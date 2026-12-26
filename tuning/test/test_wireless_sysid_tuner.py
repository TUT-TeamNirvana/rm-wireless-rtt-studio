from io import StringIO
import json
from pathlib import Path
from statistics import stdev
from struct import pack
import subprocess

import numpy as np
import pytest

from rm_rtt_workbench.core.protocol import Frame, Msg, SAMPLE, Status, StreamDecoder, decode_payload, encode_frame
from rm_tuning.sysid_bridge import SweepCapture, identify_and_tune, ram_updates
from rm_tuning.transport_sim import VirtualRobotTransport

ROOT = Path(__file__).resolve().parents[2]


class Loopback:
    def __init__(self, profile="infantry"):
        self.robot = VirtualRobotTransport(profile=profile, clock=lambda: 0)
        self.robot.connect()
        self.decoder = StreamDecoder()
        self.seq = 0

    def command(self, msg, payload=b""):
        self.seq += 1
        wire = encode_frame(Frame(msg, self.robot.boot_id, self.seq, 0, payload))
        for index in range(0, len(wire), 3):
            self.robot.write(wire[index:index + 3])

    def drain(self):
        result = []
        while chunk := self.robot.read(997, 0):
            result.extend((f, decode_payload(f)) for f in self.decoder.feed(chunk))
        assert not self.decoder.rejected
        return result


def test_wireless_raw_capture_identification_tuning_ram_and_c99_export(tmp_path):
    link = Loopback()
    link.command(Msg.GET_MANIFEST)
    frames = link.drain()
    manifest = next(body for frame, body in frames if frame.msg_type == Msg.MANIFEST)
    assert manifest["has_referee"] and len(manifest["motors"]) == 8
    assert frames[0][0].mcu_ms == 0
    link.command(Msg.HEARTBEAT)
    link.command(Msg.SWEEP_START, pack("<f", 0.65))
    assert link.drain()[-1][1]["status"] == Status.OK
    raw_wire, physical_trace = [], []
    capture = SweepCapture()
    for i in range(15000):
        if i % 50 == 0:
            link.command(Msg.HEARTBEAT)
        link.robot.advance(1)
        row = link.robot.last_step
        raw_wire.append(SAMPLE.unpack(SAMPLE.pack(
            i + 1, row.theta_ref, row.theta_imu, row.omega_imu, row.theta_enc, row.omega_enc,
            row.tau_cmd)))
        physical_trace.append((row.tau_cmd, row.tau_actual))
        if i % 50 == 49:
            for frame, body in link.drain():
                if frame.msg_type == Msg.SYSID_CHUNK:
                    capture.ingest(body)
    assert capture.complete and capture.samples == raw_wire
    from sysid import load_log

    csv_data = load_log(StringIO(capture.csv()))
    np.testing.assert_array_equal(csv_data.omega_imu, np.array(raw_wire)[:, 3])
    assert not csv_data.diagnostics.dropped_frames and not csv_data.diagnostics.jitter_count
    errors = [row[3] - row[5] for row in capture.samples]
    gyro_std = stdev(errors)
    assert gyro_std == pytest.approx(0.003, rel=0.12)
    commands, applied = np.asarray(physical_trace).T
    observed_delay = np.flatnonzero(applied)[0] - np.flatnonzero(commands)[0]
    assert observed_delay == 2
    np.testing.assert_array_equal(applied[2:], commands[:-2])
    result = identify_and_tune(capture, manifest["sweep"], max_evaluations=12)
    truth = link.robot.plant.params
    for key in ("J", "b", "tau_c", "g_cos", "g_sin"):
        assert result.identification["params"][key] == pytest.approx(getattr(truth, key), rel=0.08, abs=0.003)
    assert result.identification["residual_rms_nm"] > 0.02
    assert max(result.bode["coherence"]) > 0.95
    tuned = result.tuning
    assert tuned.evaluations == 12 and tuned.best.passed
    assert tuned.best.cost <= tuned.history[0].cost
    for metrics, delay, inertia in zip((tuned.tuned_metrics, *tuned.robustness),
                                       (2, 2, 2, 3), (1, 0.8, 1.2, 1), strict=True):
        assert metrics.observed_delay_ms == delay
        assert metrics.measured_gyro_std_rad_s == pytest.approx(0.003, rel=0.12)
        assert metrics.inertia_kg_m2 == pytest.approx(inertia * tuned.plant_params.J)
    for key, value in ram_updates(result, manifest):
        link.command(Msg.SET_PARAM, pack("<Hf", key, value))
        frame, ack = link.drain()[-1]
        assert frame.msg_type == Msg.ACK and ack["id"] == key and ack["status"] == Status.OK
        assert not ack["clamped"] and ack["effective"] == pytest.approx(value)
    link.robot.advance(2)
    assert link.robot.last_step is not None
    header = tmp_path / "gimbal_params_generated.h"
    header.write_text(result.header, encoding="ascii")
    core = ROOT / "submodules/rm-gimbal-sil/firmware_core"
    source = tmp_path / "validate.c"
    source.write_text("""#include "gimbal_params_generated.h"
#include "gimbal_ctrl.h"
#include <assert.h>

int main(void) {
    gimbal_params_t p = gimbal_params_generated_default();
    gimbal_ctrl_ctx_t controller;
    gimbal_ctrl_input_t sample = {.theta_ref = 0.1, .dt_s = 0.001};
    gimbal_ctrl_output_t out;
    assert(gimbal_ctrl_init(&controller, &p) == 0);
    assert(gimbal_ctrl_step(&controller, &sample, &out) == 0);
    assert(p.J > 0 && fabs(out.tau_cmd) <= GIMBAL_PARAM_TAU_LIMIT);
    return 0;
}
""", encoding="ascii")
    exe = tmp_path / "validate.exe"
    subprocess.run(["gcc", "-std=c99", "-pedantic-errors", "-Wall", "-Wextra",
                    "-I", str(core / "include"), str(source), str(core / "src/gimbal_ctrl.c"),
                    str(core / "src/td_filter.c"), "-lm", "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
    (tmp_path / "metrics.json").write_text(json.dumps(dict(
        samples=len(raw_wire), delay_ms=int(observed_delay), gyro_std_rad_s=gyro_std,
        identified=result.identification["params"], residual_nm=result.identification["residual_rms_nm"],
        nominal_cost_before=tuned.baseline_metrics.cost, nominal_cost_after=tuned.tuned_metrics.cost,
        robust_cost_before=tuned.history[0].cost, robust_cost_after=tuned.best.cost,
        evaluations=tuned.evaluations), indent=2))


def test_virtual_watchdog_stops_on_201st_ms_and_rejects_partial_capture():
    link = Loopback()
    link.command(Msg.GET_MANIFEST)
    link.command(Msg.HEARTBEAT)
    link.command(Msg.SWEEP_START, pack("<f", 0.65))
    link.robot.advance(200)
    assert link.robot.sweep_at is not None
    link.robot.advance(1)
    assert link.robot.sweep_at is None and link.robot.excitation_nm == 0.0
    capture = SweepCapture()
    with pytest.raises(ValueError, match="中断"):
        for frame, data in link.drain():
            if frame.msg_type == Msg.SYSID_CHUNK:
                capture.ingest(data)
    assert not capture.complete


def test_capture_does_not_interpolate_gaps():
    capture = SweepCapture()
    with pytest.raises(ValueError, match="缺口"):
        capture.ingest({"samples": [(0, 0., 0., 0., 0., 0., 0.),
                                    (2, 0., 0., 0., 0., 0., 0.)]})
    with pytest.raises(ValueError, match="完整"):
        capture.csv()


def test_chassis_without_axis_rejects_sweep():
    link = Loopback("chassis")
    link.command(Msg.GET_MANIFEST)
    link.command(Msg.HEARTBEAT)
    link.command(Msg.SWEEP_START, pack("<f", 0.5))
    assert link.drain()[-1][1]["status"] == Status.UNAVAILABLE
    assert link.robot.sweep_at is None and link.robot.excitation_nm == 0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_capture_rejects_invalid_chunk_atomically(bad):
    capture = SweepCapture()
    row = (1, 0., 0., 0., 0., 0., 0.)
    capture.ingest({"samples": [row]})
    with pytest.raises(ValueError, match="无效"):
        capture.ingest({"samples": [(2, *row[1:]), (3, *row[1:-1], bad)]})
    assert capture.samples == [row] and not capture.complete
