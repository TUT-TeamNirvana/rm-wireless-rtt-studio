import io
from pathlib import Path
from struct import pack
import subprocess
import sys

import pytest

from rm_rtt_workbench.core.config import ConfigError, load_config
from rm_rtt_workbench.core.protocol import (
    Frame, Msg, ProtocolError, StreamDecoder, crc16_ccitt, decode_payload, encode_frame,
)
from rm_rtt_workbench.core.timeline import TimelineTracker
from rm_rtt_workbench.core.registry_model import RegistryModel
from rm_rtt_workbench.io.transport_openocd import openocd_command

ROOT = Path(__file__).resolve().parents[1]
PRESET = ROOT / "config/default_workbench.toml"


def test_package_and_default_openocd():
    assert io.BytesIO.__module__ == "_io"
    assert (ROOT / "src") not in {Path(p).resolve() for p in sys.path}
    config = load_config(PRESET)
    assert config.transport == "openocd" and not config.openocd["auto_launch"]
    command = openocd_command(config.openocd)
    assert command[:5] == ["openocd", "-f", "interface/cmsis-dap.cfg", "-f", "target/stm32f4x.cfg"]
    assert command[-1].endswith("rtt setup 0x20000000 0x20000 {SEGGER RTT}; rtt start; rtt server start 9090 0")


@pytest.mark.parametrize("old,new", [
    ('transport = "openocd"', 'transport = "usb"'), ("rtt_port = 9090", "rtt_port = 0"),
    ("19021", "65536"), ("8765", "-1"), ("heartbeat_timeout_ms = 200", ""),
    ("interval_ms = 50", "interval_ms = 200"), ("interval_ms = 150", "interval_ms = 0"),
    ("0.003", "nan"), ("0.003", "inf"), ("0.003", "0"), ("2.0", "0.0"),
    ("auto_launch = false", "auto_launch = 1"), ("0x20000000", "0x00; exit"),
    ("127.0.0.1", "0.0.0.0"), ("seed = 42", ""),
])
def test_invalid_config_fails_before_connect(tmp_path, old, new):
    raw = PRESET.read_text(encoding="utf8")
    assert old in raw
    path = tmp_path / "bad.toml"
    path.write_text(raw.replace(old, new), encoding="utf8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_c99_python_wire_agreement_both_directions(tmp_path):
    exe = tmp_path / "codec.exe"
    subprocess.run(["gcc", "-std=c99", "-pedantic-errors", "-Wall", "-Wextra",
                    "-Imcu_sdk/include", "mcu_sdk/src/core/rm_rtt_frame.c",
                    "mcu_sdk/test/test_frame_cobs.c", "-o", str(exe)], cwd=ROOT, check=True)
    wire = bytes.fromhex(subprocess.check_output([exe, "--vector"], text=True))
    payload = bytes(0 if i == 600 else i % 255 + 1 for i in range(2048))
    frame = Frame(Msg.LOG, 0x1234, 0x89abcdef, 0x10203040, payload)
    assert encode_frame(frame) == wire and StreamDecoder().feed(wire) == [frame]
    command = Frame(Msg.SET_PARAM, 19, 253, 40, pack("<Hf", 513, -2.75))
    decoded = subprocess.check_output([exe, "--decode"], input=encode_frame(command).hex(), text=True)
    assert decoded.splitlines() == ["130 19 253 40 6", command.payload.hex()]


def test_stream_fragment_crc_overflow_recovery():
    assert crc16_ccitt(b"123456789") == 0x29b1
    frame = Frame(Msg.HEALTH, 1, 2, 3, pack("<fI", 41., 9))
    wire = encode_frame(frame)
    corrupt = bytearray(wire)
    corrupt[-2] ^= 4
    stream = wire + wire + corrupt + b"A" * 3000 + b"\0" + wire
    for step in range(1, 4):
        decoder = StreamDecoder()
        received = [f for i in range(0, len(stream), step) for f in decoder.feed(stream[i:i+step])]
        assert received == [frame] * 3 and decoder.rejected == 2
    with pytest.raises(ProtocolError):
        decode_payload(Frame(Msg.HEALTH, 1, 2, 3, b"truncated"))


def test_clock_reset_gap_and_duplicate():
    tracker = TimelineTracker()

    def observe(boot, seq, ms):
        return tracker.observe(Frame(Msg.LOG, boot, seq, ms), 9988)

    first = observe(1, 1, 0)
    assert first.new_boot and first.host_ts_ms == 9988
    assert observe(1, 1, 0) is None
    point = observe(1, 5, 90)
    assert point.gap == dict(first_seq=2, last_seq=4, start_mcu_ms=0, end_mcu_ms=90, missed=3)
    assert point.dropped_frames == 3 and point.session_uid == first.session_uid
    assert observe(1, 4, 90) is None
    reset = observe(1, 1, 0)
    assert reset.new_boot and reset.session_uid != first.session_uid and not reset.dropped_frames
    assert observe(2, 2, 5).new_boot


def test_manifest_replacement_must_not_inherit_reused_ids():
    model = RegistryModel()
    manifest = dict(vehicle="A", motors=[dict(id=0, name="old")], has_referee=True,
                    params=[dict(id=1, baseline=2)], sweep=None)
    model.apply(Msg.MANIFEST, manifest)
    model.apply(Msg.MOTOR_BATCH, [dict(id=0, online=True, fault_code=0)])
    model.apply(Msg.PARAM_SNAPSHOT, {1: 7})
    model.apply(Msg.REFEREE, dict(online=True))
    model.apply(Msg.MANIFEST, dict(manifest, vehicle="B", motors=[dict(id=0, name="new")]))
    assert model.motor_names == {0: "new"} and not model.motors
    assert model.params == {1: 2} and model.referee is None


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_invalid_ram_telemetry_never_reaches_editor(value):
    with pytest.raises(ProtocolError):
        decode_payload(Frame(Msg.PARAM_SNAPSHOT, 1, 1, 0, pack("<BHf", 1, 17, value)))
    with pytest.raises(ProtocolError):
        decode_payload(Frame(Msg.ACK, 1, 1, 0, pack("<BB?IHf", Msg.SET_PARAM, 0, False, 8, 17, value)))
