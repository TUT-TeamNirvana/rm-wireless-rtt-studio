"""Historical playback has no transport or live control references."""
from bisect import bisect_right
from datetime import datetime
from pathlib import Path
import sqlite3
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
                               QPushButton, QSlider, QVBoxLayout, QWidget)

from ..core.protocol import Stream
from ..io.history import export_csv
from .qt_widgets import CHANNELS, ParameterSnapshot
from .wave_plot import WavePlot


def _stamp(ms):
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M:%S")


class ReplayWidget(QWidget):
    def __init__(self, reader, editor):
        super().__init__()
        self.reader, self.editor = reader, editor
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self._tick)
        self.archive = QComboBox()
        self.archive.setMinimumContentsLength(16)
        self.archive.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.rename = QPushButton("修改备注")
        self.export = QPushButton("导出 CSV")
        self.refresh = QPushButton("刷新")
        self.source = QComboBox()
        self.channel = QComboBox()
        self.faults = QComboBox()
        self.faults.setMinimumContentsLength(12)
        self.faults.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.copy = QPushButton("复制故障")
        self.copy.setEnabled(False)
        self.copy.clicked.connect(self._copy_fault)
        self.plot = WavePlot()
        self.play = QPushButton("播放")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.clock = QLabel()
        self.info = QLabel("选择录制或上电记录")
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        layout = QVBoxLayout(self)
        for widgets in ((QLabel("历史回放"), self.archive, self.rename, self.refresh, self.export),
                        (self.source, self.channel, self.faults, self.copy)):
            row = QHBoxLayout()
            for widget in widgets:
                row.addWidget(widget, int(widget in (self.archive, self.faults)))
            layout.addLayout(row)
        layout.addWidget(self.info)
        self.snapshot = ParameterSnapshot()
        layout.addWidget(self.snapshot)
        layout.addWidget(self.plot, 1)
        row = QHBoxLayout()
        for widget in (self.play, self.slider, self.clock):
            row.addWidget(widget)
        layout.addLayout(row)
        self.refresh.clicked.connect(lambda: self.reload())
        self.rename.clicked.connect(self._rename)
        self.export.clicked.connect(self._export)
        self.archive.currentIndexChanged.connect(self._load)
        self.source.currentIndexChanged.connect(self._channels)
        self.channel.currentIndexChanged.connect(self._reset_plot)
        self.faults.currentIndexChanged.connect(self._jump)
        self.slider.valueChanged.connect(self._draw)
        self.slider.sliderPressed.connect(self.pause)
        self.play.clicked.connect(self._toggle)
        self.uid = self.rid = self.window = None

    def pause(self):
        self.timer.stop()
        self.play.setText("播放")

    def reload(self, recording_id=None, session_uid=None):
        self.pause()
        selected = (recording_id, session_uid) if recording_id or session_uid else self.archive.currentData()
        self.archive.blockSignals(True)
        self.archive.clear()
        index = 0
        try:
            if self.reader.path.is_file():
                offset = 0
                while True:
                    page = self.reader.list_recordings(limit=500, offset=offset)
                    for r in page:
                        if r["recording_id"] == (selected or (None,))[0]:
                            index = self.archive.count()
                        note = r["note"] or "未备注"
                        self.archive.addItem(f'{_stamp(r["started_ms"])}   ·   {note}',
                                             (r["recording_id"], r["session_uid"]))
                    if len(page) < 500:
                        break
                    offset += len(page)
                for b in self.reader.list_boot_sessions(1000):
                    key = (None, b["session_uid"])
                    if key == selected:
                        index = self.archive.count()
                    self.archive.addItem(f'整次上电   ·   {_stamp(b["host_ts_ms"])}   ·   #{b["boot_id"]}', key)
        except sqlite3.Error as exc:
            self.info.setText(str(exc))
        finally:
            self.archive.setCurrentIndex(index)
            self.archive.blockSignals(False)
        self._load()

    def _load(self):
        self.pause()
        self.rid, self.uid = self.archive.currentData() or (None, None)
        self.rename.setEnabled(self.rid is not None)
        for control in (self.play, self.export, self.slider):
            control.setEnabled(bool(self.uid))
        if not self.uid:
            self.snapshot.render("暂无快照")
            self.info.setText("暂无录制，连接车辆后可开始录制")
            return
        if self.rid:
            rec = self.reader.get_recording(self.rid)
            self.start, self.end = rec["start_mcu_ms"], rec["through_mcu_ms"]
        else:
            session = self.reader.session_info(self.uid)
            self.start, self.end = session["first_mcu_ms"], session["last_mcu_ms"]
        self.copy.setEnabled(False)
        self.faults.blockSignals(True)
        self.faults.clear()
        self.faults.addItem("查看故障前后 5 秒")
        self.events = self.reader.get_recent_faults(self.uid, self.rid, limit=500)
        for f in self.events:
            label = f["details"].get("name") or f["details"].get("message", "")
            names = {"MOTOR_OFFLINE": "电机离线", "MOTOR_FAULT": "电机故障", "GAP_EVENT": "缺帧",
                     "WATCHDOG": "保护触发", "SHOOTER_JAM": "卡弹", "SUPCAP_FAULT": "超电故障",
                     "SUPCAP_OFFLINE": "超电离线", "REFEREE_OFFLINE": "裁判离线",
                     "SHOOTER_FAULT": "发射故障", "LOG": "警告日志", "MALFORMED_PAYLOAD": "数据异常"}
            self.faults.addItem(f'{f["mcu_ms"]} ms   {names.get(f["kind"], f["kind"])}   {label}', f["mcu_ms"])
        self.faults.blockSignals(False)
        self.slider.blockSignals(True)
        self.slider.setRange(0, min(2147483647, max(0, self.end - self.start)))
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        manifest = self.reader.get_vehicle_manifest(self.uid) or {}
        if self.rid:
            self.snapshot.recording(rec, manifest)
        else:
            latest = self.reader.latest_snapshot(self.uid)
            self.snapshot.render("本次上电最近快照" if latest else "暂无快照", manifest, latest)
        self.source.blockSignals(True)
        self.source.clear()
        for motor in manifest.get("motors", []):
            self.source.addItem(motor["name"], ("MOTOR_BATCH", motor["id"]))
        caps = manifest.get("cap_stream_mask", 0)
        if manifest.get("has_referee"):
            self.source.addItem("裁判系统", ("REFEREE", None))
        if caps & Stream.SHOOTER:
            self.source.addItem("发射机构", ("SHOOTER", None))
        if caps & Stream.SUPCAP:
            self.source.addItem("超级电容", ("SUPCAP", None))
        self.source.addItem("系统健康", ("HEALTH", None))
        self.source.setCurrentIndex(max(0, self.source.findText("Pitch")))
        self.source.blockSignals(False)
        self._channels()

    def _channels(self):
        kind, _ = self.source.currentData()
        fields = {
            "MOTOR_BATCH": CHANNELS,
            "HEALTH": {"cpu_pct": ("CPU", "%"), "can_error_count": ("CAN 错误", "次")},
            "REFEREE": {"power_w": ("功率", "W"), "buffer_j": ("缓冲", "J"), "hp": ("血量", "HP")},
            "SUPCAP": {"chassis_power_w": ("底盘功率", "W"), "cap_energy_pct": ("电量", "%"),
                       "final_limit_w": ("功率上限", "W")},
            "SHOOTER": {"fric_left_fdb": ("左轮转速", "rpm"), "fric_right_fdb": ("右轮转速", "rpm"),
                        "heat": ("热量", "")},
        }
        self.channel.blockSignals(True)
        self.channel.clear()
        for field, (label, unit) in fields[kind].items():
            self.channel.addItem(label, (field, unit))
        self.channel.blockSignals(False)
        self._reset_plot()

    def _reset_plot(self):
        self.window = None
        self._draw()

    def title(self):
        return self.source.currentText()

    def _draw(self):
        if not self.uid:
            return
        t = self.start + self.slider.value()
        field, unit = self.channel.currentData()
        center = self.faults.currentData()
        if self.window is None or not self.window[0] <= t <= self.window[1]:
            anchor = center if center is not None and abs(center - t) <= 5000 else t
            left = max(self.start, anchor - 5000)
            right = min(self.end, anchor + 5000 if center is not None else left + 10000)
            self.window = (left, right)
            kind, key = self.source.currentData()
            rows = []
            while True:
                page = self.reader.query_telemetry(self.uid, self.rid, kind, key, left, right, 1000, len(rows))
                rows.extend(page)
                if len(page) < 1000:
                    break
            samples = [(r["mcu_ms"], r["data"][0] if key is not None else r["data"]) for r in rows]
            self.points = sorted(samples, key=lambda pair: pair[0])
            self.times = [x for x, _ in self.points]
            self.plot.configure({0: self}, [0], self.channel.currentText(), unit)
            self.plot.render_samples({0: self.points}, field, left, max(left + 20, right))
        self.plot.marker.setValue(t)
        self.plot.marker.show()
        idx = bisect_right(self.times, t) - 1
        detail = "当前区间暂无采样"
        if idx >= 0:
            ts, sample = self.points[idx]
            value = sample.get(field) if sample.get("online", True) else None
            detail = f"最近采样 {ts} ms    {value:.4f} {unit}" if value is not None else "离线或无有效值"
        self.info.setText(f"历史数据   ·   MCU {t} ms   ·   {detail}")
        self.clock.setText(f"{(t-self.start)/1000:.2f} / {self.slider.maximum()/1000:.2f} s")

    def _copy_fault(self):
        index = self.faults.currentIndex() - 1
        if 0 <= index < len(self.events):
            event = self.events[index]
            QApplication.clipboard().setText(
                f"{self.archive.currentText()}  session_uid={self.uid}  recording_id={self.rid}\n"
                f"{self.faults.currentText()}  seq={event['seq']}  {event['details']}")

    def _jump(self):
        self.pause()
        self.window = None
        t = self.faults.currentData()
        index = self.faults.currentIndex() - 1
        self.copy.setEnabled(0 <= index < len(self.events))
        if self.copy.isEnabled():
            event = self.events[index]
            kind = event["kind"].split("_")[0]
            if kind == "MOTOR":
                kind = "MOTOR_BATCH"
            for i in range(self.source.count()):
                if self.source.itemData(i) == (kind, event["details"].get("id")):
                    self.source.setCurrentIndex(i)
                    break
        self.window = None
        self.slider.setValue(0 if t is None else t - self.start)
        self._draw()

    def _toggle(self):
        if self.timer.isActive():
            self.pause()
            return
        if self.slider.value() == self.slider.maximum():
            self.slider.setValue(0)
        self.origin = monotonic() - self.slider.value() / 1000
        self.play.setText("暂停")
        self.timer.start()

    def _tick(self):
        self.slider.setValue(int((monotonic() - self.origin) * 1000))
        if self.slider.value() == self.slider.maximum():
            self.pause()

    def _rename(self):
        rec = self.reader.get_recording(self.rid)
        note, ok = QInputDialog.getText(self, "修改备注", "录制备注", text=rec["note"])
        if ok:
            try:
                self.editor.rename(self.rid, note)
                self.reload(self.rid)
            except (ValueError, sqlite3.Error) as exc:
                self.info.setText(str(exc))

    def _export(self):
        self.pause()
        name, _ = QFileDialog.getSaveFileName(self, "导出遥测", "telemetry.csv", "CSV (*.csv)")
        if name:
            try:
                export_csv(self.reader, Path(name), self.uid, self.rid, self.start, self.end)
                self.info.setText(f"已导出 {name}")
            except (OSError, sqlite3.Error, ValueError) as exc:
                self.info.setText(str(exc))
