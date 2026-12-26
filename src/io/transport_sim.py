"""Binary RTT loopback with an upstream physical pitch axis and C99 controller."""

from collections import deque
from math import isfinite
from struct import pack, unpack
from time import monotonic, sleep

from ..core.protocol import (Frame, Msg, SAMPLE, Status, Stream, StreamDecoder, encode_frame,
                             encode_manifest, wire_text)
from ..core.sysid_bridge import (GAIN_UNITS, SWEEP_DURATION_MS, gain_settings,
                                prepare_bindings, set_gain, sweep_target)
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
        self.last_heartbeat = None
        self.sweep_at = None
        self.sweep_amplitude = 0.0
        self.excitation_nm = 0.0
        self.chunk = []
        self.count = 0
        self.last_step = None
        self._dirty = False

    def _init_vehicle(self):
        from bindings import GimbalController
        from bindings.benchmarks import benchmark_params
        from sim import PitchPlant, SensorNoiseParams, SimConfig

        prepare_bindings()
        self._normal_params = benchmark_params()
        self._baseline = gain_settings(self._normal_params)
        self._params = self._baseline.copy()
        self.plant = PitchPlant(noise=SensorNoiseParams(delay_ms=self.delay_ms,
                                                       gyro_white_std=self.gyro_std),
                                config=SimConfig(seed=self.seed))
        self._controller = GimbalController(self._normal_params)
        self._controller.reset(0.0)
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
        params = []
        for i, (name, unit) in enumerate(GAIN_UNITS.items()):
            bounds = (-3, 3) if name in ("g_cos", "g_sin") else (0, 500)
            if name.startswith("enable_"):
                bounds = (0, 1)
            elif name == "J":
                bounds = (0.0001, 1)
            elif name == "omega_n":
                bounds = (1, 500)
            params.append(dict(id=i + 1, name=name, unit=unit, min=bounds[0], max=bounds[1],
                               baseline=self._baseline[name]))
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
                             sweep=None if self.pitch_id < 0 else dict(
                                 theta_min_rad=self.plant.params.theta_min,
                                 theta_max_rad=self.plant.params.theta_max,
                                 torque_limit_nm=self.plant.motor.tau_limit))
        self._log(1, "boot", "0 ms · 供电与 RTT 初始化")
        self._log(1, "boot", "0 ms · CAN、IMU 与注册表初始化")
        self._publish()

    def connect(self):
        if self._epoch is None:
            self._init_vehicle()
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

    def _publish(self):
        if self._sub_stream_mask & Stream.MOTORS:
            selected = [m for m in self.manifest["motors"] if self._sub_motor_mask & (1 << m["id"])]
            if selected:
                frame = bytearray([len(selected)])
                for motor in selected:
                    key = motor["id"]
                    pitch = self.last_step if key == self.pitch_id else None
                    values = (pitch.theta_enc, pitch.omega_enc, self._desired_nm, pitch.tau_actual, 35.0
                              ) if pitch else (0., 0., 0., 0., 28.)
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

    def _snapshot(self):
        fields = self.manifest["params"]
        data = bytes([len(fields)]) + b"".join(pack("<Hf", p["id"], self._params[p["name"]])
                                               for p in fields)
        self._emit(Msg.PARAM_SNAPSHOT, data)

    def _flush_chunk(self):
        if self.chunk:
            self._emit(Msg.SYSID_CHUNK, bytes([len(self.chunk)]) + b"".join(self.chunk))
            self.chunk.clear()

    def _end(self, status, reason=None):
        self.sweep_at = None
        self.excitation_nm = 0.0
        self._dirty = True
        self._flush_chunk()
        self._emit(Msg.SYSID_CHUNK, pack("<BBI", 0, status, self.count))
        if reason:
            self._log(2, "watchdog", reason)

    def _reload_controller(self):
        for name, value in self._params.items():
            # Wire settings are floats, including the controller's binary switches.
            set_gain(self._normal_params, name, value)
        from bindings import GimbalParams

        params = GimbalParams.from_buffer_copy(self._normal_params)
        if self.sweep_at is not None:
            params.mit_kp = params.mit_kd = 0
        self._controller.init(params)
        self._controller.reset(self.plant.state.theta_joint)
        self._dirty = False

    def write(self, data):
        if not self._connected:
            raise ConnectionError("Virtual RTT disconnected")
        for frame in self._decoder.feed(data):
            self._command(frame)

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
        if msg == Msg.HEARTBEAT:
            if not data:
                self.last_heartbeat = self.mcu_ms
            return
        status, clamped, key, effective = Status.INVALID, False, 0, 0.
        if msg == Msg.SET_PARAM and len(data) == 6:
            key, value = unpack("<Hf", data)
            param = next((p for p in self.manifest["params"] if p["id"] == key), None)
            if param is None:
                status = Status.NOT_FOUND
            else:
                name = param["name"]
                effective = self._params[name]
                if isfinite(value):
                    if self.sweep_at is not None:
                        status = Status.BUSY
                    else:
                        effective = min(param["max"], max(param["min"], value))
                        if name.startswith("enable_") and effective not in (0., 1.):
                            effective = self._params[name]
                        else:
                            self._params[name] = effective
                            clamped, status, self._dirty = effective != value, Status.OK, True
        elif msg == Msg.RESET_PARAMS and not data:
            status = Status.BUSY if self.sweep_at is not None else Status.OK
            if status == Status.OK:
                self._params = self._baseline.copy()
                self._dirty = True
        elif msg == Msg.SWEEP_START and len(data) == 4:
            amplitude, = unpack("<f", data)
            if self.sweep_at is not None:
                status = Status.BUSY
            elif self.last_heartbeat is None or self.mcu_ms - self.last_heartbeat > 200:
                status = Status.UNAVAILABLE
            elif isfinite(amplitude) and 0 < amplitude <= self.plant.motor.tau_limit and self._safe_angle():
                self.sweep_at, self.sweep_amplitude = self.mcu_ms, amplitude
                self.count, self._dirty, status = 0, True, Status.OK
        elif msg == Msg.SWEEP_STOP and not data:
            if self.sweep_at is not None:
                self._end(Status.ABORTED)
            status = Status.OK
        elif msg == Msg.SET_SUBSCRIPTION and len(data) == 6:
            stream_mask, motor_mask = unpack("<HI", data)
            self._sub_stream_mask = stream_mask & self._cap_stream_mask
            self._sub_motor_mask = motor_mask & self._all_motors_mask
            self.manifest["sub_stream_mask"] = self._sub_stream_mask
            self.manifest["sub_motor_mask"] = self._sub_motor_mask
            status = Status.OK
        elif msg not in (Msg.SET_PARAM, Msg.RESET_PARAMS, Msg.SWEEP_START, Msg.SWEEP_STOP,
                         Msg.SET_SUBSCRIPTION):
            return
        self._emit(Msg.ACK, pack("<BB?IHf", msg, status, clamped, frame.seq, key, effective))
        if msg == Msg.RESET_PARAMS and status == Status.OK:
            self._snapshot()

    def _safe_angle(self):
        angle = self.last_step.theta_enc if self.last_step else self.plant.state.theta_joint
        return isfinite(angle) and self.plant.params.theta_min < angle < self.plant.params.theta_max

    def advance(self, ticks: int):
        from bindings import GimbalInput
        from sim import MITCommand

        for _ in range(ticks):
            self.mcu_ms += 1
            if self.sweep_at is not None:
                if self.mcu_ms - self.last_heartbeat > 200:
                    self._end(Status.ABORTED, "heartbeat timeout > 200 ms")
                elif not self._safe_angle():
                    self._end(Status.ABORTED, "unsafe encoder angle [rad]")
            if self._dirty:
                self._reload_controller()
            active = self.sweep_at is not None
            target = 0.0
            if active:
                target, self.excitation_nm = sweep_target(self.count, self.sweep_amplitude)
            previous = self.last_step
            state = (previous.theta_imu, previous.omega_imu, previous.theta_enc, previous.omega_enc
                     ) if previous else (0., 0., 0., 0.)
            dt_ms = 1
            dt_s = dt_ms / 1000.0
            out = self._controller.step(GimbalInput(target, *state, dt_s))
            self._desired_nm = out.tau_desired_raw + self.excitation_nm
            limit = self.plant.motor.tau_limit
            feedforward = min(limit, max(-limit, out.mit_t_ff + self.excitation_nm))
            cmd = MITCommand(out.mit_p_des, out.mit_v_des, out.mit_kp, out.mit_kd, feedforward)
            sample = self.last_step = self.plant.step(cmd, theta_ref=target)
            if active:
                if not self._safe_angle():
                    self._end(Status.ABORTED, "unsafe encoder angle [rad]")
                else:
                    self.chunk.append(SAMPLE.pack(self.mcu_ms, target, sample.theta_imu,
                                                  sample.omega_imu, sample.theta_enc,
                                                  sample.omega_enc, sample.tau_cmd))
                    self.count += 1
                    if len(self.chunk) == 12:
                        self._flush_chunk()
                    if self.count == SWEEP_DURATION_MS:
                        self._end(Status.OK)
            if self.mcu_ms % 20 == 0:
                self._publish()
