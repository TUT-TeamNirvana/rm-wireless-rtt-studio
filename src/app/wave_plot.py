"""RTT 原始采样的滚动波形与暂停检查。"""

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal

GAP_MS = 600
COLORS = ("#0a84ff", "#ff9f0a", "#30d158", "#bf5af2", "#ff453a", "#64d2ff")


class WavePlot(pg.PlotWidget):
    reset_requested = Signal()
    inspected = Signal(float)
    manual = Signal()

    def __init__(self):
        super().__init__(background="#141416")
        self.setMinimumHeight(220)
        self.showGrid(x=True, y=True, alpha=0.14)
        self.addLegend(offset=(12, 8))
        self.setMenuEnabled(False)
        self.getPlotItem().hideButtons()
        self.disableAutoRange()
        self.getAxis("bottom").setScale(0.001)
        self.getAxis("left").setWidth(98)
        for side in ("bottom", "left"):
            self.getAxis(side).enableAutoSIPrefix(False)
        self.setLabel("bottom", "MCU 时间", units="s")
        self.getViewBox().sigRangeChangedManually.connect(lambda _: self.manual.emit())
        self.curves = {}
        self.target = None
        self.sources = ()
        self.marker = self._line(90, "#f5ac54")
        self.vertical = self._line(90, "#b7cadd")
        self.horizontal = self._line(0, "#7891a6")
        self.scene().sigMouseMoved.connect(self._inspect)

    def _line(self, angle, color):
        line = pg.InfiniteLine(angle=angle, movable=False, pen=pg.mkPen(color))
        self.addItem(line, ignoreBounds=True)
        line.hide()
        return line

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_requested.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def _inspect(self, position):
        view = self.getViewBox()
        if view.sceneBoundingRect().contains(position):
            point = view.mapSceneToView(position)
            self.horizontal.setValue(point.y())
            self.horizontal.show()
            self.inspected.emit(point.x())

    def leaveEvent(self, event):
        self.horizontal.hide()
        self.inspected.emit(float("nan"))
        super().leaveEvent(event)

    def configure(self, cards, keys, label, unit, compare=False):
        if self.target is not None:
            self.removeItem(self.target)
            self.target = None
        for curve in self.curves.values():
            self.removeItem(curve)
        self.curves.clear()
        self.setLabel("left", label, units=unit)
        for key in keys:
            if compare:
                self.curves[key] = self.plot(pen=pg.mkPen(COLORS[0], width=2.4))
                self.target = self.plot(pen=pg.mkPen(COLORS[1], width=2.2,
                                                     style=Qt.PenStyle.DashLine))
            else:
                color = COLORS[key % len(COLORS)] if isinstance(key, int) else COLORS[len(self.curves) % len(COLORS)]
                pen = pg.mkPen(color, width=2.2)
                self.curves[key] = self.plot(name=cards[key].title(), pen=pen)

    def render_samples(self, history, field, start, end):
        low, high = np.inf, -np.inf
        for key, curve in self.curves.items():
            rows = history.get(key, ())
            if not rows:
                curve.clear()
                if self.target is not None:
                    self.target.clear()
                continue
            times = np.fromiter((t for t, _ in rows), dtype=float)
            values = np.fromiter((s[field] if s.get("online", True) else np.nan for _, s in rows),
                                 dtype=float)
            valid = np.isfinite(values)
            # 每个标志表示是否连接当前点和下一个点，保留原始时间与数值。
            intervals = np.diff(times)
            connect = np.zeros(len(times), dtype=bool)
            connect[:-1] = valid[:-1] & valid[1:] & (intervals > 0) & (intervals <= GAP_MS)
            # 若存在离散孤立点（如无线抖动导致相邻间隔 > GAP_MS），自动显示圆点避免黑屏不可见。
            has_isolated = bool(valid.any() and not connect[:-1].all())
            symbol = "o" if has_isolated and valid.sum() <= 200 else None
            if self.target is not None:
                self.sources = np.fromiter((s["angle_source"] for _, s in rows), dtype=int)
                connect[:-1] &= self.sources[1:] == self.sources[:-1]
                targets = np.fromiter((s["target_deg"] for _, s in rows), dtype=float)
                self.target.setData(times, targets, connect=connect.copy())
            pen_color = curve.opts["pen"].color()
            curve.setData(times, values, connect=connect, symbol=symbol,
                          symbolSize=5 if symbol else 0,
                          symbolBrush=pen_color if symbol else None,
                          symbolPen=None)
            visible_mask = valid & (times >= start) & (times <= end)
            visible = values[visible_mask]
            if self.target is not None:
                visible = np.concatenate((visible, targets[visible_mask & np.isfinite(targets)]))
            if visible.size:
                low = min(low, visible.min())
                high = max(high, visible.max())
        if not np.isfinite(low):
            low, high = -1, 1
        margin = max((high - low) * 0.12, 0.1 if self.target is not None else 0.001)
        span = high - low + 2 * margin
        self.setLimits(xMin=max(0, end - 30000), xMax=end, minXRange=20,
                       maxXRange=30000, yMin=low - 2 * span, yMax=high + 2 * span,
                       minYRange=0.000001, maxYRange=5 * span)
        self.setRange(xRange=(start, end), yRange=(low - margin, high + margin), padding=0)
