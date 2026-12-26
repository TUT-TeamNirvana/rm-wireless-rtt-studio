from dataclasses import replace
from pathlib import Path

import pytest

from rm_tuning.online import TuningWindow
from rm_rtt_workbench.core.config import load_config
from rm_tuning.sysid_bridge import GAIN_UNITS

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def window(qtbot, tmp_path):
    preset = load_config(ROOT / "config/default_workbench.toml", transport="sim")
    ui = TuningWindow(replace(preset, storage={"db_path": tmp_path / "qt.sqlite3"}))
    qtbot.addWidget(ui)
    ui.show()
    try:
        qtbot.waitUntil(lambda: ui.ready and ui.point.mcu_ms >= 40, timeout=30000)
        yield ui
    finally:
        ui.close()


def test_ram_edit_reset_and_stop(window, qtbot):
    tuning = window.tuning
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
    tuning.start.click()
    capture = window.capture
    qtbot.waitUntil(lambda: window.capture is None and not window.tuning_busy, timeout=240000)
    sweep, = window.reader.list_sweeps(window.session_uid)
    assert sweep["status"] == "complete" and sweep["sample_count"] == 15000
    saved = window.reader.get_sweep_data(sweep["sweep_id"], offset=14998)
    assert saved["samples"] == [list(row) for row in capture.samples[-2:]]
    assert saved["result"]["settings"] == window.result.settings
    assert saved["result"]["identification"]["params"] == window.result.identification["params"]
    from rm_tuning.sil_qt import _sweep_csv
    assert _sweep_csv(window.reader, sweep["sweep_id"]) == capture.csv()
    assert capture.complete and len(capture.samples) == 15000, tuning.status.text()
    from statistics import stdev
    assert stdev(r[3] - r[5] for r in capture.samples) == pytest.approx(.003, rel=.12)
    assert window.result is not None, tuning.status.text()
    metrics = window.result.tuning.tuned_metrics
    assert metrics.observed_delay_ms == 2 and metrics.measured_gyro_std_rad_s == pytest.approx(.003, rel=.12)
    assert tuning.metrics.rowCount() == 8 and window.result.tuning.best.passed
    assert tuning.apply.isEnabled(), tuning.status.text()
    tuning.apply.click()
    qtbot.waitUntil(lambda: not window.pending and not window.ram_batch, timeout=10000)
    assert window.ram_applied == len(GAIN_UNITS) and "已确认" in tuning.status.text(), tuning.status.text()
    for item in window.registry.manifest["params"]:
        assert window.registry.params[item["id"]] == pytest.approx(window.result.settings[item["name"]])
    path = tmp_path / "ui.h"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    tuning.export.click()
    assert path.read_text(encoding="ascii") == window.result.header
