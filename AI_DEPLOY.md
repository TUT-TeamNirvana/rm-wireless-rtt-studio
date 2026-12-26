# AI_DEPLOY.md — `rm-wireless-rtt-studio` AI Agent 一键部署、接入与 MCP 联调手册

本文件面向接手或部署 `rm-wireless-rtt-studio` 的 AI Coding Agent（Antigravity / Codex / Claude Code / Cursor），提供**零踩坑**的端到端部署、固件接入、EXE 打包与只读 MCP 联调标准操作步骤。

---

## 1. 核心特性与协议能力（v1 扩展）

- **板型声明（`rm_rtt_board_role_t`）**：MCU 握手（`MSG_MANIFEST` `flags.bit2`）声明 `GIMBAL`（云台板）/ `CHASSIS`（底盘板）/ `FULL`（全车板），上位机自动隐藏无关页签与面板，零滚动一屏全览。
- **单电机 + 数据流级按需订阅（`MSG_CMD_SET_SUBSCRIPTION = 0x87`）**：上位机取消勾选任意单个电机或消息流（`MOTORS / ANGLES / SHOOTER / SUPCAP / REFEREE / HEALTH / LOGS`）后，**MCU 端真实跳过打包与发送（0 字节）**，显著降低无线 DAPLink RTT 带宽占用、防止断流。
- **发射机构与超级电容专属遥测**：
  - `MSG_SHOOTER = 9`（40 B）：左右摩擦轮目标/实测转速、到速标志、拨弹速度/电流、卡弹状态（正常/退弹/稳定等待/故障）与累计次数、热量/上限、单连发模式、使能/开火许可。
  - `MSG_SUPCAP = 10`（30 B）：超电在线/DCDC/Boost/状态机/故障位、剩余电量%、底盘实测功率、裁判上限、动态功率上限、缓冲能量。
- **统一运行日志桥接**：固件 `LOGINFO / LOGWARNING / LOGERROR` 经 CCMRAM 环形队列桥接到 `rm_rtt_log()`，前端「运行日志」页按 `[tag]` 彩色逐行展示，AI 可通过 MCP `query_rtt_logs` 直接检索。
- **零后台一键 EXE**：`OpenOcdTransport` 支持 `auto_launch = true`（Windows 下无黑窗拉起 OpenOCD、复用已有 9090、关闭窗口自动释放探针）。

---

## 2. 一键环境部署与全量自检（Windows PowerShell）

> 注意：**不要**把 `src/` 加入 `PYTHONPATH`（会遮蔽 Python 标准库 `io`）；**禁止修改**只读子模块 `submodules/rm-gimbal-sil`。

```powershell
# 1. 拉取仓库（整定需要 --recurse-submodules）
git clone --recurse-submodules https://github.com/TUT-TeamNirvana/rm-wireless-rtt-studio.git
Set-Location rm-wireless-rtt-studio

# 2. 编译并运行 MCU SDK 严格 ISO C99 单元测试
$env:CMAKE_GENERATOR = "MinGW Makefiles"
cmake -S . -B build -G "MinGW Makefiles" -DBUILD_TESTING=ON `
  -DCMAKE_C_STANDARD=99 -DCMAKE_C_STANDARD_REQUIRED=ON -DCMAKE_C_EXTENSIONS=OFF
cmake --build build
ctest --test-dir build --output-on-failure --no-tests=error

# 3. 安装 Python 依赖并运行全部无头自动化测试
$env:PYTHONDONTWRITEBYTECODE = "1"
uv sync --extra dev
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -q test

# 4. 启动本地桌面仿真预览（支持 infantry / gimbal / chassis / joint）
Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
uv run rm-wireless-rtt-studio qt --transport sim --profile gimbal
```

---

## 3. 将 `mcu_sdk/` 接入任意 STM32 RM 固件（5 步标准流程）

### Step 1：加入构建系统
在 `CMakeLists.txt`（或 Makefile / Keil）中加入：
- 头文件目录：`mcu_sdk/include` 与项目原有 SEGGER RTT 头文件目录；
- 宏定义：`RM_RTT_USE_SEGGER`；
- 比赛固件仅接入以下 4 个纯 C99 源文件，保留同目录 rm_rtt_internal.h。整定工程单独构建，见 [tuning/README.md](tuning/README.md)：
  - `mcu_sdk/src/core/rm_rtt_core.c`
  - `mcu_sdk/src/core/rm_rtt_frame.c`
  - `mcu_sdk/src/io/rm_rtt_bootbuf.c`
  - `mcu_sdk/src/io/rm_rtt_segger_io.c`

### Step 2：分配独占二进制通道并声明板型
建议将 `rm_rtt_t` 和 FreeRTOS 栈放入 `.ccmram`（STM32F4），使用独占通道 1（上行 ≥ 4096 B，下行 ≥ 512 B，`SEGGER_RTT_MODE_NO_BLOCK_SKIP`）：

```c
static rm_rtt_t link_ctx __attribute__((section(".ccmram")));
static char up[4096], down[512];
static rm_rtt_segger_io_t adapter = {1};

SEGGER_RTT_ConfigUpBuffer(1, "Studio", up, sizeof(up), SEGGER_RTT_MODE_NO_BLOCK_SKIP);
SEGGER_RTT_ConfigDownBuffer(1, "Studio", down, sizeof(down), SEGGER_RTT_MODE_NO_BLOCK_SKIP);
rm_rtt_early_init(&link_ctx, (uint16_t)(DWT->CYCCNT ^ SysTick->VAL), rm_rtt_segger_io(&adapter));
rm_rtt_set_vehicle(&link_ctx, "Sentry Gimbal");
rm_rtt_set_board_role(&link_ctx, RM_RTT_BOARD_GIMBAL); /* 或 RM_RTT_BOARD_CHASSIS / RM_RTT_BOARD_FULL */
```

### Step 3：注册电机与专属模块
- **云台板**：`rm_rtt_register_motor(...)` 注册云台三轴 + 摩擦轮/拨弹盘，并调用 `rm_rtt_register_shooter(&link_ctx, &shooter_sample)`。若附带角度对比数组 `link_ctx.angles = angles`，**数组长度必须与注册电机总数一致**（发射电机 `source = RM_ANGLE_INACTIVE`）。
- **底盘板**：`rm_rtt_register_motor(...)` 注册四轮，调用 `rm_rtt_register_referee(&link_ctx, &referee)` 与 `rm_rtt_register_supcap(&link_ctx, &supcap_sample)`。

### Step 4：线程安全桥接 `LOGINFO / LOGWARNING / LOGERROR`
不要在业务任务直接调 `rm_rtt_log()`（`rm_rtt_t` 必须由单一任务串行操作）。推荐模式：
- 在 `bsp_log.h` 中将 `LOGINFO/LOGWARNING/LOGERROR` 宏路由到 `StudioRttLogPush(level, fmt, ...)`；
- `StudioRttLogPush()` 用 `vsnprintf` 格式化并提取行首 `[tag]`，短关中断写入 `.ccmram` 32 槽环形队列；
- `StudioTask` 每 5 ms 先 `rm_rtt_poll(&link_ctx, now)`，再批量出队调 `rm_rtt_log()`（自动受上位机「运行日志」订阅开关控制）。

### Step 5：20 ms 周期发布遥测
```c
if (link_ctx.announced && link_ctx.heartbeat_seen &&
    now - link_ctx.last_heartbeat_ms <= RM_RTT_HEARTBEAT_TIMEOUT_MS &&
    now - previous >= 20U) {
    previous = now;
    ReadBoard(); /* 填充采样并过滤 NaN/Inf */
    rm_rtt_publish_telemetry(&link_ctx, now, NULL);
}
```

---

## 4. 一键打包带 RM 图标的独立 `RM-RTT-Studio.exe`

因为 `pyproject.toml` 使用 Hatchling 将 `src/` 映射为 `rm_rtt_workbench`，用 PyInstaller 打包时需先将 `src/` 暂存到 `build/pyi-pkg/rm_rtt_workbench`：

```powershell
# 1. 安装打包依赖（仅开发机需要）
uv pip install --python .venv/Scripts/python.exe pyinstaller pillow

# 2. 暂存包目录与入口
$root = (Get-Location).Path
$pkg = Join-Path $root "build\pyi-pkg\rm_rtt_workbench"
if (Test-Path $pkg) { Remove-Item -Recurse -Force $pkg }
New-Item -ItemType Directory -Force -Path $pkg | Out-Null
Copy-Item -Recurse -Force (Join-Path $root "src\*") $pkg
Set-Content -Path (Join-Path $root "build\pyi_entry.py") -Encoding utf8 -Value @"
from multiprocessing import freeze_support
from rm_rtt_workbench.app.__main__ import main

if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
"@

# 3. 打包单文件无黑窗 EXE（自动内嵌 sentry_workbench.toml 与 RM 图标）
& .venv/Scripts/pyinstaller.exe `
  --noconfirm --clean --onefile --windowed `
  --name "RM-RTT-Studio" `
  --icon "$root\config\rm_studio.ico" `
  --paths "$root\build\pyi-pkg" `
  --add-data "$root\config\sentry_workbench.toml;config" `
  --add-data "$root\config\default_workbench.toml;config" `
  --add-data "$root\config\rm_studio.ico;config" `
  --distpath "$root\dist" `
  --workpath "$root\build\pyi-work" `
  --specpath "$root\build\pyi-spec" `
  --collect-submodules "rm_rtt_workbench" `
  "$root\build\pyi_entry.py"
```

生成的 `dist/RM-RTT-Studio.exe` **直接双击即可自动无黑窗拉起 OpenOCD 连接实车**，关闭窗口自动释放探针；传参 `qt --transport sim --profile gimbal` 可进入离线仿真。

> 如需更换探针序列号或 OpenOCD 路径，在 `RM-RTT-Studio.exe` 同级目录放置 `config/sentry_workbench.toml` 即可覆盖内置默认配置，无需重打包。

---

## 5. 挂载只读 MCP 供 AI 实时诊断真车

### Stdio 配置（推荐给 Antigravity / Claude Code / Codex / Cursor）

```json
{
  "mcpServers": {
    "rm-wireless-rtt-studio": {
      "command": "D:/Project/mpc-world-yaw-control/tools/rm-wireless-rtt-studio/.venv/Scripts/rm-wireless-rtt-studio.exe",
      "args": [
        "mcp",
        "--config", "D:/Project/mpc-world-yaw-control/tools/rm-wireless-rtt-studio/config/sentry_workbench.toml",
        "--mcp-transport", "stdio"
      ]
    }
  }
}
```

### AI 标准排错调用链
1. `list_boot_sessions(limit=5)` → 获取最新 `session_uid` 与 `last_mcu_ms`
2. `get_vehicle_manifest(session_uid)` → 确认板型（`GIMBAL`/`CHASSIS`/`FULL`）、已注册电机与能力掩码
3. `summarize_fault_timeline(session_uid)` → 快速定位 `BOOT` / `GAP_EVENT` / `SHOOTER_JAM` / `SUPCAP_FAULT` / `MOTOR_OFFLINE`
4. `query_rtt_logs(session_uid, min_level="INFO", tag="gimbal")` → 检索桥接上来的固件日志
5. `inspect_context_around_time(mcu_ms, window_ms=500, session_uid=session_uid)` → 拉取异常前后 500 ms 的 `MOTOR_BATCH`、`SHOOTER`、`SUPCAP`、`REFEREE` 原始快照

### 按备注分析一次测试

先用新版 Qt 启动一次，在原数据库上自动补齐表和索引。MCP 与 Qt 必须指向同一数据库。MCP 只读，不能补表、改备注、改参数或启动扫频。AI 可在用户授权的工程内另行编辑源码。

1. 用 `list_recordings(keyword="小陀螺")` 搜索备注。备注可为空、可重名，按时间和编号确认记录。
2. 用 `get_recording(recording_id=...)` 读取会话、帧边界、初始已确认参数和关联扫频编号。用该会话的 `get_vehicle_manifest` 查电机编号、参数名称、单位和范围。不要把默认参数当成已确认值。
3. 用 `get_parameter_history(recording_id=...)` 核对期间变化。用 `get_recent_faults(recording_id=...)` 找到异常及前后各 5 秒的建议时间范围。按录制过滤时超出录制范围的数据会被排除。需要看完整上下文时改用同一 session_uid。
4. 用 `query_telemetry(recording_id=..., kind="MOTOR_BATCH", motor_id=..., start_mcu_ms=..., end_mcu_ms=...)` 查实际数据。用 `get_channel_statistics(recording_id=..., kind="MOTOR_BATCH", motor_id=..., field="omega_rad_s")` 比较有效在线数据的样本数、极值、平均值和总体标准差。缺失反馈或目标时不要推算跟踪误差。
5. 用 `list_sweeps(session_uid=...)` 和 `get_sweep_data(sweep_id=..., limit=500, offset=0)` 读取原始采样与辨识、整定结果。只将 status 为 complete 的采集视为完整。整定建议不代表车端已生效。缺少结果时检查采集状态与整定是否结束。
6. 用 `get_live_status()` 查看最新提交的各类快照和主机接收年龄。采样停更时仍可能返回旧记录。比较两次查询的序号与时间，不能由单次查询判断车辆仍在线。

新增列表与原始数据工具的 limit 为 1 到 5000，offset 从 0 开始。按相同条件逐页读取，直至本页不足 limit。需要可重复的对比时优先选择已结束的录制，保留录制编号、会话和原始时间范围。
