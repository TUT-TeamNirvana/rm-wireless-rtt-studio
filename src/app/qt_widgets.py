"""Widgets for the manifest-driven desktop workbench."""

from collections import defaultdict, deque
from math import isfinite

import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core.protocol import LEVELS

CHANNELS = {
    "theta_rad": ("角度", "rad"),
    "omega_rad_s": ("角速度", "rad/s"),
    "tau_desired_nm": ("期望力矩（限幅前）", "N*m"),
    "tau_actual_nm": ("实际输出力矩", "N*m"),
    "temp_c": ("温度", "°C"),
}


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
        self.descriptor = descriptor
        form = QFormLayout(self)
        self.status = QLabel(f"{descriptor['model']}  ·  总线 ID {descriptor['bus_id']}  ·  等待遥测")
        form.addRow(self.status)
        self.readings = {}
        for key, (label, unit) in CHANNELS.items():
            display = QLabel("—")
            self.readings[key] = display
            form.addRow(f"{label} [{unit}]", display)
        self.fault = QLabel("—")
        form.addRow("故障码", self.fault)
        self.trace = QCheckBox("显示波形")
        form.addRow(self.trace)

    def update_sample(self, sample):
        state = "在线" if sample["online"] else "离线"
        self.status.setText(f"{self.descriptor['model']}  ·  总线 ID {self.descriptor['bus_id']}  ·  {state}")
        self.fault.setText(f"0x{sample['fault_code']:08X}")
        for key, display in self.readings.items():
            display.setText(number(sample[key]))


class MonitorWidget(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.vehicle = QLabel("等待车辆")
        self.vehicle.setObjectName("vehicleTitle")
        self.connection = QLabel("后台守候")
        self.connection.setWordWrap(True)
        top.addWidget(self.vehicle, 1)
        top.addWidget(self.connection)
        layout.addLayout(top)
        self.health = QLabel("Boot ID —  |  运行时间 — ms  |  帧率 — /s  |  丢包 —")
        layout.addWidget(self.health)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        self.referee_panel = QGroupBox("裁判系统")
        referee_layout = QVBoxLayout(self.referee_panel)
        self.referee = QLabel("等待车辆注册表")
        self.referee.setWordWrap(True)
        referee_layout.addWidget(self.referee)
        content_layout.addWidget(self.referee_panel)
        self.matrix = QVBoxLayout()
        content_layout.addLayout(self.matrix)
        content_layout.addStretch()
        self.cards = {}
        self.history = defaultdict(lambda: deque(maxlen=1000))
        layout.addWidget(scroll(content), 3)

        selection = QHBoxLayout()
        selection.addWidget(QLabel("波形通道"))
        self.channel = QComboBox()
        for key, (label, unit) in CHANNELS.items():
            self.channel.addItem(f"{label} [{unit}]", key)
        self.channel.setCurrentIndex(3)
        selection.addWidget(self.channel)
        selection.addStretch()
        layout.addLayout(selection)
        self.plot = pg.PlotWidget(background="#111c29")
        self.plot.setLabel("bottom", "MCU 时间", units="ms")
        self.plot.showGrid(x=True, y=True, alpha=0.18)
        self.plot.addLegend()
        layout.addWidget(self.plot, 2)
        self.curves = {}
        self.marker = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen("#f5ac54", width=2))
        self.plot.addItem(self.marker, ignoreBounds=True)
        self.marker.hide()

    def rebuild(self, manifest):
        while self.matrix.count():
            self.matrix.takeAt(0).widget().deleteLater()
        self.cards.clear()
        self.history.clear()
        for curve in self.curves.values():
            self.plot.removeItem(curve)
        self.curves.clear()
        self.marker.hide()
        self.vehicle.setText(manifest["vehicle"])
        self.referee.setText("等待裁判系统数据" if manifest["has_referee"] else "本车未注册裁判系统")
        groups = defaultdict(list)
        for descriptor in manifest["motors"]:
            groups[descriptor["group"]].append(descriptor)
        for group, motors in groups.items():
            row = QGroupBox(group)
            grid = QGridLayout(row)
            for index, motor in enumerate(motors):
                card = MotorCardWidget(motor)
                grid.addWidget(card, index // 4, index % 4)
                self.cards[motor["id"]] = card
            self.matrix.addWidget(row)

    def update_motors(self, time_ms, samples):
        for sample in samples:
            key = sample["id"]
            if key in self.cards:
                self.cards[key].update_sample(sample)
                self.history[key].append((time_ms, sample))

    def update_referee(self, sample):
        self.referee.setText(
            f"{'在线' if sample['online'] else '离线'}  |  血量 {sample['hp']}/{sample['max_hp']}"
            f"  |  功率 {number(sample['power_w'], 1)} / {number(sample['power_limit_w'], 1)} W"
            f"  |  缓冲 {number(sample['buffer_j'], 1)} J  |  热量 {number(sample['heat'], 1)}")

    def draw(self):
        field = self.channel.currentData()
        label, unit = CHANNELS[field]
        self.plot.setLabel("left", label, units=unit)
        for key, card in self.cards.items():
            if not card.trace.isChecked():
                if key in self.curves:
                    self.plot.removeItem(self.curves.pop(key))
                continue
            if key not in self.curves:
                self.curves[key] = self.plot.plot(pen=pg.mkPen(pg.intColor(key, hues=12), width=1.5),
                                                 name=card.title())
            self.curves[key].setData([t for t, _ in self.history[key]],
                                     [row[field] for _, row in self.history[key]], connect="finite")

    def mark(self, mcu_ms):
        self.marker.setValue(mcu_ms)
        self.marker.show()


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
        self.search.setPlaceholderText("按标签或日志内容搜索")
        filters.addWidget(self.search, 1)
        layout.addLayout(filters)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Seq", "MCU 时间 [ms]", "级别", "标签", "日志 / 事件"))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._select)
        layout.addWidget(self.table, 3)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText("选择日志或事件后，查看前后 500 ms 的原始快照")
        layout.addWidget(self.details, 2)
        self.level.currentIndexChanged.connect(self.filter_changed)
        self.search.textChanged.connect(self.filter_changed)

    def _select(self):
        row = self.table.currentRow()
        item = self.table.item(row, 1) if row >= 0 else None
        if item:
            self.selected.emit(int(item.text()))

    def render(self, rows):
        selected = self.table.item(self.table.currentRow(), 0)
        seq = selected.text() if selected else None
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for col, value in enumerate(row):
                item = QTableWidgetItem(str(value))
                if col < 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(index, col, item)
            if str(row[0]) == seq:
                self.table.selectRow(index)
        self.table.blockSignals(False)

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
