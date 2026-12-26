import pytest
from PySide6.QtWidgets import QFileDialog

from rm_tuning.sil_qt import SilWindow


@pytest.fixture
def window(qtbot):
    window = SilWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: not window.busy, timeout=60000)
    assert window.result is not None, window.status.text()
    return window


def test_native_sil_scenarios_and_validation(window, qtbot):
    result = window.result
    assert result.request.scenario == "step"
    assert result.response.metrics.observed_delay_ms == pytest.approx(2)
    assert result.response.metrics.measured_gyro_std_rad_s == pytest.approx(.003, rel=.15)
    waves = result.response.waveforms
    assert len(waves.t_ms) == 1000 and waves.tau_desired_raw != waves.tau_actual
    assert list(window.plots[0].listDataItems()[1].getData()[1]) == waves.theta_imu
    window.amplitude.setValue(0)
    window.run.click()
    assert not window.busy and "幅值" in window.status.text() and not window.export.isEnabled()
    window.reset.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=30000)
    window.gains["kp_pos"].setValue(23)
    for index, scenario in [(1, "sine"), (2, "sweep")]:
        window.scenario.setCurrentIndex(index)
        window.run.click()
        qtbot.waitUntil(lambda: not window.busy, timeout=30000)
        assert window.result.request.scenario == scenario, window.status.text()
        assert window.result.request.controller.kp_pos == 23
        assert window.result.response.metrics.observed_delay_ms == pytest.approx(2)
        assert (window.result.response.bode is not None) == (scenario == "sweep")
    window.view.setCurrentIndex(window.view.findData("closed"))
    assert len(window.plots[0].listDataItems()[0].getData()[0]) > 0


def test_native_identification_tune_and_export(window, qtbot, tmp_path, monkeypatch):
    from ui.replay import sample_csv

    capture = tmp_path / "capture.csv"
    capture.write_text(sample_csv(), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(capture), ""))
    window.load.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=60000)
    fit = window.result.fit
    assert fit and fit.overlay.observed_delay_ms == pytest.approx(2), window.status.text()
    assert fit.overlay.measured_gyro_std_rad_s == pytest.approx(.003, rel=.15)
    assert fit.params.J == pytest.approx(.02, rel=.1)
    assert window.view.currentData() == "replay"
    window.budget.setValue(8)
    window.tune.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=120000)
    result = window.result
    assert result.tuning and result.tuning.evaluations == 8, window.status.text()
    assert result.request.controller == result.tuning.tuned_params
    assert result.tuning.after.observed_delay_ms == pytest.approx(2)
    assert result.tuning.after.measured_gyro_std_rad_s > 0
    for suffix in ("md", "h", "csv"):
        path = tmp_path / f"result.{suffix}"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
        window.save(suffix)
        assert path.stat().st_size > 100
    assert "系统辨识" in (tmp_path / "result.md").read_text()
    assert "tau_actual" in (tmp_path / "result.csv").read_text().splitlines()[0]
    window.gains["kp_pos"].setValue(33)
    assert not window.export.isEnabled()
    window.run.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=30000)
    assert window.result.tuning is None and window.result.fit == fit


def test_one_click_default_and_restore(window, qtbot):
    original = window.result
    assert not window.advanced.isChecked()
    window.tune.click()
    assert window.busy and not window.tune.isEnabled()
    qtbot.waitUntil(lambda: not window.busy, timeout=120000)
    r = window.result
    assert r.tuning and r.tuning.evaluations == 32, window.status.text()
    assert r.tuning.after.passed and all(case.passed for case in r.tuning.robustness)
    assert r.baseline == original.response
    assert window.metrics[0][2].isVisible()
    assert window.revert.isVisible()
    window.revert.click()
    assert window.result == original and not window.revert.isVisible()


def test_invalid_capture_does_not_replace_model(window, qtbot, tmp_path, monkeypatch):
    invalid = tmp_path / "bad.csv"
    invalid.write_text("t_ms,theta_ref\n0,nan\n")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(invalid), ""))
    original = window.result
    window.load.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=30000)
    assert "未应用新参数" in window.status.text()
    assert window.result is original and not window.export.isEnabled()
