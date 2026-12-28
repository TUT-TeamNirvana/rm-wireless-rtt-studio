import csv
from struct import pack

import pytest

from rm_rtt_workbench.core.protocol import Frame, Msg, Status, wire_text
from rm_rtt_workbench.io.archive import RecordingEditor
from rm_rtt_workbench.io.history import export_csv
from rm_rtt_workbench.io.storage_sqlite import SQLiteStorage, SQLiteReader


def motor(seq, value, boot=1, ms=20, online=True):
    return Frame(Msg.MOTOR_BATCH, boot, seq, ms,
                 pack("<BBBI5f", 1, 0, online, 0, value, 0, 0, 0, 30))


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "history.sqlite3"
    writer = SQLiteStorage(path)
    try:
        yield writer, SQLiteReader(path), RecordingEditor(path)
    finally:
        writer.close()


def test_same_time_same_note_exact_frames_params_and_csv(store, tmp_path):
    writer, reader, editor = store
    start = Frame(Msg.PARAM_SNAPSHOT, 1, 1, 1, pack("<BHf", 1, 8, 2.5))
    writer.append_batch([start, motor(2, 50)], 1)
    uid = writer.timeline.current.session_uid
    first = editor.start(uid, "")
    assert reader.get_recording(first)["note"] == ""
    for seq, status, value in [(3, Status.INVALID, 4), (4, Status.OK, 3)]:
        writer.append_batch([Frame(Msg.ACK, 1, seq, 20, pack("<BB?IHf", Msg.SET_PARAM,
                             status, True, 123, 8, value))], 2)
    writer.append_batch([motor(5, 1), motor(6, 3), motor(7, 90, online=False)], 2)
    editor.stop(uid, first)
    editor.rename(first, "试车 A")
    second = editor.start(uid, "试车 A")
    writer.append_batch([motor(8, 99)], 3)
    editor.stop(uid, second)
    assert [r["recording_id"] for r in reader.list_recordings("试车 a")] == [second, first]
    assert reader.get_recording(first)["initial_parameters"]["params"] == {"8": 2.5}
    changes = reader.get_parameter_history(recording_id=first)
    assert [(c["seq"], c["params"]) for c in changes] == [(4, {"8": 3.0})]
    assert reader.get_recording(second)["initial_parameters"]["params"] == {"8": 3.0}
    assert reader.get_channel_statistics("MOTOR_BATCH", "theta_rad", 0, recording_id=first) == {
        "count": 2, "minimum": 1, "maximum": 3, "stddev": 1, "mean": 2}
    assert reader.query_telemetry(recording_id=first, limit=1, offset=1)[0]["seq"] == 6
    assert reader.query_telemetry(recording_id=first, motor_id=1) == []
    with pytest.raises(ValueError):
        reader.query_telemetry("other", first)
    path = tmp_path / "recording.csv"
    export_csv(reader, path, uid, first, 0, 30)
    with path.open(encoding="utf-8-sig") as f:
        assert [int(r["seq"]) for r in csv.DictReader(f)] == [5, 6, 7]


def test_reboot_in_batch_closes_recording(store):
    writer, reader, editor = store
    writer.append_batch([motor(1, 1)], 1)
    uid = writer.timeline.current.session_uid
    rid = editor.start(uid, "重启")
    writer.append_batch([motor(2, 2), motor(3, 3), motor(1, 4, boot=2)], 2)
    rec = reader.get_recording(rid)
    assert rec["reason"] == "reboot" and rec["last_seq"] == 3
    assert [r["seq"] for r in reader.query_telemetry(recording_id=rid)] == [2, 3]


def test_sweep_incomplete_and_interruption(store):
    writer, reader, editor = store
    writer.append_batch([motor(1, 1)], 1)
    uid = writer.timeline.current.session_uid
    rid = editor.start(uid, "断流")
    sample = pack("<BI6f", 1, 21, 0, 1, 2, 3, 4, 5)
    writer.append_batch([Frame(Msg.SYSID_CHUNK, 1, 2, 21, sample),
                         Frame(Msg.SYSID_CHUNK, 1, 3, 22, pack("<BBI", 0, Status.OK, 1)),
                         Frame(Msg.SYSID_CHUNK, 1, 4, 23, sample)], 2)
    writer.interrupted()
    rec = reader.get_recording(rid)
    assert rec["reason"] == "disconnected"
    assert rec["sweep_ids"] == [1, 2]
    assert reader.get_sweep_data(1)["status"] == "invalid"
    assert reader.get_sweep_data(2)["status"] == "interrupted"
    assert reader.get_sweep_data(2)["samples"] == [[21, 0, 1, 2, 3, 4, 5]]


def test_fault_windows_clamp_and_include_logs(store):
    writer, reader, _ = store
    writer.append_batch([motor(1, 1), motor(2, 2, online=False),
                         Frame(Msg.LOG, 1, 3, 8000, b"\x03" + wire_text("esc") + wire_text("fault"))], 1)
    fault, offline = reader.get_recent_faults()
    assert fault["kind"] == "LOG" and fault["start_mcu_ms"] == 3000 and fault["end_mcu_ms"] == 13000
    assert offline["kind"] == "MOTOR_OFFLINE" and offline["start_mcu_ms"] == 0
    assert reader.get_live_status()["latest"]["MOTOR_BATCH"]["data"][0]["online"] is False


def test_replay_fault_selects_motor_and_exact_five_second_window(store, qtbot):
    from rm_rtt_workbench.app.replay import ReplayWidget
    from rm_rtt_workbench.core.protocol import encode_manifest

    writer, reader, editor = store
    manifest = dict(vehicle="robot", has_referee=False, params=[], sweep=None, boot_dropped_frames=0,
                    motors=[dict(name=name, bus_id=i, model="CUSTOM", group="Gimbal")
                            for i, name in enumerate(("Yaw", "Pitch"))])
    writer.append_batch([Frame(Msg.MANIFEST, 1, 1, 0, encode_manifest(manifest)),
                         motor(2, 0, ms=999), motor(3, 1, ms=1000),
                         motor(4, 2, ms=6000, online=False), motor(5, 3, ms=11000),
                         motor(6, 4, ms=11001)], 1)
    widget = ReplayWidget(reader, editor)
    qtbot.addWidget(widget)
    widget.reload()
    assert widget.source.currentText() == "Pitch"
    widget.faults.setCurrentIndex(1)
    assert widget.source.currentText() == "Yaw" and widget.copy.isEnabled()
    assert widget.window == (1000, 11000) and widget.times == [1000, 6000, 11000]
    assert widget.plot.marker.value() == 6000


def test_snapshot_rejects_late_malformed_duplicate_and_wrong_parameters(store):
    from rm_rtt_workbench.core.protocol import encode_manifest
    writer, reader, editor = store
    payload = encode_manifest(dict(vehicle="test", motors=[], has_referee=False, sweep=None,
        boot_dropped_frames=0, params=[dict(id=1, name="Kp", unit="1/s", min=0, max=10, baseline=3)]))
    writer.append_batch([Frame(Msg.MANIFEST, 1, 1, 0, payload)], 1)
    uid = reader.list_boot_sessions()[0]["session_uid"]
    first = editor.start(uid, "")
    editor.stop(uid, first)
    second = editor.start(uid, "")

    def reply(seq, rid, value, key=1):
        return Frame(Msg.RECORDING_SNAPSHOT, 1, seq, 10, pack("<qBHf", rid, 1, key, value))

    accepted = writer.append_batch([reply(2, first, 2), reply(3, second, float("nan")),
        reply(4, second, float("inf")), reply(5, second, 4, 7),
        reply(6, second, 6), reply(7, second, 7)], 20)
    assert [point.seq for point, _, _ in accepted] == [6]
    assert reader.get_recording(first)["recording_snapshot"] is None
    assert reader.get_recording(second)["recording_snapshot"]["params"] == {"1": 6}
    assert reader.latest_snapshot(uid)["seq"] == 6
    editor.stop(uid, second)
    assert not writer.append_batch([reply(8, second, 8)], 25)
    assert len(reader.get_parameter_history(session_uid=uid)) == 1


@pytest.mark.parametrize("count", [0, 24])
def test_snapshot_empty_and_full_registration(store, qtbot, count):
    from rm_rtt_workbench.app.replay import ReplayWidget
    from rm_rtt_workbench.core.protocol import encode_manifest
    writer, reader, editor = store
    params = [dict(id=i, name=f"Axis{i}.Kp", unit="1/s", min=0, max=30, baseline=1)
              for i in range(count)]
    manifest = dict(vehicle="board", motors=[], has_referee=False, params=params,
                    sweep=None, boot_dropped_frames=0)
    writer.append_batch([Frame(Msg.MANIFEST, 1, 1, 1, encode_manifest(manifest))], 1)
    uid = reader.list_boot_sessions()[0]["session_uid"]
    rid = editor.start(uid, "")
    data = pack("<qB", rid, count) + b"".join(pack("<Hf", i, i + 0.5) for i in range(count))
    writer.append_batch([Frame(Msg.RECORDING_SNAPSHOT, 1, 2, 2, data)], 2)
    editor.stop(uid, rid)
    widget = ReplayWidget(reader, editor)
    qtbot.addWidget(widget)
    widget.reload(rid)
    panel = widget.snapshot
    assert len(reader.get_recording(rid)["recording_snapshot"]["params"]) == count
    if count:
        panel.expand.click()
        assert "Axis23.Kp  23.5 1/s" in panel.values.toPlainText()
        assert panel.values.isReadOnly()
    else:
        assert "未注册参数" in panel.summary.text() and panel.expand.isHidden()
