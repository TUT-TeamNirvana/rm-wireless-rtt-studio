"""Verify board role declaration, per-motor/stream subscription filtering, shooter and supcap panels."""

from struct import pack

from rm_rtt_workbench.app.qt_main import WorkbenchWindow
from rm_rtt_workbench.core.config import load_config
from rm_rtt_workbench.core.protocol import (
    Frame, Msg, Stream, StreamDecoder, decode_payload, encode_frame, encode_manifest,
)
from rm_rtt_workbench.io.transport_sim import VirtualRobotTransport


def test_manifest_ext_roundtrip_and_legacy_compat():
    legacy = dict(
        vehicle="LegacyBot",
        has_referee=True,
        sweep=None,
        boot_dropped_frames=2,
        motors=[dict(id=0, bus_id=1, model="M3508", name="M0", group="Chassis")],
        params=[],
    )
    decoded_legacy = decode_payload(Frame(Msg.MANIFEST, 1, 1, 0, encode_manifest(legacy)))
    assert decoded_legacy["vehicle"] == "LegacyBot"
    assert "board_role" not in decoded_legacy

    ext = dict(
        vehicle="Sentry Gimbal",
        board_role="GIMBAL",
        cap_stream_mask=int(Stream.MOTORS | Stream.SHOOTER | Stream.LOGS),
        sub_stream_mask=int(Stream.MOTORS | Stream.SHOOTER),
        sub_motor_mask=0b101,
        has_referee=False,
        sweep=None,
        boot_dropped_frames=0,
        motors=[
            dict(id=0, bus_id=1, model="GM6020", name="SmallYaw", group="Gimbal"),
            dict(id=1, bus_id=5, model="DM4310", name="BigYaw", group="Gimbal"),
            dict(id=2, bus_id=2, model="M3508", name="FricLeft", group="Shooter"),
        ],
        params=[],
    )
    decoded_ext = decode_payload(Frame(Msg.MANIFEST, 2, 1, 0, encode_manifest(ext)))
    assert decoded_ext["board_role"] == "GIMBAL"
    assert decoded_ext["cap_stream_mask"] == int(Stream.MOTORS | Stream.SHOOTER | Stream.LOGS)
    assert decoded_ext["sub_stream_mask"] == int(Stream.MOTORS | Stream.SHOOTER)
    assert decoded_ext["sub_motor_mask"] == 0b101


def test_sim_gimbal_subscription_filters_motors_and_streams():
    sim = VirtualRobotTransport(profile="gimbal", boot_id=7)
    sim.connect()
    sim.write(encode_frame(Frame(Msg.GET_MANIFEST, 0, 1, 0)))
    decoder = StreamDecoder()
    frames = decoder.feed(sim.read(65536, 1))
    manifest_frames = [f for f in frames if f.msg_type == Msg.MANIFEST]
    assert len(manifest_frames) == 1
    manifest = decode_payload(manifest_frames[0])
    assert manifest["board_role"] == "GIMBAL"
    assert manifest["cap_stream_mask"] & Stream.SHOOTER
    assert not (manifest["cap_stream_mask"] & Stream.SUPCAP)

    # Unsubscribe shooter and keep only motor id=3 (FricLeft)
    sub_payload = pack("<HI", int(Stream.MOTORS), 1 << 3)
    sim.write(encode_frame(Frame(Msg.SET_SUBSCRIPTION, 7, 2, 10, sub_payload)))
    sim.advance(40)
    after = decoder.feed(sim.read(65536, 1))
    motor_batches = [decode_payload(f) for f in after if f.msg_type == Msg.MOTOR_BATCH]
    assert motor_batches
    for batch in motor_batches:
        assert [m["id"] for m in batch] == [3]
    assert not any(f.msg_type == Msg.SHOOTER for f in after)

    # Disable all motors, enable only shooter
    sim.write(encode_frame(Frame(Msg.SET_SUBSCRIPTION, 7, 3, 50, pack("<HI", int(Stream.SHOOTER), 0))))
    sim.advance(40)
    after2 = decoder.feed(sim.read(65536, 1))
    assert not any(f.msg_type == Msg.MOTOR_BATCH for f in after2)
    shooters = [decode_payload(f) for f in after2 if f.msg_type == Msg.SHOOTER]
    assert shooters and shooters[-1]["heat_limit"] == 240


def test_qt_gimbal_and_chassis_role_panels_and_log_tab(qtbot, tmp_path):
    cfg = load_config("config/default_workbench.toml", transport="sim", profile="gimbal")
    cfg = cfg.__class__(**{**cfg.__dict__, "storage": {"db_path": tmp_path / "studio.sqlite3"}})
    win = WorkbenchWindow(cfg, autostart=True)
    qtbot.addWidget(win)
    try:
        assert win.tabs.tabText(0) == "电机与波形"
        assert win.tabs.tabText(win.tabs.indexOf(win.timeline)) == "运行日志"
        assert win.tabs.indexOf(win.tuning) == -1
        qtbot.waitUntil(lambda: win.ready and win.registry.shooter is not None, timeout=5000)
        assert win.monitor.role_badge.text() == "云台板"
        assert not win.monitor.shooter_panel.isHidden()
        assert win.monitor.supcap_panel.isHidden()
        assert win.monitor.referee_panel.isHidden()
        assert "6185" in win.monitor.shooter_panel.fric_left.text()

        # Verify UI unchecking actually sends Msg.SET_SUBSCRIPTION through RttWatcher to the robot
        win.monitor.stream_checks[Stream.SHOOTER].setChecked(False)
        win.monitor.cards[0].subscribe.setChecked(False)
        qtbot.waitUntil(
            lambda: not (win.transport._sub_stream_mask & Stream.SHOOTER)
            and not (win.transport._sub_motor_mask & 1),
            timeout=3000,
        )

        # Switch to chassis board
        idx = win.profile.findData("chassis")
        assert idx >= 0
        win.profile.setCurrentIndex(idx)
        qtbot.waitUntil(lambda: win.ready and win.registry.supcap is not None, timeout=5000)
        assert win.monitor.role_badge.text() == "底盘板"
        assert win.monitor.shooter_panel.isHidden()
        assert not win.monitor.supcap_panel.isHidden()
        assert not win.monitor.referee_panel.isHidden()
        assert "%" in win.monitor.supcap_panel.energy_bar.text()
    finally:
        win.close()
