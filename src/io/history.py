"""Read-only history queries shared by the desktop and MCP."""

from math import isfinite, sqrt
import json
from time import time_ns

from ..core.protocol import SYSID_FIELDS


def _page(limit, offset):
    if not 1 <= limit <= 5000 or offset < 0:
        raise ValueError("limit must be 1..5000 and offset nonnegative")
    return limit, offset


class HistoryQueries:
    def list_recordings(self, keyword: str = "", limit: int = 50, offset: int = 0) -> list[dict]:
        """Find manual recordings by note, newest first. Times are milliseconds."""
        with self.connect() as db:
            return self._rows(db.execute("""SELECT * FROM recordings WHERE instr(lower(note),lower(?))
                ORDER BY recording_id DESC LIMIT ? OFFSET ?""", (keyword, *_page(limit, offset))))

    def get_recording(self, recording_id: int) -> dict:
        """recording_snapshot is the fresh reply or null. initial_parameters is pre-recording history."""
        with self.connect() as db:
            row = db.execute("""SELECT r.*, b.boot_id,
                coalesce(r.last_seq,b.last_seq) AS through_seq,
                coalesce(r.end_mcu_ms,b.last_mcu_ms) AS through_mcu_ms
                FROM recordings r JOIN boot_sessions b USING(session_uid) WHERE recording_id=?""",
                (recording_id,)).fetchone()
            if not row:
                raise ValueError("Unknown recording")
            rec = dict(row)
            uid, first = rec["session_uid"], rec["first_seq"]
            initial = self._rows(db.execute("""SELECT * FROM parameter_history WHERE session_uid=?
                AND seq<? ORDER BY seq DESC LIMIT 1""", (uid, first)), ("params",))
            rec["initial_parameters"] = initial[0] if initial else None
            snapshots = self._rows(db.execute("""SELECT * FROM parameter_history WHERE session_uid=?
                AND seq BETWEEN ? AND ? AND source='RECORDING_SNAPSHOT' ORDER BY seq LIMIT 1""",
                (uid, first, rec["through_seq"])), ("params",))
            rec["recording_snapshot"] = snapshots[0] if snapshots else None
            rec["sweep_ids"] = [r[0] for r in db.execute("""SELECT sweep_id FROM sweeps
                WHERE session_uid=? AND first_seq<=? AND last_seq>=? ORDER BY first_seq""",
                (uid, rec["through_seq"], first))]
            return rec

    def _bounds(self, session_uid, recording_id):
        if recording_id is not None:
            r = self.get_recording(recording_id)
            if session_uid is not None and session_uid != r["session_uid"]:
                raise ValueError("Recording belongs to another session")
            return r["session_uid"], r["first_seq"], r["through_seq"]
        with self.connect() as db:
            return self._session(db, session_uid), 0, 0xffffffff

    def latest_snapshot(self, session_uid):
        with self.connect() as db:
            rows = self._rows(db.execute("""SELECT * FROM parameter_history WHERE session_uid=?
                AND source IN ('PARAM_SNAPSHOT', 'RECORDING_SNAPSHOT') ORDER BY seq DESC LIMIT 1""",
                (session_uid,)), ("params",))
            return rows[0] if rows else None

    def get_parameter_history(self, session_uid: str | None = None, recording_id: int | None = None,
                              limit: int = 200, offset: int = 0) -> list[dict]:
        """Confirmed full state after each snapshot or successful parameter ACK. See get_recording for initial state."""
        bounds = self._bounds(session_uid, recording_id)
        with self.connect() as db:
            return self._rows(db.execute("""SELECT * FROM parameter_history WHERE session_uid=?
                AND seq BETWEEN ? AND ? ORDER BY seq LIMIT ? OFFSET ?""",
                (*bounds, *_page(limit, offset))), ("params",))

    def query_telemetry(self, session_uid: str | None = None, recording_id: int | None = None,
                        kind: str | None = None, motor_id: int | None = None,
                        start_mcu_ms: int = 0, end_mcu_ms: int = 4294967295,
                        limit: int = 200, offset: int = 0) -> list[dict]:
        """Page raw MOTOR_BATCH, REFEREE, SHOOTER, SUPCAP or HEALTH frames. Bounds inclusive."""
        return list(self._samples(session_uid, recording_id, kind, motor_id, start_mcu_ms,
                                  end_mcu_ms, _page(limit, offset)))

    def _samples(self, session_uid, recording_id, kind, motor_id, start_mcu_ms, end_mcu_ms, page=None):
        bounds = self._bounds(session_uid, recording_id)
        if start_mcu_ms > end_mcu_ms:
            raise ValueError("Reversed time interval")
        sql = """SELECT * FROM telemetry_snapshots WHERE session_uid=? AND seq BETWEEN ? AND ?
                 AND mcu_ms BETWEEN ? AND ?"""
        args = [*bounds, start_mcu_ms, end_mcu_ms]
        if kind:
            sql += " AND kind=?"
            args.append(kind.upper())
        if motor_id is not None:
            sql += """ AND kind='MOTOR_BATCH' AND EXISTS
                (SELECT 1 FROM json_each(telemetry_snapshots.data) WHERE json_extract(value,'$.id')=?)"""
            args.append(motor_id)
        sql += " ORDER BY seq"
        if page:
            sql += " LIMIT ? OFFSET ?"
            args.extend(page)
        with self.connect() as db:
            for raw in db.execute(sql, args):
                row = dict(raw)
                data = json.loads(row["data"])
                row["data"] = data if motor_id is None else [m for m in data if m["id"] == motor_id]
                yield row

    def get_channel_statistics(self, kind: str, field: str, motor_id: int | None = None,
                               session_uid: str | None = None, recording_id: int | None = None,
                               start_mcu_ms: int = 0, end_mcu_ms: int = 4294967295) -> dict:
        """Min/max/mean/population deviation of finite online measurements. Supply motor_id for MOTOR_BATCH."""
        if kind.upper() == "MOTOR_BATCH" and motor_id is None:
            raise ValueError("Specify a motor_id")
        if not kind:
            raise ValueError("Specify a telemetry kind")
        # Welford's algorithm uses one consistent SQLite snapshot and constant memory.
        count = 0
        mean = m2 = 0.0
        low = high = None
        for row in self._samples(session_uid, recording_id, kind, motor_id, start_mcu_ms, end_mcu_ms):
            data = row["data"][0] if motor_id is not None else row["data"]
            value = data.get(field)
            if data.get("online", True) and type(value) in (int, float) and isfinite(value):
                count += 1
                low = value if low is None else min(low, value)
                high = value if high is None else max(high, value)
                delta = value - mean
                mean += delta / count
                m2 += delta * (value - mean)
        return dict(count=count, minimum=low, maximum=high, mean=mean if count else None,
                    stddev=sqrt(max(0, m2 / count)) if count else None)

    def get_live_status(self, session_uid: str | None = None) -> dict:
        """Latest committed snapshots and host ages. A saved sample is not proof of connectivity."""
        with self.connect() as db:
            uid = self._session(db, session_uid)
            now = time_ns() // 1_000_000
            latest = {}
            for kind in ("MOTOR_BATCH", "REFEREE", "SHOOTER", "SUPCAP", "HEALTH"):
                rows = self._rows(db.execute("""SELECT * FROM telemetry_snapshots WHERE session_uid=?
                    AND kind=? ORDER BY seq DESC LIMIT 1""", (uid, kind)), ("data",))
                if rows:
                    latest[kind] = dict(rows[0], age_ms=now - rows[0]["host_ts_ms"])
            return dict(session_uid=uid, queried_ms=now, latest=latest)

    def get_recent_faults(self, session_uid: str | None = None, recording_id: int | None = None,
                          limit: int = 30, offset: int = 0) -> list[dict]:
        """Newest faults/warnings with suggested +/-5 s MCU bounds for query_telemetry."""
        uid, first, last = self._bounds(session_uid, recording_id)
        with self.connect() as db:
            rows = self._rows(db.execute("""SELECT * FROM (
                SELECT * FROM system_events WHERE session_uid=? AND seq BETWEEN ? AND ?
                  AND kind NOT IN ('BOOT','MOTOR_ONLINE','REFEREE_ONLINE','SUPCAP_ONLINE')
                UNION ALL SELECT session_uid,seq,mcu_ms,host_ts_ms,'LOG',
                  json_object('tag',tag,'message',message,'level',level) FROM rtt_logs
                  WHERE session_uid=? AND seq BETWEEN ? AND ? AND level>=2 AND tag<>'watchdog')
                ORDER BY seq DESC,kind LIMIT ? OFFSET ?""",
                (uid, first, last, uid, first, last, *_page(limit, offset))), ("details",))
        for row in rows:
            row.update(start_mcu_ms=max(0, row["mcu_ms"] - 5000),
                       end_mcu_ms=min(0xffffffff, row["mcu_ms"] + 5000))
        return rows

    def list_sweeps(self, session_uid: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
        """List sweep metadata, including interrupted attempts. Omit session for all sessions."""
        with self.connect() as db:
            return self._rows(db.execute("""SELECT sweep_id,session_uid,start_mcu_ms,end_mcu_ms,
                first_seq,last_seq,sample_count,status,reason,result IS NOT NULL AS has_result FROM sweeps
                WHERE (? IS NULL OR session_uid=?) ORDER BY sweep_id DESC LIMIT ? OFFSET ?""",
                (session_uid, session_uid, *_page(limit, offset))))

    def get_sweep_data(self, sweep_id: int, limit: int = 500, offset: int = 0) -> dict:
        """Return sweep result and a page of measured samples in original order. Null means invalid."""
        with self.connect() as db:
            rows = self._rows(db.execute("SELECT * FROM sweeps WHERE sweep_id=?", (sweep_id,)), ("result",))
            if not rows:
                raise ValueError("Unknown sweep")
            samples = db.execute("""SELECT t_ms,theta_ref,theta_imu,omega_imu,theta_enc,omega_enc,tau_cmd
                FROM sweep_samples WHERE sweep_id=? ORDER BY ordinal LIMIT ? OFFSET ?""",
                (sweep_id, *_page(limit, offset)))
            return dict(**rows[0], fields=list(SYSID_FIELDS),
                        samples=[[v if v is not None and isfinite(v) else None for v in r] for r in samples])

    def session_info(self, uid):
        with self.connect() as db:
            return dict(db.execute("SELECT * FROM boot_sessions WHERE session_uid=?", (uid,)).fetchone())


def export_csv(reader, path, uid, recording_id, start, end):
    """One row per sample and motor, in wire sequence order."""
    import csv
    from ..core.protocol import (MOTOR_FIELDS, HEALTH_FIELDS, REFEREE_FIELDS, SHOOTER_FIELDS,
                                 SUPCAP_FIELDS)
    fields = dict.fromkeys(("session_uid", "seq", "mcu_ms", "host_ts_ms", "kind", "id", "online",
                            "fault_code", *MOTOR_FIELDS, "angle_source", "feedback_rad", "target_rad",
                            *REFEREE_FIELDS, *SHOOTER_FIELDS, *SUPCAP_FIELDS, *HEALTH_FIELDS))
    if path.resolve() == reader.path:
        raise ValueError("无法覆盖采集数据库")
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(fields))
        writer.writeheader()
        for row in reader._samples(uid, recording_id, None, None, start, end):
            data = row.pop("data")
            for sample in data if isinstance(data, list) else [data]:
                writer.writerow({**row, **sample})
