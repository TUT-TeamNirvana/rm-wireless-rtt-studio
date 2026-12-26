import pytest
from PySide6.QtCore import Qt

from rm_rtt_workbench.app.qt_widgets import MonitorWidget


@pytest.fixture
def monitor(qtbot):
    widget = MonitorWidget()
    qtbot.addWidget(widget)
    widget.resize(1100, 800)
    widget.show()
    motors = [dict(id=i, name=name, group="Gimbal", model="CUSTOM", bus_id=i)
              for i, name in enumerate(("Yaw", "Pitch"))]
    widget.rebuild(dict(vehicle="Sentry Gimbal", motors=motors, has_referee=False))
    return widget


def feed(widget, t, value, online=True):
    widget.update_motors(t, [
        dict(id=i, theta_rad=value + i, omega_rad_s=-value, tau_actual_nm=0,
             tau_desired_nm=0, temp_c=20, online=online, fault_code=0)
        for i in range(2)
    ])


def test_zoom_pause_resume_and_split(monitor, qtbot):
    feed(monitor, 20000, 0.1)
    feed(monitor, 20020, 0.2)
    monitor.draw()
    view = monitor.plot.getViewBox()
    assert view.viewRange()[0] == pytest.approx([10020, 20020])
    view.scaleBy((1e9, 1e9))
    view.sigRangeChangedManually.emit([True, True])
    assert monitor.pause.isChecked()
    assert view.viewRange()[1][1] < 10
    feed(monitor, 20040, 0.3)
    monitor.draw()
    assert monitor.curves[0].getData()[0][-1] == 20020
    monitor.split.setChecked(True)
    monitor.draw()
    assert [list(p.curves) for p in monitor.panels] == [[0], [1]]
    assert monitor.curves[1].getData()[1][-1] == pytest.approx(1.2)
    qtbot.mouseDClick(monitor.plot.viewport(), Qt.MouseButton.LeftButton)
    assert not monitor.pause.isChecked()
    assert monitor.curves[0].getData()[0][-1] == 20040
    for i, width in enumerate((2000, 5000, 10000, 30000)):
        monitor.time_window.setCurrentIndex(i)
        monitor.draw()
        left, right = view.viewRange()[0]
        assert right - left == pytest.approx(width)
    monitor._inspect(20020)
    assert "0.2000" in monitor.readout.text()


def test_gap_and_invalid_samples(monitor):
    for t, value in [(1000, 0), (1020, 1), (2020, 2), (2040, float("nan")),
                     (2060, float("inf")), (2080, 3)]:
        feed(monitor, t, value)
    feed(monitor, 2100, 4, online=False)
    monitor.draw()
    assert list(monitor.curves[0].opts["connect"]) == [True, False, False, False,
                                                       False, False, False]
    monitor.last_arrival -= 1
    monitor.draw()
    assert "断流" in monitor.sampling.text()
    monitor._inspect(1500)
    assert "—" in monitor.readout.text()


def test_single_point_and_continuous_recovery(monitor):
    feed(monitor, 100, 1)
    monitor.draw()
    curve = monitor.curves[0]
    assert curve.opts["symbol"] == "o"
    feed(monitor, 120, 2)
    monitor.draw()
    assert curve.opts["symbol"] is None
    assert list(curve.opts["connect"]) == [True, False]


def test_mixed_angle_frames_leave_gaps(monitor):
    feed(monitor, 100, 0)
    for t, source in [(120, 1), (140, 2)]:
        monitor.update_motors(t, [dict(id=0, theta_rad=0, omega_rad_s=0,
            tau_actual_nm=0, tau_desired_nm=0, temp_c=20, online=True, fault_code=0,
            angle_source=source, feedback_rad=0.1, target_rad=0.2)])
    feed(monitor, 160, 0)
    monitor.draw()
    curve = monitor.curves[0]
    assert not any(curve.opts["connect"])
    assert curve.opts["symbol"] == "o"
    panel = next(p for p in monitor.panels if 0 in p.curves)
    assert panel.target.opts["symbol"] == "o"
    assert panel.sources.tolist() == [0, 1, 2, 0]
