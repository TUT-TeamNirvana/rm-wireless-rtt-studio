"""Read-only diagnostic tools. The server opens SQLite directly in mode=ro."""

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ..io.storage_sqlite import SQLiteReader


def create_server(db_path, *, host: str = "127.0.0.1", port: int = 8765) -> FastMCP:
    reader = SQLiteReader(db_path)
    mcp = FastMCP("rm-rtt-workbench", host=host, port=port,
                  stateless_http=True, json_response=True)
    readonly = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                               idempotentHint=True, openWorldHint=False)

    @mcp.tool(annotations=readonly)
    def list_boot_sessions(limit: int = 20) -> list[dict]:
        """List boot sessions, newest first, with MCU times in ms and sequence gaps."""
        return reader.list_boot_sessions(limit)

    @mcp.tool(annotations=readonly)
    def get_vehicle_manifest(session_uid: str | None = None) -> dict | None:
        """Return the motors, referee capability, sweep limits and RAM declarations."""
        return reader.get_vehicle_manifest(session_uid)

    @mcp.tool(annotations=readonly)
    def query_rtt_logs(session_uid: str | None = None, start_mcu_ms: int = 0,
                       end_mcu_ms: int | None = None, min_level: str = "INFO",
                       tag: str | None = None, keyword: str | None = None,
                       limit: int = 200) -> list[dict]:
        """Find RTT logs by MCU time (ms), severity, tag or literal message keyword."""
        return reader.query_rtt_logs(session_uid, start_mcu_ms, end_mcu_ms, min_level,
                                     tag, keyword, limit)

    @mcp.tool(annotations=readonly)
    def inspect_context_around_time(mcu_ms: int, window_ms: int = 500,
                                    session_uid: str | None = None) -> dict:
        """Return telemetry and events within the requested MCU time span in ms."""
        return reader.inspect_context_around_time(mcu_ms, window_ms, session_uid)

    @mcp.tool(annotations=readonly)
    def summarize_fault_timeline(session_uid: str | None = None) -> list[dict]:
        """Return boot, GAP, online/offline, motor fault and watchdog events in order."""
        return reader.summarize_fault_timeline(session_uid)

    for query in (reader.get_live_status, reader.query_telemetry, reader.get_recent_faults,
                  reader.get_channel_statistics, reader.list_recordings, reader.get_recording,
                  reader.get_parameter_history, reader.list_sweeps, reader.get_sweep_data):
        mcp.tool(annotations=readonly)(query)

    return mcp
