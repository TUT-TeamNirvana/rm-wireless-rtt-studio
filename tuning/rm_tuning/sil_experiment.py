"""Standalone pitch experiments using the pinned SIL implementation."""
from dataclasses import dataclass
from io import StringIO
import csv

from ui.experiment import header, markdown, optimize
from ui.models import Controller, Identification, Report, Search, SearchResult, Simulation, SimulationResult
from ui.replay import identify
from ui.traces import simulate

from .sysid_bridge import prepare_bindings


@dataclass(frozen=True)
class Experiment:
    request: Simulation
    response: SimulationResult
    fit: Identification | None = None
    tuning: SearchResult | None = None
    baseline: SimulationResult | None = None
    original: Controller | None = None

    def render(self, suffix):
        if suffix == "csv":
            data = self.response.waveforms.model_dump()
            stream = StringIO()
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(data.keys())
            writer.writerows(zip(*data.values(), strict=True))
            return stream.getvalue()
        report = Report(plant=self.request.plant, controller=self.request.controller,
                        identification=self.fit, tuning=self.tuning, sweep=self.response.bode)
        if suffix == "h":
            return header(report)
        if suffix != "md":
            raise ValueError("不支持的导出格式")
        return markdown(report)


def run_experiment(request, *, previous=None, capture=None, evaluations=None, progress):
    """Produce an immutable selection of matching inputs, traces and export metadata."""
    prepare_bindings()
    fit = previous.fit if previous else None
    tuning = previous.tuning if previous else None
    if previous and previous.request.controller != request.controller:
        tuning = None
    if capture is not None:
        progress("正在根据日志辨识模型")
        fit = Identification.model_validate(identify(
            capture, None, request.controller.tau_limit, request.plant.friction_speed, 50000))
        coeff = fit.params.model_dump()
        raw = request.model_dump()
        raw["plant"].update(coeff)
        raw["controller"].update(coeff)
        request = Simulation.model_validate(raw)
        tuning = None
    if request.delay_ms != 2 or request.gyro_white_std_rad_s <= 0 or request.amplitude_rad == 0:
        raise ValueError("请保留 2 ms 延迟、非零陀螺仪噪声和非零幅值")
    progress("正在计算闭环响应")
    response = simulate(request)
    original = previous.original if tuning else None
    baseline = None
    if evaluations is not None:
        progress(f"正在整定并验证 4 种工况，共 {evaluations} 次评估")
        tuning = optimize(Search(plant=request.plant, controller=request.controller,
                                 max_evaluations=evaluations, seed=request.seed))
        if not tuning.after.passed or not all(case.passed for case in tuning.robustness):
            raise ValueError("未通过全部工况，保留原参数")
        progress("正在用相同激励复测")
        original = request.controller
        baseline = response
        request = request.model_copy(update={"controller": tuning.tuned_params})
        response = simulate(request)
    elif original:
        baseline = simulate(request.model_copy(update={"controller": original}))
    return Experiment(request, response, fit, tuning, baseline, original)
