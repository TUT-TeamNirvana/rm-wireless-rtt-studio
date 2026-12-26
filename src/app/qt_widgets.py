"""Widgets for the manifest-driven desktop workbench."""

from collections import defaultdict, deque
from math import degrees, isfinite, remainder

from time import monotonic

from .wave_plot import GAP_MS, WavePlot
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core.protocol import BOARD_ROLE_LABELS, LEVELS, Stream

CHANNELS = {
    "theta_rad": ("角度", "rad"),
    "omega_rad_s": ("角速度", "rad/s"),
    "tau_desired_nm": ("期望力矩（限幅前）", "N*m"),
    "tau_actual_nm": ("实际输出力矩", "N*m"),
    "temp_c": ("温度", "°C"),
}

SHOOTER_MODES = ("停止", "单发", "连发", "反转")
JAM_STATES = (
    ("正常", "#30d158"),
    ("退弹中", "#ff9f0a"),
    ("稳定等待", "#0a84ff"),
    ("卡弹故障", "#ff453a"),
)
SHOOTER_FAULTS = ("无", "重试超限", "退弹超时")
SUPCAP_STATES = ("BOOT", "WAIT_FDB", "WAIT_REF", "WAIT_DIS", "ENABLE_REQ",
                 "RUNNING", "FAULT", "OFFLINE", "TX_ERR")
STREAM_LABELS = (
    (Stream.MOTORS, "电机遥测"),
    (Stream.ANGLES, "角度对比"),
    (Stream.SHOOTER, "发射机构"),
    (Stream.SUPCAP, "超级电容"),
    (Stream.REFEREE, "裁判系统"),
    (Stream.HEALTH, "系统健康"),
    (Stream.LOGS, "运行日志"),
)


class _SeriesProxy:
    def __init__(self, label):
        self._label = label

    def title(self):
        return self._label


AXES = {"BigYaw": "大 Yaw", "SmallYaw": "小 Yaw", "Pitch": "Pitch"}
SOURCES = ("无目标", "关节", "IMU", "世界")


def angle_sample(sample, rows, time_ms):
    # 只在同一连续反馈段展开跨圈角度，误差始终取最短方向。
    actual = degrees(sample["feedback_rad"])
    if rows:
        last_ms, last = rows[-1]
        if (0 < time_ms - last_ms <= GAP_MS and sample["online"] and last["online"]
                and last.get("angle_source") == sample["angle_source"]):
            actual = last["actual_deg"] + remainder(actual - last["actual_deg"], 360)
    target = sample["target_rad"]
    error = remainder(degrees(target - sample["feedback_rad"]), 360) if target is not None else float("nan")
    return dict(sample, actual_deg=actual, target_deg=actual + error)


def number(value, digits=4):
    return f"{value:.{digits}f}" if value is not None and isfinite(value) else "—"


def scroll(content):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(content)
    return area


class MotorCardWidget(QGroupBox):
    def __init__(self, descriptor):
        super().__init__(descriptor["name"])
        self.setObjectName("motorCard")
        self.descriptor = descriptor
        form = QFormLayout(self)
        form.setContentsMargins(10, 8, 10, 8)
        form.setVerticalSpacing(3)
        form.setHorizontalSpacing(10)
        self.status = QLabel(f"{descriptor['model']}  ·  ID {descriptor['bus_id']}  ·  等待遥测")
        self.status.setStyleSheet("color: rgba(235, 235, 245, 0.62); font-size: 11px;")
        form.addRow(self.status)
        self.readings = {}
        mono = QFont("Cascadia Mono")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(9)
        for key, (label, unit) in CHANNELS.items():
            display = QLabel("—")
            display.setFont(mono)
            display.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.readings[key] = display
            form.addRow(f"{label} [{unit}]", display)
        self.fault = QLabel("—")
        self.fault.setFont(mono)
        self.fault.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.addRow("故障码", self.fault)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 2, 0, 0)
        self.subscribe = QCheckBox("传输")
        self.subscribe.setChecked(True)
        self.trace = QCheckBox("显示波形")
        controls.addWidget(self.subscribe)
        controls.addWidget(self.trace)
        controls.addStretch()
        form.addRow(controls)

    def set_subscribed(self, enabled):
        self.setStyleSheet(
            "" if enabled else
            "QGroupBox#motorCard { background: #18181a; color: rgba(235, 235, 245, 0.35); border-color: rgba(84, 84, 88, 0.25); }")
        if not enabled:
            self.status.setText(f"{self.descriptor['model']}  ·  ID {self.descriptor['bus_id']}  ·  已暂停传输")
            self.status.setStyleSheet("color: rgba(235, 235, 245, 0.38); font-size: 12px;")

    def update_sample(self, sample):
        if not self.subscribe.isChecked():
            return
        online = sample["online"]
        state = "在线" if online else "离线"
        color = "#30d158" if online else "#ff453a"
        self.status.setText(f"{self.descriptor['model']}  ·  ID {self.descriptor['bus_id']}  ·  ● {state}")
        self.status.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: 500;")
        self.fault.setText(f"0x{sample['fault_code']:08X}")
        self.fault.setStyleSheet("color: #ff453a; font-weight: 600;" if sample["fault_code"] else "color: rgba(235, 235, 245, 0.65);")
        for key, display in self.readings.items():
            display.setText(number(sample[key]))


class ShooterPanelWidget(QGroupBox):
    def __init__(self):
        super().__init__("发射机构监控（摩擦轮 / 拨弹盘 / 卡弹）")
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.jam_badge = QLabel("卡弹状态: 等待数据")
        self.jam_badge.setStyleSheet("padding: 3px 10px; border-radius: 4px; background: #26384b; font-weight: 600;")
        self.flags = QLabel("使能: —  |  上膛: —  |  到速: —  |  热量许可: —  |  模式: —")
        self.flags.setWordWrap(True)
        top.addWidget(self.jam_badge)
        top.addWidget(self.flags, 1)
        layout.addLayout(top)

        grid = QGridLayout()
        self.fric_left = QLabel("— / — rpm")
        self.fric_right = QLabel("— / — rpm")
        self.trigger = QLabel("速度 —  |  电流 —")
        self.jam_info = QLabel("卡弹次数 0  |  故障 无")
        grid.addWidget(QLabel("左摩擦轮 (目标/实测)"), 0, 0)
        grid.addWidget(self.fric_left, 0, 1)
        grid.addWidget(QLabel("右摩擦轮 (目标/实测)"), 0, 2)
        grid.addWidget(self.fric_right, 0, 3)
        grid.addWidget(QLabel("拨弹盘"), 1, 0)
        grid.addWidget(self.trigger, 1, 1)
        grid.addWidget(QLabel("卡弹统计"), 1, 2)
        grid.addWidget(self.jam_info, 1, 3)
        layout.addLayout(grid)

        heat_row = QHBoxLayout()
        heat_row.addWidget(QLabel("枪口热量"))
        self.heat_bar = QProgressBar()
        self.heat_bar.setRange(0, 100)
        self.heat_bar.setValue(0)
        self.heat_bar.setFormat("0 / 0")
        heat_row.addWidget(self.heat_bar, 1)
        layout.addLayout(heat_row)

    def reset(self):
        self.jam_badge.setText("卡弹状态: 等待数据")
        self.jam_badge.setStyleSheet("padding: 3px 10px; border-radius: 4px; background: #26384b; font-weight: 600;")
        self.flags.setText("使能: —  |  上膛: —  |  到速: —  |  热量许可: —  |  模式: —")
        self.fric_left.setText("— / — rpm")
        self.fric_right.setText("— / — rpm")
        self.trigger.setText("速度 —  |  电流 —")
        self.jam_info.setText("卡弹次数 0  |  故障 无")
        self.heat_bar.setRange(0, 100)
        self.heat_bar.setValue(0)
        self.heat_bar.setFormat("0 / 0")

    def update_sample(self, s):
        jam_idx = s["jam_state"] if s["jam_state"] < len(JAM_STATES) else 3
        jam_text, color = JAM_STATES[jam_idx]
        self.jam_badge.setText(f"卡弹状态 · {jam_text}")
        self.jam_badge.setStyleSheet(
            f"padding: 4px 12px; border-radius: 11px; background: {color}; color: #0d0d0f; font-weight: 700;")
        mode_text = SHOOTER_MODES[s["mode"]] if s["mode"] < len(SHOOTER_MODES) else str(s["mode"])
        fault_text = SHOOTER_FAULTS[s["fault"]] if s["fault"] < len(SHOOTER_FAULTS) else f"0x{s['fault']:02X}"
        self.flags.setText(
            f"使能: {'开' if s['enabled'] else '关'}  |  上膛: {'是' if s['armed'] else '否'}"
            f"  |  摩擦轮到速: {'是' if s['fric_at_speed'] else '否'}"
            f"  |  热量许可: {'允许' if s['heat_allowed'] else '禁止'}  |  模式: {mode_text}")
        self.fric_left.setText(f"{number(s['fric_left_ref'], 0)} / {number(s['fric_left_fdb'], 0)} rpm")
        self.fric_right.setText(f"{number(s['fric_right_ref'], 0)} / {number(s['fric_right_fdb'], 0)} rpm")
        self.trigger.setText(f"速度 {number(s['trigger_speed'], 2)}  |  电流 {number(s['trigger_current'], 0)}")
        self.jam_info.setText(f"卡弹次数 {s['jam_count']}  |  故障 {fault_text}")
        limit = max(1, int(s["heat_limit"]))
        self.heat_bar.setRange(0, limit)
        self.heat_bar.setValue(min(limit, int(s["heat"])))
        self.heat_bar.setFormat(f"{s['heat']} / {s['heat_limit']}")


class SupCapPanelWidget(QGroupBox):
    def __init__(self):
        super().__init__("超级电容监控")
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.state_badge = QLabel("超电: 等待数据")
        self.state_badge.setStyleSheet("padding: 3px 10px; border-radius: 4px; background: #26384b; font-weight: 600;")
        self.flags = QLabel("DCDC: —  |  Boost: —  |  使用超电: —  |  故障位: 0x00")
        self.flags.setWordWrap(True)
        top.addWidget(self.state_badge)
        top.addWidget(self.flags, 1)
        layout.addLayout(top)

        energy_row = QHBoxLayout()
        energy_row.addWidget(QLabel("电容电量"))
        self.energy_bar = QProgressBar()
        self.energy_bar.setRange(0, 100)
        self.energy_bar.setValue(0)
        self.energy_bar.setFormat("0.0%")
        energy_row.addWidget(self.energy_bar, 1)
        layout.addLayout(energy_row)

        self.power_info = QLabel("底盘实测 — W  |  裁判上限 — W  |  动态上限 — W  |  超电回报上限 — W  |  缓冲 — J")
        self.power_info.setWordWrap(True)
        layout.addWidget(self.power_info)

    def reset(self):
        self.state_badge.setText("超电: 等待数据")
        self.state_badge.setStyleSheet("padding: 3px 10px; border-radius: 4px; background: #26384b; font-weight: 600;")
        self.flags.setText("DCDC: —  |  Boost: —  |  使用超电: —  |  故障位: 0x00")
        self.energy_bar.setValue(0)
        self.energy_bar.setFormat("0.0%")
        self.power_info.setText("底盘实测 — W  |  裁判上限 — W  |  动态上限 — W  |  超电回报上限 — W  |  缓冲 — J")

    def update_sample(self, s):
        state_name = SUPCAP_STATES[s["state"]] if s["state"] < len(SUPCAP_STATES) else str(s["state"])
        fault_bits = s["status_flags"] & 0x7F
        if not s["online"]:
            color, label = "#636366", f"离线 ({state_name})"
        elif fault_bits:
            color, label = "#ff453a", f"故障 ({state_name})"
        else:
            color, label = "#30d158", f"在线 ({state_name})"
        self.state_badge.setText(f"超电 · {label}")
        self.state_badge.setStyleSheet(
            f"padding: 4px 12px; border-radius: 11px; background: {color}; color: #0d0d0f; font-weight: 700;")
        self.flags.setText(
            f"DCDC: {'关闭' if s['output_disabled'] else '开启'}"
            f"  |  Boost: {'开' if s['boost_enabled'] else '关'}"
            f"  |  使用超电: {'是' if s['using_cap'] else '否'}"
            f"  |  状态位: 0x{s['status_flags']:02X}")
        pct = max(0.0, min(100.0, s["cap_energy_pct"]))
        bar_color = "#30d158" if pct >= 40 else ("#ff9f0a" if pct >= 20 else "#ff453a")
        self.energy_bar.setStyleSheet(f"QProgressBar::chunk {{ background: {bar_color}; border-radius: 6px; }}")
        self.energy_bar.setValue(int(round(pct)))
        self.energy_bar.setFormat(f"{pct:.1f}%")
        self.power_info.setText(
            f"底盘实测 {number(s['chassis_power_w'], 1)} W"
            f"  |  裁判上限 {number(s['referee_limit_w'], 1)} W"
            f"  |  动态上限 {number(s['final_limit_w'], 1)} W"
            f"  |  超电回报 {number(s['power_limit_w'], 1)} W"
            f"  |  缓冲 {number(s['energy_buffer_j'], 1)} J")


class MonitorWidget(QWidget):
    subscription_changed = Signal(int, int)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.vehicle = QLabel("等待车辆")
        self.vehicle.setObjectName("vehicleTitle")
        self.role_badge = QLabel("未连接")
        self.role_badge.setStyleSheet(
            "padding: 4px 12px; border-radius: 11px; background: rgba(10, 132, 255, 0.20);"
            " color: #3f9eff; border: 1px solid rgba(10, 132, 255, 0.45); font-weight: 600; font-size: 12px;")
        self.connection = QLabel("后台守候")
        self.connection.setObjectName("secondaryText")
        self.connection.setWordWrap(True)
        top.addWidget(self.vehicle)
        top.addWidget(self.role_badge)
        top.addStretch(1)
        top.addWidget(self.connection)
        layout.addLayout(top)
        self.health = QLabel("Boot ID —  |  运行时间 — ms  |  帧率 — /s  |  丢包 —")
        self.health.setObjectName("secondaryText")
        layout.addWidget(self.health)

        self.sub_panel = QGroupBox("按需传输订阅（取消勾选后 MCU 立即停发，节省无线带宽）")
        sub_layout = QHBoxLayout(self.sub_panel)
        self.stream_checks = {}
        for bit, label in STREAM_LABELS:
            box = QCheckBox(label)
            box.setChecked(True)
            box.toggled.connect(self._emit_subscription)
            sub_layout.addWidget(box)
            self.stream_checks[bit] = box
        self.sub_all_btn = QPushButton("全开")
        self.sub_mute_btn = QPushButton("仅基础(省流)")
        self.sub_all_btn.clicked.connect(lambda: self._apply_preset(True))
        self.sub_mute_btn.clicked.connect(lambda: self._apply_preset(False))
        sub_layout.addStretch()
        sub_layout.addWidget(self.sub_all_btn)
        sub_layout.addWidget(self.sub_mute_btn)
        self.sub_panel.hide()
        layout.addWidget(self.sub_panel)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(6)
        self.referee_panel = QGroupBox("裁判系统")
        referee_layout = QVBoxLayout(self.referee_panel)
        referee_layout.setContentsMargins(10, 6, 10, 6)
        self.referee = QLabel("等待车辆注册表")
        self.referee.setWordWrap(True)
        referee_layout.addWidget(self.referee)
        content_layout.addWidget(self.referee_panel)
        self.matrix = QVBoxLayout()
        self.matrix.setSpacing(6)
        content_layout.addLayout(self.matrix)
        content_layout.addStretch()
        # 独立页签容器：发射机构与超级电容各占一页，避免挤在首页滚动
        self.shooter_tab = QWidget()
        shooter_tab_layout = QVBoxLayout(self.shooter_tab)
        shooter_tab_layout.setContentsMargins(4, 4, 4, 4)
        shooter_tab_layout.setSpacing(10)
        self.shooter_panel = ShooterPanelWidget()
        shooter_tab_layout.addWidget(self.shooter_panel)
        self.shooter_matrix = QHBoxLayout()
        self.shooter_matrix.setSpacing(10)
        shooter_tab_layout.addLayout(self.shooter_matrix)
        self.shooter_plot = WavePlot()
        self.shooter_plot.setMinimumHeight(220)
        shooter_tab_layout.addWidget(self.shooter_plot, 1)

        self.supcap_tab = QWidget()
        supcap_tab_layout = QVBoxLayout(self.supcap_tab)
        supcap_tab_layout.setContentsMargins(4, 4, 4, 4)
        supcap_tab_layout.setSpacing(10)
        self.supcap_panel = SupCapPanelWidget()
        supcap_tab_layout.addWidget(self.supcap_panel)
        self.supcap_plot = WavePlot()
        self.supcap_plot.setMinimumHeight(240)
        supcap_tab_layout.addWidget(self.supcap_plot, 1)

        self.cards = {}
        self.aux_proxies = {
            "shooter_l_ref": _SeriesProxy("左摩擦轮目标"),
            "shooter_l_fdb": _SeriesProxy("左摩擦轮实测"),
            "shooter_r_ref": _SeriesProxy("右摩擦轮目标"),
            "shooter_r_fdb": _SeriesProxy("右摩擦轮实测"),
            "supcap_power": _SeriesProxy("底盘实测功率"),
            "supcap_limit": _SeriesProxy("动态功率上限"),
            "supcap_energy": _SeriesProxy("超电电量"),
        }
        self._shooter_plot_configured = False
        self._supcap_plot_configured = False
        self._syncing_sub = False
        self._cap_mask = 0
        self.history = defaultdict(lambda: deque(maxlen=4096))
        layout.addWidget(scroll(content), 3)

        selection = QHBoxLayout()
        selection.addWidget(QLabel("波形通道"))
        self.channel = QComboBox()
        for key, (label, unit) in CHANNELS.items():
            self.channel.addItem(f"{label} [{unit}]", key)
        selection.addWidget(self.channel)
        self.time_window = QComboBox()
        for seconds in (2, 5, 10, 30):
            self.time_window.addItem(f"{seconds} 秒", seconds * 1000)
        self.time_window.setCurrentIndex(2)
        selection.addWidget(self.time_window)
        self.legend = QLabel('<span style="color:#ffb857">┄ 目标</span>　'
                             '<span style="color:#57d6ff">━ 实际</span>　误差 = 目标 − 实际')
        self.legend.hide()
        selection.addWidget(self.legend)
        self.split = QCheckBox("分图")
        selection.addWidget(self.split)
        self.pause = QPushButton("暂停")
        self.pause.setCheckable(True)
        selection.addWidget(self.pause)
        reset = QPushButton("恢复实时")
        reset.clicked.connect(self.resume)
        selection.addWidget(reset)
        selection.addStretch()
        self.sampling = QLabel()
        selection.addWidget(self.sampling)
        layout.addLayout(selection)
        self.readout = QLabel()
        self.readout.setWordWrap(True)
        layout.addWidget(self.readout)
        canvas = QWidget()
        self.stack = QVBoxLayout(canvas)
        self.stack.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll(canvas), 7)
        self.panels = []
        self.plot = self._add_panel()
        self.marker = self.plot.marker
        self.curves = {}
        self.times = deque(maxlen=128)
        self.pause.toggled.connect(self._pause_changed)
        self.channel.currentIndexChanged.connect(self._invalidate)
        self.time_window.currentIndexChanged.connect(self._invalidate)
        self.split.toggled.connect(self._invalidate)
        self._clear_plot()

    def _add_panel(self):
        panel = WavePlot()
        panel.reset_requested.connect(self.resume)
        panel.manual.connect(lambda: self.pause.setChecked(True))
        panel.inspected.connect(self._inspect)
        self.stack.addWidget(panel)
        self.panels.append(panel)
        return panel

    def _clear_plot(self):
        self.cursor_ms = None
        self.history.clear()
        self.times.clear()
        self.last_arrival = None
        self.frozen = None
        self.pause.setChecked(False)
        self.curves.clear()
        self.sampling.clear()
        for panel in self.panels:
            panel.configure({}, [], "", "")
            panel.marker.hide()
            panel.vertical.hide()
            panel.setVisible(panel is self.plot)
        self._invalidate()

    def _invalidate(self):
        self.layout_key = None
        self.dirty = True
        self._inspect(float("nan"))
        self.readout.setText("勾选电机显示波形  ·  滚轮缩放，拖动平移，双击恢复实时")

    def _pause_changed(self, paused):
        self.pause.setText("继续" if paused else "暂停")
        self.frozen = {k: tuple(rows) for k, rows in self.history.items()} if paused else None
        if not paused:
            self.dirty = True

    def resume(self):
        self.pause.setChecked(False)
        self.dirty = True
        self.draw()

    def _apply_preset(self, enable_all):
        self._syncing_sub = True
        for bit, box in self.stream_checks.items():
            if not box.isHidden():
                if enable_all:
                    box.setChecked(True)
                else:
                    box.setChecked(bit in (Stream.SHOOTER, Stream.SUPCAP, Stream.REFEREE))
        for card in self.cards.values():
            card.subscribe.setChecked(enable_all)
            card.set_subscribed(enable_all)
        self._syncing_sub = False
        self._emit_subscription()

    def _emit_subscription(self, *_):
        if self._syncing_sub:
            return
        stream_mask = 0
        for bit, box in self.stream_checks.items():
            if not box.isHidden() and box.isChecked():
                stream_mask |= int(bit)
        motor_mask = 0
        for motor_id, card in self.cards.items():
            checked = card.subscribe.isChecked()
            card.set_subscribed(checked)
            if checked:
                motor_mask |= (1 << motor_id)
        self.subscription_changed.emit(stream_mask, motor_mask)

    def rebuild(self, manifest):
        while self.matrix.count():
            self.matrix.takeAt(0).widget().deleteLater()
        while self.shooter_matrix.count():
            self.shooter_matrix.takeAt(0).widget().deleteLater()
        self.cards.clear()
        self._shooter_plot_configured = False
        self._supcap_plot_configured = False
        self.shooter_plot.configure({}, [], "", "")
        self.supcap_plot.configure({}, [], "", "")
        for key in ("actual_deg", "shooter_rpm", "supcap_power", "supcap_energy"):
            idx = self.channel.findData(key)
            if idx >= 0:
                self.channel.removeItem(idx)
        self._clear_plot()
        self.vehicle.setText(manifest["vehicle"])
        role = manifest.get("board_role", "UNKNOWN")
        self.role_badge.setText(BOARD_ROLE_LABELS.get(role, role) if manifest["motors"] or manifest.get("cap_stream_mask") else "未连接")
        caps = int(manifest.get("cap_stream_mask", 0))
        sub_streams = int(manifest.get("sub_stream_mask", caps))
        sub_motors = int(manifest.get("sub_motor_mask", (1 << len(manifest["motors"])) - 1))
        self._cap_mask = caps
        self._syncing_sub = True
        self.sub_panel.setVisible(bool(caps))
        for bit, box in self.stream_checks.items():
            supported = bool(caps & bit)
            box.setVisible(supported)
            box.setChecked(bool(sub_streams & bit))
        self.shooter_panel.reset()
        self.shooter_panel.setVisible(bool(caps & Stream.SHOOTER))
        self.supcap_panel.reset()
        self.supcap_panel.setVisible(bool(caps & Stream.SUPCAP))
        if caps & Stream.SHOOTER:
            self.channel.addItem("摩擦轮转速 (目标/实测) [rpm]", "shooter_rpm")
        if caps & Stream.SUPCAP:
            self.channel.addItem("底盘功率 / 动态上限 [W]", "supcap_power")
            self.channel.addItem("超电剩余电量 [%]", "supcap_energy")
        self.referee_panel.setVisible(manifest["has_referee"])
        self.referee.setText("等待裁判系统数据" if manifest["has_referee"] else "本车未注册裁判系统")
        groups = defaultdict(list)
        for descriptor in manifest["motors"]:
            groups[descriptor["group"]].append(descriptor)
        split_shooter = (role == "GIMBAL") and bool(caps & Stream.SHOOTER)
        for group, motors in groups.items():
            if split_shooter and group in ("Shooter", "发射机构", "摩擦轮"):
                for motor in motors:
                    card = MotorCardWidget(motor)
                    subscribed = bool(sub_motors & (1 << motor["id"]))
                    card.subscribe.setChecked(subscribed)
                    card.set_subscribed(subscribed)
                    card.subscribe.toggled.connect(self._emit_subscription)
                    card.trace.setChecked(False)
                    card.trace.toggled.connect(self._invalidate)
                    self.shooter_matrix.addWidget(card)
                    self.cards[motor["id"]] = card
                continue
            row = QGroupBox(group)
            grid = QGridLayout(row)
            grid.setContentsMargins(8, 6, 8, 6)
            grid.setSpacing(8)
            for index, motor in enumerate(motors):
                card = MotorCardWidget(motor)
                subscribed = bool(sub_motors & (1 << motor["id"]))
                card.subscribe.setChecked(subscribed)
                card.set_subscribed(subscribed)
                card.subscribe.toggled.connect(self._emit_subscription)
                card.trace.setChecked(manifest["vehicle"].startswith("Sentry "))
                card.trace.toggled.connect(self._invalidate)
                grid.addWidget(card, index // 4, index % 4)
                self.cards[motor["id"]] = card
            self.matrix.addWidget(row)
        self._syncing_sub = False

    def update_shooter(self, time_ms, sample):
        self.shooter_panel.update_sample(sample)
        self.last_arrival = monotonic()
        self.dirty = True
        for key, value in (
            ("shooter_l_ref", sample["fric_left_ref"]),
            ("shooter_l_fdb", sample["fric_left_fdb"]),
            ("shooter_r_ref", sample["fric_right_ref"]),
            ("shooter_r_fdb", sample["fric_right_fdb"]),
        ):
            rows = self.history[key]
            rows.append((time_ms, {"shooter_rpm": value, "online": True}))
            while time_ms - rows[0][0] > 30000:
                rows.popleft()

    def update_supcap(self, time_ms, sample):
        self.supcap_panel.update_sample(sample)
        self.last_arrival = monotonic()
        self.dirty = True
        for key, field, value in (
            ("supcap_power", "supcap_power", sample["chassis_power_w"]),
            ("supcap_limit", "supcap_power", sample["final_limit_w"]),
            ("supcap_energy", "supcap_energy", sample["cap_energy_pct"]),
        ):
            rows = self.history[key]
            rows.append((time_ms, {field: value, "online": True}))
            while time_ms - rows[0][0] > 30000:
                rows.popleft()

    def update_motors(self, time_ms, samples):
        if self.times and time_ms < self.times[-1]:
            self._clear_plot()
        self.times.append(time_ms)
        self.last_arrival = monotonic()
        self.dirty = True
        for sample in samples:
            key = sample["id"]
            if key in self.cards:
                self.cards[key].update_sample(sample)
                rows = self.history[key]
                if "angle_source" in sample:
                    if self.channel.findData("actual_deg") < 0:
                        self.channel.addItem("目标与实际角度 [°]", "actual_deg")
                        self.channel.setCurrentIndex(self.channel.count() - 1)
                    sample = angle_sample(sample, rows, time_ms)
                rows.append((time_ms, sample))
                while time_ms - rows[0][0] > 30000:
                    rows.popleft()

    def update_referee(self, sample):
        self.referee.setText(
            f"{'在线' if sample['online'] else '离线'}  |  血量 {sample['hp']}/{sample['max_hp']}"
            f"  |  功率 {number(sample['power_w'], 1)} / {number(sample['power_limit_w'], 1)} W"
            f"  |  缓冲 {number(sample['buffer_j'], 1)} J  |  热量 {number(sample['heat'], 1)}")

    def _inspect(self, x):
        self.cursor_ms = x if isfinite(x) else None
        for panel in self.panels:
            panel.vertical.setVisible(isfinite(x))
            if not isfinite(x):
                panel.horizontal.hide()
            if isfinite(x):
                panel.vertical.setValue(x)
        if self.channel.currentData() == "actual_deg" and self.layout_key is not None:
            self._angle_readout()
            return
        if not isfinite(x):
            self.readout.setText("滚轮缩放，拖动平移，双击恢复实时")
            return
        parts = [f"{x / 1000:.3f} s"]
        for key, curve in self.curves.items():
            times, values = curve.getData()
            if times is None or not len(times):
                continue
            index = min(int(times.searchsorted(x)), len(times) - 1)
            if index and abs(times[index - 1] - x) < abs(times[index] - x):
                index -= 1
            value = values[index] if abs(times[index] - x) <= GAP_MS / 2 else None
            label = self.cards[key].title() if key in self.cards else self.aux_proxies[key].title()
            parts.append(f"{label}  {number(value)}")
        self.readout.setText("   |   ".join(parts))

    def _angle_readout(self):
        parts = []
        x = self.cursor_ms
        if x is not None:
            parts.append(f"{x / 1000:.3f} s")
        for panel in self.panels:
            if panel.target is None:
                continue
            key, curve = next(iter(panel.curves.items()))
            times, values = curve.getData()
            if times is None or not len(times):
                continue
            index = len(times) - 1
            if x is not None:
                index = min(int(times.searchsorted(x)), index)
                if index and abs(times[index - 1] - x) < abs(times[index] - x):
                    index -= 1
                if abs(times[index] - x) > GAP_MS / 2:
                    parts.append(f"{self.cards[key].title()} —")
                    continue
            actual = values[index]
            target = panel.target.getData()[1][index]
            name = self.cards[key].title()
            mode = SOURCES[panel.sources[index]]
            parts.append(f"{AXES.get(name, name)} · {mode}  {number(target, 2)}° / "
                         f"{number(actual, 2)}°  Δ {number(target - actual, 2)}°")
        self.readout.setText("   |   ".join(parts))

    def draw(self):
        if self.last_arrival is not None:
            age = monotonic() - self.last_arrival
            duration = (self.times[-1] - self.times[0]) if len(self.times) >= 2 else 0
            hz = 1000 * (len(self.times) - 1) / duration if duration > 0 else 0
            status = f"断流 {age:.1f} s" if age * 1000 > 1000 else f"采样 {hz:.1f} Hz"
            self.sampling.setText(status)
        if not self.dirty or (self.frozen is not None and self.layout_key is not None):
            return
        self.dirty = False
        field = self.channel.currentData()
        if field == "shooter_rpm":
            keys = ("shooter_l_ref", "shooter_l_fdb", "shooter_r_ref", "shooter_r_fdb")
        elif field == "supcap_power":
            keys = ("supcap_power", "supcap_limit")
        elif field == "supcap_energy":
            keys = ("supcap_energy",)
        else:
            keys = tuple(key for key, card in self.cards.items() if card.trace.isChecked())
        compare = field == "actual_deg"
        if compare:
            order = {name: i for i, name in enumerate(AXES)}
            keys = tuple(sorted(keys, key=lambda k: order.get(self.cards[k].title(), len(order))))
        layout_key = (field, keys, self.split.isChecked())
        if self.layout_key != layout_key:
            self.split.setVisible(not compare)
            self.legend.setVisible(compare)
            groups = [[key] for key in keys] if (compare or self.split.isChecked()) and keys else [keys]
            while len(self.panels) < len(groups):
                self._add_panel()
            self.curves.clear()
            all_cards = {**self.cards, **self.aux_proxies}
            for index, panel in enumerate(self.panels):
                panel.setVisible(index < len(groups))
                panel.showAxis("bottom", index == len(groups) - 1)
                group = groups[index] if index < len(groups) else ()
                if compare:
                    name = self.cards[group[0]].title() if group else "角度"
                    panel.configure(self.cards, group, AXES.get(name, name), "", compare=True)
                elif field == "shooter_rpm":
                    panel.configure(all_cards, group, "摩擦轮转速", "rpm")
                elif field == "supcap_power":
                    panel.configure(all_cards, group, "底盘功率 / 上限", "W")
                elif field == "supcap_energy":
                    panel.configure(all_cards, group, "超电电量", "%")
                else:
                    panel.configure(self.cards, group, *CHANNELS[field])
                self.curves.update(panel.curves)
            self.layout_key = layout_key
        history = self.history if self.frozen is None else self.frozen
        width = self.time_window.currentData()
        end = max((rows[-1][0] for rows in history.values() if rows), default=0)
        end = max(end, width)
        for panel in self.panels:
            if not panel.isHidden():
                panel.render_samples(history, field, end - width, end)
        if self._cap_mask & Stream.SHOOTER and not self.shooter_tab.isHidden():
            if not self._shooter_plot_configured:
                self.shooter_plot.configure(
                    self.aux_proxies,
                    ("shooter_l_ref", "shooter_l_fdb", "shooter_r_ref", "shooter_r_fdb"),
                    "摩擦轮转速", "rpm")
                self._shooter_plot_configured = True
            self.shooter_plot.render_samples(history, "shooter_rpm", end - width, end)
        if self._cap_mask & Stream.SUPCAP and not self.supcap_tab.isHidden():
            if not self._supcap_plot_configured:
                self.supcap_plot.configure(
                    self.aux_proxies,
                    ("supcap_power", "supcap_limit"),
                    "底盘功率 / 动态上限", "W")
                self._supcap_plot_configured = True
            self.supcap_plot.render_samples(history, "supcap_power", end - width, end)
        if compare:
            for panel in self.panels:
                if panel.underMouse() and panel.isVisible():
                    position = panel.mapToScene(panel.mapFromGlobal(QCursor.pos()))
                    if panel.getViewBox().sceneBoundingRect().contains(position):
                        panel._inspect(position)
                        return
            self._inspect(float("nan"))

    def mark(self, mcu_ms):
        for panel in self.panels:
            panel.marker.setValue(mcu_ms)
            panel.marker.show()


class _LogListCompat:
    def __init__(self, widget):
        self._widget = widget

    def rowCount(self):
        return self._widget.count()

    def selectRow(self, row):
        self._widget.setCurrentRow(row)


class TimelineWidget(QWidget):
    selected = Signal(object)
    filter_changed = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        filters.addWidget(QLabel("最低级别"))
        self.level = QComboBox()
        self.level.addItems(LEVELS)
        self.level.setCurrentText("INFO")
        filters.addWidget(self.level)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按标签或日志内容过滤...")
        filters.addWidget(self.search, 1)
        self.autoscroll = QCheckBox("自动滚到底部")
        self.autoscroll.setChecked(True)
        filters.addWidget(self.autoscroll)
        layout.addLayout(filters)
        self.log_list = QListWidget()
        self.table = _LogListCompat(self.log_list)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(10)
        self.log_list.setFont(font)
        self.log_list.setStyleSheet(
            "QListWidget { background: #141416; border: 1px solid rgba(84, 84, 88, 0.45); border-radius: 10px; padding: 4px; }"
            "QListWidget::item { padding: 3px 8px; border-radius: 5px; }"
            "QListWidget::item:selected { background: #0974df; color: #ffffff; }")
        self.log_list.currentRowChanged.connect(self._select)
        layout.addWidget(self.log_list, 4)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("点击上方任意一条日志，可在此查看该时刻前后 500 ms 的关键快照")
        layout.addWidget(self.details, 1)
        self._rows = []
        self.level.currentIndexChanged.connect(self.filter_changed)
        self.search.textChanged.connect(self.filter_changed)

    def _select(self, row):
        if 0 <= row < len(self._rows):
            self.selected.emit(int(self._rows[row][1]))

    def render(self, rows):
        cur = self.log_list.currentRow()
        sel_seq = self._rows[cur][0] if 0 <= cur < len(self._rows) else None
        self._rows = list(rows)
        colors = {"ERROR": "#ff453a", "WARN": "#ff9f0a", "INFO": "#f5f5f7", "DEBUG": "#8e8e93"}
        self.log_list.blockSignals(True)
        self.log_list.clear()
        restore_idx = -1
        for idx, row in enumerate(self._rows):
            seq, mcu_ms, level, tag, msg = row
            text = f"[{int(mcu_ms):>8d} ms] [{str(level):<5s}] [{tag}] {msg}"
            item = QListWidgetItem(text)
            item.setForeground(QColor(colors.get(str(level), "#e1edf7")))
            self.log_list.addItem(item)
            if seq == sel_seq:
                restore_idx = idx
        if restore_idx >= 0:
            self.log_list.setCurrentRow(restore_idx)
        elif self.autoscroll.isChecked() and self._rows:
            self.log_list.scrollToBottom()
        self.log_list.blockSignals(False)

    def show_context(self, context, registry):
        lines = [f"MCU {context['mcu_ms']} ms ± {context['window_ms']} ms"]
        for snapshot in context["snapshots"]:
            t, kind, data = snapshot["mcu_ms"], snapshot["kind"], snapshot["data"]
            if kind == "MOTOR_BATCH":
                for motor in data:
                    name = registry.motor_names.get(motor["id"], str(motor["id"]))
                    lines.append(f"{t} ms  {name}  {number(motor['theta_rad'])} rad  "
                                 f"{number(motor['omega_rad_s'])} rad/s  期望 "
                                 f"{number(motor['tau_desired_nm'])} N*m  实际 "
                                 f"{number(motor['tau_actual_nm'])} N*m  "
                                 f"故障 0x{motor['fault_code']:08X}")
            elif kind == "SHOOTER":
                lines.append(f"{t} ms  发射机构  左 {number(data['fric_left_fdb'], 0)}/{number(data['fric_left_ref'], 0)}  "
                             f"右 {number(data['fric_right_fdb'], 0)}/{number(data['fric_right_ref'], 0)} rpm  "
                             f"卡弹状态 {data['jam_state']} 次数 {data['jam_count']}  热量 {data['heat']}/{data['heat_limit']}")
            elif kind == "SUPCAP":
                lines.append(f"{t} ms  超级电容  电量 {number(data['cap_energy_pct'], 1)}%  "
                             f"功率 {number(data['chassis_power_w'], 1)}/{number(data['final_limit_w'], 1)} W  "
                             f"状态 {data['state']} flags=0x{data['status_flags']:02X}")
            elif kind == "REFEREE":
                lines.append(f"{t} ms  裁判系统  HP {data['hp']}/{data['max_hp']}  "
                             f"功率 {number(data['power_w'])}/{number(data['power_limit_w'])} W  "
                             f"缓冲 {number(data['buffer_j'])} J")
            elif kind == "HEALTH":
                lines.append(f"{t} ms  CPU {number(data['cpu_pct'], 1)}%  CAN 错误 {data['can_error_count']}")
        self.details.setPlainText("\n".join(lines))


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
