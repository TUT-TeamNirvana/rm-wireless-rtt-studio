"""Read-only demonstration telemetry for the monitor."""

from collections import deque
from math import isfinite
from struct import pack, unpack
from time import monotonic, sleep

from ..core.protocol import (Frame, Msg, Status, Stream, StreamDecoder, encode_frame,
                             encode_manifest, wire_text)
from .transport_base import RttTransport


class VirtualRobotTransport(RttTransport):
    def __init__(self, profile="infantry", *, delay_ms=2.0, gyro_white_std_rad_s=0.003,
                 seed=42, clock=monotonic, boot_id=1):
        if profile not in ("infantry", "gimbal", "chassis", "joint") or delay_ms != 2.0 or not (
                isfinite(gyro_white_std_rad_s) and gyro_white_std_rad_s > 0):
            raise ValueError("Simulation requires a known profile, 2 ms CAN delay and gyro noise")
        self.profile, self.boot_id = profile, boot_id
        self.delay_ms, self.gyro_std, self.seed = delay_ms, gyro_white_std_rad_s, seed
        self.clock = clock
        self._epoch = None
        self._connected = False
        self._decoder = StreamDecoder()
        self._tx = bytearray()
        self._early = deque()
        self._early_bytes = 0
        self.seq = self.mcu_ms = self.boot_dropped = 0
        self.announced = False

    def _parameter_descriptors(self):
        self._params = {"Demo_Kp": 25., "Demo_Ki": 0.5, "Demo_Kd": 0.125}
        return [dict(id=i, name=name, unit="", min=0., max=100., baseline=value)
                for i, (name, value) in enumerate(self._params.items(), 1)]

    def _init_vehicle(self):
        if self.profile == "infantry":
            definitions = [(f"底盘 {i}", "底盘", "M3508", i) for i in range(1, 5)]
            definitions += [("Yaw", "云台", "GM6020", 5), ("Pitch", "云台", "DM4310", 1),
                            ("摩擦轮 L", "发射机构", "M3508", 6),
                            ("摩擦轮 R", "发射机构", "M3508", 7)]
            self.pitch_id = 5
            board_role, vehicle_name = "FULL", "全车步兵"
            has_referee, has_shooter, has_supcap = True, True, True
        elif self.profile == "gimbal":
            definitions = [("SmallYaw", "云台", "GM6020", 1), ("BigYaw", "云台", "DM4310", 5),
                           ("Pitch", "云台", "CUSTOM", 4),
                           ("FricLeft", "发射机构", "M3508", 1),
                           ("FricRight", "发射机构", "M3508", 2),
                           ("Trigger", "发射机构", "M2006", 3)]
            self.pitch_id = 2
            board_role, vehicle_name = "GIMBAL", "哨兵云台板"
            has_referee, has_shooter, has_supcap = False, True, False
        elif self.profile == "chassis":
            definitions = [("FL", "底盘", "M3508", 1), ("FR", "底盘", "M3508", 2),
                           ("RR", "底盘", "M3508", 3), ("RL", "底盘", "M3508", 4)]
            self.pitch_id = -1
            board_role, vehicle_name = "CHASSIS", "哨兵底盘板"
            has_referee, has_shooter, has_supcap = True, False, True
        else:
            definitions = [("Joint 1", "关节", "DM4310", 1), ("Joint 2", "关节", "CUSTOM", 2)]
            self.pitch_id = 0
            board_role, vehicle_name = "GIMBAL", "关节测试台"
            has_referee, has_shooter, has_supcap = False, False, False
        motors = [dict(id=i, name=n, group=g, model=m, bus_id=b)
                  for i, (n, g, m, b) in enumerate(definitions)]
        params = self._parameter_descriptors()
        cap_mask = int(Stream.MOTORS | Stream.HEALTH | Stream.LOGS |
                       (Stream.REFEREE if has_referee else 0) |
                       (Stream.SHOOTER if has_shooter else 0) |
                       (Stream.SUPCAP if has_supcap else 0))
        all_motors = (1 << len(motors)) - 1
        self._cap_stream_mask = cap_mask
        self._sub_stream_mask = cap_mask
        self._sub_motor_mask = all_motors
        self._all_motors_mask = all_motors
        self.manifest = dict(vehicle=vehicle_name, board_role=board_role,
                             cap_stream_mask=cap_mask,
                             sub_stream_mask=cap_mask,
                             sub_motor_mask=all_motors,
                             motors=motors, params=params, has_referee=has_referee,
                             boot_dropped_frames=0,
                             sweep=None)

    def _announce_boot(self):
        self._log(1, "boot", "0 ms · 供电与 RTT 初始化")
        self._log(1, "boot", "0 ms · CAN、IMU 与注册表初始化")
        self._publish()

    def connect(self):
        if self._epoch is None:
            self._init_vehicle()
            self._announce_boot()
            self._epoch = self.clock()
        self._connected = True
        self.announced = False
        self._decoder = StreamDecoder()

    def close(self):
        self._connected = False
        self.announced = False
        self._tx.clear()

    def read(self, max_bytes, timeout_ms):
        if not self._connected:
            raise ConnectionError("Virtual RTT disconnected")
        target = int((self.clock() - self._epoch) * 1000.0)
        if target <= self.mcu_ms and not self._tx:
            sleep(timeout_ms / 1000.0)
            target = int((self.clock() - self._epoch) * 1000.0)
        # Catch up without skipping ticks or starving downlink commands.
        target = min(target, self.mcu_ms + 20)
        while self.mcu_ms < target and len(self._tx) < max_bytes:
            self.advance(1)
        data = bytes(self._tx[:max_bytes])
        del self._tx[:max_bytes]
        return data

    def _emit(self, msg, data):
        self.seq = (self.seq + 1) & 0xffffffff
        wire = encode_frame(Frame(msg, self.boot_id, self.seq, self.mcu_ms, data))
        if self.announced:
            self._tx.extend(wire)
        elif self._early_bytes + len(wire) + 2 <= 16384:
            self._early.append(wire)
            self._early_bytes += len(wire) + 2
        else:
            self.boot_dropped += 1

    def _log(self, level, tag, message):
        if self.announced and not (self._sub_stream_mask & Stream.LOGS):
            return
        self._emit(Msg.LOG, bytes([level]) + wire_text(tag) + wire_text(message, 255))

    def _motor_values(self, key):
        return 0., 0., 0., 0., 28.

    def _publish(self):
        if self._sub_stream_mask & Stream.MOTORS:
            selected = [m for m in self.manifest["motors"] if self._sub_motor_mask & (1 << m["id"])]
            if selected:
                frame = bytearray([len(selected)])
                for motor in selected:
                    key = motor["id"]
                    values = self._motor_values(key)
                    frame += pack("<BBI5f", key, True, 0, *values)
                self._emit(Msg.MOTOR_BATCH, frame)
        if self.manifest["has_referee"] and (self._sub_stream_mask & Stream.REFEREE):
            self._emit(Msg.REFEREE, pack("<?HH4f", True, 200, 200, 40., 80., 55., 0.))
        if self._sub_stream_mask & Stream.SHOOTER:
            jam_phase = (self.mcu_ms // 4000) % 6 == 5
            jam_state = 1 if jam_phase else 0
            jam_count = self.mcu_ms // 24000
            self._emit(Msg.SHOOTER, pack(
                "<????BBBBHHI6f",
                True, True, True, True, 2, jam_state, 0, 0,
                48, 240, jam_count,
                6200.0, 6185.0, -6200.0, -6190.0,
                -1.8 if jam_phase else 6.5, 4200.0 if jam_phase else 1350.0,
            ))
        if self._sub_stream_mask & Stream.SUPCAP:
            energy = 60.0 + 25.0 * (((self.mcu_ms % 10000) / 10000.0) * 2.0 - 1.0)
            self._emit(Msg.SUPCAP, pack(
                "<????BB6f",
                True, False, True, True, 5, 0,
                max(10.0, min(100.0, energy)), 52.0, 100.0, 80.0, 110.0, 56.0,
            ))
        if self._sub_stream_mask & Stream.HEALTH:
            self._emit(Msg.HEALTH, pack("<fI", 22., 0))

    def write(self, data):
        if not self._connected:
            raise ConnectionError("Virtual RTT disconnected")
        for frame in self._decoder.feed(data):
            self._command(frame)

    def _snapshot(self, recording_id=b""):
        fields = self.manifest["params"]
        data = bytes([len(fields)]) + b"".join(pack("<Hf", p["id"], self._params[p["name"]])
                                               for p in fields)
        kind = Msg.RECORDING_SNAPSHOT if recording_id else Msg.PARAM_SNAPSHOT
        self._emit(kind, recording_id + data)

    def _command(self, frame):
        msg, data = frame.msg_type, frame.payload
        if msg == Msg.GET_MANIFEST and not data:
            self.announced = True
            self._tx.extend(b"".join(self._early))
            self._early.clear()
            self._early_bytes = 0
            self.manifest["boot_dropped_frames"] = self.boot_dropped
            self._emit(Msg.MANIFEST, encode_manifest(self.manifest))
            self._snapshot()
            return
        if frame.boot_id != self.boot_id or not self.announced:
            return
        if msg == Msg.GET_PARAMS and len(data) == 8:
            self._snapshot(data)
            return
        if msg != Msg.SET_SUBSCRIPTION:
            return
        status, clamped, key, effective = Status.INVALID, False, 0, 0.
        if len(data) == 6:
            stream_mask, motor_mask = unpack("<HI", data)
            self._sub_stream_mask = stream_mask & self._cap_stream_mask
            self._sub_motor_mask = motor_mask & self._all_motors_mask
            self.manifest["sub_stream_mask"] = self._sub_stream_mask
            self.manifest["sub_motor_mask"] = self._sub_motor_mask
            status = Status.OK
        self._emit(Msg.ACK, pack("<BB?IHf", msg, status, clamped, frame.seq, key, effective))

    def advance(self, ticks):
        for _ in range(ticks):
            self.mcu_ms += 1
            if self.mcu_ms % 20 == 0:
                self._publish()
