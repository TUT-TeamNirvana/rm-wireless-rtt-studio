"""From intact 1 kHz torque-mode captures to the upstream SIL tuner."""

import csv
from dataclasses import dataclass
from io import StringIO
from math import isfinite, sin, tau
import os

from rm_rtt_workbench.core.protocol import SYSID_FIELDS, Status, SWEEP_DURATION_MS

SWEEP_STATIC_MS = 6000
_TONES = ((1, 0.5), (3, 0.25), (7, 0.16), (13, 0.09))
GAIN_UNITS = {
    "kp_pos": "1/s", "ki_pos": "1/s^2", "kd_pos": "1",
    "kp_vel": "N*m*s/rad", "ki_vel": "N*m/rad",
    "mit_kp": "N*m/rad", "mit_kd": "N*m*s/rad",
    "omega_n": "rad/s", "J": "kg*m^2", "b": "N*m*s/rad",
    "tau_c": "N*m", "g_cos": "N*m", "g_sin": "N*m",
}
GAIN_UNITS.update({field: "1" for field in (
    "enable_td", "enable_gravity_ff", "enable_inertial_ff", "enable_damping_ff",
    "enable_friction_ff")})


def sweep_target(elapsed_ms: int, amplitude_nm: float) -> tuple[float, float]:
    if elapsed_ms < SWEEP_STATIC_MS:
        return (elapsed_ms // 2000 - 1) * 0.4, 0.0
    phase = tau * ((elapsed_ms - SWEEP_STATIC_MS) / 1000.0)
    return 0.0, amplitude_nm * sum(weight * sin(frequency * phase) for frequency, weight
                                   in _TONES)


def prepare_bindings():
    if os.name == "nt":
        os.environ.setdefault("CMAKE_GENERATOR", "MinGW Makefiles")
    from bindings import verify_abi

    verify_abi()


def _restore_params(raw):
    from bindings import GimbalParams

    return GimbalParams.from_buffer_copy(raw)


def init_tuner_worker():
    """The SIL ctypes record has slots and no pointers. Send its checked ABI bytes."""
    import copyreg
    from bindings import GimbalParams

    copyreg.pickle(GimbalParams, lambda params: (_restore_params, (bytes(params),)))


def _gain_value(params, name):
    return getattr(params.td if name == "omega_n" else params, name)


def gain_settings(params):
    return {name: _gain_value(params, name) for name in GAIN_UNITS}


def set_gain(params, name, value):
    field = params.td if name == "omega_n" else params
    setattr(field, name, int(value) if name.startswith("enable_") else value)


class SweepCapture:
    def __init__(self):
        self.samples = []
        self.complete = False

    def ingest(self, chunk):
        if self.complete:
            raise ValueError("Capture is already complete")
        if "samples" not in chunk:
            if (chunk["status"] != Status.OK or
                    chunk["total"] != len(self.samples) or len(self.samples) != SWEEP_DURATION_MS):
                raise ValueError(f"扫频中断或缺帧，收到 {len(self.samples)} 个原始采样")
            self.complete = True
            return True
        rows = chunk["samples"]
        previous = self.samples[-1][0] if self.samples else None
        if not rows or len(self.samples) + len(rows) > SWEEP_DURATION_MS:
            raise ValueError("扫频采样数量无效，需重新采集")
        for row in rows:
            if (len(row) != len(SYSID_FIELDS) or not all(map(isfinite, row)) or
                    (previous is not None and ((row[0] - previous) & 0xffffffff) != 1)):
                raise ValueError("扫频采样无效或存在缺口，需重新采集")
            previous = row[0]
        self.samples.extend(rows)
        return False

    def csv(self):
        if not self.complete:
            raise ValueError("完整采样结束后方可辨识")
        output = StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(SYSID_FIELDS)
        # The origin can change. Every measured channel is preserved bit for bit.
        first = self.samples[0][0]
        writer.writerows((((row[0] - first) & 0xffffffff), *row[1:]) for row in self.samples)
        return output.getvalue()


@dataclass(frozen=True)
class SweepResult:
    identification: dict
    bode: dict
    tuning: object
    header: str
    settings: dict


def _identify_capture(capture, limit_nm, delay_ms):
    """只接收完整的 1 kHz 纯力矩扫频。末 3 秒保留给独立时间段验证。"""
    import numpy as np
    from sysid import LogData, LogDiagnostics, estimate_bode, identify_from_logs

    if not capture.complete or len(capture.samples) != SWEEP_DURATION_MS:
        raise ValueError("完整采样结束后方可辨识")
    data = np.array(capture.samples, dtype=np.float64, copy=True)
    if (data.shape != (SWEEP_DURATION_MS, len(SYSID_FIELDS)) or
            not np.isfinite(data).all() or not np.all(np.diff(data[:, 0]) % 2**32 == 1)):
        raise ValueError("扫频采样无效或存在缺口，需重新采集")
    data[:, 0] = (data[:, 0] - data[0, 0]) % 2**32

    def log(rows):
        n = len(rows)
        return LogData(*rows.T, 1.0, LogDiagnostics(n, n, 0, 0, 0, 1.0, 0))

    static = log(data[:SWEEP_STATIC_MS])
    dynamic = log(data[SWEEP_STATIC_MS:])
    training = log(data[SWEEP_STATIC_MS:-3000])
    fit = identify_from_logs(static, training, delay_ms=delay_ms, tau_limit_nm=limit_nm)
    delay = fit["delay_ms"]
    # 整段对齐后再切分，保留验证段起点前的命令历史。
    command = dynamic.applied_torque(delay_ms=delay, tau_limit_nm=limit_nm)[-3000:]
    measured = command.reshape(-1, 40).mean(axis=1)
    spread = float(measured.std())
    if spread <= 1e-9:
        raise ValueError("验证段缺少力矩变化，无法验证模型")
    # 2 s 窗口使所有整数 Hz 激励落在谱线上。只检查已知激励频点。
    bode = estimate_bode(dynamic, loop="open", delay_ms=delay,
                         tau_limit_nm=limit_nm, nperseg=2000)
    spectrum = dict(zip(bode["freq_hz"], bode["coherence"]))
    coherence = {str(hz): spectrum.get(hz, 0.0) for hz, _ in _TONES}
    weak = [hz for hz, value in coherence.items() if not isfinite(value) or value < 0.8]
    if len(weak) > 1:
        raise ValueError(f"扫频响应不可靠，{', '.join(weak)} Hz 相干度不足 0.8 或无有效响应")

    # 比较每 40 ms 的角动量变化与力矩积分，避免对带噪角速度逐点求导。
    p = fit["params"]
    w = dynamic.omega_imu[-3001:] - np.mean(training.omega_imu - training.omega_enc)
    theta = dynamic.theta_imu[-3001:]
    v = (w[1:] + w[:-1]) * 0.5
    angle = (theta[1:] + theta[:-1]) * 0.5
    load = (p["b"] * v + p["tau_c"] * np.tanh(v / 0.01) +
            p["g_cos"] * np.cos(angle) + p["g_sin"] * np.sin(angle))
    predicted = p["J"] * np.diff(w[::40]) / 0.040 + load.reshape(-1, 40).mean(axis=1)
    error = float(np.sqrt(np.mean((predicted - measured) ** 2)) / spread)
    if not isfinite(error) or error > 0.2:
        raise ValueError(f"末 3 秒力矩验证误差 {error:.1%}，超过 20%，停止整定")
    # 验证合格后才使用全量样本，避免减少数据量导致摩擦项估计方差增大。
    final = identify_from_logs(static, dynamic, delay_ms=delay, tau_limit_nm=limit_nm)
    final["quality"] = dict(coherence=coherence, validation_nrmse=error,
                            torque_source="delayed_clipped_tau_cmd", validation_ms=3000,
                            validated_params=fit["params"])
    return final, bode


def identify_and_tune(capture: SweepCapture, envelope: dict, *,
                      current_gains: dict | None = None, max_evaluations: int = 32,
                      seed: int = 42, delay_ms: float = 2.0) -> SweepResult:
    limit_nm = envelope["torque_limit_nm"]
    identification, bode = _identify_capture(capture, limit_nm, delay_ms)
    prepare_bindings()
    from bindings.benchmarks import benchmark_params
    from sim import PlantParams
    from tuner import tune
    from tuner.exporter import render_header

    plant = PlantParams(**identification["params"], theta_min=envelope["theta_min_rad"],
                        theta_max=envelope["theta_max_rad"])
    initial = benchmark_params()
    initial.theta_min, initial.theta_max = plant.theta_min, plant.theta_max
    initial.tau_limit = limit_nm
    for name, value in identification["params"].items():
        set_gain(initial, name, value)
    for name, value in (current_gains or {}).items():
        if name in GAIN_UNITS:
            set_gain(initial, name, value)
    result = tune(initial, plant=plant, seed=seed, max_evaluations=max_evaluations)
    return SweepResult(identification, bode, result, render_header(result.best_params, plant),
                       gain_settings(result.best_params))


def ram_updates(result: SweepResult, manifest: dict) -> list[tuple[int, float]]:
    descriptors = {item["name"]: item for item in manifest["params"]}
    updates = []
    for name, value in result.settings.items():
        item = descriptors.get(name)
        if item is None:
            raise ValueError(f"车端缺少整定参数 {name}")
        if item["unit"] != GAIN_UNITS[name] or not item["min"] <= value <= item["max"]:
            raise ValueError(f"车端参数 {name} 的单位或边界与整定结果不兼容")
        updates.append((item["id"], value))
    return updates
