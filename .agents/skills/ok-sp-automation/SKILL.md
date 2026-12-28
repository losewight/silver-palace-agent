---
name: ok-sp-automation
description: >-
  Authoritative project runbook to control, orchestrate, monitor, troubleshoot,
  and extend ok-sp (D:\ok-sp) for Silver Palace (白银之城) PC automation from
  natural-language user instructions. Activate whenever the user asks to farm,
  run dailies, clear stamina, grind training dungeons, play Coffee Workshop /
  RedVine / Hilbert Hotel, triage pending records, inspect run reports/errors,
  or modify/debug ok-sp source code.
---

# Silver Palace (`ok-sp`) Authoritative Project Skill

> **SSoT**：本文件是 `ok-sp` 自动化与二开的唯一权威 Skill；全局副本 `%USERPROFILE%\.gemini\config\skills\ok-sp-automation\SKILL.md` 仅作重定向存根。

## 0. Operator Mandate & Pending-Record Gatekeeping

本机 `ok-sp` 由 Agent 直接使用与维护，按以下规则全流程把关：

1. **待核验记录（证据核验 + 单次告知）**：
   - **严禁盲删、盲改或绕过** `configs/daily-pending*.json`、`estate-pending.txt` 及保护锁（`daily-pending-blocked-*.json` / `daily-pending-archiving-*.json`）。
   - 先核查 JSON + 日志 + `final_screenshot` / 错误截图：
     - **已证实未发生领奖/扣费**（如仅点入口键打开突破页、零领奖输入）：经受支持 CLI 归档：`& 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner archive-pending --file <file_name> --confirmed`。
     - **证据不足/结果不明**：**保留锁定不伪造归档**；`blocks_all_inputs: false` 分项锁不阻断其他模块。
   - 同一笔**只通知用户一次**，后续轮次静默沿用。
2. **授权闭环**：收到“刷日常/清体力/刷本/修好再测”后直接预检、校验、启动、监控、核验与还原；未提消费保持免费模式，已明确授权时 `dry_run` 通过后直接执行。
3. **底层红线**：仅纯视觉 + 标准键鼠；禁读内存、注入、改封包或削弱前台/F10/窗口身份/遮挡核验；默认 `restore_configs_after=True`。

## 1. Environment & Tooling

- `D:\ok-sp` · `D:\ok-sp\python\python.exe`（Py 3.12，`ok-script 3.0.26`、`mcp`、`cv2`、`onnxocr-ppocrv6`、`pywin32`、`openvino`）
- **MCP `ok-sp`**（首选）：`oksp_status` / `oksp_catalog` / `oksp_get_config` / `oksp_read_logs` / `oksp_configure` / `oksp_run_plan` / `oksp_poll_run` / `oksp_stop` / `oksp_start_dev_runtime` / `oksp_live_screenshot` / `oksp_list_runtime_tasks` / `oksp_reload_tasks` / `oksp_run_code`
- **CLI 回退**：见 [references/cli-fallback.md](references/cli-fallback.md)。

## 2. Standard 4-Step Workflow

### Step 1: Preflight（`oksp_status()`）
1. **Stale MCP Check**：若 `mcp_bridge.stale == true`、缺失 `mcp_bridge` 或 `ok_sp_version` 落后于 `src/config.py`，提醒用户重启 `ok-sp` MCP 服务一次，并立刻按 [references/cli-fallback.md](references/cli-fallback.md) 走新鲜 CLI。
2. **Pending Gate**：执行 §0；`blocks_all_inputs: true` 绝不绕过。
3. **Single-Instance & Window Check**：若 `oksp_processes` 非空先确认归属再决定是否 `oksp_stop`；若 `game_windows[0].minimized` 或 `client_width == 0`，先在交互式桌面恢复窗口（`SW_RESTORE`），否则启动 ~6s 后报 `游戏窗口尚未绑定`。

### Step 2: Plan（以 `oksp_catalog()` 为唯一权威源）
不要硬背副本名或字段边界——直接调用 `oksp_catalog()`（精简总览）或 `oksp_catalog(task="<任务或别名>", verbose=True)` 获取全部 **10** 个 `MANUAL_TASKS`、副本组与校验边界。常用映射：

| 用户意图 | 任务类 | 关键快捷项 / 提示 |
| :--- | :--- | :--- |
| 一键日常（含地产/地产协助/邮件/声望/成就/漫游/行令） | `DailyUnifiedTask` | 后接独立 `TrainingTask` 时显式设 `自动历练: false` |
| **一键日常 + 清空全部体力（推荐）** | `DailyUnifiedTask` | `all_dungeons: ["<副本名>"]`, `允许消耗精力领奖: true`（60 优先、尾数 30 降单倍） |
| 刷单个/队列历练（固定倍率） | `TrainingTask` | `dungeon` 或 `queue` + `rate: "单倍"\|"双倍"`（**不支持** `"自动选择"`） |
| 重案回顾 / 限时战斗 / 悬赏 / 狼人 | `WeeklyReviewTask` / `CombatTask` / `BountyTask` / `StreetHuntTask` | 参数查 `oksp_catalog(task=...)`；重案回顾需编队不可自动开战 |
| 咖啡工坊 / 速清 / 红藤秘弈 / 旅馆 | `CoffeeTask` / `CoffeeIdleTask` / `VineTask` / `HotelTask` | 消费开关、策略与层数查 `oksp_catalog(task=...)` |

多任务串联放入同一 `steps`，若存在不影响其他模块的既有分项锁可设 `continue_on_error=True`。

### Step 3: Dry-Run（消费步骤必做）
涉及消耗**精力**或**空闲行程**时先调 `oksp_configure(task, updates={...}, dry_run=True)`（参数名是 `updates`，非 `overrides`），核对 `warnings`、`diff` 与消耗估算。

### Step 4: Launch, Event Wait & Visual Triage
1. **启动**：新鲜 MCP 调 `oksp_run_plan(steps=[...], gui=False, enable_mcp=True, continue_on_error=True, restore_configs_after=True)`；陈旧 MCP 走 [references/cli-fallback.md](references/cli-fallback.md)（临时交互式计划任务，勿在 `run_command` 裸起 `pythonw.exe`）。提醒用户勿遮挡/动键鼠，按住 **F10** 急停。
2. **等待（事件驱动，零轮询）**：优先 fresh MCP `oksp_wait_run`（若已注册）或挂起 CLI：
   `& 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner wait-run --run-id <rid> --timeout 600`（`WaitMsBeforeAsync=500, NotificationTimeoutSeconds=630`，结束回合等回调）。中间查看才用 `oksp_poll_run(run_id=..., verbose=False)`；若需 `schedule` 兜底异步脱离任务，传 `TimerCondition='any'`（对齐全局规则 #5）。
3. **汇报与排障**：简报耗时、已核验动作、精力变化、配置是否还原。失败/停机必用 `read_file` 看 `final_screenshot` 与最新 `*_boxed.png` + `oksp_read_logs(exclude_noise=True)`；仅证实未领奖/扣费的锁按 §0 归档。

## 3. Source-Code Extension & Verification（二开）

1. **按需读索引**：改 `D:\ok-sp\src\` 前读 [context/AI_CODEBASE_MANUAL.md](../../../context/AI_CODEBASE_MANUAL.md)（≤12 KB 核心索引）；涉及跨模块/本机台账/历史时再经 `context/INDEX.md` 按需读分卷，并按手册 §0 同步更新。
2. **实时调试**：`oksp_start_dev_runtime(gui=True, connect=False)`（或 `keep_mcp_alive=True`）→ `oksp_live_screenshot()` → `oksp_run_code("...")` → `oksp_reload_tasks(...)`。
3. **必跑验证**：改 `agent_bridge` / `server.py` / 依赖后跑：
   ```powershell
   Set-Location 'D:\ok-sp'
   & 'D:\ok-sp\python\python.exe' -X utf8 -m unittest tests.test_agent_bridge tests.test_architecture tests.test_import_cycles tests.test_architecture_entries tests.test_platform_imports -v
   ```
   改玩法模块则加跑对应单测与真实错误帧复核，并清理 `$env:TEMP` 下临时启动脚本。
