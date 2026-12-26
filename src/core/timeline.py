"""Split the MCU clock into unique boot sessions and detect sequence gaps."""

from dataclasses import dataclass
from uuid import uuid4

from .protocol import Frame


@dataclass(frozen=True)
class TimelinePoint:
    session_uid: str
    boot_id: int
    seq: int
    mcu_ms: int
    host_ts_ms: int
    new_boot: bool
    gap: dict | None
    dropped_frames: int


class TimelineTracker:
    def __init__(self):
        self.current: TimelinePoint | None = None

    def observe(self, frame: Frame, host_ts_ms: int) -> TimelinePoint | None:
        previous = self.current
        if previous is None or frame.boot_id != previous.boot_id or (
                frame.mcu_ms < previous.mcu_ms and frame.seq < previous.seq):
            point = TimelinePoint(uuid4().hex, frame.boot_id, frame.seq, frame.mcu_ms,
                                  host_ts_ms, True, None, 0)
        elif frame.seq <= previous.seq:
            return None
        else:
            missed = frame.seq - previous.seq - 1
            gap = None
            if missed:
                gap = dict(first_seq=previous.seq + 1, last_seq=frame.seq - 1,
                           start_mcu_ms=previous.mcu_ms, end_mcu_ms=frame.mcu_ms,
                           missed=missed)
            point = TimelinePoint(previous.session_uid, frame.boot_id, frame.seq,
                                  frame.mcu_ms, host_ts_ms, False, gap,
                                  previous.dropped_frames + missed)
        self.current = point
        return point
