"""Binary RTT loopback with an upstream physical pitch axis and C99 controller."""

from math import isfinite
from struct import pack, unpack
from time import monotonic

from rm_rtt_workbench.core.protocol import Msg, SAMPLE, Status
from rm_rtt_workbench.io.transport_sim import VirtualRobotTransport as MonitorTransport
from .sysid_bridge import (GAIN_UNITS, SWEEP_DURATION_MS, gain_settings,
                           prepare_bindings, set_gain, sweep_target)


class VirtualRobotTransport(MonitorTransport):
    def __init__(self, profile="infantry", *, delay_ms=2.0, gyro_white_std_rad_s=0.003,
                 seed=42, clock=monotonic, boot_id=1):
        super().__init__(profile, delay_ms=delay_ms, gyro_white_std_rad_s=gyro_white_std_rad_s,
                         seed=seed, clock=clock, boot_id=boot_id)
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
        super()._init_vehicle()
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
        self.manifest.update(tuning=True, params=params,
                             sweep=None if self.pitch_id < 0 else dict(
                                 theta_min_rad=self.plant.params.theta_min,
                                 theta_max_rad=self.plant.params.theta_max,
                                 torque_limit_nm=self.plant.motor.tau_limit))

    def _motor_values(self, key):
        pitch = self.last_step if key == self.pitch_id else None
        if pitch:
            return pitch.theta_enc, pitch.omega_enc, self._desired_nm, pitch.tau_actual, 35.0
        return super()._motor_values(key)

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

    def _command(self, frame):
        msg, data = frame.msg_type, frame.payload
        if msg in (Msg.GET_MANIFEST, Msg.SET_SUBSCRIPTION):
            return super()._command(frame)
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
            elif (self.manifest["sweep"] is None or self.last_heartbeat is None
                  or self.mcu_ms - self.last_heartbeat > 200):
                status = Status.UNAVAILABLE
            elif isfinite(amplitude) and 0 < amplitude <= self.plant.motor.tau_limit and self._safe_angle():
                self.sweep_at, self.sweep_amplitude = self.mcu_ms, amplitude
                self.count, self._dirty, status = 0, True, Status.OK
        elif msg == Msg.SWEEP_STOP and not data:
            if self.sweep_at is not None:
                self._end(Status.ABORTED)
            status = Status.OK
        elif msg not in (Msg.SET_PARAM, Msg.RESET_PARAMS, Msg.SWEEP_START, Msg.SWEEP_STOP):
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
