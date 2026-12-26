# rm-wireless-rtt-studio（RoboMaster 无线 RTT 调参与诊断工作台）

在 Windows 上用一条双向 RTT 二进制通道监视整车、修改 RAM 参数、采集云台原始数据并向本地 AI 暴露只读 MCP 时序诊断端口。没有开发板时，可从虚拟步兵或双关节台开始。工作台不会烧写 Flash。

> **给其他 AI Agent 的部署与自动接入说明**：直接阅读 [AI_DEPLOY.md](AI_DEPLOY.md)（最新一键部署、板型声明、按需订阅、发射/超电遥测、日志桥接、独立 EXE 打包与 MCP 排错全流程）及 [AGENTS.md](AGENTS.md)。

## 快速开始

在仓库根目录打开 PowerShell。需要 Git、uv、Python 3.12、CMake、MinGW-w64 的 gcc、mingw32-make。Python 工程支持 3.11 及以上。新克隆时用 `git clone --recurse-submodules https://github.com/TUT-TeamNirvana/rm-wireless-rtt-studio.git`，已有子模块且状态正确时无需更新。

```powershell
Set-Location D:\Project\rm-wireless-rtt-studio
$env:CMAKE_GENERATOR="MinGW Makefiles"
$env:PYTHONDONTWRITEBYTECODE="1"
uv sync --extra dev
uv run rm-wireless-rtt-studio qt --transport sim --profile infantry
```

在右上角切换为关节测试台，或直接运行 `uv run rm-wireless-rtt-studio qt --transport sim --profile joint`（兼容旧命令别名 `rm-rtt-workbench`）。从无头测试切回桌面前运行 `Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue`。

- 步兵有 4 个底盘 M3508、Yaw GM6020、Pitch DM4310、2 个摩擦轮和裁判系统。关节台只有 2 张卡片。仅 Pitch 或第一个关节使用动力学模型，其余通道是演示状态。
- 勾选电机的“显示波形”，切换角度、角速度、限幅前期望力矩、实际输出力矩或温度。每条曲线保留最近 1000 个遥测点。显示刷新周期 100 ms，仿真常规遥测周期 20 ms，扫频原始数据周期 1 ms。
- 在“上电时序”按级别、标签或内容筛选。选中日志可看同一会话前后 500 ms 的快照，波形竖线标出对应时刻。老数据可能已离开实时曲线窗口。
- 在“RAM 调参与扫频”修改单项后点击下发，核对车端确认值。恢复基线会重置全部注册参数。批量写入逐项确认，中途失败时前面已确认的值仍然生效，必要时恢复基线。

## 架构和数据边界

1. MCU 在 0 ms 初始化静态队列。主机请求注册表后，MCU 先输出积压帧，再发描述表和 RAM 快照。
2. `src/io` 的 RttWatcher 在后台守候 TCP 或虚拟车，默认每 150 ms 重试。连接后立即请求注册表，收到后每 50 ms 发心跳。断开时清除待发命令。OpenOCD 子进程仅在托管模式下由工作台启动和关闭。
3. `src/core` 解帧、跟踪时间、实例化状态、校验扫频并调用 SIL。首次收帧、boot_id 改变、序号和 MCU 时间同时回退都会创建新 session_uid。重复序号丢弃。跳号产生 GAP_EVENT，按缺失数累计。主机时间使用 Unix 毫秒。
4. SQLite 用 WAL 让写入和只读查询同时进行。默认库为 `build/workbench.sqlite3`，相对路径以 TOML 所在目录解析。boot_sessions 保存注册表，rtt_logs 保存日志，system_events 记录上电、缺帧、上下线、故障和看门狗，telemetry_snapshots 保存电机、裁判和健康数据。原始扫频在内存采集，不会自动归档到这四张表。数据库无自动清理策略。
5. `src/app` 的 Qt 主线程负责交互，整定在独立进程运行。MCP 是另一个只读进程。Hatchling 将 src 映射为 rm_rtt_workbench，可编辑安装用构建钩子映射包名。不要将 src 放进 PYTHONPATH。

## 电控端三步接入

将 mcu_sdk 下五个 .c 作为 C99 编译，加入 mcu_sdk/include，按需链接数学库。C++ 工程从 rm_rtt_link.h 调用。所有对象使用静态或足够长的生命周期，同一上下文交给一个控制循环串行操作。示例可按顺序放入同一源文件。示例范围只用于展示接口，接入前要按实际关节和控制器标定。

### 1. 从 main 的起点开始记日志

使用 SEGGER 时在编译 rm_rtt_segger_io.c 时定义 RM_RTT_USE_SEGGER 并链接项目已有 RTT 实现。初次 poll 前初始化好底层 RTT 通道。使用独占二进制通道，上行设为 NO_BLOCK_SKIP，建议至少 4096 字节，下行至少 256 字节。不要混发 printf。自定义 io 时 read 必须非阻塞且不超过请求长度，write 必须整包写入或返回 0。

```c
#include "rm_rtt_link.h"

static rm_rtt_t link_ctx;
static rm_rtt_segger_io_t adapter = {0};

void telemetry_begin(uint16_t boot_id)
{
    rm_rtt_early_init(&link_ctx, boot_id, rm_rtt_segger_io(&adapter));
    rm_rtt_log(&link_ctx, 0, RM_RTT_INFO, "boot", "0 ms");
}
```

每次启动提供不同的 16 位 boot_id。若复用 ID，只有时间和序号同时回退才能推断复位。16 KiB 队列满时拒绝新帧，计数见注册表 boot_dropped_frames。每次 poll 最多刷 8 帧。队列越早溢出，可恢复的历史越少。整个上下文还包含编解码缓存和描述符，按目标 ABI 检查 sizeof(rm_rtt_t)，编码栈还要预留约 2 KiB 和调用开销。

### 2. 注册长期有效的采样对象与参数

```c
static rm_rtt_motor_sample_t pitch;
static rm_rtt_referee_sample_t referee;
static float kp_pos = 25.0f;
static float excitation_nm;

static void on_excitation(void *user, float tau_nm)
{
    *(float *)user = tau_nm;
}

int telemetry_register(void)
{
    if (!rm_rtt_set_vehicle(&link_ctx, "Infantry")) return -1;
    if (rm_rtt_register_motor(&link_ctx, "Pitch", "Gimbal", RM_RTT_DM4310,
                              1, &pitch) < 0) return -1;
    if (rm_rtt_register_referee(&link_ctx, &referee) < 0) return -1;
    if (rm_rtt_register_param_f32(&link_ctx, 1, "kp_pos", "1/s",
                                  &kp_pos, 15.0f, 38.0f) < 0) return -1;
    return rm_rtt_bind_sweep_axis(&link_ctx, &pitch.theta_rad,
                                  -0.9f, 0.9f, 2.0f, on_excitation, &excitation_nm);
}
```

必须在首次 poll 前完成注册。任何一步失败都终止调参初始化。无裁判的车省略对应注册。无需扫频时可省略绑定并返回 0。最多 24 个电机、24 个参数，名称与单位各最多 31 个 UTF-8 字节，整份描述必须放入 2048 字节。单项 RAM 写入拒绝 NaN 和 Inf，越界钳位，回执携带实际值。将注册变量接入实际控制器，若控制器在初始化时复制参数，需在控制周期边界同步更新。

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
        rm_rtt_record_sysid(&link_ctx, &s);
    }
    rm_rtt_poll(&link_ctx, now_ms);
    previous_active = rm_rtt_step_sweep(&link_ctx, now_ms, pitch.theta_rad, &tau_nm);
    previous_ref = rm_rtt_sweep_reference_rad(&link_ctx, now_ms);
    if (previous_active) *theta_ref_rad = previous_ref;
    if (now_ms % 20u == 0) rm_rtt_publish_telemetry(&link_ctx, now_ms, health);
    return previous_active;
}
```

以 1 ms 周期调用。时间从 MCU 单调时钟获得，不能用主机接收时间代替。返回真时控制器跟踪 theta_ref_rad，将钩子写入的 excitation_nm **只加一次** 到总力矩，随后执行本机限幅和保护。填入 tau_desired_nm 的是限幅前总期望，tau_actual_nm 是实际输出反馈。last_tau_cmd_nm 是上一拍限幅后送往电机的命令，不能用实际反馈代替。角度 rad、角速度 rad/s、力矩 N*m、温度 °C。控制器需要秒时只在积分入口做一次 dt_ms / 1000.0 转换。

心跳间隔超过 200 ms、触及限位或角度非有限时，SDK 当拍清零**附加激励**并结束采集。它不会切断原控制器的重力补偿和全部电机输出。控制任务停摆时软件检查也会停止，保留独立硬件保护与急停。

## 无线 DAPLink 和 J-Link

默认读取 config/default_workbench.toml，缺项、非法范围或非有限数值在启动前报错。可用 `--config 路径` 指向其他预设。

```powershell
uv run rm-rtt-workbench openocd-command
uv run rm-rtt-workbench qt
uv run rm-rtt-workbench qt --transport jlink
```

- OpenOCD 默认直连 127.0.0.1:9090。无线 CMSIS-DAP 可由外部 OpenOCD 接管，或将 auto_launch 改为 true 并配置 executable、interface_cfg、target_cfg。自动启动只绑定本机。外部设备直接提供二进制 RTT TCP 时保持 false，填写实际 host 和 rtt_port。
- 默认按 STM32F4 的示例搜索区生成 `rtt setup 0x20000000 0x20000 {SEGGER RTT}; rtt start; rtt server start 9090 0`。用链接映射核实实际 RTT 控制块地址与可读 RAM 范围。通道号和 MCU 一致，目标运行时再检查注册表。若 TCP 可连却没有数据，先检查固件是否轮询、上下行是否均可用、端口是否混入终端文本。
- J-Link 使用外部已连接目标、已启用双向 RTT 的 TCP 服务，默认 127.0.0.1:19021。确保通道与该服务对应。两个后端均要求透明字节流。扫频净样本约 28 kB/s，另有分帧和整车遥测开销，实测吞吐不足时应降低常规遥测频率。不要将可下发命令的 TCP 端口暴露到不可信网络。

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

## 本地只读 MCP

先运行 Qt 产生数据库，再在另一个终端运行 `uv run rm-wireless-rtt-studio mcp`。支持 Streamable HTTP 的客户端可使用以下配置。

```json
{"mcpServers":{"rm-wireless-rtt-studio":{"url":"http://127.0.0.1:8765/mcp"}}}
```

也可让客户端直接启动标准输入输出模式。

```json
{"mcpServers":{"rm-wireless-rtt-studio":{"command":"uv","args":["--directory","D:/Project/rm-wireless-rtt-studio","run","rm-wireless-rtt-studio","mcp","--mcp-transport","stdio"]}}}
```

服务只绑定回环地址，使用 mode=ro 和 query_only。没有下行传输对象。先调用 list_boot_sessions 选 session_uid，再用 get_vehicle_manifest、query_rtt_logs、inspect_context_around_time、summarize_fault_timeline。省略会话时取最新记录。日志默认 INFO 以上 200 条，按车端毫秒筛选，默认上下文 ±500 ms。查询其他进程正在写的 WAL 库时，请保留同目录的共享内存和 WAL 文件。

## 构建与验收

```powershell
$env:CMAKE_GENERATOR="MinGW Makefiles"
cmake -S . -B build -G "MinGW Makefiles" -DBUILD_TESTING=ON -DCMAKE_C_STANDARD=99 -DCMAKE_C_STANDARD_REQUIRED=ON -DCMAKE_C_EXTENSIONS=OFF
cmake --build build
ctest --test-dir build --output-on-failure --no-tests=error
$env:TEMP="$PWD\build"
$env:TMP=$env:TEMP
$env:UV_CACHE_DIR="$PWD\build\uv-cache"
$env:PYTHONDONTWRITEBYTECODE="1"
uv sync --extra dev
uv pip check
$env:QT_QPA_PLATFORM="offscreen"
uv run pytest -q test
git -C D:\Project\rm-gimbal-sil status --short
git -C D:\Project\rm-rtt-workbench\submodules\rm-gimbal-sil status --short
```

pytest 真实运行 15 秒 Qt 扫频和独立的逐拍仿真，随后用 GCC 编译并执行导出头文件的验证程序。可在 build/pytest-tmp 下查看 metrics.json 和生成的头文件。下一轮 pytest 会重建此测试临时区。TCP 用本机双向套接字验收。实车另需检查探针、无线吞吐、车端上电日志、实际反馈和断流保护。
