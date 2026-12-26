# AGENTS.md — rm-wireless-rtt-studio 部署与多框架接入指南（面向 AI Coding Agents）

本文件面向任何接手、部署或集成 `rm-wireless-rtt-studio` 的 AI Agent（如 Antigravity、Codex、Claude Code、Cursor）。

## 1. 项目定位与硬边界

- **定位**：Windows 桌面端 RoboMaster 无线 RTT 全车监控、RAM 在线调参、无线扫频辨识/自动整定（复用子模块 `submodules/rm-gimbal-sil`）与只读 MCP 排错工作台。
- **严禁破坏的 5 条红线**：
  1. **只读子模块**：禁止修改 `submodules/rm-gimbal-sil/` 内的任何源码；保持 `git -C submodules/rm-gimbal-sil status --short` 为空。
  2. **纯 C99 零硬件依赖**：`mcu_sdk/` 必须通过 `-std=c99 -pedantic-errors`，禁止包含 `stm32*.h`、`main.h`、HAL 或 RTOS 头文件。
  3. **物理单位与真实响应**：角度 `rad`、角速度 `rad/s`、力矩 `N*m`、时间/延迟 `ms`；分别记录限幅前期望力矩 `tau_desired_nm` 与实际反馈 `tau_actual_nm`；严禁对辨识/评分/展示曲线做事后平滑；仿真与整定必须保留 `2 ms` 延迟与非零陀螺仪噪声。
  4. **仅 RAM 生效与断流归零**：禁止向单片机写入 Flash；扫频期间心跳超时 `200 ms` 或触及软限位必须当拍清零附加激励。
  5. **MCP 物理只读**：`src/app/mcp_server.py` 只能以 SQLite `mode=ro` + `PRAGMA query_only=ON` 访问本地时序库，严禁注入任何 `RttTransport` 发送句柄。

## 2. 一键环境部署与全量自检（Windows PowerShell）

其他 Agent 首次拉取仓库后，按以下顺序执行完整部署与验证（不要把 `src` 加入 `PYTHONPATH`，避免 `src/io` 遮蔽标准库 `io`）：

```powershell
# 1. 克隆（必须带 --recurse-submodules）
git clone --recurse-submodules https://github.com/TUT-TeamNirvana/rm-wireless-rtt-studio.git
Set-Location rm-wireless-rtt-studio

# 2. 编译并验证单片机侧严格 ISO C99 核心
$env:CMAKE_GENERATOR = "MinGW Makefiles"
cmake -S . -B build -G "MinGW Makefiles" -DBUILD_TESTING=ON -DCMAKE_C_STANDARD=99 -DCMAKE_C_STANDARD_REQUIRED=ON -DCMAKE_C_EXTENSIONS=OFF
cmake --build build
ctest --test-dir build --output-on-failure --no-tests=error

# 3. 安装 Python 依赖并运行全部 34 项无头自动化测试
$env:PYTHONDONTWRITEBYTECODE = "1"
uv sync --extra dev
uv pip check
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -q test

# 4. 清理无头环境变量后可启动桌面端虚拟演示
Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
uv run rm-wireless-rtt-studio qt --transport sim --profile infantry
```

**前置工具检查清单**：
- `git --version`、`uv --version`、`cmake --version`、`gcc --version`（MinGW-w64）、`mingw32-make --version`
- Python 3.12（`.python-version` 已指定，uv 自动管理）

## 3. 如何将 `mcu_sdk/` 自动接入任意 RM 电控框架

当用户要求把本项目的 RTT 回传调参模块集成到某台车的现有固件仓库（STM32F4/H7、裸机、FreeRTOS、C 或 C++ 框架）时，Agent 按以下 5 步执行：

1. **勘察目标固件**：
   - 找到构建系统（`CMakeLists.txt` / `Makefile` / Keil `.uvprojx` / CubeMX 工程）；
   - 找到 `main()` 初始化入口、1 kHz 主控周期函数、毫秒单调时钟函数（如 `HAL_GetTick()` 或 DWT 毫秒计）、电机状态结构体、裁判系统结构体、可调 PID 参数变量及已有 SEGGER RTT 源码。
2. **引入 `mcu_sdk/`**：
   - 将 `mcu_sdk/include/` 加入头文件路径；
   - 将以下 5 个 C99 源文件加入编译（编译选项启用 C99）：
     - `mcu_sdk/src/core/rm_rtt_core.c`
     - `mcu_sdk/src/core/rm_rtt_frame.c`
     - `mcu_sdk/src/core/rm_rtt_param.c`
     - `mcu_sdk/src/io/rm_rtt_bootbuf.c`
     - `mcu_sdk/src/io/rm_rtt_segger_io.c`
   - 若使用 SEGGER RTT，定义宏 `RM_RTT_USE_SEGGER`，并分配独占二进制通道（上行 `SEGGER_RTT_MODE_NO_BLOCK_SKIP`，建议 ≥ 4096 B；下行 ≥ 256 B；禁止与 `printf` 共用同一通道）。
3. **在 `main()` 最早期调用上电初始化**：
   - 调用 `rm_rtt_early_init(&link_ctx, boot_id, io_ops)`，立即开始带 `mcu_ms` 与 `seq` 的上电 0 ms 环形缓冲。
4. **在首次 `poll` 前注册全车清单（Manifest）**：
   - `rm_rtt_set_vehicle(...)`
   - 对每个电机调用 `rm_rtt_register_motor(...)`（单位必须转换为 `rad`、`rad/s`、`N*m`、`°C`）
   - 若有裁判系统，调用 `rm_rtt_register_referee(...)`
   - 对每个 RAM 可调参数调用 `rm_rtt_register_param_f32(...)` 并填写安全上下限 `[min_v, max_v]`
   - 若需无线扫频辨识整定，调用 `rm_rtt_bind_sweep_axis(...)`
5. **在 1 ms 控制循环中按顺序驱动**：
   - 先写入上一拍采样（`rm_rtt_record_sysid`，如处于扫频中）→ 调用 `rm_rtt_poll(&link_ctx, now_ms)` → 调用 `rm_rtt_step_sweep(...)` 并在激活时仅叠加一次附加激励 → 每 `20 ms` 调用 `rm_rtt_publish_telemetry(...)`。

## 4. 接入本地只读 MCP 服务（供 AI 辅助排查实车日志）

1. 先启动 Qt 工作台产生/更新 SQLite WAL 时序库（默认 `build/workbench.sqlite3`）：
   ```powershell
   uv run rm-wireless-rtt-studio qt
   ```
2. 按客户端类型选择其一挂载只读 MCP：
   - **Streamable HTTP**（需另开终端运行 `uv run rm-wireless-rtt-studio mcp`）：
     ```json
     {"mcpServers":{"rm-wireless-rtt-studio":{"url":"http://127.0.0.1:8765/mcp"}}}
     ```
   - **Stdio（推荐给 Antigravity / Claude Code / Cursor / Codex 自动拉起）**：
     ```json
     {
       "mcpServers": {
         "rm-wireless-rtt-studio": {
           "command": "uv",
           "args": ["--directory", "D:/Project/rm-wireless-rtt-studio", "run", "rm-wireless-rtt-studio", "mcp", "--mcp-transport", "stdio"]
         }
       }
     }
     ```
3. **标准 AI 排错调用顺序**：
   `list_boot_sessions` → `get_vehicle_manifest` → `summarize_fault_timeline` → `query_rtt_logs` → `inspect_context_around_time(mcu_ms, window_ms=500)`。
