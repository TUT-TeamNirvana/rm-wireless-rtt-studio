from struct import pack

import pytest

from rm_rtt_workbench.core.protocol import Frame, Msg, StreamDecoder, encode_frame, encode_manifest, wire_text
from rm_rtt_workbench.io.storage_sqlite import SQLiteReader, SQLiteStorage
from rm_tuning.watcher import TuningWatcher as RttWatcher


def log(seq, ms, tag="boot", boot=7):
    return Frame(Msg.LOG, boot, seq, ms, b"\x02" + wire_text(tag) + wire_text("启动"))


@pytest.mark.parametrize("rejected", [False, True])
def test_sweep_timeout_ignores_other_live_telemetry(tmp_path, monkeypatch, rejected):
    from rm_tuning import watcher as transport_base

    manifest = encode_manifest(dict(tuning=True, vehicle="Test", motors=[], params=[], has_referee=False,
        sweep=dict(theta_min_rad=-1, theta_max_rad=1, torque_limit_nm=1), boot_dropped_frames=0))
    first_reply = (Frame(Msg.ACK, 7, 2, 150, pack("<BB?IHf", Msg.SWEEP_START, 4, False, 2, 0, 0.))
                   if rejected else
                   Frame(Msg.SYSID_CHUNK, 7, 2, 150, pack("<BI6f", 1, 150, *([0.] * 6))))
    packets = iter([
        (0, Frame(Msg.MANIFEST, 7, 1, 0, manifest)),
        (150, first_reply),
        (300, log(3, 300)),
        (351, log(4, 351)),
    ])
    sent = []
    now = 0

    class Link:
        def read(self, size, timeout):
            nonlocal now
            if now == 351:
                raise ConnectionError("测试结束")
            now, frame = next(packets)
            return encode_frame(frame)

        def write(self, data):
            frame, = StreamDecoder().feed(data)
            sent.append((now, frame.msg_type, frame.boot_id))

    monkeypatch.setattr(transport_base, "monotonic", lambda: now / 1000)
    watcher = RttWatcher(Link(), tmp_path / "timeout.sqlite3")

    def start(point, msg, data):
        if msg == Msg.MANIFEST:
            watcher.send(Msg.SWEEP_START, pack("<f", 0.5))

    watcher.on_frame = start
    storage = SQLiteStorage(watcher.db_path)
    try:
        with pytest.raises(ConnectionError, match="测试结束" if rejected else "扫频"):
            watcher._consume(storage)
        assert (300, Msg.HEARTBEAT, 7) in sent
        if rejected:
            assert all(msg != Msg.SWEEP_STOP for _, msg, _ in sent)
            return
        assert [entry for entry in sent if entry[0] == 351] == [(351, Msg.SWEEP_STOP, 7)]
        with pytest.raises(ConnectionError):
            watcher.send(Msg.RESET_PARAMS)
    finally:
        storage.close()


def test_competition_firmware_cannot_receive_writes_or_heartbeats(tmp_path):
    from rm_rtt_workbench.io.transport_sim import VirtualRobotTransport

    now = 0
    link = VirtualRobotTransport(clock=lambda: now)
    link.connect()
    sent = []
    original_read = link.read
    attempts = iter(range(8))

    def read(size, timeout):
        assert next(attempts, None) is not None, "未在预期帧数内完成握手"
        return original_read(size, timeout)

    link.read = read
    original = link.write

    def transmit(data):
        sent.extend(StreamDecoder().feed(data))
        original(data)

    link.write = transmit
    watcher = RttWatcher(link, tmp_path / "competition.sqlite3")

    def inspect(point, msg, data):
        nonlocal now
        if msg == Msg.MANIFEST:
            assert not data.get("tuning")
            for command in (Msg.SET_PARAM, Msg.RESET_PARAMS, Msg.SWEEP_START, Msg.SWEEP_STOP):
                with pytest.raises(ConnectionError):
                    watcher.send(command)
            now = 0.020
        if point.mcu_ms >= 20:
            watcher._halt.set()

    watcher.on_frame = inspect
    storage = SQLiteStorage(watcher.db_path)
    try:
        watcher._consume(storage)
        assert [frame.msg_type for frame in sent] == [Msg.GET_MANIFEST]
    finally:
        storage.close()
        link.close()
