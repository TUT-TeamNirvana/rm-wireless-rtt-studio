"""Explicitly connected tuning workstation."""
import argparse
from contextlib import closing
import json
from multiprocessing import freeze_support
from math import isfinite
import sys
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from dataclasses import asdict
import sqlite3
from pathlib import Path
from secrets import randbelow
from struct import pack
from time import monotonic

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QApplication, QDoubleSpinBox, QFileDialog, QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QMainWindow, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from rm_rtt_workbench.app.qt_main import STYLE
from rm_rtt_workbench.app.qt_widgets import number, scroll
from rm_rtt_workbench.core.config import load_config
from rm_rtt_workbench.core.protocol import Msg, Status
from rm_rtt_workbench.core.registry_model import RegistryModel
from .sysid_bridge import SweepCapture, identify_and_tune, init_tuner_worker, ram_updates
from rm_rtt_workbench.io.storage_sqlite import SQLiteReader
from rm_rtt_workbench.io.transport_jlink import JLinkTransport
from rm_rtt_workbench.io.transport_openocd import OpenOcdTransport
from rm_tuning.transport_sim import VirtualRobotTransport
from .watcher import TuningWatcher


def _save_result(path, uid, seq, result):
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("UPDATE sweeps SET result=? WHERE session_uid=? AND last_seq=?",
                   (json.dumps(result, ensure_ascii=False, allow_nan=False), uid, seq))


class TuningWidget(QWidget):
    set_requested = Signal(int, float)
    reset_requested = Signal()
    sweep_requested = Signal(float)
    stop_requested = Signal()
    apply_requested = Signal()
    export_requested = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        form_widget = QWidget()
        self.form = QGridLayout(form_widget)
        layout.addWidget(scroll(form_widget), 2)
        self.editors, self.actual, self.send_buttons = {}, {}, []
        bar = QHBoxLayout()
        self.reset = QPushButton("恢复上电基线")
        self.reset.clicked.connect(self.reset_requested)
        bar.addWidget(self.reset)
        bar.addWidget(QLabel("动态激励上限 [N*m]"))
        self.amplitude = QDoubleSpinBox()
        self.amplitude.setDecimals(3)
        bar.addWidget(self.amplitude)
        self.start = QPushButton("扫频并自动整定")
        self.start.clicked.connect(lambda: self.sweep_requested.emit(self.amplitude.value()))
        bar.addWidget(self.start)
        self.stop = QPushButton("停止扫频")
        self.stop.clicked.connect(self.stop_requested)
        bar.addWidget(self.stop)
        self.apply = QPushButton("下发整定值到 RAM")
        self.apply.clicked.connect(self.apply_requested)
        bar.addWidget(self.apply)
        self.export = QPushButton("导出 C99 .h")
        self.export.clicked.connect(self.export_requested)
        bar.addWidget(self.export)
        layout.addLayout(bar)
        self.status = QLabel("等待车辆注册表")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.metrics = QTableWidget(0, 3)
        self.metrics.setHorizontalHeaderLabels(("指标", "当前参数", "整定参数"))
        self.metrics.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.metrics.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.metrics, 1)
        self.enable(False, False, False, False)

    def rebuild(self, manifest, values):
        while self.form.count():
            self.form.takeAt(0).widget().deleteLater()
        self.editors.clear()
        self.actual.clear()
        self.send_buttons.clear()
        for i, name in enumerate(("RAM 参数", "范围 / 单位", "车端生效值", "待下发值", "")):
            self.form.addWidget(QLabel(name), 0, i)
        for row, param in enumerate(manifest["params"], 1):
            key = param["id"]
            value = values[key]
            editor = QDoubleSpinBox()
            editor.setDecimals(7)
            editor.setRange(param["min"], param["max"])
            editor.setValue(value)
            effective = QLabel(number(value, 6))
            send = QPushButton("下发")
            send.clicked.connect(lambda checked=False, k=key, e=editor: self.set_requested.emit(k, e.value()))
            self.editors[key], self.actual[key] = editor, effective
            self.send_buttons.append(send)
            limits = f"[{param['min']:.6g}, {param['max']:.6g}] {param['unit']}"
            for col, widget in enumerate((QLabel(param["name"]), QLabel(limits), effective, editor, send)):
                self.form.addWidget(widget, row, col)
        if manifest["sweep"]:
            limit = manifest["sweep"]["torque_limit_nm"]
            self.amplitude.setRange(min(limit, 0.001), limit)
            self.amplitude.setValue(min(0.65, limit))
        self.status.setText("已读取车辆 RAM 参数")

    def update_values(self, values, update_editor=False):
        for key, value in values.items():
            if key in self.actual:
                self.actual[key].setText(number(value, 6))
                if update_editor and isfinite(value):
                    self.editors[key].setValue(value)

    def enable(self, ready, sweep_allowed, active, result, busy=False):
        for button in self.send_buttons:
            button.setEnabled(ready and not active and not busy)
        self.reset.setEnabled(ready and bool(self.editors) and not active and not busy)
        self.start.setEnabled(ready and sweep_allowed and not active and not busy)
        self.amplitude.setEnabled(self.start.isEnabled())
        self.stop.setEnabled(ready and active)
        self.apply.setEnabled(ready and result and not active and not busy)
        self.export.setEnabled(result)

    def show_result(self, result):
        before, after = result.tuning.baseline_metrics, result.tuning.tuned_metrics
        fields = {
            "上升时间 [ms]": "rise_time_ms",
            "稳定时间 [ms]": "settling_time_ms",
            "超调 [%]": "overshoot_pct",
            "稳态误差 [rad]": "steady_state_error_rad",
            "5 Hz 相位滞后 [deg]": "sine_phase_lag_deg",
            "5 Hz RMS 误差 [rad]": "sine_rms_error_rad",
            "实际峰值力矩 [N*m]": "peak_actual_nm",
            "期望峰值力矩 [N*m]": "peak_desired_raw_nm",
        }
        self.metrics.setRowCount(len(fields))
        for row, (label, key) in enumerate(fields.items()):
            for col, text in enumerate((label, number(getattr(before, key)), number(getattr(after, key)))):
                self.metrics.setItem(row, col, QTableWidgetItem(text))


class TuningWindow(QMainWindow):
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
        self.pending = {}
        self.capture = self.result = None
        self.capture_deadline = None
        self.tuning_busy = False
        self.ram_batch = deque()
        self.ram_applied = 0
        self.batch_seq = None
        # SIL is CPU-bound. Keep the interpreter running heartbeats independent.
        self.pool = ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn"),
                                        initializer=init_tuner_worker)
        self.setWindowTitle(f"在线整定 · {config.transport} · 仅写入 RAM")
        self.resize(920, 720)
        self.setStyleSheet(STYLE)
        self.tuning = TuningWidget()
        self.setCentralWidget(self.tuning)
        self.frame_received.connect(self._on_frame)
        self.state_received.connect(self._on_state)
        self.tuning_finished.connect(self._on_tuned)
        self.tuning.set_requested.connect(self._set_param)
        self.tuning.reset_requested.connect(lambda: self._send(Msg.RESET_PARAMS))
        self.tuning.sweep_requested.connect(self._start_sweep)
        self.tuning.stop_requested.connect(lambda: self._send(Msg.SWEEP_STOP))
        self.tuning.apply_requested.connect(self._apply)
        self.tuning.export_requested.connect(self._export)
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()
        self._reset_session(None)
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
        if self.config.transport == "sim":
            settings = self.config.sim
            self.transport = VirtualRobotTransport(**settings, boot_id=randbelow(65535) + 1)
        elif self.config.transport == "openocd":
            self.transport = OpenOcdTransport(self.config.openocd)
        else:
            self.transport = JLinkTransport(**self.config.jlink)
        self.watcher = TuningWatcher(self.transport, self.config.storage["db_path"],
                                  **self.config.watcher, **self.config.safety,
                                  on_frame=lambda *args: self.frame_received.emit(gen, *args),
                                  on_state=lambda state: self.state_received.emit(gen, state))
        self.watcher.start()

    def _reset_session(self, uid):
        self.ready = False
        self.session_uid = uid
        self.registry = RegistryModel()
        self.point = None
        self.pending.clear()
        self.ram_batch.clear()
        self.ram_applied = 0
        self.batch_seq = None
        self.capture = self.result = None
        self.capture_deadline = None
        self.tuning_busy = False
        self.tuning.metrics.setRowCount(0)
        self.tuning.rebuild(dict(params=[], sweep=None), {})
        self.tuning.status.setText("等待车辆注册表")
        self._enable()

    def _on_state(self, generation, state):
        if generation == self.generation and state != "已连接":
            self._reset_session(None)
            self.tuning.status.setText(state)

    def _on_frame(self, generation, point, msg, data):
        if generation != self.generation:
            return
        if self.session_uid != point.session_uid:
            self._reset_session(point.session_uid)
        self.point = point
        self.registry.apply(msg, data)
        if msg == Msg.MANIFEST:
            self.ready = bool(data.get("tuning"))
            if not self.ready:
                self._reset_session(point.session_uid)
                self.tuning.status.setText("未检测到整定固件，禁止在线修改")
                return
            self.tuning.rebuild(data, self.registry.params)
            self.tuning.status.setText(f"{data['vehicle']} · 已连接整定固件")
            self._enable()
        elif msg == Msg.PARAM_SNAPSHOT:
            self.tuning.update_values(self.registry.params, update_editor=True)
        elif msg == Msg.ACK:
            self._ack(data)
        elif msg == Msg.SYSID_CHUNK and self.capture is not None:
            self._ingest(data)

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
        self.tuning.status.setToolTip("")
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
        future = self.pool.submit(identify_and_tune, self.capture, manifest["sweep"],
                                  current_gains=gains, delay_ms=None)
        generation, uid, seq = self.generation, self.session_uid, self.point.seq
        self.capture = self.capture_deadline = None
        self.tuning_busy = True
        self.tuning.status.setText("正在辨识模型和运行 SIL 鲁棒整定")
        self._enable()

        def finished(job):
            try:
                outcome = job.result()
            except Exception as exc:
                outcome = exc
            try:
                if isinstance(outcome, Exception):
                    summary = {"error": str(outcome)}
                else:
                    summary = dict(identification=outcome.identification, settings=outcome.settings,
                                   before=asdict(outcome.tuning.baseline_metrics),
                                   after=asdict(outcome.tuning.tuned_metrics),
                                   evaluations=outcome.tuning.evaluations, passed=bool(outcome.tuning.best.passed))
                _save_result(self.reader.path, uid, seq, summary)
            except (sqlite3.Error, ValueError, TypeError) as exc:
                outcome = RuntimeError(f"整定结果归档失败 · {exc}")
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
            tones = detail["quality"]["coherence"]
            self.tuning.status.setToolTip("命令力矩与 IMU 角度的相干度\n" + "\n".join(
                f"{hz} Hz   {value:.3f}" for hz, value in tones.items()))
            self.tuning.status.setText(
                f"整定完成 · {result.tuning.evaluations} 次 SIL 评估  |  "
                f"命令力矩等效模型 · 估计延迟 {detail['delay_ms']:.1f} ms  |  "
                f"验证误差 {detail['quality']['validation_nrmse']:.1%}  |  "
                f"原始残差 {detail['residual_rms_nm']:.4f} N*m")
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

    def closeEvent(self, event):
        self.generation += 1
        self.timer.stop()
        self._close_transport()
        self.pool.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)


def main():
    freeze_support()
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[2] / "config/default_workbench.toml")
    parser.add_argument("--transport", choices=("sim", "openocd", "jlink"), default="sim")
    args = parser.parse_args()
    config = load_config(args.config, transport=args.transport)
    app = QApplication(sys.argv[:1])
    window = TuningWindow(config)
    window.show()
    return app.exec()
