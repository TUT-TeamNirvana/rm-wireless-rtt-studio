"""From intact 1 kHz torque-mode captures to the upstream SIL tuner."""

import csv
from dataclasses import dataclass
from io import StringIO
from math import isfinite, sin, tau
import os

from rm_rtt_workbench.core.protocol import SYSID_FIELDS, Status, SWEEP_DURATION_MS

SWEEP_STATIC_MS = 6000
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
                                   in ((1, 0.5), (3, 0.25), (7, 0.16), (13, 0.09)))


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


def identify_and_tune(capture: SweepCapture, envelope: dict, *,
                      current_gains: dict | None = None, max_evaluations: int = 32,
                      seed: int = 42, delay_ms: float = 2.0) -> SweepResult:
    prepare_bindings()
    from bindings.benchmarks import benchmark_params
    from sim import PlantParams
    from sysid import estimate_bode, identify_from_logs
    from tuner import tune
    from tuner.exporter import render_header

    raw = capture.csv()
    header, *lines = raw.splitlines()
    static = StringIO("\n".join((header, *lines[:SWEEP_STATIC_MS])))
    dynamic = "\n".join((header, *lines[SWEEP_STATIC_MS:]))
    limit_nm = envelope["torque_limit_nm"]
    identification = identify_from_logs(static, StringIO(dynamic), delay_ms=delay_ms,
                                        tau_limit_nm=limit_nm)
    bode = estimate_bode(StringIO(dynamic), loop="open", delay_ms=delay_ms,
                         tau_limit_nm=limit_nm)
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
