# RoboMaster 无线 RTT 通用监控框架

**在自己的电控工程里打开 AI 编程助手，让它阅读 [AI_DEPLOY.md](AI_DEPLOY.md)，就可以开始接入。** 你可以继续使用原有的 C/C++ 工程、控制算法和任务调度。框架提供通用 C99 SDK 和 Qt 上位机，AI 负责把你项目里的电机反馈、传感器数据和日志接到 SDK。

## 把这段话发给 AI

在能读写你工程的 Codex、Claude Code 或 Cursor 中粘贴下面的指令。如果助手无法访问 GitHub，直接把 [部署文档](AI_DEPLOY.md) 作为附件发给它。

```text
请阅读 https://github.com/TUT-TeamNirvana/rm-wireless-rtt-studio/blob/main/AI_DEPLOY.md
按文档把只读 RTT 监控接入当前电控工程。先检查构建方式、任务调度、日志出口和真实数据来源，
保留原有控制逻辑和安全保护，完成板端适配、上位机配置、编译和测试。
交付修改清单、启动命令、验证结果和回退方法。未经授权不要烧录、驱动电机或推送代码。
```

## 接入后能做什么

- **看实时数据**。固件上报板型、电机和可用模块，Qt 自动生成对应的监控界面。按需订阅波形、裁判系统、发射机构和超级电容数据。
- **回放一次测试**。填写一条备注即可录制，之后可以回看故障前后的波形、查询日志或导出 CSV。
- **让 AI 排查问题**。通过只读 MCP 按备注查找录制，对照当前和历史数据分析异常。MCP 无法向设备发送控制命令。

适配时，AI 会从目标工程核对数据单位、RTT 通道、内存和工具链。接入需要可用的双向通信链路。缺少板卡时可以先编译和模拟验证，实车数据与控制周期仍需上板确认。

### 比赛监控与在线整定分开部署

默认只接入根目录的 `rm_rtt`。比赛固件下行只接受注册表查询、只读参数查询和遥测订阅，参数只读，无需安装 SIL。需要在线修改 RAM 参数或扫频时，单独构建[整定工程](tuning/README.md)的固件和客户端。离线 SIL 窗口只读文件。

## 先在电脑上预览监控界面

没有开发板也可以使用模拟数据。以下命令在 Windows PowerShell 中执行，需要 Git、uv 和 Python 3.11 或更新版本。已有仓库时直接进入仓库根目录，从 `uv sync` 开始。

```powershell
git clone https://github.com/TUT-TeamNirvana/rm-wireless-rtt-studio.git
Set-Location rm-wireless-rtt-studio
uv sync
uv run rm-wireless-rtt-studio qt --transport sim --profile infantry
```

在右上角切换为关节测试台，或直接运行 `uv run rm-wireless-rtt-studio qt --transport sim --profile joint`（兼容旧命令别名 `rm-rtt-workbench`）。从无头测试切回桌面前运行 `Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue`。

- 步兵有 4 个底盘 M3508、Yaw GM6020、Pitch DM4310、2 个摩擦轮和裁判系统。关节台只有 2 台电机。监控版模拟数据用于展示界面，电机默认静止。需要动力学模型时使用整定版。
- 连接后直接查看电机表和波形，优先显示 Pitch。勾选电机名称叠加对比，切换通道查看角度、角速度、期望力矩、实际力矩或温度。将鼠标停在电机名称上查看型号和总线 ID。
- 点击“放大波形”隐藏电机表。点击“暂停”只冻结显示，点击“恢复实时”或双击波形继续。曲线最多保留最近 30 秒、每通道 4096 个原始点。
- “传输设置”控制车端发送的数据，取消勾选会停传。只想隐藏曲线时，在电机表取消勾选即可。悬停在帧率上可查看启动编号、运行时间和上电丢帧数。
- 在“运行日志”按级别、标签或内容筛选。选中日志可看同一会话前后 500 ms 的快照，波形竖线标出对应时刻。老数据可能已离开实时曲线窗口。
- 顶部只需填写一个可选的录制备注，点击“开始录制”，结束时点击“停止录制”。后台照常入库，录制保存起止帧，未订阅的数据无法补录。断开、重启或正常退出会结束本段。
- **PID / 参数快照**。连接时“运行日志”显示握手快照。每次开始录制会自动再读一次，回包后显示 MCU 采样时间、名称、实际值及单位。点击“展开参数”查看完整列表。“历史回放”选择录制可看该段开始时的快照，选择整次上电可看该会话最近一次快照。两处均只读。
- 需更新板端 SDK 并注册真实参数。未注册时显示“未注册参数”。旧固件或丢包时仍能录制，若有旧值则标为“录制前参考”。模拟数据使用 Demo_Kp、Demo_Ki、Demo_Kd，仅用于界面演示。
- “历史回放”可选录制或整次上电，修改备注、选择数据源和通道、播放、拖动定位并导出遥测 CSV。回放只读，后台仍继续采集。点击“刷新”获取正在进行的记录的最新范围。界面列出最近 1000 次上电，每段最多列出最近 500 条告警，MCP 可按编号或分页查询。
- 点“最近故障”或在日志中选中一行后点“回看前后 5 秒”。在历史页面也可选择故障并复制相关信息。范围受会话、录制边界和已采集数据限制。
- 录制以数据库提交时的序号为界，不按点击时间猜测车端时刻。只有实际收到的 RAM 快照和成功确认值可追溯。没有自动清理策略，请留意磁盘余量。

## 独立 Qt 云台仿真与一键整定

在仓库根目录运行，使用 tuning 独立环境和锁定的 SIL 子模块。首次运行需要 CMake 和 C 编译器。无需启动 RTT 工作台、MCP 服务或浏览器。

```sh
uv sync --extra dev
git submodule update --init --recursive -- submodules/rm-gimbal-sil
uv run --project tuning rm-gimbal-sil-qt
```

1. **直接整定**。启动自动仿真示例 Pitch 模型，点击“一键整定”即可。默认使用原版 Optuna 搜索，种子 42，32 次闭环评估。高级设置可调评估次数、增益、前馈和力矩上限。
2. **使用自己的数据**。先点“读取 RTT 扫频记录”选择 SQLite 文件及完整扫频，自动使用车端登记的扫频力矩上限。也可导入固定底盘、纯力矩模式、1 ms 采样和 2 ms 指令延迟的连续七列 CSV，先在高级设置中确认力矩上限。字段为 `t_ms,theta_ref,theta_imu,omega_imu,theta_enc,omega_enc,tau_cmd`。普通遥测导出和仿真响应 CSV 不适用于辨识。导入后自动完成模型辨识和回放，再点“一键整定”。
3. **查看结果**。左侧显示标准工况的 5 Hz 跟踪误差和综合成本，顶部对比当前场景的同输入复测结果。标准测试含标称、惯量增减 20%、延迟 3 ms。切换阶跃、正弦、扫频后点“运行仿真”，可在图表菜单查看力矩分解及对应的频率响应。仿真保留 2 ms 延迟和非零陀螺仪噪声。
4. **选择结果**。可恢复最近一次整定前的参数，或在右上角导出实验报告、控制参数头文件和逐毫秒仿真波形。改动增益后需重新运行。结果仅应用于离线仿真，程序不连接设备，不写入固件。

## 架构和数据边界

1. MCU 在 0 ms 初始化静态队列。主机请求注册表后，MCU 先输出积压帧，再发描述表和 RAM 快照。
2. `src/io` 的 RttWatcher 在后台守候 TCP 或虚拟车，默认每 150 ms 重试。连接后立即请求注册表，监控端不发控制心跳。断开时清除待发命令。OpenOCD 子进程仅在托管模式下由工作台启动和关闭。
3. `src/core` 解帧、跟踪时间、维护监控状态。首次收帧、boot_id 改变、序号和 MCU 时间同时回退都会创建新 session_uid。重复序号丢弃。跳号产生 GAP_EVENT，按缺失数累计。主机时间使用 Unix 毫秒。
4. SQLite 用 WAL 让写入和只读查询同时进行。默认库为 `build/workbench.sqlite3`，相对路径以 TOML 所在目录解析。boot_sessions 保存注册表，rtt_logs 保存日志，system_events 记录上电、缺帧、上下线、故障和看门狗，telemetry_snapshots 保存电机、裁判和健康数据。recordings 保存录制备注和边界，parameter_history 保存参数状态，sweeps 和 sweep_samples 保存扫频状态、结果和原始采样。旧库由新版 Qt 首次打开时增量建表，历史上没有写入的参数和扫频样本无法补回。
5. `src/app` 的 Qt 主线程负责交互，不加载整定控件或算法。MCP 是另一个只读进程。Hatchling 将 src 映射为 rm_rtt_workbench，可编辑安装用构建钩子映射包名。不要将 src 放进 PYTHONPATH。

## 手动接入电控端（可选）

将 mcu_sdk/src 下四个 .c 作为 C99 编译，加入 mcu_sdk/include，按需链接数学库。C++ 工程从 rm_rtt_link.h 调用。所有对象使用静态或足够长的生命周期，同一上下文交给一个控制循环串行操作。示例可按顺序放入同一源文件。示例范围只用于展示接口，接入前要按实际关节和控制器标定。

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

int telemetry_register(void)
{
    if (!rm_rtt_set_vehicle(&link_ctx, "Infantry")) return -1;
    if (rm_rtt_register_motor(&link_ctx, "Pitch", "Gimbal", RM_RTT_DM4310,
                              1, &pitch) < 0) return -1;
    if (rm_rtt_register_referee(&link_ctx, &referee) < 0) return -1;
    if (rm_rtt_register_param_f32(&link_ctx, 1, "kp_pos", "1/s",
                                  &kp_pos, 15.0f, 38.0f) < 0) return -1;
    return 0;
}
```

首次 poll 前完成注册，任一步失败都终止初始化。最多 24 个电机、24 个参数，名称与单位各最多 31 个 UTF-8 字节，整份描述必须放入 2048 字节。参数指针只读，握手和开始录制时各读取一次，录制中不会连续追踪固件自行切换的增益。

### 3. 采集与发布

```c
void telemetry_tick(uint32_t now_ms, const rm_rtt_motor_sample_t *motor,
                    const rm_rtt_referee_sample_t *ref,
                    const rm_rtt_health_sample_t *health)
{
    pitch = *motor;
    referee = *ref;
    rm_rtt_poll(&link_ctx, now_ms);
    if (now_ms % 20u == 0) rm_rtt_publish_telemetry(&link_ctx, now_ms, health);
}
```

每毫秒调用，使用 MCU 单调时钟。将期望力矩和实际力矩分开记录，保持原有控制环与保护逻辑。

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

请按[整定工程接入与实测步骤](tuning/README.md)操作。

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

MCP 共 14 个只读工具。按备注检索、参数追溯、原始数据分页及故障分析示例见 [AI_DEPLOY.md](AI_DEPLOY.md#按备注分析一次测试)。查询最新快照不会自动订阅推送，工具不能直接控制实车。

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
cmake -S tuning -B tuning/build
cmake --build tuning/build
ctest --test-dir tuning/build --output-on-failure
uv run --directory tuning --extra dev pytest -q test
git -C submodules/rm-gimbal-sil status --short
```

整定工程的 pytest 运行 15 秒 Qt 扫频和独立的逐拍仿真，随后用 GCC 编译并执行导出头文件的验证程序。可在 tuning/build/pytest-tmp 下查看 metrics.json 和生成的头文件。下一轮 pytest 会重建此测试临时区。TCP 用本机双向套接字验收。实车另需检查探针、无线吞吐、车端上电日志、实际反馈和断流保护。
