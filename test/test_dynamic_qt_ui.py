from dataclasses import replace
from pathlib import Path

import pytest

from rm_rtt_workbench.app.qt_main import WorkbenchWindow
from rm_rtt_workbench.core.config import load_config
from rm_rtt_workbench.core.sysid_bridge import GAIN_UNITS

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def window(qtbot, tmp_path):
    preset = load_config(ROOT / "config/default_workbench.toml", transport="sim")
    ui = WorkbenchWindow(replace(preset, storage={"db_path": tmp_path / "qt.sqlite3"}))
    qtbot.addWidget(ui)
    ui.show()
    try:
        qtbot.waitUntil(lambda: ui.ready and ui.point.mcu_ms >= 40, timeout=30000)
        yield ui
    finally:
        ui.close()


def test_cards_raw_plot_boot_filters_and_reconnect(window, qtbot):
    monitor, timeline = window.monitor, window.timeline
    assert len(monitor.cards) == 8 and monitor.matrix.count() == 3
    assert "200/200" in monitor.referee.text() and "55.0 J" in monitor.referee.text()
    card = monitor.cards[5]
    assert card.title() == "Pitch" and "在线" in card.status.text()
    card.trace.setChecked(True)
    for index, field in [(2, "tau_desired_nm"), (3, "tau_actual_nm")]:
        monitor.channel.setCurrentIndex(index)
        monitor.draw()
        times, values = monitor.curves[5].getData()
        assert list(zip(times, values)) == [(t, d[field]) for t, d in monitor.history[5]]
        assert float(card.readings[field].text()) == pytest.approx(values[-1], abs=.000051)
    window.tabs.setCurrentWidget(timeline)
    timeline.search.setText("供电")
    qtbot.waitUntil(lambda: timeline.table.rowCount() == 1)
    timeline.table.selectRow(0)
    qtbot.waitUntil(lambda: "Pitch" in timeline.details.toPlainText())
    assert "裁判系统" in timeline.details.toPlainText() and monitor.marker.value() == 0
    timeline.level.setCurrentText("ERROR")
    qtbot.waitUntil(lambda: timeline.table.rowCount() == 0)
    session = window.session_uid
    window.profile.setCurrentIndex(1)
    qtbot.waitUntil(lambda: window.ready and len(monitor.cards) == 2, timeout=10000)
    assert window.session_uid != session and monitor.matrix.count() == 1
    assert monitor.referee.text() == "本车未注册裁判系统"
    assert not monitor.curves and not monitor.marker.isVisible()
    assert len(window.reader.list_boot_sessions()) == 2


def test_ram_edit_reset_and_stop(window, qtbot):
    tuning = window.tuning
    window.tabs.setCurrentWidget(tuning)
    assert len(tuning.editors) == len(GAIN_UNITS)
    editor = tuning.editors[1]
    initial = editor.value()
    editor.setValue(initial + 1)
    tuning.send_buttons[0].click()
    qtbot.waitUntil(lambda: not window.pending and window.registry.params[1] == initial + 1)
    assert float(tuning.actual[1].text()) == initial + 1
    tuning.reset.click()
    qtbot.waitUntil(lambda: not window.pending and editor.value() == initial)
    tuning.start.click()
    qtbot.waitUntil(lambda: window.capture is not None and len(window.capture.samples) >= 12)
    assert not tuning.reset.isEnabled() and tuning.stop.isEnabled()
    tuning.stop.click()
    qtbot.waitUntil(lambda: window.capture is None and not window.pending)
    assert window.result is None and not tuning.apply.isEnabled()


def test_one_click_real_time_sweep_and_all_acks(window, qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    tuning = window.tuning
    window.tabs.setCurrentWidget(tuning)
    tuning.start.click()
    capture = window.capture
    qtbot.waitUntil(lambda: window.capture is None and not window.tuning_busy, timeout=240000)
    assert capture.complete and len(capture.samples) == 15000, tuning.status.text()
    from statistics import stdev
    assert stdev(r[3] - r[5] for r in capture.samples) == pytest.approx(.003, rel=.12)
    assert window.result is not None, tuning.status.text()
    metrics = window.result.tuning.tuned_metrics
    assert metrics.observed_delay_ms == 2 and metrics.measured_gyro_std_rad_s == pytest.approx(.003, rel=.12)
    assert tuning.metrics.rowCount() == 8 and window.result.tuning.best.passed
    assert tuning.apply.isEnabled(), window.monitor.connection.text()
    tuning.apply.click()
    qtbot.waitUntil(lambda: not window.pending and not window.ram_batch, timeout=10000)
    assert window.ram_applied == len(GAIN_UNITS) and "已确认" in tuning.status.text(), tuning.status.text()
    for item in window.registry.manifest["params"]:
        assert window.registry.params[item["id"]] == pytest.approx(window.result.settings[item["name"]])
    path = tmp_path / "ui.h"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    tuning.export.click()
    assert path.read_text(encoding="ascii") == window.result.header
