"""Verify Mission-Planner-style multi-device discovery, selection, connect and disconnect."""

from dataclasses import replace
from pathlib import Path
import pytest

from rm_rtt_workbench.app.qt_main import WorkbenchWindow
from rm_rtt_workbench.core.config import ConfigError, load_config
from rm_rtt_workbench.io.probe_discovery import build_device_options
from rm_rtt_workbench.io.transport_openocd import OpenOcdTransport

ROOT = Path(__file__).resolve().parents[1]


def test_build_device_options_merges_presets_and_live_probes():
    cfg = load_config(ROOT / "config/sentry_workbench.toml")
    assert len(cfg.devices) == 2

    live = [
        {
            "name": "Horco CMSIS-DAP v2",
            "family": "CMSIS-DAP",
            "serial": "7afc8f2e",
            "vid": "FAED",
            "pid": "4873",
            "transport": "openocd",
            "interface_cfg": "interface/cmsis-dap.cfg",
        },
        {
            "name": "ST-LINK/V2-1",
            "family": "ST-Link",
            "serial": "066EFF5552",
            "vid": "0483",
            "pid": "374B",
            "transport": "openocd",
            "interface_cfg": "interface/stlink.cfg",
        },
    ]
    options = build_device_options(cfg, live)
    keys = [o.key for o in options]

    # Detected probes must be prioritized at the top and deduplicated case-insensitively.
    assert options[0].key == "openocd:7AFC8F2E"
    assert options[0].detected is True and options[0].preset is True
    assert "●" in options[0].label
    assert options[1].key == "openocd:066EFF5552"
    assert options[1].detected is True and options[1].preset is False
    assert options[1].params["interface_cfg"] == "interface/stlink.cfg"

    # Offline preset stays available below online probes without duplicating 7AFC8F2E.
    assert keys.count("openocd:7AFC8F2E") == 1
    assert "openocd:134244635068" in keys
    assert any(o.transport == "jlink" for o in options)
    # Real hardware config must NOT expose simulator targets in the dropdown.
    assert not any(o.transport == "sim" for o in options)

    # Explicit sim config keeps simulator options for headless tests.
    sim_cfg = load_config(ROOT / "config/default_workbench.toml", transport="sim")
    sim_opts = build_device_options(sim_cfg, [])
    assert sum(o.transport == "sim" for o in sim_opts) == 4


def test_config_rejects_invalid_device_preset(tmp_path):
    base = (ROOT / "config/default_workbench.toml").read_text(encoding="utf-8")
    bad = tmp_path / "bad.toml"
    bad.write_text(base + '\n[[devices]]\nname = "Bad"\ntransport = "uart"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)


def test_mp_style_standby_refresh_select_connect_disconnect(qtbot, tmp_path):
    cfg = load_config(ROOT / "config/sentry_workbench.toml")
    cfg = replace(cfg, storage={"db_path": tmp_path / "selector.sqlite3"})
    probes = [
        {
            "name": "Horco CMSIS-DAP v2",
            "family": "CMSIS-DAP",
            "serial": "7AFC8F2E",
            "vid": "FAED",
            "pid": "4873",
            "transport": "openocd",
            "interface_cfg": "interface/cmsis-dap.cfg",
        }
    ]
    win = WorkbenchWindow(cfg, autostart=False, probe_scanner=lambda: list(probes))
    qtbot.addWidget(win)
    try:
        # Starts idle without grabbing any probe
        assert win.is_connected is False
        assert win.watcher is None
        assert win.connect_btn.text() == "连接"
        assert win.device_combo.isEnabled() and win.refresh_btn.isEnabled()
        assert win.current_device().key == "openocd:7AFC8F2E"

        # Hot-plug a second probe and hit refresh
        probes.append(
            {
                "name": "Horco CMSIS-DAP v2",
                "family": "CMSIS-DAP",
                "serial": "134244635068",
                "vid": "FAED",
                "pid": "4870",
                "transport": "openocd",
                "interface_cfg": "interface/cmsis-dap.cfg",
            }
        )
        win.refresh_btn.click()
        assert win.device_combo.findData("openocd:134244635068") >= 0
        # Preserves previous selection after refresh
        assert win.current_device().key == "openocd:7AFC8F2E"

        # Verify real hardware dropdown contains zero simulator entries
        labels = [win.device_combo.itemText(i) for i in range(win.device_combo.count())]
        assert all("仿真" not in lbl for lbl in labels)

        # Verify OpenOCD transport command uses the chosen probe's serial
        opt_2 = win.current_device()
        transport = win._build_transport(opt_2)
        assert isinstance(transport, OpenOcdTransport)
        assert any("adapter serial 7afc8f2e" in part for part in transport.command)
    finally:
        win.close()

    # Verify full connect -> telemetry -> disconnect -> switch lifecycle in headless sim mode
    sim_cfg = load_config(ROOT / "config/default_workbench.toml", transport="sim", profile="gimbal")
    sim_cfg = replace(sim_cfg, storage={"db_path": tmp_path / "selector_sim.sqlite3"})
    sim_win = WorkbenchWindow(sim_cfg, autostart=False, probe_scanner=lambda: [])
    qtbot.addWidget(sim_win)
    try:
        assert sim_win.is_connected is False
        sim_idx = sim_win.device_combo.findData("sim:gimbal")
        assert sim_idx >= 0
        sim_win.device_combo.setCurrentIndex(sim_idx)
        sim_win.connect_btn.click()
        assert sim_win.is_connected is True
        assert sim_win.connect_btn.text() == "断开"
        assert not sim_win.device_combo.isEnabled()
        assert not sim_win.refresh_btn.isEnabled()
        qtbot.waitUntil(lambda: sim_win.ready and sim_win.registry.shooter is not None, timeout=6000)

        # Disconnect releases transport and re-enables device switching
        sim_win.connect_btn.click()
        assert sim_win.is_connected is False
        assert sim_win.watcher is None and sim_win.transport is None
        assert sim_win.connect_btn.text() == "连接"
        assert sim_win.device_combo.isEnabled() and sim_win.refresh_btn.isEnabled()

        # Switch to chassis sim and connect again
        chassis_idx = sim_win.device_combo.findData("sim:chassis")
        assert chassis_idx >= 0
        sim_win.device_combo.setCurrentIndex(chassis_idx)
        sim_win.connect_btn.click()
        qtbot.waitUntil(lambda: sim_win.ready and sim_win.registry.supcap is not None, timeout=6000)
        assert sim_win.monitor.role_badge.text() == "底盘板"
    finally:
        sim_win.close()


def test_openocd_transport_retries_serial_case_and_surfaces_error(monkeypatch):
    from rm_rtt_workbench.io import transport_base, transport_openocd

    cfg = load_config(ROOT / "config/sentry_workbench.toml")
    ocd_cfg = {**cfg.openocd, "adapter_serial": "7AFC8F2E", "auto_launch": True}
    t = OpenOcdTransport(ocd_cfg)

    seen_cmds = []

    class FakeProc:
        def __init__(self, code):
            self.returncode = code

        def poll(self):
            return self.returncode

        def terminate(self):
            pass

        def wait(self, timeout=None):
            pass

    def fake_spawn(cmd):
        seen_cmds.append(cmd)
        if any("adapter serial 7afc8f2e" in part for part in cmd):
            return FakeProc(None), True
        t._stderr_lines.append("Error: unable to find a matching CMSIS-DAP device")
        return FakeProc(1), False

    tcp_calls = []

    def fake_tcp_connect(self):
        tcp_calls.append(len(seen_cmds))
        if not seen_cmds:
            raise ConnectionRefusedError("no existing server")

    monkeypatch.setattr(t, "_spawn", fake_spawn)
    monkeypatch.setattr(transport_base.TcpRttTransport, "connect", fake_tcp_connect)

    t.connect()
    assert len(seen_cmds) == 2
    assert any("adapter serial 7AFC8F2E" in part for part in seen_cmds[0])
    assert any("adapter serial 7afc8f2e" in part for part in seen_cmds[1])
    assert t.config["adapter_serial"] == "7afc8f2e"

    # When every case variant fails, the real OpenOCD error line is surfaced.
    t2 = OpenOcdTransport(ocd_cfg)
    def always_fail(cmd):
        t2._stderr_lines.append("Error: unable to find a matching CMSIS-DAP device")
        return FakeProc(1), False

    monkeypatch.setattr(t2, "_spawn", always_fail)
    monkeypatch.setattr(transport_base.TcpRttTransport, "connect", lambda self: (_ for _ in ()).throw(ConnectionRefusedError()))
    with pytest.raises(ConnectionError, match="unable to find a matching CMSIS-DAP device"):
        t2.connect()
