# 把无线 RTT 接入现有机器人固件

把这份文件交给能读写目标工程的 AI。打开目标固件仓库后，直接发下面这句话。

> 按 AI_DEPLOY.md 把只读 RTT 监控接入当前固件，沿用本项目的构建、日志和调度方式。自行查找真实数据来源，完成适配、编译和测试，交付可运行命令、修改清单和回退方法。没有明确授权不要烧录、驱动电机或推送代码。

## 给执行 AI 的任务

**输入**是用户的固件仓库和这份文件。框架源码取自 [TUT-TeamNirvana/rm-wireless-rtt-studio](https://github.com/TUT-TeamNirvana/rm-wireless-rtt-studio)，录制快照要求使用含 `MSG_CMD_GET_PARAMS` 和 `MSG_RECORDING_SNAPSHOT` 的配套 SDK 和监视器。优先使用用户指定的版本或已有检出，记录实际提交。若只有这份文件，在目标工程外的工作区获取框架，避免嵌套仓库。只读监控无需 SIL 子模块。

**输出**是目标工程内最小的板级适配代码、原构建系统可编译的固件、与探针匹配的上位机配置，以及接入验证结果。保留用户原有的入口、控制频率、任务优先级、控制算法、保护和日志出口。上位机、数据库、MCP、Python 和整定工程都留在电脑侧或独立工程。

**启动顺序**为板端初始化可用的时钟与通信 → 注册真实数据来源 → 单一执行上下文轮询、转发日志并发布快照。电脑端启动探针服务 → Qt 采集入库 → 按需启动只读 MCP。电脑离线时机器人仍按原流程运行。

## 1. 先读目标工程，再做适配

先读目标仓库的开发约束、构建脚本和当前差异。记录原有改动，按原命令构建一次作为基线。不要替用户清理工作区。沿实际调用链核实下表，给出文件、函数和字段。能从代码确定的信息直接使用。多个目标无法区分、单位不明或通道冲突时，只询问影响接入的缺项。

| 要找什么 | 如何决定接入点 |
|---|---|
| 实际编译目标、芯片、工具链、链接脚本 | 从构建目标追到入口和周期任务，确认 RAM、栈余量及探针可访问区域。多板分别做映射，不能把另一块板的反馈当成本板实测。 |
| 时钟、启动编号、调度 | 找单调毫秒时钟和已有启动计数。每次上电尽量使用不同的 16 位编号。裸机复用周期调度，RTOS 复用可串行执行的低优先级任务。不要在中断或控制计算里格式化日志、阻塞收发。 |
| 通信实现和通道占用 | 查 SEGGER 源码、控制块、上下行通道数、printf 和探针配置。核实同一通道双向可用，二进制流与文本分开。不要假定通道 0 或 1 空闲。 |
| 电机、裁判、发射、超电、健康和参数 | 追到真正更新数据的位置。逐项记录原字段、原单位、比例、方向、坐标系、时间戳、离线判据和对应 SDK 字段。只注册能提供可靠数据的模块。 |
| 日志来源 | 查现有日志回调、队列、标签和级别。优先增加旁路输出，保留原日志出口。没有日志框架时先接入启动和已有故障事件。 |

先做最小闭环。以一条启动日志和一个来源明确的模块验证通信，再扩展到其他模块。如果只能取得日志，先交付日志接入并说明缺失的遥测来源。不要用演示车、假反馈或零值填补未知数据。

## 2. 让原工程编译 SDK

沿用目标项目现有第三方库管理方式。可引用固定版本的 SDK，或按项目惯例复制下列文件并保留来源及许可。无需改变目标仓库目录布局。不要复制框架的顶层构建文件覆盖原工程。

```text
mcu_sdk/
  include/rm_rtt_link.h
  include/rm_rtt_protocol.h
  src/core/rm_rtt_internal.h
  src/core/rm_rtt_core.c
  src/core/rm_rtt_frame.c
  src/io/rm_rtt_bootbuf.c
  src/io/rm_rtt_segger_io.c
```

- CMake 将四个 C 文件加入实际固件 target 的 `target_sources`，将 `mcu_sdk/include` 加入其头文件路径。Makefile 加入对应源码列表和 include 参数。Keil、IAR 加入当前使用的工程目标。自动生成工程优先使用保留区或外部构建扩展。确认重新生成后接入仍在。
- SDK 用 C99 编译。C++ 应用直接包含 `rm_rtt_link.h`，不要把 SDK 当 C++ 编译。硬件、OS、项目类型和单位转换仅在目标工程的适配代码中出现。
- 使用 SEGGER 时，给编译 `rm_rtt_segger_io.c` 的目标定义 `RM_RTT_USE_SEGGER`，链接已有的 SEGGER RTT 实现且仅链接一次。缺少此宏时 `rm_rtt_segger_io()` 的读写回调为空，即使编译成功也无法收发。
- 在板端按已有初始化流程配置独占二进制通道，检查配置返回值。可从上行 4096 B、下行 512 B 开始评估，上行使用 `SEGGER_RTT_MODE_NO_BLOCK_SKIP`。控制块和缓冲区放在探针可访问且缓存一致的 RAM。按链接映射和实际芯片验证，不能照搬特定芯片的地址或段名。
- 已有其他双向字节流时，可实现 `rm_rtt_io_t`。读回调非阻塞，最多返回请求字节数。写回调只允许整帧写入成功或返回 0。电脑端也要提供匹配的透明双向字节流或适配 `RttTransport`。只有单向日志、没有可用传输或 RAM 不足时，明确报告限制。

## 3. 接入现有生命周期

下面是最小的纯 C 适配示例。它接受已初始化的通信接口和真实快照，不依赖特定 HAL、任务名或电机驱动。将函数放入目标工程已有的适配层，按实际板型、名称和数据来源调用。没有电机时省去对应注册和采样。

```c
#include "rm_rtt_link.h"

static rm_rtt_t studio;
static rm_rtt_motor_sample_t motor_snapshot;
static uint32_t last_publish_ms;

int studio_begin(rm_rtt_io_t io, uint16_t boot_id, uint32_t now_ms,
                 const char *vehicle, rm_rtt_board_role_t role,
                 const char *motor_name, const char *group,
                 rm_rtt_motor_type_t model, uint16_t bus_id)
{
    if (!io.read || !io.write) return -1;
    rm_rtt_early_init(&studio, boot_id, io);
    if (!rm_rtt_set_vehicle(&studio, vehicle) ||
        !rm_rtt_set_board_role(&studio, role)) return -1;
    if (rm_rtt_register_motor(&studio, motor_name, group, model,
                              bus_id, &motor_snapshot) < 0) return -1;
    last_publish_ms = now_ms;
    rm_rtt_log(&studio, now_ms, RM_RTT_INFO, "boot", "RTT ready");
    return 0;
}

void studio_service(uint32_t now_ms, const rm_rtt_motor_sample_t *sample)
{
    rm_rtt_poll(&studio, now_ms);
    if (!studio.announced || !sample) return;
    if ((uint32_t)(now_ms - last_publish_ms) < 20u) return;
    last_publish_ms = now_ms;
    motor_snapshot = *sample;
    rm_rtt_publish_telemetry(&studio, now_ms, NULL);
}
```

1. SEGGER 适配器用长期有效的 `rm_rtt_segger_io_t` 保存已核实的通道号，将 `rm_rtt_segger_io(&adapter)` 传入初始化函数。初始化失败时通过原日志报告，停止该监控实例，不能用半初始化的上下文继续。SDK 只能记录初始化后的事件。
2. 在首次轮询前完成所有注册。车辆和板型设置返回非零表示成功。电机注册返回从 0 开始的索引，负值才是失败。其他注册也检查负值。所有被 SDK 保存的指针都必须长期有效。最多 24 个电机、24 个参数，文本每项最多 31 个 UTF-8 字节，整个清单不超过 2048 字节。
3. 用项目已有的同步方式复制同一时刻的快照，退出临界区后再交给服务函数。多电机按实际数量分配稳定数组，逐项注册，发布前更新全部已注册项。角度用 rad，角速度用 rad/s，力矩用 N·m，温度用 °C。区分电机轴与输出轴、限幅前期望力矩与实际反馈。电流换算力矩必须有可靠标定。拒绝 NaN、Inf 和过期样本，掉线时更新在线标志，不能继续展示旧数据为在线。
4. 按实际能力接入 `rm_rtt_register_referee`、`rm_rtt_register_shooter`、`rm_rtt_register_supcap`。角度对比数组 `studio.angles` 与电机注册顺序和数量一致，无目标项用 `RM_ANGLE_INACTIVE`。健康数据有效时作为发布函数第三个参数传入。只读参数用 `rm_rtt_register_param_f32`，握手和开始录制时分别回传快照。
5. 让一个执行上下文独占 SDK。其他任务通过已有队列投递日志，保留产生时间、级别、标签和消息。由该上下文限量出队并调用 `rm_rtt_log`。队列满时统计丢弃，不能拖慢控制。断开时仍须轮询，以便重新握手。比赛端不发送控制心跳，不用心跳作为发布条件。
6. 比赛目标的下行只接受清单查询、只读参数查询和遥测订阅。严禁引入 `tuning/`、写参、参数复位、扫频、力矩回调或切换模式的分支。仅当用户明确要求在线整定时，另建独立固件目标和客户端，遵循框架的 [整定说明](https://github.com/TUT-TeamNirvana/rm-wireless-rtt-studio/blob/1c6baa9/tuning/README.md)。

### PID 与其他只读参数的接入

1. 找到控制器**实际使用**的增益。区分轴、位置环和速度环，按控制器实际定义注册 Kp、Ki、Kd，名称例如 `Pitch.Pos.Kp`、`Pitch.Vel.Ki`。可同时注册前馈和限幅参数。使用真实单位和工程已定义的上下限，禁止把默认值、目标值或未生效的候选值当作实测值。
2. 在第一次 `rm_rtt_poll` 前调用 `rm_rtt_register_param_f32`。参数依次为上下文地址、唯一的 16 位 ID、唯一名称、单位、长期有效的只读 float 指针、最小值和最大值。每项需要独立地址。检查负返回值。超过 24 项时与用户确认优先级，明确列出未注册项。
3. 若 PID 存在切换、并发更新或原类型不是 float，按工程已有同步方式把整组有效值复制到长期有效的 float 数组。注册前先填充一次，以后每次轮询**之前**更新。禁止强转不匹配的指针、把栈上临时变量交给 SDK 或向控制器回写。不要把寄存器、枚举或缺失量当作 PID。
4. 监视器点击“开始录制”后先建立录制边界，再发送一次 `GET_PARAMS`（0x88），载荷为 8 字节小端正整数录制编号。SDK 收到后读取当前值并返回 `RECORDING_SNAPSHOT`（0x0B），载荷是原编号加普通参数快照。使用回包的 MCU 时间作为采样时刻。无需重握手、写参或逐项打印日志。此操作不改变订阅或控制状态，也不持续跟踪增益。
5. 验收时在“运行日志”确认连接快照。用不同备注连续录制两次，在“历史回放”分别核对时间和数值。整次上电视图显示最近快照。未注册时应看到“未注册参数”。旧固件、断包或录制结束前未收到有效回包时保留日志，不能把前次值标为本次采样。协议升级需同步更新板端并按用户授权重新构建和部署。

## 4. 配置电脑端

在框架仓库根目录运行。需要 Python 3.11 或更新版本、uv、CMake 和可用的 C 编译器。不要将 `src` 加入 PYTHONPATH。下面的模拟命令只验证界面。

```sh
cmake -S . -B build -DBUILD_TESTING=ON
cmake --build build
ctest --test-dir build --output-on-failure --no-tests=error
uv sync --extra dev
uv run --extra dev pytest -q test
uv run rm-wireless-rtt-studio qt --transport sim --profile infantry
```

无显示环境运行 pytest 前设置 `QT_QPA_PLATFORM=offscreen`，桌面预览前清除。根据 `config/default_workbench.toml` 生成目标专用配置，不覆盖用户配置。下方命令以 `config/board.toml` 为生成后的文件名，实际执行时替换为真实路径。

- OpenOCD 核对接口、目标芯片配置、控制块地址、搜索范围、通道、端口和服务归属。默认 `auto_launch=false` 需要已有服务。先用 `openocd-command` 检查生成命令。J-Link 使用已配置相同通道的双向 TCP 服务，选择 `--transport jlink`。不要抢占正在调试的探针。
- 每块板、模拟和实车使用可区分的数据库路径。同一块板的 Qt 与 MCP 指向同一个文件。`storage.db_path` 相对于 TOML 所在目录解析。首次运行先启动 Qt 建表。MCP 使用本地只读数据库，不持有设备发送句柄。

```sh
uv run rm-wireless-rtt-studio openocd-command --config config/board.toml
uv run rm-wireless-rtt-studio qt --transport openocd --config config/board.toml
```

若需要 AI 诊断，在另一个终端执行 `uv run rm-wireless-rtt-studio mcp --config config/board.toml`，按配置连接 HTTP 服务，默认地址为 `http://127.0.0.1:8765/mcp`。使用 stdio 时由客户端启动进程，按其配置格式填写框架虚拟环境中可执行文件的绝对路径，参数为 `mcp --config 配置文件绝对路径 --mcp-transport stdio`。不要把机器专用路径提交到共享仓库。

## 5. 验收与交付

| 层级 | 通过依据 |
|---|---|
| 框架 | CTest、pytest 通过。覆盖分包、粘包、错误帧和旧写参命令。模拟界面能显示数据。 |
| 目标固件 | 用原工程命令重新编译并对比改前改后 RAM、Flash、栈预算。检查实际参与构建的源文件及链接映射，确认没有整定对象、写参或扫频符号。 |
| 板端联调 | 仅在授权和硬件具备时执行。核对板型、启动日志、时间递增、真实反馈及单位、按需订阅、断开重连、重启分段。上位机关闭或上行满时，检查原控制周期和保护行为。禁止用运动指令验证只读性。 |
| 记录与 AI | 填一个备注开始录制，停止后回放并导出 CSV。按备注查询，再按录制编号核对区间、样本和日志。对比两次实时读数，排除旧快照。 |

交付时列出实际修改的文件和调用点、字段映射、SDK 提交、构建与启动命令、配置文件路径、已通过与未验证项。回退时只撤销这次增加的构建引用、适配调用和专用文件，保留用户原改动及数据库。没有板卡时交付编译和模拟证据，明确写出实车待验项。

## 6. MCP 查询示例
1. `list_boot_sessions(limit=5)` → 获取最新 `session_uid` 与 `last_mcu_ms`
2. `get_vehicle_manifest(session_uid)` → 确认板型（`GIMBAL`/`CHASSIS`/`FULL`）、已注册电机与能力掩码
3. `summarize_fault_timeline(session_uid)` → 快速定位 `BOOT` / `GAP_EVENT` / `SHOOTER_JAM` / `SUPCAP_FAULT` / `MOTOR_OFFLINE`
4. `query_rtt_logs(session_uid, min_level="INFO", tag="gimbal")` → 检索桥接上来的固件日志
5. `inspect_context_around_time(mcu_ms, window_ms=500, session_uid=session_uid)` → 拉取异常前后 500 ms 的 `MOTOR_BATCH`、`SHOOTER`、`SUPCAP`、`REFEREE` 原始快照

### 按备注分析一次测试

先用新版 Qt 启动一次，在原数据库上自动补齐表和索引。MCP 与 Qt 必须指向同一数据库。MCP 只读，不能补表、改备注、改参数或启动扫频。AI 可在用户授权的工程内另行编辑源码。

1. 用 `list_recordings(keyword="小陀螺")` 搜索备注。备注可为空、可重名，按时间和编号确认记录。
2. 用 `get_recording(recording_id=...)` 读取会话、帧边界、关联扫频编号和 `recording_snapshot`。其中 `params` 按参数 ID 索引，`mcu_ms` 是采样时间。字段为 null 表示没有本次录制快照，空参数表表示板端未注册参数。`initial_parameters` 只代表录制前最近一次已知状态，不能替代本次回包。用该会话的 `get_vehicle_manifest` 查电机编号、参数名称、单位和范围。不要把默认参数当成已确认值。
3. 用 `get_parameter_history(recording_id=...)` 核对期间变化。用 `get_recent_faults(recording_id=...)` 找到异常及前后各 5 秒的建议时间范围。按录制过滤时超出录制范围的数据会被排除。需要看完整上下文时改用同一 session_uid。
4. 用 `query_telemetry(recording_id=..., kind="MOTOR_BATCH", motor_id=..., start_mcu_ms=..., end_mcu_ms=...)` 查实际数据。用 `get_channel_statistics(recording_id=..., kind="MOTOR_BATCH", motor_id=..., field="omega_rad_s")` 比较有效在线数据的样本数、极值、平均值和总体标准差。缺失反馈或目标时不要推算跟踪误差。
5. 用 `list_sweeps(session_uid=...)` 和 `get_sweep_data(sweep_id=..., limit=500, offset=0)` 读取原始采样与辨识、整定结果。只将 status 为 complete 的采集视为完整。整定建议不代表车端已生效。缺少结果时检查采集状态与整定是否结束。
6. 用 `get_live_status()` 查看最新提交的各类快照和主机接收年龄。采样停更时仍可能返回旧记录。比较两次查询的序号与时间，不能由单次查询判断车辆仍在线。

新增列表与原始数据工具的 limit 为 1 到 5000，offset 从 0 开始。按相同条件逐页读取，直至本页不足 limit。需要可重复的对比时优先选择已结束的录制，保留录制编号、会话和原始时间范围。
