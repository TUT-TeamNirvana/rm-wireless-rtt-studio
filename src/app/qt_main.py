"""Desktop assembly. The capture thread owns the transport and SQLite writer."""

from collections import deque
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from secrets import randbelow
from struct import pack
from time import monotonic, time_ns

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QMainWindow,
                               QTabWidget, QVBoxLayout, QWidget)

from ..core.protocol import LEVELS, Msg, Status
from ..core.registry_model import RegistryModel
from ..core.sysid_bridge import SweepCapture, identify_and_tune, init_tuner_worker, ram_updates
from ..io.storage_sqlite import SQLiteReader
from ..io.transport_base import RttWatcher
from ..io.transport_jlink import JLinkTransport
from ..io.transport_openocd import OpenOcdTransport
from ..io.transport_sim import VirtualRobotTransport
from .qt_widgets import MonitorWidget, TimelineWidget, TuningWidget, number

STYLE = """
QMainWindow, QWidget { background: #101823; color: #e1edf7; font-size: 13px; }
QLabel#vehicleTitle { font-size: 25px; font-weight: 650; color: #e8f4ff; }
QGroupBox { border: 1px solid #2b4057; border-radius: 6px; margin-top: 12px;
            padding: 10px 7px 6px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; color: #83d2f2; }
QTabBar::tab { background: #192735; padding: 9px 20px; }
QTabBar::tab:selected { background: #254159; color: #a9e6ff; }
QPushButton, QComboBox, QLineEdit, QDoubleSpinBox { background: #21354a;
    border: 1px solid #365775; padding: 5px 8px; border-radius: 4px; }
QPushButton:hover { background: #325674; }
QPushButton:disabled { color: #8293a6; background: #1a2531; }
QHeaderView::section { color: #a9c5d9; background: #1c3043; padding: 5px; border: 0; }
QTableWidget, QPlainTextEdit { background: #141f2d; gridline-color: #294057; }
QTableWidget::item:selected { background: #286084; color: #fff; }
"""


class WorkbenchWindow(QMainWindow):
    frame_received = Signal(int, object, object, object)
    state_received = Signal(int, str)
    tuning_finished = Signal(int, str, object)

    def __init__(self, config, *, autostart=True):
        super().__init__()
        self.config = config
        self.reader = SQLiteReader(config.storage["db_path"])
        self.registry = RegistryModel()
        self.generation = 0
        self.session_uid = None
        self.transport = self.watcher = None
        self.ready = False
        self.point = None
        self.arrivals = deque()
        self.pending = {}
        self.capture = self.result = None
        self.capture_deadline = None
        self.tuning_busy = False
        self.ram_batch = deque()
        self.ram_applied = 0
        self.batch_seq = None
        self.logs_dirty = False
        # SIL is CPU-bound. Keep the interpreter running heartbeats independent.
        self.pool = ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn"),
                                        initializer=init_tuner_worker)
        self.setWindowTitle("RoboMaster RTT 工作台")
        self.resize(1280, 900)
        self.setStyleSheet(STYLE)
        root = QWidget()
        base = QVBoxLayout(root)
        base.setContentsMargins(16, 12, 16, 12)
        header = QHBoxLayout()
        header.addWidget(QLabel("RoboMaster RTT 工作台"))
        header.addStretch()
        header.addWidget(QLabel(config.transport.upper()))
        self.profile = QComboBox()
        self.profile.addItem("全车步兵", "infantry")
        self.profile.addItem("关节测试台", "joint")
        self.profile.setCurrentIndex(self.profile.findData(config.sim["profile"]))
        if config.transport == "sim":
            header.addWidget(self.profile)
        else:
            self.profile.hide()
        base.addLayout(header)
        self.tabs = QTabWidget()
        self.monitor, self.timeline, self.tuning = MonitorWidget(), TimelineWidget(), TuningWidget()
        self.tabs.addTab(self.monitor, "整车监控")
        self.tabs.addTab(self.timeline, "上电时序")
        self.tabs.addTab(self.tuning, "RAM 调参与扫频")
        base.addWidget(self.tabs)
        self.setCentralWidget(root)

        self.frame_received.connect(self._on_frame)
        self.state_received.connect(self._on_state)
        self.tuning_finished.connect(self._on_tuned)
        self.timeline.selected.connect(self._inspect)
        self.timeline.filter_changed.connect(self._mark_logs_dirty)
        self.tuning.set_requested.connect(self._set_param)
        self.tuning.reset_requested.connect(lambda: self._send(Msg.RESET_PARAMS))
        self.tuning.sweep_requested.connect(self._start_sweep)
        self.tuning.stop_requested.connect(lambda: self._send(Msg.SWEEP_STOP))
        self.tuning.apply_requested.connect(self._apply)
        self.tuning.export_requested.connect(self._export)
        self.profile.currentIndexChanged.connect(self._connect)
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()
        if autostart:
            self._connect()

    def _close_transport(self):
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None
        if isinstance(self.transport, OpenOcdTransport):
            self.transport.shutdown()
        self.transport = None

    def _connect(self, *_):
        self.generation += 1
        gen = self.generation
        self._close_transport()
        self._reset_session(None)
        self.monitor.connection.setText("后台守候")
        if self.config.transport == "sim":
            settings = {**self.config.sim, "profile": self.profile.currentData()}
            self.transport = VirtualRobotTransport(**settings, boot_id=randbelow(65535) + 1)
        elif self.config.transport == "openocd":
            self.transport = OpenOcdTransport(self.config.openocd)
        else:
            self.transport = JLinkTransport(**self.config.jlink)
        self.watcher = RttWatcher(self.transport, self.config.storage["db_path"],
                                  **self.config.watcher, **self.config.safety,
                                  on_frame=lambda *args: self.frame_received.emit(gen, *args),
                                  on_state=lambda state: self.state_received.emit(gen, state))
        self.watcher.start()

    def _reset_session(self, uid):
        self.ready = False
        self.session_uid = uid
        self.registry = RegistryModel()
        self.point = None
        self.arrivals.clear()
        self.pending.clear()
        self.ram_batch.clear()
        self.ram_applied = 0
        self.batch_seq = None
        self.capture = self.result = None
        self.capture_deadline = None
        self.tuning_busy = False
        self.tuning.metrics.setRowCount(0)
        self.monitor.rebuild(dict(vehicle="等待车辆", motors=[], has_referee=False))
        self.monitor.referee.setText("等待车辆注册表")
        self.monitor.health.setText("Boot ID —  |  运行时间 — ms  |  帧率 — /s  |  丢包 —")
        self.tuning.rebuild(dict(params=[], sweep=None), {})
        self.tuning.status.setText("等待车辆注册表")
        self.timeline.render([])
        self.timeline.details.clear()
        self._enable()

    def _on_state(self, generation, state):
        if generation != self.generation:
            return
        self.monitor.connection.setText(state)
        if state != "已连接":
            self.ready = False
            if self.capture is not None or self.pending or self.ram_batch:
                self.tuning.status.setText("连接已中断，未确认操作已取消")
            self.capture = self.capture_deadline = None
            self.pending.clear()
            self.ram_batch.clear()
            self.batch_seq = None
        self._enable()

    def _on_frame(self, generation, point, msg, data):
        if generation != self.generation:
            return
        if self.session_uid != point.session_uid:
            self._reset_session(point.session_uid)
        self.point = point
        self.arrivals.append(point.host_ts_ms)
        previous = self.registry.manifest
        edges = self.registry.apply(msg, data)
        if msg == Msg.MANIFEST:
            self.ready = True
            descriptors = ("vehicle", "motors", "params", "has_referee", "sweep")
            if previous is None or any(previous[k] != data[k] for k in descriptors):
                self.result = None
                self.tuning.metrics.setRowCount(0)
                self.monitor.rebuild(data)
                if self.registry.motors:
                    self.monitor.update_motors(point.mcu_ms, self.registry.motors.values())
                if self.registry.referee:
                    self.monitor.update_referee(self.registry.referee)
                self.tuning.rebuild(data, self.registry.params)
            self._enable()
        elif msg == Msg.MOTOR_BATCH:
            self.monitor.update_motors(point.mcu_ms, data)
        elif msg == Msg.REFEREE and (previous is None or previous["has_referee"]):
            self.monitor.update_referee(data)
        elif msg == Msg.PARAM_SNAPSHOT:
            self.tuning.update_values(self.registry.params, update_editor=True)
        elif msg == Msg.ACK:
            self._ack(data)
        elif msg == Msg.SYSID_CHUNK and self.capture is not None:
            self._ingest(data)
        if msg == Msg.LOG or point.gap or point.new_boot or edges:
            self.logs_dirty = True

    def _enable(self):
        manifest = self.registry.manifest
        self.tuning.enable(self.ready, bool(manifest and manifest["sweep"]),
                           self.capture is not None, self.result is not None,
                           self.tuning_busy or bool(self.pending) or bool(self.ram_batch))

    def _send(self, command, payload=b""):
        try:
            if self.watcher is None or not self.ready:
                raise ConnectionError("车辆尚未就绪")
            seq = self.watcher.send(command, payload)
        except (OSError, ValueError) as exc:
            self.tuning.status.setText(str(exc))
            return False
        self.pending[seq] = (command, monotonic() + 1.0, payload)
        self._enable()
        return seq

    def _set_param(self, key, value):
        self._send(Msg.SET_PARAM, pack("<Hf", key, value))

    def _ack(self, data):
        seq = data["request_seq"]
        pending = self.pending.get(seq)
        if pending is None:
            return
        command, _, payload = pending
        if data["command"] != command or (command == Msg.SET_PARAM and
                                          data["id"] != int.from_bytes(payload[:2], "little")):
            return
        del self.pending[seq]
        batch = seq == self.batch_seq
        if batch:
            self.batch_seq = None
        status = Status(data["status"])
        if status != Status.OK:
            suffix = f"，已下发 {self.ram_applied} 项" if batch else ""
            self.tuning.status.setText(f"{command.name} 被车端拒绝 · {status.name}{suffix}")
            self.ram_batch.clear()
            if command == Msg.SWEEP_START:
                self.capture = self.capture_deadline = None
        elif command == Msg.SET_PARAM:
            self.tuning.update_values({data["id"]: data["effective"]}, update_editor=True)
            clamped = "（已钳位）" if data["clamped"] else ""
            self.tuning.status.setText(f"RAM 生效值 {data['effective']:.7g}{clamped}")
            if batch:
                self.ram_applied += 1
                if data["clamped"] or pack("<f", data["effective"]) != payload[2:]:
                    self.tuning.status.setText(f"整定下发中止 · 第 {self.ram_applied} 项与请求值不符")
                    self.ram_batch.clear()
                elif self.ram_batch:
                    self._next_ram()
                else:
                    self.tuning.status.setText(f"已确认 {self.ram_applied} 项 RAM 整定值")
        elif command == Msg.RESET_PARAMS:
            self.tuning.status.setText("已恢复上电 RAM 基线")
        elif command == Msg.SWEEP_START:
            self.tuning.status.setText("采集中 · 0 / 15000，采样周期 1 ms")
        self._enable()

    def _start_sweep(self, amplitude_nm):
        if self.capture is not None or self.tuning_busy:
            return
        self.capture = SweepCapture()
        self.capture_deadline = monotonic() + 22
        self.result = None
        self.tuning.metrics.setRowCount(0)
        if not self._send(Msg.SWEEP_START, pack("<f", amplitude_nm)):
            self.capture = self.capture_deadline = None
        self._enable()

    def _ingest(self, data):
        try:
            complete = self.capture.ingest(data)
        except ValueError as exc:
            self.capture = self.capture_deadline = None
            if "samples" in data:
                self._send(Msg.SWEEP_STOP)
            self.tuning.status.setText(str(exc))
            self._enable()
            return
        if not complete:
            self.tuning.status.setText(f"采集中 · {len(self.capture.samples)} / 15000，采样周期 1 ms")
            return
        manifest = self.registry.manifest
        gains = {p["name"]: self.registry.params[p["id"]] for p in manifest["params"]}
        future = self.pool.submit(identify_and_tune, self.capture, manifest["sweep"], current_gains=gains)
        generation, uid = self.generation, self.session_uid
        self.capture = self.capture_deadline = None
        self.tuning_busy = True
        self.tuning.status.setText("正在辨识模型和运行 SIL 鲁棒整定")
        self._enable()

        def finished(job):
            try:
                outcome = job.result()
            except Exception as exc:
                outcome = exc
            self.tuning_finished.emit(generation, uid, outcome)

        future.add_done_callback(finished)

    def _on_tuned(self, generation, uid, result):
        if generation != self.generation or uid != self.session_uid:
            return
        self.tuning_busy = False
        if isinstance(result, Exception):
            self.tuning.status.setText(f"整定失败 · {result}")
        else:
            self.result = result
            self.tuning.show_result(result)
            detail = result.identification
            self.tuning.status.setText(
                f"整定完成 · {result.tuning.evaluations} 次 SIL 评估  |  "
                f"辨识采用延迟 {detail['delay_ms']:.1f} ms  |  原始残差 {detail['residual_rms_nm']:.4f} N*m")
        self._enable()

    def _apply(self):
        try:
            self.ram_batch.extend(ram_updates(self.result, self.registry.manifest))
        except ValueError as exc:
            self.tuning.status.setText(str(exc))
            return
        self.ram_applied = 0
        self._next_ram()

    def _next_ram(self):
        key, value = self.ram_batch[0]
        seq = self._send(Msg.SET_PARAM, pack("<Hf", key, value))
        if seq is False:
            self.ram_batch.clear()
            self._enable()
        else:
            self.batch_seq = seq
            self.ram_batch.popleft()

    def _export(self):
        if self.result is None:
            return
        name, _ = QFileDialog.getSaveFileName(self, "导出 C99 参数头文件",
                                             "gimbal_params_generated.h", "C header (*.h)")
        if name:
            try:
                Path(name).write_text(self.result.header, encoding="ascii")
            except OSError as exc:
                self.tuning.status.setText(f"导出失败 · {exc}")
            else:
                self.tuning.status.setText(f"已导出 {name}")

    def _mark_logs_dirty(self, *_):
        self.logs_dirty = True

    def _paint_logs(self):
        level = self.timeline.level.currentText()
        keyword = self.timeline.search.text().strip().casefold()
        logs = self.reader.query_rtt_logs(self.session_uid, min_level=level, limit=5000)
        rows = [(r["seq"], r["mcu_ms"], r["level"], r["tag"], r["message"]) for r in logs]
        for event in self.reader.summarize_fault_timeline(self.session_uid):
            kind = event["kind"]
            if kind == "LOG":
                continue
            severity = "WARN" if kind in ("GAP_EVENT", "WATCHDOG", "MOTOR_FAULT",
                                          "MOTOR_OFFLINE", "REFEREE_OFFLINE",
                                          "MALFORMED_PAYLOAD") else "INFO"
            if LEVELS.index(severity) < LEVELS.index(level):
                continue
            details = event.get("details", {})
            message = (f"缺失 seq {details['first_seq']}–{details['last_seq']}，共 {details['missed']} 帧"
                       if kind == "GAP_EVENT" else details.get("message", details.get("name", kind)))
            rows.append((event["seq"], event["mcu_ms"], severity, kind, message))
        self.timeline.render(sorted((r for r in rows if keyword in f"{r[3]} {r[4]}".casefold()),
                                    key=lambda r: (r[0], r[1])))

    def _inspect(self, mcu_ms):
        if self.session_uid:
            context = self.reader.inspect_context_around_time(mcu_ms, 500, self.session_uid)
            self.timeline.show_context(context, self.registry)
            self.monitor.mark(mcu_ms)

    def _refresh(self):
        now = monotonic()
        if self.capture_deadline is not None and now >= self.capture_deadline:
            self.capture = self.capture_deadline = None
            self._send(Msg.SWEEP_STOP)
            self.tuning.status.setText("扫频等待超时，已请求停止")
            self._enable()
        for seq, (command, deadline, _) in list(self.pending.items()):
            if now < deadline:
                continue
            del self.pending[seq]
            self.batch_seq = None
            self.ram_batch.clear()
            if command == Msg.SWEEP_START:
                self.capture = self.capture_deadline = None
                self._send(Msg.SWEEP_STOP)
            self.tuning.status.setText(f"{command.name} ACK 超时 · 车端生效状态待确认")
            self._enable()
        if self.point:
            now_ms = time_ns() // 1_000_000
            while self.arrivals and self.arrivals[0] <= now_ms - 1000:
                self.arrivals.popleft()
            h = self.registry.health or {}
            manifest = self.registry.manifest or {}
            self.monitor.health.setText(
                f"Boot ID {self.point.boot_id}  |  运行 {self.point.mcu_ms} ms  |  "
                f"{len(self.arrivals)} 帧/s  |  丢包 {self.point.dropped_frames}  |  "
                f"上电队列丢弃 {manifest.get('boot_dropped_frames', '—')}  |  "
                f"CPU {number(h.get('cpu_pct'), 1)}%  |  CAN 错误 {h.get('can_error_count', '—')}")
            self.monitor.draw()
        if self.session_uid is not None and self.logs_dirty:
            self.logs_dirty = False
            self._paint_logs()

    def closeEvent(self, event):
        self.generation += 1
        self.timer.stop()
        self._close_transport()
        self.pool.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)
