import socket
from struct import pack
from threading import Event

import pytest

from rm_rtt_workbench.core.protocol import Frame, Msg, StreamDecoder, encode_frame, encode_manifest, wire_text
from rm_rtt_workbench.io.storage_sqlite import SQLiteReader, SQLiteStorage
from rm_rtt_workbench.io.transport_base import RttWatcher
from rm_rtt_workbench.io.transport_jlink import JLinkTransport
from rm_rtt_workbench.io.transport_openocd import OpenOcdTransport


def log(seq, ms, tag="boot", boot=7):
    return Frame(Msg.LOG, boot, seq, ms, b"\x02" + wire_text(tag) + wire_text("启动"))


def test_wal_boot_gap_edges_and_context(tmp_path):
    path = tmp_path / "trace.sqlite3"
    writer, reader = SQLiteStorage(path), SQLiteReader(path)
    try:
        assert writer.connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        frames = [log(1, 0), log(5, 100, "watchdog")]
        for i, ms in enumerate((100, 600, 601)):
            online = i != 1
            motor = pack("<BBBI5f", 1, 0, online, int(not online), .2, 1., 9., 2., 34.)
            referee = pack("<?HH4f", online, 180, 200, 45., 80., 35., 1.)
            frames.extend([Frame(Msg.MOTOR_BATCH, 7, 6+i*2, ms, motor),
                           Frame(Msg.REFEREE, 7, 7+i*2, ms, referee)])
        writer.append_batch(frames + [Frame(Msg.HEALTH, 7, 12, 602), log(1, 0), log(2, 1, boot=8)], 42)
        sessions = reader.list_boot_sessions()
        assert [s["boot_id"] for s in sessions] == [8, 7, 7]
        assert len({s["session_uid"] for s in sessions}) == 3
        uid = sessions[-1]["session_uid"]
        assert sessions[-1]["dropped_frames"] == 3
        assert reader.query_rtt_logs(uid)[0]["mcu_ms"] == 0
        events = reader.summarize_fault_timeline(uid)
        assert {e["kind"] for e in events} == {
            "BOOT", "GAP_EVENT", "WATCHDOG", "MOTOR_FAULT", "MOTOR_OFFLINE", "MOTOR_ONLINE",
            "REFEREE_OFFLINE", "REFEREE_ONLINE", "MALFORMED_PAYLOAD", "LOG"}
        assert next(e for e in events if e["kind"] == "GAP_EVENT")["details"]["missed"] == 3
        snapshots = reader.inspect_context_around_time(100, 500, uid)["snapshots"]
        assert [s["mcu_ms"] for s in snapshots] == [100, 100, 600, 600]
        motor = snapshots[0]["data"][0]
        assert (motor["tau_desired_nm"], motor["tau_actual_nm"]) == (9., 2.)
    finally:
        writer.close()


def receive(sock, command):
    decoder = StreamDecoder()
    sock.settimeout(3)
    for _ in range(32):
        chunk = sock.recv(256)
        assert chunk
        for frame in decoder.feed(chunk):
            if frame.msg_type == command:
                return frame
    pytest.fail(f"Missing {command}")


@pytest.mark.parametrize("backend", ["openocd", "jlink"])
def test_watcher_before_power_and_tcp_reconnect(tmp_path, backend):
    path = tmp_path / "watch.sqlite3"
    waiting, ready = Event(), Event()
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.settimeout(5)
        host, port = server.getsockname()
        link = (OpenOcdTransport(dict(auto_launch=False, host=host, rtt_port=port))
                if backend == "openocd" else JLinkTransport(host, port))
        watcher = RttWatcher(link, path, reconnect_interval_ms=20,
                             on_state=lambda s: waiting.set() if s.startswith("等待车辆 ·") else None,
                             on_frame=lambda p, m, d: ready.set() if m == Msg.MANIFEST else None)
        watcher.start()
        try:
            assert waiting.wait(4)
            with pytest.raises(ConnectionError):
                watcher.send(Msg.SET_SUBSCRIPTION, pack("<HI", 1, 1))
            server.listen()
            manifest = encode_manifest(dict(vehicle="TCP", motors=[], params=[], has_referee=False,
                                            sweep=None, boot_dropped_frames=0))
            for seq in (1, 5):
                ready.clear()
                with server.accept()[0] as client:
                    assert receive(client, Msg.GET_MANIFEST).boot_id == 0
                    stream = encode_frame(log(seq, seq-1)) + encode_frame(Frame(Msg.MANIFEST, 7, seq+1, seq, manifest))
                    client.sendall(stream[:3])
                    client.sendall(stream[3:])
                    assert ready.wait(3)
                    for cmd in (Msg.SET_PARAM, Msg.RESET_PARAMS, Msg.SWEEP_START, Msg.SWEEP_STOP):
                        with pytest.raises(ValueError):
                            watcher.send(cmd)
                    request = watcher.send(Msg.SET_SUBSCRIPTION, pack("<HI", 1, 1))
                    assert receive(client, Msg.SET_SUBSCRIPTION).seq == request
        finally:
            watcher.stop()
    session, = SQLiteReader(path).list_boot_sessions()
    assert session["first_mcu_ms"] == 0 and session["last_seq"] == 6 and session["dropped_frames"] == 2


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_invalid_measurements_are_logged_and_next_packet_survives(tmp_path, bad):
    packets = [
        (Msg.MOTOR_BATCH, pack("<BBBI5f", 1, 0, 1, 0, 0, 0, 0, bad, 22)),
        (Msg.REFEREE, pack("<?HH4f", True, 1, 2, 3, bad, 5, 6)),
        (Msg.HEALTH, pack("<fI", bad, 0)),
    ]
    frames = [Frame(msg, 7, i, i, payload) for i, (msg, payload) in enumerate(packets, 1)]
    wire = b"".join(map(encode_frame, [*frames, log(4, 4)]))
    decoder = StreamDecoder()
    writer = SQLiteStorage(tmp_path / "invalid.sqlite3")
    try:
        assert not decoder.feed(wire[:7])
        accepted = writer.append_batch(decoder.feed(wire[7:]), 10)
        assert [p.seq for p, _, _ in accepted] == [4]
        assert accepted[0][0].dropped_frames == 0
        assert writer.connection.execute(
            "SELECT seq FROM system_events WHERE kind='MALFORMED_PAYLOAD' ORDER BY seq"
        ).fetchall() == [(1,), (2,), (3,)]
    finally:
        writer.close()


def test_session_progress_written_once_per_batch_per_boot(tmp_path):
    writer = SQLiteStorage(tmp_path / "batch.sqlite3")
    statements = []
    try:
        writer.connection.set_trace_callback(statements.append)
        frames = [log(i, i) for i in range(1, 101)]
        frames.extend([log(1, 0, boot=8), log(3, 2, boot=8), log(3, 2, boot=8),
                       Frame(Msg.HEALTH, 8, 4, 3, b"")])
        assert len(writer.append_batch(frames, 42)) == 102
        assert writer.connection.execute(
            "SELECT boot_id, last_seq, last_mcu_ms, dropped_frames FROM boot_sessions ORDER BY boot_id"
        ).fetchall() == [(7, 100, 100, 0), (8, 4, 3, 1)]
        updates = [sql for sql in statements if sql.startswith("UPDATE boot_sessions SET last_seq")]
        assert len(updates) == 2
    finally:
        writer.close()
