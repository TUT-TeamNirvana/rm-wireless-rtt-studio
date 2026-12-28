"""User bookmarks and raw sweep archives. Never imported as an MCP write tool."""

from contextlib import closing
import json
from math import isfinite
import sqlite3
from time import time_ns

from ..core.protocol import Msg, Status, SWEEP_DURATION_MS

ARCHIVE_SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    recording_id INTEGER PRIMARY KEY, session_uid TEXT NOT NULL REFERENCES boot_sessions,
    note TEXT NOT NULL, started_ms INTEGER NOT NULL, stopped_ms INTEGER,
    first_seq INTEGER NOT NULL, last_seq INTEGER,
    start_mcu_ms INTEGER NOT NULL, end_mcu_ms INTEGER, reason TEXT
);
CREATE INDEX IF NOT EXISTS recording_session ON recordings(session_uid, stopped_ms);
CREATE TABLE IF NOT EXISTS parameter_history (
    session_uid TEXT NOT NULL REFERENCES boot_sessions, seq INTEGER NOT NULL,
    mcu_ms INTEGER NOT NULL, source TEXT NOT NULL, params TEXT NOT NULL,
    PRIMARY KEY(session_uid,seq)
);
CREATE TABLE IF NOT EXISTS sweeps (
    sweep_id INTEGER PRIMARY KEY, session_uid TEXT NOT NULL REFERENCES boot_sessions,
    first_seq INTEGER NOT NULL, last_seq INTEGER NOT NULL,
    start_mcu_ms INTEGER NOT NULL, end_mcu_ms INTEGER NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'collecting',
    reason TEXT, result TEXT, UNIQUE(session_uid,first_seq)
);
CREATE TABLE IF NOT EXISTS sweep_samples (
    sweep_id INTEGER NOT NULL REFERENCES sweeps, ordinal INTEGER NOT NULL,
    t_ms INTEGER NOT NULL, theta_ref REAL, theta_imu REAL, omega_imu REAL,
    theta_enc REAL, omega_enc REAL, tau_cmd REAL, PRIMARY KEY(sweep_id,ordinal)
);
"""


def _finish(db, uid, reason, recording_id=None):
    return db.execute("""UPDATE recordings SET stopped_ms=?, reason=?,
        (last_seq,end_mcu_ms)=(SELECT last_seq,last_mcu_ms FROM boot_sessions WHERE session_uid=?)
        WHERE session_uid=? AND stopped_ms IS NULL AND (? IS NULL OR recording_id=?)""",
        (time_ns() // 1_000_000, reason, uid, uid, recording_id, recording_id)).rowcount


class RecordingEditor:
    """Short write transactions independent of the capture thread's connection."""
    def __init__(self, path):
        self.path = path

    def start(self, uid, note):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            cur = db.execute("""INSERT INTO recordings
                (session_uid,note,started_ms,first_seq,start_mcu_ms)
                SELECT session_uid,?,?,last_seq+1,last_mcu_ms FROM boot_sessions
                WHERE session_uid=? AND NOT EXISTS
                (SELECT 1 FROM recordings WHERE session_uid=? AND stopped_ms IS NULL)""",
                (note.strip(), time_ns() // 1_000_000, uid, uid))
            if not cur.rowcount:
                raise ValueError("上电记录不存在或正在录制")
            return cur.lastrowid

    def stop(self, uid, recording_id, reason="manual"):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            _finish(db, uid, reason, recording_id)

    def rename(self, recording_id, note):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            if not db.execute("UPDATE recordings SET note=? WHERE recording_id=?",
                              (note.strip(), recording_id)).rowcount:
                raise ValueError("找不到录制记录")


class CaptureArchive:
    """Runs inside the same transaction as the frame writer."""
    def __init__(self, db):
        self.db = db
        self.params = {}
        self.active = None
        self.aborted_at = None

    def interrupt(self, uid, reason):
        if uid:
            _finish(self.db, uid, reason)
        if self.active is not None:
            self.db.execute("UPDATE sweeps SET status='interrupted',reason=? WHERE sweep_id=?",
                            (reason, self.active))
            self.active = None

    def matches_recording(self, point, recording_id):
        # Only the first reply inside this recording can establish its snapshot.
        return self.db.execute("""SELECT 1 FROM recordings r
            WHERE recording_id=? AND session_uid=? AND stopped_ms IS NULL AND first_seq<=?
            AND NOT EXISTS (SELECT 1 FROM parameter_history h WHERE h.session_uid=r.session_uid
                            AND h.seq>=r.first_seq AND h.source='RECORDING_SNAPSHOT')""",
            (recording_id, point.session_uid, point.seq)).fetchone() is not None

    def append(self, p, msg, body):
        if msg == Msg.LOG and body["tag"] == "watchdog" and self.aborted_at == p.mcu_ms:
            self.db.execute("""UPDATE sweeps SET reason=? WHERE session_uid=? AND last_seq=?
                               AND status='aborted'""", (body["message"], p.session_uid, p.seq - 1))
        if msg == Msg.ACK and body["command"] == Msg.RESET_PARAMS and body["status"] == Status.OK:
            # The next board snapshot supplies effective values, never infer them from defaults.
            self.params.clear()
            self.db.execute("INSERT INTO parameter_history VALUES (?,?,?,?,?)",
                            (p.session_uid, p.seq, p.mcu_ms, "RESET_PENDING_SNAPSHOT", "{}"))
        if msg in (Msg.PARAM_SNAPSHOT, Msg.RECORDING_SNAPSHOT) or (
                msg == Msg.ACK and body["command"] == Msg.SET_PARAM and body["status"] == Status.OK):
            if msg == Msg.RECORDING_SNAPSHOT:
                self.params = dict(body["params"])
            elif msg == Msg.PARAM_SNAPSHOT:
                self.params = dict(body)
            else:
                self.params[body["id"]] = body["effective"]
            self.db.execute("INSERT INTO parameter_history VALUES (?,?,?,?,?)",
                            (p.session_uid, p.seq, p.mcu_ms, msg.name, json.dumps(self.params)))
        start = msg == Msg.ACK and body["command"] == Msg.SWEEP_START and body["status"] == Status.OK
        if not start and msg != Msg.SYSID_CHUNK:
            return
        if start and self.active is not None:
            self.db.execute("UPDATE sweeps SET status='interrupted',reason='restarted' WHERE sweep_id=?",
                            (self.active,))
            self.active = None
        if self.active is None:
            self.active = self.db.execute("""INSERT INTO sweeps
                (session_uid,first_seq,last_seq,start_mcu_ms,end_mcu_ms) VALUES(?,?,?,?,?)""",
                (p.session_uid, p.seq, p.seq, p.mcu_ms, p.mcu_ms)).lastrowid
            self.count = 0
            self.previous = None
            self.invalid = False
        if start:
            return
        rows = body.get("samples", [])
        for row in rows:
            if (not all(map(isfinite, row)) or
                    (self.previous is not None and (row[0] - self.previous) % 2**32 != 1)):
                self.invalid = True
            self.previous = row[0]
        self.db.executemany("INSERT INTO sweep_samples VALUES (?,?,?,?,?,?,?,?,?)",
                            ((self.active, i, *row) for i, row in enumerate(rows, self.count)))
        self.count += len(rows)
        status, reason = "collecting", None
        if not rows:
            if body["status"] != Status.OK:
                status, reason = "aborted", body["status"].name
                self.aborted_at = p.mcu_ms
            elif self.invalid or self.count != body["total"] or self.count != SWEEP_DURATION_MS:
                status, reason = "invalid", "nonfinite, missing or incomplete samples"
            else:
                status = "complete"
        self.db.execute("""UPDATE sweeps SET last_seq=?,end_mcu_ms=?,sample_count=?,status=?,reason=?
                           WHERE sweep_id=?""", (p.seq, p.mcu_ms, self.count, status, reason, self.active))
        if not rows:
            self.active = None
