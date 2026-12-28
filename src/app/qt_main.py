"""Desktop assembly. The capture thread owns the transport and SQLite writer."""

from collections import deque
import sqlite3
from secrets import randbelow
from struct import pack
from time import monotonic, time_ns

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QMainWindow, QLineEdit, QPushButton,
                               QTabWidget, QVBoxLayout, QWidget)

from ..core.protocol import LEVELS, Msg, Stream
from ..core.registry_model import RegistryModel
from ..io.probe_discovery import DeviceOption, build_device_options, discover_usb_probes
from ..io.storage_sqlite import SQLiteReader
from ..io.archive import RecordingEditor
from .replay import ReplayWidget
from ..io.transport_base import RttWatcher
from ..io.transport_jlink import JLinkTransport
from ..io.transport_openocd import OpenOcdTransport
from ..io.transport_sim import VirtualRobotTransport
from .qt_widgets import MonitorWidget, TimelineWidget, number

STYLE = """
QMainWindow, QWidget {
    background: #0e131b;
    color: #f5f5f7;
    font-family: "Segoe UI Variable Text", "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif;
    font-size: 13px;
}
QLabel, QCheckBox { background: transparent; }
QWidget#motorHeader QLabel { color: #9eafc4; font-size: 12px; }
QLabel#transportPill {
    background: #19212d;
    color: #8e8e93;
    border: 1px solid rgba(84, 84, 88, 0.55);
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#vehicleTitle {
    font-size: 18px;
    font-weight: 700;
    color: #ffffff;
    letter-spacing: -0.3px;
}
QLabel#secondaryText {
    color: rgba(235, 235, 245, 0.65);
    font-size: 12px;
}
QScrollArea {
    border: none;
    background: transparent;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QGroupBox {
    background: #19212d;
    border: 1px solid rgba(84, 84, 88, 0.45);
    border-radius: 12px;
    margin-top: 22px;
    padding: 14px 14px 12px 14px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    top: 2px;
    padding: 0 4px;
    color: rgba(235, 235, 245, 0.68);
    font-size: 12px;
    font-weight: 600;
}
QTabWidget::pane {
    border: none;
    background: transparent;
    margin-top: 8px;
}
QTabBar {
    background: #19212d;
    border-radius: 10px;
}
QTabBar::tab {
    background: transparent;
    color: rgba(235, 235, 245, 0.65);
    padding: 7px 18px;
    margin: 3px;
    border-radius: 7px;
    font-weight: 500;
    min-height: 20px;
}
QTabBar::tab:hover {
    color: #ffffff;
    background: rgba(120, 120, 128, 0.20);
}
QTabBar::tab:selected {
    background: #155e95;
    color: #ffffff;
    font-weight: 600;
}
QPushButton {
    background: #253140;
    color: #f5f5f7;
    border: 1px solid rgba(84, 84, 88, 0.55);
    padding: 5px 14px;
    border-radius: 8px;
    min-height: 20px;
    font-weight: 500;
}
QPushButton:hover {
    background: #3a3a3c;
    border-color: rgba(120, 120, 128, 0.75);
}
QPushButton:pressed {
    background: #0a84ff;
    border-color: #0a84ff;
    color: #ffffff;
}
QPushButton:checked {
    background: #0974df;
    border-color: #0a84ff;
    color: #ffffff;
}
QPushButton:disabled {
    color: rgba(235, 235, 245, 0.30);
    background: #19212d;
    border-color: rgba(84, 84, 88, 0.25);
}
QComboBox, QLineEdit, QDoubleSpinBox {
    background: #19212d;
    color: #f5f5f7;
    border: 1px solid rgba(84, 84, 88, 0.55);
    padding: 5px 10px;
    border-radius: 8px;
    min-height: 20px;
}
QComboBox:hover, QLineEdit:hover, QDoubleSpinBox:hover {
    border-color: rgba(142, 142, 147, 0.8);
}
QComboBox:focus, QLineEdit:focus, QDoubleSpinBox:focus {
    border-color: #0a84ff;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background: #253140;
    color: #f5f5f7;
    border: 1px solid rgba(84, 84, 88, 0.7);
    border-radius: 8px;
    selection-background-color: #0a84ff;
    selection-color: #ffffff;
    outline: none;
}
QCheckBox {
    spacing: 7px;
    color: #f5f5f7;
}
QCheckBox::indicator:unchecked {
    background: #253140;
    border-radius: 4px;
    border: 1px solid #728399;
}
QProgressBar {
    background: #253140;
    border: none;
    border-radius: 6px;
    height: 18px;
    text-align: center;
    color: #ffffff;
    font-size: 11px;
    font-weight: 600;
}
QProgressBar::chunk {
    background: #0a84ff;
    border-radius: 6px;
}
QHeaderView::section {
    color: rgba(235, 235, 245, 0.65);
    background: #19212d;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid rgba(84, 84, 88, 0.45);
    font-weight: 600;
}
QTableWidget, QPlainTextEdit {
    background: #121923;
    border: 1px solid rgba(84, 84, 88, 0.45);
    border-radius: 10px;
    gridline-color: rgba(84, 84, 88, 0.30);
}
QTableWidget::item:selected {
    background: #0974df;
    color: #ffffff;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: rgba(142, 142, 147, 0.40);
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(142, 142, 147, 0.65);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
"""


class WorkbenchWindow(QMainWindow):
    frame_received = Signal(int, object, object, object)
    state_received = Signal(int, str)

    def __init__(self, config, *, autostart=True, probe_scanner=discover_usb_probes):
        super().__init__()
        self.config = config
        self._probe_scanner = probe_scanner
        self._device_options: list[DeviceOption] = []
        self.is_connected = False
        self.active_device: DeviceOption | None = None
        self.reader = SQLiteReader(config.storage["db_path"])
        self.editor = RecordingEditor(self.reader.path)
        self.recording_id = None
        self.snapshot_deadline = None
        self.registry = RegistryModel()
        self.generation = 0
        self.session_uid = None
        self.transport = self.watcher = None
        self.ready = False
        self.point = None
        self.arrivals = deque()
        self._rx_bytes_prev = 0
        self._rx_bytes_at = monotonic()
        self._rx_kbps = 0.0
        self.logs_dirty = False
        self.setWindowTitle("RoboMaster RTT 工作台")
        self.resize(1280, 900)
        self.setStyleSheet(STYLE)
        root = QWidget()
        base = QVBoxLayout(root)
        base.setContentsMargins(16, 12, 16, 12)
        controls = QWidget()
        header = QHBoxLayout(controls)
        header.setContentsMargins(8, 0, 0, 0)
        header.setSpacing(8)
        self.profile = QComboBox()
        self.profile.addItem("全车步兵", "infantry")
        self.profile.addItem("关节测试台", "joint")
        self.profile.addItem("哨兵云台板", "gimbal")
        self.profile.addItem("哨兵底盘板", "chassis")
        self.profile.setCurrentIndex(self.profile.findData(config.sim["profile"]))
        self.profile.hide()

        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(190)
        self.device_combo.setMaximumWidth(260)
        self.device_combo.setToolTip("选择要连接的调试器或 J-Link 设备")
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setToolTip("重新扫描本机已插入的 USB 调试器")
        self.refresh_btn.clicked.connect(self.refresh_devices)
        self.connect_btn = QPushButton("连接")
        self.connect_btn.setToolTip("连接或断开当前选中的设备")
        self.connect_btn.clicked.connect(self._toggle_connection)

        self.tabs = QTabWidget()
        self.monitor, self.timeline = MonitorWidget(), TimelineWidget()
        self.tabs.setCornerWidget(controls)
        self.tabs.addTab(self.monitor, "电机与波形")
        self.shooter_tab_index = self.tabs.addTab(self.monitor.shooter_tab, "发射机构")
        self.supcap_tab_index = self.tabs.addTab(self.monitor.supcap_tab, "超级电容")
        self.tabs.addTab(self.timeline, "运行日志")
        self.replay = ReplayWidget(self.reader, self.editor)
        self.tabs.addTab(self.replay, "历史回放")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.note = QLineEdit()
        self.note.setPlaceholderText("录制备注（选填）")
        self.note.setMaximumWidth(140)
        self.record = QPushButton("开始录制")
        self.record.setEnabled(False)
        self.record.clicked.connect(self._record)
        header.addWidget(self.note)
        header.addWidget(self.record)
        header.addWidget(self.device_combo)
        header.addWidget(self.refresh_btn)
        header.addWidget(self.connect_btn)
        header.addWidget(self.monitor.connection)
        self.timeline.review.clicked.connect(self._review)
        self.monitor.review.clicked.connect(self._last_fault)
        self.record_error = ""
        self.tabs.setTabVisible(self.shooter_tab_index, False)
        self.tabs.setTabVisible(self.supcap_tab_index, False)
        base.addWidget(self.tabs)
        self.setCentralWidget(root)

        self.frame_received.connect(self._on_frame)
        self.state_received.connect(self._on_state)
        self.timeline.selected.connect(self._inspect)
        self.timeline.filter_changed.connect(self._mark_logs_dirty)
        self.monitor.subscription_changed.connect(self._set_subscription)
        self.profile.currentIndexChanged.connect(self._on_profile_changed)
        self.refresh_devices(prefer_config=True)
        self._apply_disconnected_ui("未连接")

        self.plot_timer = QTimer(self, interval=33)
        self.plot_timer.timeout.connect(self.monitor.draw)
        self.plot_timer.start()
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._refresh)
        self.timer.start()
        if autostart:
            self.connect_selected()

    def _default_option_key(self) -> str:
        if self.config.transport == "sim":
            return f"sim:{self.config.sim['profile']}"
        if self.config.transport == "jlink":
            return f"jlink:{self.config.jlink['host']}:{self.config.jlink['rtt_port']}"
        serial = str(self.config.openocd.get("adapter_serial", "")).strip().upper()
        return f"openocd:{serial or 'default'}"

    def refresh_devices(self, *_args, prefer_config: bool = False):
        previous_key = None if prefer_config else (self.device_combo.currentData() or None)
        probes = self._probe_scanner() if self._probe_scanner is not None else []
        self._device_options = build_device_options(self.config, probes)
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for opt in self._device_options:
            self.device_combo.addItem(opt.label, opt.key)
        target_index = -1
        if previous_key:
            target_index = self.device_combo.findData(previous_key)
        if target_index < 0 and prefer_config:
            if self.config.transport == "sim":
                target_index = self.device_combo.findData(self._default_option_key())
            else:
                # Prefer an actually connected probe first, then config's default serial
                detected_idx = next(
                    (i for i, opt in enumerate(self._device_options) if opt.detected), -1
                )
                cfg_idx = self.device_combo.findData(self._default_option_key())
                if cfg_idx >= 0 and self._device_options[cfg_idx].detected:
                    target_index = cfg_idx
                elif detected_idx >= 0:
                    target_index = detected_idx
                elif cfg_idx >= 0:
                    target_index = cfg_idx
        if target_index < 0 and self._device_options:
            target_index = 0
        if target_index >= 0:
            self.device_combo.setCurrentIndex(target_index)
        self.device_combo.blockSignals(False)

    def current_device(self) -> DeviceOption | None:
        key = self.device_combo.currentData()
        for opt in self._device_options:
            if opt.key == key:
                return opt
        return self._device_options[0] if self._device_options else None

    def _sync_connection_controls(self):
        historical = self.tabs.currentWidget() == self.replay
        locked_device = self.is_connected or self.recording_id is not None
        self.device_combo.setEnabled(not locked_device)
        self.refresh_btn.setEnabled(not locked_device)
        self.profile.setEnabled(not historical and self.recording_id is None)
        self.record.setEnabled(self.recording_id is not None or (self.ready and not historical))
        if self.is_connected:
            self.connect_btn.setText("断开")
            self.connect_btn.setStyleSheet(
                "background: #a92d42; border-color: #ff453a; color: #ffffff; font-weight: 600;"
            )
        else:
            self.connect_btn.setText("连接")
            self.connect_btn.setStyleSheet(
                "background: #0a84ff; border-color: #0a84ff; color: #ffffff; font-weight: 600;"
            )

    def _apply_disconnected_ui(self, label: str):
        self.monitor.connection.setText(label)
        self.monitor.connection.setStyleSheet("color: #9eafc4")
        self.monitor.connection.setToolTip("选择设备后点击“连接”开始监控")
        self.monitor.summary.setText("请选择设备并点击连接")
        self.monitor.sub_panel.setEnabled(False)
        self.monitor.motor_area.setEnabled(False)
        self._sync_connection_controls()

    def _toggle_connection(self):
        if self.is_connected:
            self.disconnect_device()
        else:
            self.connect_selected()

    def _on_profile_changed(self, *_):
        prof = self.profile.currentData()
        if not prof:
            return
        idx = self.device_combo.findData(f"sim:{prof}")
        if idx >= 0:
            self.device_combo.blockSignals(True)
            self.device_combo.setCurrentIndex(idx)
            self.device_combo.blockSignals(False)
        if self.is_connected:
            self.connect_selected()

    def _tab_changed(self, *_):
        historical = self.tabs.currentWidget() == self.replay
        self._sync_connection_controls()
        if historical:
            self.replay.reload()
        else:
            self.replay.pause()

    def _record(self):
        if self.recording_id is not None:
            self._finish_recording("manual")
            return
        if not self.ready or self.tabs.currentWidget() == self.replay:
            return
        self.record_error = ""
        try:
            self.recording_id = self.editor.start(self.session_uid, self.note.text())
        except (sqlite3.Error, ValueError) as exc:
            self.record_error = f"录制失败 · {exc}"
            return
        self.started = monotonic()
        self.timeline.snapshot.render("等待本次录制快照")
        try:
            self.watcher.send(Msg.GET_PARAMS, pack("<q", self.recording_id))
            self.snapshot_deadline = self.started + 2.0
        except (OSError, ValueError):
            self.timeline.snapshot.render("快照请求失败 · 录制继续")
        self.record.setText("停止录制  00:00")
        self.record.setStyleSheet("background: #a92d42; color: white;")
        self.note.setReadOnly(True)
        self.note.setCursorPosition(0)
        self.note.setToolTip(self.note.text())
        self._sync_connection_controls()

    def _finish_recording(self, reason):
        if self.recording_id is None:
            return
        try:
            self.editor.stop(self.session_uid, self.recording_id, reason)
        except sqlite3.Error as exc:
            self.record_error = f"停止录制失败 · {exc}"
            return
        self.record_error = ""
        rid, self.recording_id = self.recording_id, None
        self.snapshot_deadline = None
        self.timeline.snapshot.recording(self.reader.get_recording(rid), self.registry.manifest)
        self.record.setText("开始录制")
        self.record.setStyleSheet("")
        self.note.setReadOnly(False)
        self.note.clear()
        self.note.setToolTip("")
        historical = self.tabs.currentWidget() == self.replay
        self._sync_connection_controls()
        if historical:
            self.replay.reload(rid)

    def _review(self):
        index = self.timeline.log_list.currentRow()
        if index >= 0:
            row = self.timeline._rows[index]
            self._show_window(row[1], row[0])

    def _last_fault(self):
        if self.session_uid:
            faults = self.reader.get_recent_faults(self.session_uid, limit=1)
            if faults:
                self._show_window(faults[0]["mcu_ms"], faults[0]["seq"])

    def _show_window(self, ms, seq):
        self.tabs.setCurrentWidget(self.replay)
        self.replay.reload(session_uid=self.session_uid)
        index = next((i for i, event in enumerate(self.replay.events, 1) if event["seq"] == seq), -1)
        if index < 0:
            self.replay.faults.addItem(f"日志定位  {ms} ms", ms)
            index = self.replay.faults.count() - 1
        self.replay.faults.setCurrentIndex(index)

    def _close_transport(self):
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None
        if isinstance(self.transport, OpenOcdTransport):
            self.transport.shutdown()
        self.transport = None

    def disconnect_device(self):
        self.generation += 1
        self._finish_recording("disconnected")
        self._close_transport()
        self.is_connected = False
        self.active_device = None
        self.ready = False
        self.record.setEnabled(False)
        self.timeline.snapshot.render("已断开连接")
        self._apply_disconnected_ui("已断开")

    def _build_transport(self, option: DeviceOption):
        if option.transport == "sim":
            profile = option.params.get("profile", self.profile.currentData() or self.config.sim["profile"])
            pidx = self.profile.findData(profile)
            if pidx >= 0:
                self.profile.blockSignals(True)
                self.profile.setCurrentIndex(pidx)
                self.profile.blockSignals(False)
            settings = {**self.config.sim, "profile": profile}
            return VirtualRobotTransport(**settings, boot_id=randbelow(65535) + 1)
        if option.transport == "openocd":
            ocd_cfg = {**self.config.openocd}
            for key in ("adapter_serial", "interface_cfg", "target_cfg", "host", "rtt_port",
                        "adapter_speed", "rtt_channel", "rtt_polling_interval", "auto_launch"):
                if key in option.params:
                    ocd_cfg[key] = option.params[key]
            if "transport_mode" in option.params:
                ocd_cfg["transport"] = option.params["transport_mode"]
            if "adapter_serial" not in option.params and option.detected:
                ocd_cfg.pop("adapter_serial", None)
            return OpenOcdTransport(ocd_cfg)
        jlink_cfg = {**self.config.jlink}
        for key in ("host", "rtt_port"):
            if key in option.params:
                jlink_cfg[key] = option.params[key]
        return JLinkTransport(**jlink_cfg)

    def connect_selected(self):
        option = self.current_device()
        if option is None:
            return
        self.generation += 1
        gen = self.generation
        self._close_transport()
        self._reset_session(None)
        self.is_connected = True
        self.active_device = option
        self.monitor.connection.setText("正在连接")
        self.monitor.connection.setStyleSheet("color: #ffc466")
        self.monitor.connection.setToolTip(f"正在连接 {option.label}")
        self._sync_connection_controls()
        self.transport = self._build_transport(option)
        self.watcher = RttWatcher(self.transport, self.config.storage["db_path"],
                                  **self.config.watcher, **self.config.safety,
                                  on_frame=lambda *args: self.frame_received.emit(gen, *args),
                                  on_state=lambda state: self.state_received.emit(gen, state))
        self.watcher.start()

    def _connect(self, *_):
        self.connect_selected()

    def _reset_session(self, uid):
        self._finish_recording("reboot")
        self.record.setEnabled(False)
        self.monitor.review.hide()
        self.monitor.summary.clear()
        self.ready = False
        self.session_uid = uid
        self.registry = RegistryModel()
        self.point = None
        self.arrivals.clear()
        self._rx_bytes_prev = 0
        self._rx_bytes_at = monotonic()
        self._rx_kbps = 0.0
        self.monitor.rebuild(dict(vehicle="等待车辆", motors=[], has_referee=False))
        self.tabs.setTabVisible(self.shooter_tab_index, False)
        self.tabs.setTabVisible(self.supcap_tab_index, False)
        self.monitor.referee.setText("等待车辆注册表")
        self.monitor.health.clear()
        self.monitor.health.setToolTip("")
        self.timeline.snapshot.render("等待连接")
        self.timeline.render([])
        self.timeline.details.clear()

    def _on_state(self, generation, state):
        if generation != self.generation:
            return
        connected = state == "已连接"
        self.monitor.connection.setToolTip(state)
        self.monitor.connection.setText("●  已连接" if connected else state.split(" · ")[0])
        self.monitor.connection.setStyleSheet("color: #52dfaf" if connected else "color: #ffc466")
        self.monitor.sub_panel.setEnabled(connected)
        self.monitor.motor_area.setEnabled(connected)
        if not connected:
            self._finish_recording("disconnected")
            self.record.setEnabled(False)
            self.ready = False
            self.timeline.snapshot.render("连接已断开")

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
            self.record.setEnabled(self.tabs.currentWidget() != self.replay or self.recording_id is not None)
            descriptors = ("vehicle", "board_role", "cap_stream_mask",
                           "motors", "params", "has_referee")
            if previous is None or any(previous.get(k) != data.get(k) for k in descriptors):
                self.monitor.rebuild(data)
                caps = int(data.get("cap_stream_mask", 0))
                self.tabs.setTabVisible(self.shooter_tab_index, bool(caps & Stream.SHOOTER))
                self.tabs.setTabVisible(self.supcap_tab_index, bool(caps & Stream.SUPCAP))
                if self.registry.motors:
                    self.monitor.update_motors(point.mcu_ms, self.registry.motors.values())
                if self.registry.referee:
                    self.monitor.update_referee(self.registry.referee)
                if self.registry.shooter:
                    self.monitor.update_shooter(point.mcu_ms, self.registry.shooter)
                if self.registry.supcap:
                    self.monitor.update_supcap(point.mcu_ms, self.registry.supcap)
        elif msg == Msg.PARAM_SNAPSHOT and self.recording_id is None:
            self.timeline.snapshot.render("连接快照", previous, dict(mcu_ms=point.mcu_ms, params=data))
        elif msg == Msg.RECORDING_SNAPSHOT and data["recording_id"] == self.recording_id:
            self.snapshot_deadline = None
            snapshot = dict(mcu_ms=point.mcu_ms, params=data["params"])
            self.timeline.snapshot.render("录制开始", previous, snapshot)
            if self.replay.rid == self.recording_id:
                self.replay.snapshot.render("录制开始", previous, snapshot)
        elif msg == Msg.MOTOR_BATCH:
            self.monitor.update_motors(point.mcu_ms, data)
        elif msg == Msg.REFEREE and (previous is None or previous["has_referee"]):
            self.monitor.update_referee(data)
        elif msg == Msg.SHOOTER:
            self.monitor.update_shooter(point.mcu_ms, data)
        elif msg == Msg.SUPCAP:
            self.monitor.update_supcap(point.mcu_ms, data)
        if msg == Msg.LOG or point.gap or point.new_boot or edges:
            self.logs_dirty = True

    def _set_subscription(self, stream_mask, motor_mask):
        if self.watcher is None or not self.ready:
            return
        try:
            self.watcher.send(Msg.SET_SUBSCRIPTION, pack("<HI", stream_mask, motor_mask))
        except (OSError, ValueError) as exc:
            self.monitor.connection.setText("订阅下发失败")
            self.monitor.connection.setStyleSheet("color: #ff907b")
            self.monitor.connection.setToolTip(str(exc))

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
        self.monitor.review.setVisible(bool(self.reader.get_recent_faults(self.session_uid, limit=1)))
        self.timeline.render(sorted((r for r in rows if keyword in f"{r[3]} {r[4]}".casefold()),
                                    key=lambda r: (r[0], r[1])))

    def _inspect(self, mcu_ms):
        if self.session_uid:
            context = self.reader.inspect_context_around_time(mcu_ms, 500, self.session_uid)
            self.timeline.show_context(context, self.registry)
            self.monitor.mark(mcu_ms)

    def _refresh(self):
        now = monotonic()
        if self.snapshot_deadline is not None and now >= self.snapshot_deadline:
            self.snapshot_deadline = None
            self.timeline.snapshot.render("尚未收到快照 · 请检查固件版本或连接")
        if self.recording_id is not None:
            minutes, seconds = divmod(int(now - self.started), 60)
            self.record.setText(f"停止录制  {minutes:02d}:{seconds:02d}")
        if self.point:
            now_ms = time_ns() // 1_000_000
            while self.arrivals and self.arrivals[0] <= now_ms - 1000:
                self.arrivals.popleft()
            if self.watcher is not None:
                dt_bw = now - self._rx_bytes_at
                if dt_bw >= 0.5:
                    cur_bytes = self.watcher.rx_bytes
                    self._rx_kbps = max(0, cur_bytes - self._rx_bytes_prev) / dt_bw / 1024.0
                    self._rx_bytes_prev = cur_bytes
                    self._rx_bytes_at = now
            h = self.registry.health or {}
            manifest = self.registry.manifest or {}
            current = [m for key, m in self.registry.motors.items()
                       if self.ready and key in self.monitor.cards
                       and self.monitor.cards[key].receiving]
            faults = sum(bool(m["fault_code"]) for m in current)
            offline = sum(not m["online"] for m in current)
            overview = []
            total = len(self.monitor.cards)
            if total:
                overview.append(f"电机在线 {len(current)-offline}/{total}")
            cap = self.registry.supcap
            if cap and cap["online"] and self.monitor.stream_checks[Stream.SUPCAP].isChecked():
                overview.append(f"底盘 {cap['chassis_power_w']:.0f} / {cap['final_limit_w']:.0f} W")
                overview.append(f"超电 {cap['cap_energy_pct']:.0f}%")
            if self.registry.shooter and self.monitor.stream_checks[Stream.SHOOTER].isChecked():
                shooter = self.registry.shooter
                overview.append(f"发射热量 {shooter['heat']}/{shooter['heat_limit']}")
            self.monitor.summary.setText(
                "     ".join(overview) if self.ready
                else ("正在连接…" if self.is_connected else "请选择设备并点击连接")
            )
            warning = f"故障 {faults}   离线 {offline}" if faults or offline else ""
            self.monitor.alert.setText(self.record_error or warning)
            self.monitor.health.setText(
                f"{len(self.arrivals)} 帧/s     {self._rx_kbps:.1f} KB/s     "
                f"丢包 {self.point.dropped_frames}     CPU {number(h.get('cpu_pct'), 1)}%     "
                f"CAN 错误 {h.get('can_error_count', '—')}")
            self.monitor.health.setToolTip(
                f"Boot ID {self.point.boot_id}  ·  运行 {self.point.mcu_ms} ms  ·  "
                f"上电队列丢弃 {manifest.get('boot_dropped_frames', '—')}")
        if self.session_uid is not None and self.logs_dirty:
            self.logs_dirty = False
            self._paint_logs()

    def closeEvent(self, event):
        self._finish_recording("closed")
        self.replay.pause()
        self.generation += 1
        self.plot_timer.stop()
        self.timer.stop()
        self._close_transport()
        super().closeEvent(event)
