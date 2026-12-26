"""Native, offline Qt frontend. No transport, HTTP server or live controls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path
import sqlite3
import sys

import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMenu,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)
from ui.models import Simulation

from .sil_experiment import run_experiment
from .sysid_bridge import SweepCapture
from rm_rtt_workbench.core.protocol import Status
from rm_rtt_workbench.io.storage_sqlite import SQLiteReader

STYLE = """
QMainWindow, QWidget { background: #0d1420; color: #dce7f5; font-size: 13px; }
QFrame#card { background: #151f2f; border: 1px solid #263548; border-radius: 10px; }
QLabel, QCheckBox { background: transparent; }
QLabel#title { font-size: 20px; font-weight: bold; color: white; }
QLabel#muted { color: #a0b2cd; }
QLabel#metric { font-size: 18px; font-weight: bold; color: #68ddca; }
QPushButton, QComboBox, QAbstractSpinBox, QMenu {
    background: #1d2c41; padding: 6px 9px; border-radius: 6px; border: 1px solid #32455e;
}
QPushButton:hover, QComboBox:hover, QMenu::item:selected { background: #284666; }
QPushButton:disabled, QAbstractSpinBox:disabled { color: #8595aa; }
QPushButton#primary { background: #2dd4bf; color: #081d23; font-weight: bold; padding: 10px; }
QPushButton#primary:disabled { background: #335962; color: #b6cbd6; }
QPushButton:checked { background: #245784; }
QScrollArea { border: 0; }
QMenu::item { padding: 6px 16px; }
"""
GAINS = {
    "kp_pos": "位置 Kp", "ki_pos": "位置 Ki", "kd_pos": "位置 Kd",
    "kp_vel": "速度 Kp", "ki_vel": "速度 Ki", "mit_kp": "MIT Kp", "mit_kd": "MIT Kd",
    "tau_limit": "力矩上限 N·m",
}
SWITCHES = {"enable_td": "跟踪微分器", "enable_gravity_ff": "重力前馈",
            "enable_inertial_ff": "惯性前馈", "enable_damping_ff": "阻尼前馈",
            "enable_friction_ff": "摩擦前馈"}
COLORS = ("#f6b85b", "#52dbce", "#849cfe", "#ed83b1", "#d4e8f7")


def _label(text, style="muted"):
    item = QLabel(text)
    item.setObjectName(style)
    item.setTextFormat(Qt.TextFormat.PlainText)
    return item


def _spin(lo, hi, value, step=1, decimals=0):
    field = QDoubleSpinBox() if decimals else QSpinBox()
    if decimals:
        field.setDecimals(decimals)
    field.setRange(lo, hi)
    field.setSingleStep(step)
    field.setValue(value)
    field.setKeyboardTracking(False)
    return field


def _number(value):
    return "—" if value is None else f"{value:.4g}"


def _sweep_csv(reader, sweep_id):
    data = SweepCapture()
    while True:
        page = reader.get_sweep_data(sweep_id, 1000, len(data.samples))
        if page["status"] != "complete" or not page["samples"]:
            raise ValueError("扫频不完整")
        data.ingest(page)
        if len(data.samples) >= page["sample_count"]:
            data.ingest(dict(status=Status.OK, total=page["sample_count"]))
            return data.csv()


class SilWindow(QMainWindow):
    progress = Signal(str)
    finished = Signal(object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Gimbal SIL · 云台仿真与整定")
        self.setStyleSheet(STYLE)
        self.resize(1180, 800)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="SIL")
        self.busy = self.closing = False
        self.result = None
        self.defaults = Simulation(max_points=50000)
        self.current = self.defaults
        self.source_name = "默认云台模型"
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(_label("Gimbal SIL   /   云台仿真", "title"))
        top.addStretch()
        top.addWidget(_label("离线仿真    ·    1 kHz    ·    延迟 2 ms"))
        self.reset = QPushButton("恢复默认")
        self.reset.clicked.connect(self._reset)
        top.addWidget(self.reset)
        self.export = QPushButton("导出结果")
        menu = QMenu(self.export)
        for text, suffix in (("实验报告  .md", "md"), ("控制参数  .h", "h"), ("响应数据  .csv", "csv")):
            menu.addAction(text, partial(self.save, suffix))
        self.export.setMenu(menu)
        top.addWidget(self.export)
        layout.addLayout(top)
        body = QHBoxLayout()
        body.setSpacing(16)
        layout.addLayout(body, 1)
        self.controls = QWidget()
        side = QVBoxLayout(self.controls)
        side.setContentsMargins(0, 0, 5, 0)
        side.setSpacing(10)
        scroll = QScrollArea()
        scroll.setFixedWidth(268)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.controls)
        body.addWidget(scroll)
        self.source = _label(self.source_name)
        self.source.setWordWrap(True)
        side.addWidget(self.source)
        self.load = QPushButton("导入扫频 CSV")
        self.load.clicked.connect(self._load)
        self.load.setToolTip("固定底盘、纯力矩模式，七列 RTT 扫频日志，1 ms 采样")
        self.archive = QPushButton("读取 RTT 扫频记录")
        self.archive.clicked.connect(self._archive)
        side.addWidget(self.load)
        side.addWidget(self.archive)
        side.addSpacing(4)
        self.scenario = QComboBox()
        for name, key in (("阶跃", "step"), ("正弦", "sine"), ("扫频", "sweep")):
            self.scenario.addItem(name, key)
        self.amplitude = _spin(-1.5, 1.5, .1, .01, 3)
        self.duration = _spin(200, 10000, 1000, 100)
        self.frequency = _spin(.01, 100, 5, .5, 2)
        self.freq_title = QLabel("频率 Hz")
        form = QFormLayout()
        form.addRow("测试场景", self.scenario)
        form.addRow("幅值 rad", self.amplitude)
        form.addRow("时长 ms", self.duration)
        form.addRow(self.freq_title, self.frequency)
        side.addLayout(form)
        self.run = QPushButton("运行仿真")
        self.run.clicked.connect(lambda: self._launch())
        self.tune = QPushButton("一键整定")
        self.tune.setObjectName("primary")
        self.tune.clicked.connect(lambda: self._launch(tune=True))
        side.addWidget(self.run)
        side.addWidget(self.tune)
        hint = _label("自动对比原参数，并验证惯量 ±20% 和延迟 3 ms 工况。仅在本机计算。")
        hint.setWordWrap(True)
        side.addWidget(hint)
        self.revert = QPushButton("恢复整定前")
        self.revert.clicked.connect(self._revert)
        self.revert.hide()
        side.addWidget(self.revert)
        self.comparison = _label("")
        self.comparison.setWordWrap(True)
        self.comparison.hide()
        side.addWidget(self.comparison)
        self.advanced = QPushButton("高级设置")
        self.advanced.setCheckable(True)
        side.addWidget(self.advanced)
        extra = QWidget()
        advanced = QFormLayout(extra)
        advanced.setContentsMargins(0, 0, 0, 0)
        self.budget = _spin(8, 200, 32, 4)
        advanced.addRow("评估次数", self.budget)
        self.gains = {}
        for key, title in GAINS.items():
            field = _spin(.000001 if key == "tau_limit" else 0, 100000, getattr(self.current.controller, key),
                          .1, 6)
            advanced.addRow(title, field)
            self.gains[key] = field
            field.valueChanged.connect(self._dirty)
        for key, title in SWITCHES.items():
            box = QCheckBox(title)
            box.setChecked(getattr(self.current.controller, key))
            advanced.addRow(box)
            self.gains[key] = box
            box.toggled.connect(self._dirty)
        extra.hide()
        self.advanced.toggled.connect(extra.setVisible)
        side.addWidget(extra)
        side.addStretch()
        right = QVBoxLayout()
        body.addLayout(right, 1)
        cards = QGridLayout()
        self.metrics = []
        for col in range(4):
            card = QFrame()
            card.setObjectName("card")
            tile = QVBoxLayout(card)
            name, value = _label(""), _label("—", "metric")
            tile.addWidget(name)
            tile.addWidget(value)
            cards.addWidget(card, 0, col)
            old = _label("")
            old.hide()
            tile.addWidget(old)
            self.metrics.append((name, value, old))
        right.addLayout(cards)
        toolbar = QHBoxLayout()
        self.view = QComboBox()
        self.view.setMinimumWidth(180)
        self.view.currentIndexChanged.connect(self._plot)
        toolbar.addWidget(self.view)
        toolbar.addStretch()
        self.measured = _label("")
        toolbar.addWidget(self.measured)
        right.addLayout(toolbar)
        self.plots = []
        for _ in range(2):
            chart = pg.PlotWidget(background="#121e2f")
            chart.showGrid(x=True, y=True, alpha=.18)
            chart.addLegend(offset=(-8, 6), labelTextColor="#e2eaf6", brush="#121e2fc0")
            chart.setMenuEnabled(False)
            chart.getAxis("left").setWidth(82)
            chart.getAxis("bottom").enableAutoSIPrefix(False)
            chart.getAxis("left").enableAutoSIPrefix(False)
            right.addWidget(chart, 1)
            self.plots.append(chart)
        self.plots[1].setXLink(self.plots[0])
        self.status = _label("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress.connect(self.status.setText)
        self.finished.connect(self._done)
        self.scenario.currentIndexChanged.connect(self._dirty)
        for field in (self.amplitude, self.frequency, self.duration):
            field.valueChanged.connect(self._dirty)
        self._dirty()
        self._launch()

    def _dirty(self):
        scenario = self.scenario.currentData()
        self.frequency.setVisible(scenario != "step")
        self.freq_title.setVisible(scenario != "step")
        self.freq_title.setText("终止频率 Hz" if scenario == "sweep" else "频率 Hz")
        self.export.setEnabled(False)
        self.comparison.hide()
        self.status.setText("设置已修改，图表仍为上次结果。点击运行仿真或一键整定。")

    def _sync(self):
        for key, field in self.gains.items():
            value = getattr(self.current.controller, key)
            with QSignalBlocker(field):
                if isinstance(field, QCheckBox):
                    field.setChecked(value)
                else:
                    field.setValue(value)

    def _revert(self):
        r = self.result
        if not r or not r.original:
            return
        request = r.request.model_copy(update={"controller": r.original})
        self.scenario.setCurrentIndex(self.scenario.findData(request.scenario))
        self.duration.setValue(request.duration_ms)
        self.amplitude.setValue(request.amplitude_rad)
        self.frequency.setValue(request.frequency_hz)
        self._done(replace(r, request=request, response=r.baseline, tuning=None, baseline=None, original=None))
        self.status.setText("已恢复本次整定前的参数和仿真结果")

    def _reset(self):
        self.current = self.defaults
        self.result = None
        self.scenario.setCurrentIndex(0)
        self.amplitude.setValue(self.defaults.amplitude_rad)
        self.duration.setValue(self.defaults.duration_ms)
        self.frequency.setValue(self.defaults.frequency_hz)
        self.budget.setValue(32)
        self.source_name = "默认云台模型"
        self._sync()
        self._launch()

    def _launch(self, *, tune=False, capture=None, name=None, limit=None):
        if self.busy:
            return
        if not self.amplitude.value():
            self.status.setText("幅值不能为零")
            return
        if self.scenario.currentData() == "sweep" and self.frequency.value() <= .5:
            self.status.setText("扫频终止频率必须大于 0.5 Hz")
            return
        data = self.current.model_dump()
        for key, field in self.gains.items():
            if isinstance(field, QCheckBox):
                data["controller"][key] = field.isChecked()
            elif field.value() != round(data["controller"][key], field.decimals()):
                data["controller"][key] = field.value()
        if limit is not None:
            data["controller"]["tau_limit"] = limit
        data.update(scenario=self.scenario.currentData(), amplitude_rad=self.amplitude.value(),
                    frequency_hz=self.frequency.value(), duration_ms=self.duration.value())
        try:
            request = Simulation.model_validate(data)
        except ValueError as exc:
            self.status.setText(str(exc)[:220])
            return
        if self.result and self.result.fit and capture is None and (
                request.controller.tau_limit != self.result.fit.tau_limit_nm):
            self.status.setText("力矩上限已改变，请重新导入日志辨识，或恢复默认模型。")
            return
        self.busy = True
        self.pending_name = name or self.source_name
        self.controls.setEnabled(False)
        self.export.setEnabled(False)
        self.reset.setEnabled(False)
        self.status.setText("准备 C99 控制器…")
        future = self.pool.submit(run_experiment, request, previous=self.result, capture=capture,
                                  evaluations=self.budget.value() if tune else None, progress=self.progress.emit)
        future.add_done_callback(self._finished)

    def _finished(self, job):
        try:
            value = job.result()
        except Exception as exc:
            value = exc
        self.finished.emit(value)

    def _done(self, value):
        self.busy = False
        self.reset.setEnabled(True)
        self.controls.setEnabled(True)
        if self.closing:
            self.close()
            return
        if isinstance(value, Exception):
            self.status.setText(f"计算未完成，未应用新参数 · {str(value)[:220]}")
            return
        self.result = value
        self.current = value.request
        self.source_name = self.pending_name
        self.source.setText(self.source_name)
        self.source.setToolTip(self.source_name)
        self._sync()
        self.export.setEnabled(True)
        t = value.tuning
        self.revert.setVisible(t is not None)
        self.comparison.setVisible(t is not None)
        if t:
            self.comparison.setText(
                "标准工况    整定前 → 整定后\n" + "\n".join(
                    f"{title}    {_number(getattr(t.before, key))} → {_number(getattr(t.after, key))}"
                    for key, title in (("sine_rms_error_rad", "5 Hz 误差 rad"), ("robust_cost", "综合成本"))))
        with QSignalBlocker(self.view):
            self.view.clear()
            self.view.addItem("角度与力矩", "response")
            self.view.addItem("速度与力矩分解", "terms")
            if value.response.bode:
                self.view.addItem("闭环频响", "closed")
            if value.fit:
                self.view.addItem("实测与模型回放", "replay")
                self.view.addItem("机械开环频响", "open")
                if not t:
                    self.view.setCurrentIndex(self.view.findData("replay"))
        self._plot()
        if t:
            note = "保留原参数" if value.original == value.request.controller else "已应用于离线仿真"
            self.status.setText(f"4 项工况全部通过   ·   {t.evaluations} 次评估   ·   {note}")
        elif value.fit:
            self.status.setText(f"辨识完成   ·   惯量 {value.fit.params.J:.6g} kg·m²   ·   可直接一键整定")
        else:
            self.status.setText("仿真完成   ·   可直接一键整定，或导入固定底盘、纯力矩模式的七列 RTT 扫频日志。")

    def _plot(self):
        if not self.result:
            return
        r, mode = self.result, self.view.currentData()
        m = r.response.metrics
        tiles = [("跟踪误差 RMS · rad", m.rms_error_rad), ("力矩抖动 · N·m", m.chatter_rms_nm),
                 ("饱和周期 · 次", m.saturated_ticks), ("相位滞后 · °", m.phase_lag_deg)]
        if r.request.scenario == "step":
            tiles[1:] = [("上升时间 · ms", m.rise_time_ms), ("调节时间 · ms", m.settling_time_ms),
                         ("超调 · %", m.overshoot_pct)]
        elif r.request.scenario == "sweep":
            tiles[-1] = ("终止频率 · Hz", r.request.frequency_hz)
        self.measured.setText(f"实测延迟 {_number(m.observed_delay_ms)} ms   ·   陀螺噪声 {m.measured_gyro_std_rad_s:.4f} rad/s")
        w = r.response.waveforms
        x = w.t_ms
        axis = "时间 (ms)"
        if mode in ("open", "closed"):
            b = r.fit.bode if mode == "open" else r.response.bode
            x, axis = b.freq_hz, "频率 (Hz)"
            curves = [("幅值 (dB)", [("增益", b.mag_db)]), ("相位 (°)", [("相位", b.phase_deg)])]
            tiles = [("最低频率 · Hz", x[0]), ("最高频率 · Hz", x[-1]),
                     ("频点数", len(x)), ("平均相干度", sum(b.coherence) / len(x))]
            self.measured.setText("机械开环 · 角度 / 实际力矩" if mode == "open" else "闭环 · 角度 / 目标角")
        elif mode == "replay":
            o = r.fit.overlay
            x = o.t_ms
            curves = [("角度 (rad)", [("实测", o.theta_real), ("模型", o.theta_sim)]),
                      ("角速度 (rad/s)", [("实测", o.omega_real), ("模型", o.omega_sim)])]
            tiles = [("角度残差 · rad", o.residual_rms_rad), ("速度残差 · rad/s", o.residual_rms_rad_s),
                     ("惯量 · kg·m²", r.fit.params.J), ("力矩残差 · N·m", r.fit.residual_rms_nm)]
            self.measured.setText(f"回放延迟 {o.observed_delay_ms:g} ms   ·   噪声 {o.measured_gyro_std_rad_s:.4f} rad/s")
        elif mode == "terms":
            curves = [("角速度 (rad/s)", [("IMU", w.omega_imu)]),
                      ("力矩 (N·m)", [("反馈", w.tau_fb), ("重力", w.tau_ff_gravity),
                                     ("惯性", w.tau_ff_inertia), ("阻尼", w.tau_ff_damping),
                                     ("摩擦", w.tau_ff_friction)])]
        else:
            angles = [("目标", w.theta_ref), ("IMU", w.theta_imu), ("编码器", w.theta_enc)]
            if r.baseline:
                angles.append(("整定前 IMU", r.baseline.waveforms.theta_imu))
            curves = [("角度 (rad)", angles), ("力矩 (N·m)", [
                ("限幅前", w.tau_desired_raw), ("下发", w.tau_cmd), ("实际", w.tau_actual)])]
        before = []
        if r.baseline and mode in ("response", "terms"):
            b = r.baseline.metrics
            if r.request.scenario == "step":
                before = [b.rms_error_rad, b.rise_time_ms, b.settling_time_ms, b.overshoot_pct]
            else:
                before = [b.rms_error_rad, b.chatter_rms_nm, b.saturated_ticks, b.phase_lag_deg]
                if r.request.scenario == "sweep":
                    before.pop()
        for i, ((name, text, old), (title, number)) in enumerate(zip(self.metrics, tiles, strict=True)):
            old.setVisible(i < len(before))
            if i < len(before):
                old.setText(f"整定前  {_number(before[i])}")
            name.setText(title)
            text.setText(_number(number))
        for plot, (label, series) in zip(self.plots, curves, strict=True):
            plot.clear()
            plot.setLabel("left", label)
            plot.setLabel("bottom", axis)
            for i, (name, values) in enumerate(series):
                pen = pg.mkPen(COLORS[i], width=1.6, style=Qt.PenStyle.DashLine if i == 0 else Qt.PenStyle.SolidLine)
                line = plot.plot(x, values, name=name, pen=pen)
                if name == "整定前 IMU":
                    line.setZValue(-1)
            plot.enableAutoRange()

    def _load(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入七列 RTT 扫频日志", "", "CSV (*.csv)")
        if path:
            try:
                self._launch(capture=Path(path).read_text(encoding="utf-8-sig"), name=Path(path).name)
            except (OSError, UnicodeError) as exc:
                self.status.setText(str(exc))

    def _archive(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 RTT 数据库", "", "SQLite (*.sqlite3 *.db *.sqlite)")
        if not path:
            return
        reader = SQLiteReader(path)
        try:
            sweeps = [s for s in reader.list_sweeps(limit=1000) if s["status"] == "complete"]
            if not sweeps:
                raise ValueError("数据库没有完整的扫频记录")
            choices = {f"#{s['sweep_id']}   ·   MCU {s['start_mcu_ms']} ms": s for s in sweeps}
            choice, ok = QInputDialog.getItem(self, "选择扫频记录", "可用记录", list(choices), 0, False)
            if ok:
                sweep = choices[choice]
                capture = _sweep_csv(reader, sweep["sweep_id"])
                manifest = reader.get_vehicle_manifest(sweep["session_uid"]) or {}
                limit = (manifest.get("sweep") or {}).get("torque_limit_nm")
                if limit is None:
                    raise ValueError("缺少车端力矩上限，无法自动辨识")
                self._launch(capture=capture, limit=limit, name=f"{Path(path).name}  ·  #{sweep['sweep_id']}")
        except (sqlite3.Error, ValueError, TypeError) as exc:
            self.status.setText(f"导入失败 · {exc}")

    def save(self, suffix):
        if not self.result or not self.export.isEnabled():
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出结果", f"gimbal.{suffix}", f"*.{suffix}")
        if path:
            try:
                Path(path).write_text(self.result.render(suffix), encoding="utf-8")
                self.status.setText(f"已导出 {path}")
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))

    def closeEvent(self, event):
        if self.busy:
            self.closing = True
            self.hide()
            event.ignore()
            return
        self.pool.shutdown(wait=False)
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    window = SilWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
