"""SQLite WAL writer and independent read-only query connections."""

from contextlib import closing, contextmanager
import json
from math import isfinite
from pathlib import Path
import sqlite3

from .history import HistoryQueries
from .archive import ARCHIVE_SCHEMA, CaptureArchive
from ..core.protocol import LEVELS, Msg, ProtocolError, decode_payload
from ..core.registry_model import RegistryModel
from ..core.timeline import TimelineTracker

SCHEMA = """
CREATE TABLE IF NOT EXISTS boot_sessions (
    session_uid TEXT PRIMARY KEY, boot_id INTEGER NOT NULL, host_ts_ms INTEGER NOT NULL,
    first_seq INTEGER NOT NULL, first_mcu_ms INTEGER NOT NULL,
    last_seq INTEGER NOT NULL, last_mcu_ms INTEGER NOT NULL,
    dropped_frames INTEGER NOT NULL DEFAULT 0, manifest TEXT
);
CREATE TABLE IF NOT EXISTS rtt_logs (
    session_uid TEXT NOT NULL REFERENCES boot_sessions(session_uid),
    seq INTEGER NOT NULL, mcu_ms INTEGER NOT NULL, host_ts_ms INTEGER NOT NULL,
    level INTEGER NOT NULL, tag TEXT NOT NULL, message TEXT NOT NULL,
    PRIMARY KEY (session_uid, seq)
);
CREATE TABLE IF NOT EXISTS system_events (
    session_uid TEXT NOT NULL REFERENCES boot_sessions(session_uid),
    seq INTEGER NOT NULL, mcu_ms INTEGER NOT NULL, host_ts_ms INTEGER NOT NULL,
    kind TEXT NOT NULL, details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telemetry_snapshots (
    session_uid TEXT NOT NULL REFERENCES boot_sessions(session_uid),
    seq INTEGER NOT NULL, mcu_ms INTEGER NOT NULL, host_ts_ms INTEGER NOT NULL,
    kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (session_uid, seq)
);
CREATE INDEX IF NOT EXISTS logs_time ON rtt_logs(session_uid, mcu_ms, seq);
CREATE INDEX IF NOT EXISTS events_time ON system_events(session_uid, mcu_ms, seq);
CREATE INDEX IF NOT EXISTS latest_kind ON telemetry_snapshots(session_uid,kind,seq);
CREATE INDEX IF NOT EXISTS snapshots_time ON telemetry_snapshots(session_uid, mcu_ms, seq);
"""


def _json_values(value):
    if isinstance(value, float) and not isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _json_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_values(item) for item in value]
    return value


def _json(value):
    return json.dumps(_json_values(value), ensure_ascii=False, allow_nan=False)


class SQLiteStorage:
    """Single-writer storage. Instantiate and use this object on the same thread."""
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA synchronous=NORMAL")
        self.connection.executescript(SCHEMA + ARCHIVE_SCHEMA)
        self.archive = CaptureArchive(self.connection)
        self.timeline = TimelineTracker()
        self.registry = RegistryModel()

    def interrupted(self, reason="disconnected"):
        with self.connection:
            if self.timeline.current:
                self.archive.interrupt(self.timeline.current.session_uid, reason)

    def close(self):
        self.interrupted("closed")
        self.connection.close()

    def append_batch(self, frames, host_ts_ms: int):
        accepted = []
        progress = None
        with self.connection:
            for frame in frames:
                try:
                    payload = decode_payload(frame)
                except ProtocolError as exc:
                    payload = exc
                previous = self.timeline.current
                point = self.timeline.observe(frame, host_ts_ms)
                if point is None:
                    continue
                if point.new_boot:
                    if progress:
                        self._progress(progress)
                        progress = None
                    if previous:
                        self.archive.interrupt(previous.session_uid, "reboot")
                    self.archive = CaptureArchive(self.connection)
                    self.registry = RegistryModel()
                else:
                    progress = point
                if frame.msg_type == Msg.RECORDING_SNAPSHOT and not isinstance(payload, ProtocolError):
                    manifest = self.registry.manifest
                    if not self.archive.matches_recording(point, payload["recording_id"]):
                        payload = ProtocolError("Unmatched recording snapshot")
                    elif not manifest or {p["id"] for p in manifest["params"]} != payload["params"].keys():
                        payload = ProtocolError("Recording parameters do not match manifest")
                self._append(point, frame.msg_type, payload)
                if not isinstance(payload, ProtocolError):
                    accepted.append((point, frame.msg_type, payload))
            # 新会话首帧已由 INSERT 写入，后续只需保存每个会话最后一帧的进度。
            if progress:
                self._progress(progress)
        return accepted

    def _progress(self, p):
        self.connection.execute("""UPDATE boot_sessions SET last_seq=?, last_mcu_ms=?, dropped_frames=?
                                   WHERE session_uid=?""",
                                (p.seq, p.mcu_ms, p.dropped_frames, p.session_uid))

    def _append(self, p, msg, body):
        db = self.connection
        base = (p.session_uid, p.seq, p.mcu_ms, p.host_ts_ms)

        def event(kind, payload):
            db.execute("INSERT INTO system_events VALUES (?, ?, ?, ?, ?, ?)",
                       (*base, kind, _json(payload)))

        if p.new_boot:
            db.execute("""INSERT INTO boot_sessions
                       (session_uid, boot_id, host_ts_ms, first_seq, first_mcu_ms, last_seq, last_mcu_ms)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                       (p.session_uid, p.boot_id, p.host_ts_ms, p.seq, p.mcu_ms, p.seq, p.mcu_ms))
            event("BOOT", {"boot_id": p.boot_id})
        if p.gap:
            event("GAP_EVENT", p.gap)
        if isinstance(body, ProtocolError):
            event("MALFORMED_PAYLOAD", {"message": str(body)})
            return
        self.archive.append(p, msg, body)
        for kind, details in self.registry.apply(msg, body):
            event(kind, details)
        if msg == Msg.MANIFEST:
            db.execute("UPDATE boot_sessions SET manifest=? WHERE session_uid=?",
                       (_json(body), p.session_uid))
        elif msg == Msg.LOG:
            db.execute("INSERT INTO rtt_logs VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (*base, LEVELS.index(body["level"]), body["tag"], body["message"]))
            if body["tag"] == "watchdog":
                event("WATCHDOG", body)
        elif msg in (Msg.MOTOR_BATCH, Msg.REFEREE, Msg.SHOOTER, Msg.SUPCAP, Msg.HEALTH):
            db.execute("INSERT INTO telemetry_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                       (*base, msg.name, _json(body)))


class SQLiteReader(HistoryQueries):
    """Open every query with SQLite's read-only URI and query_only guard."""
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only = ON")
            with db:
                db.execute("BEGIN")
                yield db

    @staticmethod
    def _session(db, uid):
        if uid is not None:
            return uid
        latest = db.execute("SELECT session_uid FROM boot_sessions ORDER BY rowid DESC LIMIT 1").fetchone()
        return latest[0] if latest else None

    @staticmethod
    def _rows(cursor, json_fields=()):
        rows = [dict(row) for row in cursor]
        for row in rows:
            for field in json_fields:
                row[field] = json.loads(row[field]) if row[field] is not None else None
        return rows

    def list_boot_sessions(self, limit: int = 20):
        with self.connect() as db:
            return self._rows(db.execute("""SELECT session_uid, boot_id, host_ts_ms, first_seq,
                first_mcu_ms, last_seq, last_mcu_ms, dropped_frames FROM boot_sessions
                ORDER BY rowid DESC LIMIT ?""", (min(1000, max(0, limit)),)))

    def get_vehicle_manifest(self, session_uid=None):
        with self.connect() as db:
            uid = self._session(db, session_uid)
            row = db.execute("SELECT manifest FROM boot_sessions WHERE session_uid = ?", (uid,)).fetchone()
            return json.loads(row[0]) if row and row[0] else None

    def query_rtt_logs(self, session_uid=None, start_mcu_ms=0, end_mcu_ms=None,
                       min_level="INFO", tag=None, keyword=None, limit=200):
        level = LEVELS.index(min_level.upper())
        with self.connect() as db:
            uid = self._session(db, session_uid)
            rows = self._rows(db.execute("""SELECT * FROM rtt_logs
                WHERE session_uid=? AND mcu_ms BETWEEN ? AND ? AND level>=?
                AND (? IS NULL OR tag=?) AND (? IS NULL OR instr(lower(message), lower(?))>0)
                ORDER BY seq LIMIT ?""",
                (uid, start_mcu_ms, 0xffffffff if end_mcu_ms is None else end_mcu_ms,
                 level, tag, tag, keyword, keyword, min(5000, max(0, limit)))))
            for row in rows:
                row["level"] = LEVELS[row["level"]]
            return rows

    def inspect_context_around_time(self, mcu_ms, window_ms=500, session_uid=None):
        if not 0 <= window_ms <= 10000 or not 0 <= mcu_ms <= 0xffffffff:
            raise ValueError("Invalid MCU time or context window")
        with self.connect() as db:
            uid = self._session(db, session_uid)
            args = (uid, max(0, mcu_ms - window_ms), mcu_ms + window_ms)
            snapshots = self._rows(db.execute("""SELECT * FROM telemetry_snapshots
                WHERE session_uid=? AND mcu_ms BETWEEN ? AND ? ORDER BY seq""", args), ("data",))
            events = self._rows(db.execute("""SELECT * FROM system_events
                WHERE session_uid=? AND mcu_ms BETWEEN ? AND ? ORDER BY seq""", args), ("details",))
            return dict(session_uid=uid, mcu_ms=mcu_ms, window_ms=window_ms,
                        snapshots=snapshots, events=events)

    def summarize_fault_timeline(self, session_uid=None):
        with self.connect() as db:
            uid = self._session(db, session_uid)
            events = self._rows(db.execute("""SELECT * FROM system_events
                WHERE session_uid=? ORDER BY seq""", (uid,)), ("details",))
            faults = self._rows(db.execute("""SELECT seq,mcu_ms,host_ts_ms,level,tag,message
                FROM rtt_logs WHERE session_uid=? AND level>=2 AND tag<>'watchdog'
                ORDER BY seq""", (uid,)))
            for row in faults:
                row["level"] = LEVELS[row["level"]]
                row["kind"] = "LOG"
            return sorted(events + faults, key=lambda row: row["seq"])
