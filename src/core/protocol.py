"""Version 1 RTT wire format. All numbers use little-endian byte order."""

from binascii import crc_hqx
from dataclasses import dataclass
from enum import IntEnum
from math import isfinite
from struct import Struct, error as StructError, pack

HEADER = Struct("<BBHIIH")
MAX_PAYLOAD = 2048
MAX_RAW = HEADER.size + MAX_PAYLOAD + 2
MAX_ENCODED = MAX_RAW + MAX_RAW // 254 + 1
SAMPLE = Struct("<I6f")
LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
MODELS = ("CUSTOM", "M3508", "GM6020", "M2006", "DM4310")
MOTOR_FIELDS = ("theta_rad", "omega_rad_s", "tau_desired_nm", "tau_actual_nm", "temp_c")
REFEREE_FIELDS = ("online", "hp", "max_hp", "power_w", "power_limit_w", "buffer_j", "heat")
ACK_FIELDS = ("command", "status", "clamped", "request_seq", "id", "effective")
HEALTH_FIELDS = ("cpu_pct", "can_error_count")
SYSID_FIELDS = ("t_ms", "theta_ref", "theta_imu", "omega_imu", "theta_enc", "omega_enc", "tau_cmd")


class ProtocolError(ValueError):
    pass


class Msg(IntEnum):
    MANIFEST = 1
    LOG = 2
    MOTOR_BATCH = 3
    REFEREE = 4
    HEALTH = 5
    PARAM_SNAPSHOT = 6
    SYSID_CHUNK = 7
    ACK = 8
    GET_MANIFEST = 0x81
    SET_PARAM = 0x82
    RESET_PARAMS = 0x83
    SWEEP_START = 0x84
    SWEEP_STOP = 0x85
    HEARTBEAT = 0x86


class Status(IntEnum):
    OK = 0
    INVALID = 1
    NOT_FOUND = 2
    BUSY = 3
    UNAVAILABLE = 4
    ABORTED = 5


@dataclass(frozen=True)
class Frame:
    msg_type: Msg
    boot_id: int
    seq: int
    mcu_ms: int
    payload: bytes = b""


def cobs_encode(raw: bytes) -> bytes:
    out = bytearray([0])
    code_at = 0
    code = 1
    for value in raw:
        if value:
            out.append(value)
            code += 1
        if not value or code == 255:
            out[code_at] = code
            code_at = len(out)
            out.append(0)
            code = 1
    out[code_at] = code
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out = bytearray()
    start = 0
    while start < len(data):
        code = data[start]
        end = start + code
        if not code or end > len(data):
            raise ProtocolError("Invalid COBS block")
        out += data[start + 1:end]
        if end < len(data) and code != 255:
            out.append(0)
        start = end
    return bytes(out)


def crc16_ccitt(data: bytes) -> int:
    return crc_hqx(data, 0xFFFF)


def encode_frame(frame: Frame) -> bytes:
    if len(frame.payload) > MAX_PAYLOAD:
        raise ProtocolError("Payload exceeds the RTT limit")
    raw = HEADER.pack(1, frame.msg_type, frame.boot_id, frame.seq, frame.mcu_ms,
                      len(frame.payload)) + frame.payload
    return cobs_encode(raw + pack("<H", crc16_ccitt(raw))) + b"\x00"


def decode_frame(encoded: bytes) -> Frame:
    raw = cobs_decode(encoded)
    if len(raw) < HEADER.size + 2:
        raise ProtocolError("Truncated frame")
    version, msg, boot, seq, ms, size = HEADER.unpack_from(raw)
    if version != 1 or size > MAX_PAYLOAD or len(raw) != HEADER.size + size + 2:
        raise ProtocolError("Invalid version or payload length")
    if crc16_ccitt(raw[:-2]) != int.from_bytes(raw[-2:], "little"):
        raise ProtocolError("CRC mismatch")
    try:
        return Frame(Msg(msg), boot, seq, ms, raw[HEADER.size:-2])
    except ValueError as exc:
        raise ProtocolError(f"Unknown message {msg:#x}") from exc


class StreamDecoder:
    def __init__(self):
        self.pending = bytearray()
        self.discarding = False
        self.rejected = 0

    def feed(self, data: bytes) -> list[Frame]:
        frames = []
        for part_id, part in enumerate(data.split(b"\x00")):
            if part_id:
                if self.pending and not self.discarding:
                    try:
                        frames.append(decode_frame(self.pending))
                    except ProtocolError:
                        self.rejected += 1
                self.pending.clear()
                self.discarding = False
            if not self.discarding:
                if len(self.pending) + len(part) <= MAX_ENCODED:
                    self.pending.extend(part)
                else:
                    self.rejected += 1
                    self.pending.clear()
                    self.discarding = True
        return frames


def wire_text(value: str, max_bytes: int = 31) -> bytes:
    raw = value.encode("utf-8")
    if len(raw) > max_bytes:
        raise ProtocolError("Text exceeds its wire limit")
    return bytes([len(raw)]) + raw


class _Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def get(self, fmt):
        codec = Struct("<" + fmt)
        values = codec.unpack_from(self.data, self.pos)
        self.pos += codec.size
        return values

    def text(self, max_bytes=31):
        length, = self.get("B")
        end = self.pos + length
        if length > max_bytes or end > len(self.data):
            raise ProtocolError("Invalid payload text length")
        value = self.data[self.pos:end].decode("utf-8", errors="replace")
        self.pos = end
        return value


def encode_manifest(manifest: dict) -> bytes:
    motors, params = manifest["motors"], manifest["params"]
    sweep = manifest["sweep"]
    flags = int(manifest["has_referee"]) | (2 if sweep else 0)
    data = [wire_text(manifest["vehicle"]), pack("<BBBI", flags, len(motors), len(params),
                                                manifest["boot_dropped_frames"])]
    if sweep:
        data.append(pack("<3f", sweep["theta_min_rad"], sweep["theta_max_rad"],
                         sweep["torque_limit_nm"]))
    for motor in motors:
        data.extend((pack("<HB", motor["bus_id"], MODELS.index(motor["model"])),
                     wire_text(motor["name"]), wire_text(motor["group"])))
    for param in params:
        data.extend((pack("<H3f", param["id"], param["min"], param["max"], param["baseline"]),
                     wire_text(param["name"]), wire_text(param["unit"])))
    return b"".join(data)


def _manifest(reader):
    vehicle = reader.text()
    flags, motors, params, dropped = reader.get("BBBI")
    if flags & ~3 or motors > 24 or params > 24 or not vehicle:
        raise ProtocolError("Invalid manifest descriptor counts or flags")
    sweep = None
    if flags & 2:
        lo, hi, limit = reader.get("3f")
        if not all(map(isfinite, (lo, hi, limit))) or not lo < -0.4 < 0.4 < hi or limit <= 0:
            raise ProtocolError("Invalid sweep envelope")
        sweep = dict(theta_min_rad=lo, theta_max_rad=hi, torque_limit_nm=limit)
    motor_list, param_list = [], []
    for index in range(motors):
        bus, model = reader.get("HB")
        motor_list.append(dict(id=index, bus_id=bus, model=MODELS[model],
                               name=reader.text(), group=reader.text()))
    for _ in range(params):
        key, lo, hi, baseline = reader.get("H3f")
        if not all(map(isfinite, (lo, hi, baseline))) or not lo <= baseline <= hi:
            raise ProtocolError("Invalid parameter bounds")
        param_list.append(dict(id=key, min=lo, max=hi, baseline=baseline,
                               name=reader.text(), unit=reader.text()))
    for items in (motor_list, param_list):
        if (len({item["id"] for item in items}) != len(items) or
                len({item["name"] for item in items if item["name"]}) != len(items)):
            raise ProtocolError("Duplicate or empty descriptor")
    if any(not motor["group"] for motor in motor_list):
        raise ProtocolError("Empty motor group")
    return dict(vehicle=vehicle, has_referee=bool(flags & 1), sweep=sweep,
                boot_dropped_frames=dropped, motors=motor_list, params=param_list)


def decode_payload(frame: Frame):
    reader = _Reader(frame.payload)
    msg = frame.msg_type
    try:
        if msg == Msg.MANIFEST:
            result = _manifest(reader)
        elif msg == Msg.LOG:
            level, = reader.get("B")
            result = dict(level=LEVELS[level], tag=reader.text(), message=reader.text(255))
        elif msg == Msg.MOTOR_BATCH:
            count, = reader.get("B")
            if count > 24:
                raise ProtocolError("Too many motors")
            result = []
            for _ in range(count):
                key, online, fault, *values = reader.get("BBI5f")
                if key >= 24 or online > 1 or any(m["id"] == key for m in result):
                    raise ProtocolError("Invalid motor id or online state")
                result.append(dict(zip(MOTOR_FIELDS, values, strict=True),
                                   id=key, online=bool(online), fault_code=fault))
        elif msg == Msg.REFEREE:
            result = dict(zip(REFEREE_FIELDS, reader.get("?HH4f"), strict=True))
        elif msg == Msg.HEALTH:
            result = dict(zip(HEALTH_FIELDS, reader.get("fI"), strict=True))
        elif msg == Msg.PARAM_SNAPSHOT:
            count, = reader.get("B")
            result = dict(reader.get("Hf") for _ in range(count))
            if count > 24 or count != len(result) or not all(map(isfinite, result.values())):
                raise ProtocolError("Invalid parameter snapshot")
        elif msg == Msg.SYSID_CHUNK:
            count, = reader.get("B")
            if count > 12:
                raise ProtocolError("Oversized sample batch")
            if count:
                result = {"samples": [reader.get("I6f") for _ in range(count)]}
            else:
                status, total = reader.get("BI")
                result = dict(status=Status(status), total=total)
        elif msg == Msg.ACK:
            result = dict(zip(ACK_FIELDS, reader.get("BB?IHf"), strict=True))
            Status(result["status"])
            if not isfinite(result["effective"]):
                raise ProtocolError("Nonfinite ACK")
        else:
            raise ProtocolError(f"Unexpected upstream message {msg.name}")
    except (StructError, IndexError, ValueError) as exc:
        raise ProtocolError(f"Invalid {msg.name} payload: {exc}") from exc
    if reader.pos != len(frame.payload):
        raise ProtocolError(f"Trailing bytes in {msg.name}")
    return result
