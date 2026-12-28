# 独立整定工程

在仓库根目录执行以下命令。整定端使用自己的虚拟环境，复用上层的收发、只读遥测和历史记录格式。先用模拟端检查采集流程。

```sh
uv sync --project tuning --extra dev
uv run --project tuning rm-rtt-tuning --transport sim
```

1. **在线采集**。确认窗口标题中的连接方式以及车辆名称。先设置采集幅值，再点击扫频。成功后自动辨识模型并运行 SIL。普通 RTT 日志不能替代完整的 15 秒采样。
2. **检查结果**。查看误差和力矩等指标。只有点击下发才会写入 RAM，逐项等待回执。中途失败时先重新读取快照，已经确认的项目会保留。复位恢复本次上电基线。
3. **离线复测**。运行 `uv run --project tuning rm-gimbal-sil-qt`，读取同一 SQLite 文件中的完整扫频，或导入原始 CSV。示例模型仅适合演示。

### 在线扫频结果怎么判断

仅适用于固定基座、纯力矩模式的 1 kHz 采样。前 6 秒静态数据和接下来 6 秒动态数据用于拟合，在线界面自动搜索 0～10 ms 整数延迟。模型使用限幅并对齐后的命令力矩，得到的是等效参数。仿真仍保留原来的延迟和传感器噪声。

- 将鼠标悬停在整定完成状态上，可查看 1、3、7、13 Hz 的相干度。它表示各段输入与响应的关系是否稳定。至少三个频点达到 0.8 才进入下一步。
- 最后 3 秒留作验证。每 40 ms 比较模型预测和记录的平均力矩，用误差均方根除以记录力矩的标准差。无力矩变化或误差超过 20% 时停止自动整定。通过后用完整 15 秒重算最终参数。界面验证误差对应重算前的模型，归档的 `quality.validated_params` 保存该组参数。
- 这些阈值是基于模拟验证的初始选择。同一轮留出的数据不能替代独立实车复测。若提示拒收，请检查纯力矩模式、时间对齐和反馈完整性。离线任意 CSV 不套用固定的四个频点。
4. **回到比赛版**。确认参数后在正常工程里更新源码、编译并重新烧录比赛固件。关闭工具不会切换固件。MCP 始终只读。

## 独立固件接入

```sh
cmake -S tuning -B tuning/build
cmake --build tuning/build
ctest --test-dir tuning/build --output-on-failure
uv run --directory tuning --extra dev pytest -q test
```

此处构建的是 SDK 和主机测试。实车需要独立的板级整定目标，链接 `rm_tuning` 和其依赖 `rm_rtt`，使用专用控制循环。不要在比赛循环里放模式分支。旧固件若支持写入，必须重新烧录才能移除。新版整定固件在注册表 flags 中声明 0x08，扫频轴另占 0x02。能力标志用于识别固件，不提供身份认证。探针端口仅允许可信连接。新版客户端拒绝向缺少 0x08 的设备写参。

```c
#include "rm_tuning.h"

static rm_tuning_t bench;
static rm_rtt_motor_sample_t pitch;
static rm_rtt_referee_sample_t referee;
static float kp_pos = 25.0f;
static float excitation_nm;

static void on_excitation(void *user, float tau_nm)
{
    *(float *)user = tau_nm;
}

int bench_begin(uint16_t boot_id, rm_rtt_io_t io)
{
    rm_tuning_early_init(&bench, boot_id, io);
    if (!rm_rtt_set_vehicle(&bench.link, "Infantry")) return -1;
    if (rm_rtt_register_motor(&bench.link, "Pitch", "Gimbal", RM_RTT_DM4310,
                              1, &pitch) < 0) return -1;
    if (rm_rtt_register_referee(&bench.link, &referee) < 0) return -1;
    if (rm_tuning_register_param_f32(&bench, 1, "kp_pos", "1/s",
                                  &kp_pos, 15.0f, 38.0f) < 0) return -1;
    return rm_rtt_bind_sweep_axis(&bench, &pitch.theta_rad,
                                  -0.9f, 0.9f, 2.0f, on_excitation, &excitation_nm);
}
```

示例只注册一个参数，必须将它接到整定控制器实际读取的变量。批量下发前按下表补全注册，限位和限幅按实际机构标定。无扫频轴时可省略绑定。任何注册失败都应终止启动。实车客户端通过 `uv run --project tuning rm-rtt-tuning --transport jlink` 或 `--transport openocd` 启动，默认使用仓库 config/default_workbench.toml，可用 `--config` 指定文件。

### 3. 先完成上一拍采样，再处理下一拍的命令

```c
int telemetry_tick(uint32_t now_ms, const rm_rtt_motor_sample_t *motor,
                   const rm_rtt_referee_sample_t *ref,
                   const rm_rtt_health_sample_t *health,
                   float theta_imu_rad, float omega_imu_rad_s,
                   float last_tau_cmd_nm, float *theta_ref_rad)
{
    static int previous_active;
    static float previous_ref;
    float tau_nm;
    pitch = *motor;
    referee = *ref;
    if (previous_active) {
        rm_rtt_sysid_sample_t s = {now_ms, previous_ref, theta_imu_rad,
            omega_imu_rad_s, pitch.theta_rad, pitch.omega_rad_s, last_tau_cmd_nm};
        rm_rtt_record_sysid(&bench, &s);
    }
    rm_tuning_poll(&bench, now_ms);
    previous_active = rm_rtt_step_sweep(&bench, now_ms, pitch.theta_rad, &tau_nm);
    previous_ref = rm_rtt_sweep_reference_rad(&bench, now_ms);
    if (previous_active) *theta_ref_rad = previous_ref;
    if (now_ms % 20u == 0) rm_rtt_publish_telemetry(&bench.link, now_ms, health);
    return previous_active;
}
```

以 1 ms 周期调用。时间从 MCU 单调时钟获得，不能用主机接收时间代替。返回真时控制器跟踪 theta_ref_rad，将钩子写入的 excitation_nm **只加一次** 到总力矩，随后执行本机限幅和保护。填入 tau_desired_nm 的是限幅前总期望，tau_actual_nm 是实际输出反馈。last_tau_cmd_nm 是上一拍限幅后送往电机的命令，不能用实际反馈代替。角度 rad、角速度 rad/s、力矩 N*m、温度 °C。控制器需要秒时只在积分入口做一次 dt_ms / 1000.0 转换。

桌面端发出扫频启动命令后，单独检查扫频样本是否持续到达。超过 200 ms 未收到首批或后续样本时，采集线程在下一轮检查时请求停扫、清空待发命令并暂停心跳，再重连。普通日志和其他遥测无法延长该期限。启动被拒绝或收到扫频结束帧后解除这项检查。普通监控仍允许 1.5 s 上行中断。桌面检查受系统调度和通信延迟影响，发送停止请求不能证明车端已执行。

心跳间隔超过 200 ms、触及限位或角度非有限时，SDK 当拍清零**附加激励**并结束采集。它不会切断原控制器的重力补偿和全部电机输出。控制任务停摆时软件检查也会停止，保留独立硬件保护与急停。

## 无线辨识、整定与导出

先在仿真操作。实车必须确认固定底座、编码器方向、运动空间、力矩限幅、急停和本机联锁。仅使用已标定且支持轨迹的关节。扫频时令电机侧 MIT kp、kd 为零，由主控制器闭环执行纯力矩命令。扫频结束恢复常规模式。

点击“扫频并自动整定”。开始前必须收到心跳。前 6 秒依次停留在 −0.4、0、+0.4 rad，各 2 秒。随后 9 秒在零参考叠加 1、3、7、13 Hz 激励。停止、缺样、非有限样本或结束计数不符都会拒绝辨识。

- 原始七列为 t_ms、theta_ref、theta_imu、omega_imu、theta_enc、omega_enc、tau_cmd，单位依次为 ms、rad、rad、rad/s、rad、rad/s、N*m。桥接只平移时间原点，保持 15,000 行，分段传给 identify_from_logs 和 estimate_bode。无插值或事后平滑。上游辨识器内部对回归方程各项做同一滤波用于求解，残差使用原始方程，显示和整定评分不替换原始响应。
- 仿真固定 2 ms 命令延迟和非零陀螺仪白噪声，默认标准差 0.003 rad/s。实车辨识也按 2 ms 输入，该值不代表无线网络往返实测时间。上游 tune 比较标称、惯量 80%、120% 和延迟 3 ms 四种工况。桌面默认 32 次评估。上游测试轨迹含 −0.7 rad，行程不满足时会拒绝整定。
- 对比表为 SIL 仿真指标。未注册的控制器字段来自 SIL 示例基准。核对实际控制器的固定参数和单位后再选择“下发整定值到 RAM”或“导出 C99 .h”。后者使用 tuner.exporter.render_header，需要同版本 firmware_core/include/gimbal_params.h。示例只注册一项，完整下发必须注册以下全部名称，ID 可自定。

| 参数 | 单位 |
|---|---|
| kp_pos、ki_pos、kd_pos | 1/s、1/s^2、1 |
| kp_vel、mit_kd | N*m*s/rad |
| ki_vel、mit_kp | N*m/rad |
| omega_n、J、b | rad/s、kg*m^2、N*m*s/rad |
| tau_c、g_cos、g_sin | N*m |
| enable_td、enable_gravity_ff、enable_inertial_ff、enable_damping_ff、enable_friction_ff | 1，取 0 或 1 |

首次加载 bindings 会在子模块忽略的 build/bindings 中增量构建，通过 library-Release.txt 读取 DLL 绝对路径并校验 C 数据布局。不要从外部同名仓库复制二进制。
