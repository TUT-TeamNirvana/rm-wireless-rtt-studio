import asyncio
import json
import os
import sqlite3
from struct import pack
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from rm_rtt_workbench.core.protocol import Frame, Msg, encode_manifest, wire_text
from rm_rtt_workbench.io.archive import RecordingEditor
from rm_rtt_workbench.io.storage_sqlite import SQLiteReader, SQLiteStorage


def test_sqlite_query_guard_and_file_readonly(tmp_path):
    path = tmp_path / "只读 #1.sqlite3"
    reader = SQLiteReader(path)
    with pytest.raises(sqlite3.OperationalError):
        reader.list_boot_sessions()
    assert not path.exists()
    SQLiteStorage(path).close()
    with reader.connect() as db:
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        for guard in ("ON", "OFF"):
            db.execute(f"PRAGMA query_only={guard}")
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                db.execute("CREATE TABLE forbidden(x)")
    assert reader.list_boot_sessions() == []


def test_real_mcp_stdio_fourteen_tools_against_live_wal(tmp_path):
    path = tmp_path / "mcp.sqlite3"
    writer = SQLiteStorage(path)
    manifest = dict(vehicle="test", motors=[], has_referee=False, sweep=None, boot_dropped_frames=0,
                    params=[dict(id=8, name="Pitch_Kp", unit="1/s", min=0, max=20, baseline=1)])
    writer.append_batch([Frame(Msg.MANIFEST, 4, 1, 0, encode_manifest(manifest)),
                         Frame(Msg.LOG, 4, 4, 12, b"\x03"+wire_text("watchdog")+wire_text("断流"))], 91)

    async def check():
        code = ("import sys; from rm_rtt_workbench.app.mcp_server import create_server; "
                "assert not any(k.startswith('rm_rtt_workbench.io.transport') for k in sys.modules); "
                "create_server(sys.argv[1]).run(transport='stdio')")
        params = StdioServerParameters(command=sys.executable, args=["-c", code, str(path)], env=dict(os.environ))
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == {"list_boot_sessions", "get_vehicle_manifest",
                "query_rtt_logs", "inspect_context_around_time", "summarize_fault_timeline",
                "get_live_status", "query_telemetry", "get_recent_faults", "get_channel_statistics",
                "list_recordings", "get_recording", "get_parameter_history", "list_sweeps", "get_sweep_data"}
            assert all(t.annotations.readOnlyHint and not t.annotations.destructiveHint for t in tools)

            async def call(name, **kwargs):
                reply = await client.call_tool(name, kwargs)
                assert not reply.isError
                return [json.loads(c.text) for c in reply.content]

            session, = await call("list_boot_sessions", limit=1)
            assert session["dropped_frames"] == 2
            assert await call("get_vehicle_manifest", session_uid=session["session_uid"]) == [manifest]
            log, = await call("query_rtt_logs", min_level="WARN", start_mcu_ms=12, end_mcu_ms=12,
                              tag="watchdog", keyword="断流")
            assert log["level"] == "ERROR"
            assert not await call("query_rtt_logs", tag="' OR 1=1 --")
            context, = await call("inspect_context_around_time", mcu_ms=12, window_ms=0)
            assert [e["kind"] for e in context["events"]] == ["GAP_EVENT", "WATCHDOG"]
            assert [e["kind"] for e in await call("summarize_fault_timeline")] == ["BOOT", "GAP_EVENT", "WATCHDOG"]

            # The MCP process stays open while the independent live writer commits new frames.
            editor = RecordingEditor(path)
            rid = editor.start(session["session_uid"], "试车")
            writer.append_batch([
                Frame(Msg.RECORDING_SNAPSHOT, 4, 5, 13, pack("<qBHf", rid, 1, 8, 1.5)),
                Frame(Msg.HEALTH, 4, 6, 14, pack("<fI", 22.5, 3)),
                Frame(Msg.SYSID_CHUNK, 4, 7, 15, pack("<BI6f", 1, 15, 0, 1, 2, 3, 4, 5)),
                Frame(Msg.SYSID_CHUNK, 4, 8, 16, pack("<BBI", 0, 5, 1)),
                Frame(Msg.LOG, 4, 9, 16, b"\x02"+wire_text("watchdog")+wire_text("限位")),
            ], 100)
            editor.stop(session["session_uid"], rid)
            editor.rename(rid, "俯仰测试")
            rec, = await call("list_recordings", keyword="俯仰")
            assert rec["recording_id"] == rid
            detail, = await call("get_recording", recording_id=rid)
            assert detail["initial_parameters"] is None
            assert detail["recording_snapshot"]["params"] == {"8": 1.5}
            assert detail["recording_snapshot"]["mcu_ms"] == 13
            assert detail["sweep_ids"] == [1] and detail["note"] == "俯仰测试"
            live, = await call("get_live_status")
            assert live["latest"]["HEALTH"]["data"]["cpu_pct"] == 22.5
            health, = await call("query_telemetry", recording_id=rid, kind="HEALTH")
            assert health["seq"] == 6
            stats, = await call("get_channel_statistics", recording_id=rid, kind="HEALTH", field="cpu_pct")
            assert stats["mean"] == 22.5 and stats["count"] == 1
            fault, = await call("get_recent_faults", recording_id=rid)
            assert fault["kind"] == "WATCHDOG" and fault["end_mcu_ms"] == 5016
            param, = await call("get_parameter_history", recording_id=rid)
            assert param["params"] == {"8": 1.5}
            sweep, = await call("list_sweeps")
            assert sweep["reason"] == "限位"
            raw, = await call("get_sweep_data", sweep_id=1)
            assert raw["samples"] == [[15, 0, 1, 2, 3, 4, 5]]

    try:
        asyncio.run(asyncio.wait_for(check(), timeout=30))
    finally:
        writer.close()
