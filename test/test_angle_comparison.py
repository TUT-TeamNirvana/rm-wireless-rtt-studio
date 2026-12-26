from math import isnan, radians
from struct import pack

import pytest

from rm_rtt_workbench.app.qt_widgets import MonitorWidget
from rm_rtt_workbench.core.protocol import Frame, Msg, ProtocolError, decode_payload


def batch(target, actual, source=1, extended=True):
    data = pack("B", 0x83 if extended else 3)
    for key in range(3):
        data += pack("<BBI5f", key, 1, 0, 0.25, 0, 0, 0, 20)
        if extended:
            data += pack("<Bff", source, radians(target), radians(actual))
    return Frame(Msg.MOTOR_BATCH, 4, 1, 200, data)


def test_angle_extension():
    assert "target_rad" not in decode_payload(batch(0, 0, extended=False))[0]
    assert decode_payload(batch(0, 0, source=0))[0]["target_rad"] is None
    for packet in [batch(1, 2, 4), batch(float("inf"), 0), batch(1, float("nan")),
                   Frame(Msg.MOTOR_BATCH, 4, 1, 200, batch(0, 0).payload[:-1])]:
        with pytest.raises(ProtocolError):
            decode_payload(packet)


def test_three_axis_comparison(qtbot):
    monitor = MonitorWidget()
    qtbot.addWidget(monitor)
    monitor.resize(1240, 800)
    monitor.show()
    monitor.rebuild(dict(vehicle="Sentry Gimbal", has_referee=False, motors=[
        dict(id=i, name=name, group="Gimbal", model="CUSTOM", bus_id=i)
        for i, name in enumerate(("SmallYaw", "BigYaw", "Pitch"))]))
    for t, target, actual, source in [(100, -179, 179, 1), (120, -178, -179, 1),
                                       (140, -5, 1, 2), (160, 0, 2, 0)]:
        monitor.update_motors(t, decode_payload(batch(target, actual, source)))
    monitor.draw()
    assert [list(p.curves) for p in monitor.panels] == [[1], [0], [2]]
    for panel in monitor.panels:
        feedback = next(iter(panel.curves.values()))
        assert feedback.getData()[1] == pytest.approx([179, 181, 1, 2])
        targets = panel.target.getData()[1]
        assert targets[:3] == pytest.approx([181, 182, -5])
        assert isnan(targets[-1])
        assert list(feedback.opts["connect"]) == [True, False, False, False]
    monitor._inspect(100)
    assert "Δ 2.00°" in monitor.readout.text()
    monitor.channel.setCurrentIndex(0)
    monitor.draw()
    assert monitor.plot.target is None
    assert monitor.curves[0].getData()[1][-1] == 0.25
