"""使用真实模拟器、协议帧与辨识器，验证扫频质量检查。"""

from struct import pack

import numpy as np
import pytest

from rm_rtt_workbench.core.protocol import Msg
from rm_tuning.sysid_bridge import SweepCapture, _identify_capture, identify_and_tune
from test_wireless_sysid_tuner import Loopback


@pytest.fixture(scope="module")
def recording():
    link = Loopback()
    link.command(Msg.GET_MANIFEST)
    link.drain()
    link.command(Msg.HEARTBEAT)
    link.command(Msg.SWEEP_START, pack("<f", 0.65))
    capture = SweepCapture()
    for _ in range(300):
        link.command(Msg.HEARTBEAT)
        link.robot.advance(50)
        for frame, body in link.drain():
            if frame.msg_type == Msg.SYSID_CHUNK:
                capture.ingest(body)
    assert capture.complete
    return capture.samples, link.robot.plant.params, link.robot.manifest["sweep"]


@pytest.fixture
def sweep(recording):
    capture = SweepCapture()
    capture.samples = list(recording[0])
    capture.complete = True
    return capture


@pytest.mark.parametrize("shift", [0, 2, 4])
def test_delay_and_physical_parameters(recording, sweep, shift):
    rows, truth, envelope = recording
    # 仅移动日志中的力矩通道，模拟时间记录错位，保留原始 2 ms 仿真和噪声。
    sweep.samples = [((row[0] + 0xfffffff0) & 0xffffffff, *row[1:-1],
                      rows[min(i + shift, len(rows) - 1)][-1]) for i, row in enumerate(rows)]
    result, _ = _identify_capture(sweep, envelope["torque_limit_nm"], None)
    assert result["delay_ms"] == 2 + shift
    assert result["quality"]["validation_nrmse"] < 0.05
    assert min(result["quality"]["coherence"].values()) > 0.90
    for key in ("J", "b", "tau_c", "g_cos", "g_sin"):
        assert result["params"][key] == pytest.approx(getattr(truth, key), rel=0.02, abs=0.0001)


@pytest.mark.parametrize("fault,reason", [
    ("gap", "缺口"), ("nan", "无效"), ("inf", "无效"),
    ("gyro", "验证误差"), ("angle", "扫频响应"), ("flat", "缺少力矩变化"),
])
def test_reject_before_tuning(recording, sweep, fault, reason):
    data = np.asarray(sweep.samples)
    if fault == "gap":
        data[9000, 0] += 1
    elif fault in ("nan", "inf"):
        data[6001, 3] = float(fault)
    elif fault == "gyro":
        data[-3000:, 3] *= 2
    elif fault == "angle":
        data[6000:, 2] = np.random.default_rng(42).normal(0, 0.02, 9000)
    else:
        data[-3010:, 6] = 0.0
    sweep.samples = data.tolist()
    with pytest.raises(ValueError, match=reason):
        identify_and_tune(sweep, recording[2], delay_ms=None)
