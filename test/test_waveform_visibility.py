"""回归测试：验证超电/发射机构波形不抛 KeyError，且稀疏离散采样自动显示圆点不黑屏。"""

from math import isnan

from rm_rtt_workbench.app.qt_widgets import MonitorWidget
from rm_rtt_workbench.core.protocol import Stream


def test_supcap_and_shooter_plots_render_without_online_key_error(qtbot):
    widget = MonitorWidget()
    qtbot.addWidget(widget)
    widget.resize(1200, 820)
    widget.show()
    widget.supcap_tab.show()
    manifest = {
        "vehicle": "Sentry Chassis",
        "board_role": "CHASSIS",
        "cap_stream_mask": int(Stream.MOTORS | Stream.REFEREE | Stream.SUPCAP | Stream.LOGS),
        "sub_stream_mask": int(Stream.MOTORS | Stream.REFEREE | Stream.SUPCAP | Stream.LOGS),
        "sub_motor_mask": 0x0F,
        "has_referee": True,
        "motors": [
            {"id": i, "name": n, "group": "Chassis", "model": "M3508", "bus_id": i + 1}
            for i, n in enumerate(("FL", "FR", "RR", "RL"))
        ],
    }
    widget.rebuild(manifest)
    for t, pwr in ((1000, 45.0), (1050, 120.5), (1100, 188.0)):
        sample = {
            "online": True,
            "output_disabled": False,
            "using_cap": True,
            "boost_enabled": True,
            "state": 5,
            "status_flags": 0,
            "cap_energy_pct": 92.0,
            "chassis_power_w": pwr,
            "power_limit_w": 500.0,
            "referee_limit_w": 100.0,
            "final_limit_w": 300.0,
            "energy_buffer_j": 58.0,
        }
        widget.update_supcap(t, sample)
    widget.draw()
    xs, ys = widget.supcap_plot.curves["supcap_power"].getData()
    assert len(xs) == 3
    assert ys[-1] == 188.0
    widget.update_supcap(1150, dict(sample, online=False))
    widget.draw()
    curve = widget.supcap_plot.curves["supcap_power"]
    assert not curve.opts["connect"][-2]
    assert isnan(curve.getData()[1][-1])


def test_sparse_motor_samples_show_dot_markers(qtbot):
    widget = MonitorWidget()
    qtbot.addWidget(widget)
    widget.resize(1200, 820)
    widget.show()
    widget.rebuild({
        "vehicle": "Sentry Chassis",
        "board_role": "CHASSIS",
        "cap_stream_mask": int(Stream.MOTORS),
        "sub_stream_mask": int(Stream.MOTORS),
        "sub_motor_mask": 1,
        "has_referee": False,
        "motors": [{"id": 0, "name": "FL", "group": "Chassis", "model": "M3508", "bus_id": 1}],
    })
    # 相邻间隔 > GAP_MS (600 ms)，确保即使断连也自动显示散点标记，不会一片黑屏
    for t, w in ((1000, 10.0), (2000, 20.0), (3000, 30.0)):
        widget.update_motors(t, [{
            "id": 0, "theta_rad": 0.0, "omega_rad_s": w,
            "tau_actual_nm": 1.0, "tau_desired_nm": 1.0,
            "temp_c": 25.0, "online": True, "fault_code": 0,
        }])
    widget.draw()
    assert widget.curves[0].opts["symbol"] == "o"
