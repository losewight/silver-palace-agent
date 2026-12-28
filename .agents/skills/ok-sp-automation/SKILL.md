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

> **权威源声明（Single Source of Truth）**：本文件（`D:\ok-sp\.agents\skills\ok-sp-automation\SKILL.md`）是 `ok-sp` 自动化调用、排障与二开的**唯一权威 Skill**（Workspace Priority #1）。全局副本 `%USERPROFILE%\.gemini\config\skills\ok-sp-automation\SKILL.md` 仅作重定向入口，不得维护分叉内容。

## 0. Operator Mandate & Pending-Record Gatekeeping（本项目核心约定）

本机 `ok-sp` 实例**完全由 Agent 直接使用与维护**，用户明确授权 Agent 负责全流程把关：

1. **待核验记录（Pending Records）把关规则 — 证据核验 + 单次告知**：
   - **严禁盲删、盲改或绕过** `configs/daily-pending*.json`、`estate-pending.txt` 或归档保护锁（`daily-pending-blocked-*.json` / `daily-pending-archiving-*.json`）。
   - 遇到任何 pending 记录时，Agent **自己先核查记录 JSON + 对应日志 + `final_screenshot` / 错误截图**：
     - **已证实未发生模糊领奖/扣费**（例如仅点击了入口导航键 `rep_entry` 打开「履迹」40 级突破页、全程零领奖输入）：由 Agent 直接通过受支持 CLI 归档并继续执行，简要记录核验依据：
       ```powershell
       & 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner archive-pending --file <file_name> --confirmed
       ```
     - **证据不足以证明是否已领奖/扣费**（如缺失截图的历史记录，或点击领奖键后未见回执）：**保留锁定不伪造归档**；若为 `blocks_all_inputs: false` 的分项锁（如 `achievement` / `reputation`），不阻断其他模块继续运行。
   - **只通知用户一次**：同一笔待核验记录在确认并告知用户**一次**后，后续轮次静默按作用域跳过/沿用判断，**不要反复弹窗追问或重复提醒用户手动处理**。
2. **明确授权下的执行与修复闭环**：
   - 用户下达“刷日常”“清体力”“刷某副本”“优化好再测”等明确指令时，Agent 直接完成预检、配置校验、启动、监控、结果核验与配置还原；无需在安全护栏已满足的中间步骤反复停下来索要确认。
   - 消耗开关（`允许消耗精力领奖`、`领取次数 > 0`）仍须匹配用户意图：未提及消费时保持免费模式；已明确授权“清体力/刷本/领奖”时，在 `dry_run` 校验通过后直接执行。
3. **不可省略的底层红线**：
   - 仅使用纯视觉识别 + 标准键鼠；严禁读内存、DLL 注入、改封包、削弱前台/F10 急停/窗口身份/遮挡核验。
   - 一次性任务默认传 `restore_configs_after=True`，避免永久覆盖用户原预设。

## 1. Environment & Tooling

- **Working Dir**: `D:\ok-sp`
- **Embedded Python**: `D:\ok-sp\python\python.exe` (Python 3.12 with `ok-script 3.0.26`, `mcp`, `cv2`, `onnxocr-ppocrv6`, `pywin32`, `openvino`)
- **Primary Interface (Preferred)**: MCP server `ok-sp` (`%USERPROFILE%\.gemini\config\mcp_servers\ok-sp-agent\server.py`):
  - Read-only: `oksp_status`, `oksp_catalog`, `oksp_get_config`, `oksp_read_logs`
  - Configure & Run: `oksp_configure`, `oksp_run_plan`, `oksp_poll_run`, `oksp_stop`
  - Live Dev & Debug (bridges `ok-script` native `LocalMcpServer`): `oksp_start_dev_runtime`, `oksp_live_screenshot`, `oksp_list_runtime_tasks`, `oksp_reload_tasks`, `oksp_run_code`
- **CLI Fallback** (PowerShell 5.1-safe `--json -` stdin or `--json-file` avoids quote stripping):
  ```powershell
  & 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner status
  & 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner catalog
  & 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner config-get
  '{"dungeon":"动机分析","rate":"双倍"}' | & 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner config-set --task TrainingTask --json - --dry-run
  ```

## 2. Standard Execution Workflow (Natural Language -> Verified Result)

### Step 1: Preflight (`oksp_status` + Stale MCP + Window Restore)
1. **Stale MCP Check**: Call `oksp_status()`. If `mcp_bridge.stale` is `true`, **OR `mcp_bridge` is missing, OR `ok_sp_version` lags disk code (`src/config.py`)**, the persistent MCP daemon is stale:
   - Tell the user once to restart the `ok-sp` MCP service in Antigravity.
   - Immediately fall back to fresh `D:\ok-sp\python\python.exe -X utf8 -m src.agent_bridge.runner ...` (or freshly imported `server.py` helper) for authoritative `status` / `pending` / `catalog` / `configure` / `poll`.
2. **Pending Gate**: Apply §0 rule (evidence-based check -> archive via `archive-pending --confirmed` if proven non-mutating, otherwise keep scoped lock & notify once; **never** bypass `blocks_all_inputs: true` locks).
3. **Single-Instance Gate**: If `oksp_processes` is non-empty, inspect whether it is alive and relevant before calling `oksp_stop`.
4. **Minimized Game Window Check**: Check `game_windows[0].minimized` and `client_width > 0`. If minimized (`client_width == 0`), `ok-sp` fails fast with `游戏窗口尚未绑定` (~6s); restore it inside the interactive desktop session first (`win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)` + wait 2s) before launching `ok-sp`.

### Step 2: Translate Natural Language into a Validated Plan
Call `oksp_catalog()` (compact overview) or `oksp_catalog(task="<任务名或别名>", verbose=True)` whenever unsure about exact dungeon names or field bounds.

| User Intent | Canonical Task | Key Overrides / Shorthands |
| :--- | :--- | :--- |
| 一键日常（地产/邮件/声望/成就/漫游/侦探行令） | `DailyUnifiedTask` | `城市地产`, `邮件`, `声望奖励`, `成就奖励`, `城中漫游/足迹`, `侦探行令`, `每日送礼`, `自动历练`（后接独立 `TrainingTask` 时设 `false`） |
| **一键日常 + 清空全部体力（推荐）** | `DailyUnifiedTask` | `all_dungeons: ["英雄的道路"]`, `允许消耗精力领奖: true`（自动开启 `自动历练` + `历练精力消耗: "全部消耗"` + `领取倍率: "自动选择"`，按 **60 优先、尾数 30 降单倍** 清到 `< 30`；不自动开消费开关） |
| 刷单个历练副本（固定倍率） | `TrainingTask` | `dungeon: "<副本名>"`, `rate: "单倍"\|"双倍"`（**不支持** `"自动选择"`）, `连续挑战上限（场）: N`, `本轮精力预算（0仅单场）: B`, `预留精力（0不预留）: R`, `允许消耗精力领奖: true` |
| 刷多个历练副本（队列） | `TrainingTask` | `queue: [{"dungeon": "动机分析", "rounds": 2}, {"dungeon": "资金筹集", "rounds": 1}]`, `rate: "单倍"\|"双倍"`, `本轮精力预算（0仅单场）: B`, `预留精力（0不预留）: R`, `允许消耗精力领奖: true` |
| 自动重案回顾（每周） | `WeeklyReviewTask` | `重案回顾精力消耗: "次数消耗"\|"全部消耗"`, `重案回顾阶段`, `永恒与瞬息次数`, `告别与焚毁次数` |
| 接管当前限时战斗 | `CombatTask` | `左键长按普攻`, `右键格挡（时缓中央化解提示）`, `Shift 闪避（时缓中央闪避提示）`, `大招 Q`, `技能 E` |
| 刷咖啡工坊 / 速清 | `CoffeeTask` / `CoffeeIdleTask` | `CoffeeTask`: `领取次数: 0..10`; `CoffeeIdleTask`: `消耗模式: "全部"\|"部分"`, `部分领取次数` |
| 刷红藤秘弈 | `VineTask` | `领取次数: 0..10`, `红藤出牌策略`, `两倍速出牌`, `快速连选多张牌`, `通关后进入下一关`, `总超时（秒）: 7200` |
| 刷希尔伯特旅馆（实验） | `HotelTask` | `旅馆层级`, `旅馆难度`, `自动续打下一难度`, `旅馆选牌策略`, `催化剂流派`, `优先牌名` |

**Quick Dungeon Reference** (always authoritative from `oksp_catalog()`):
- **日常筹备**：实战锻炼、动机分析、资金筹集
- **潜质探索**：燃烧实验、凝结实验、电激实验、重力实验、辐射实验、纯化实验、腐化实验（`腐化实验`需下翻，单次队列最多出现一处）
- **行装整顿**：狼王的狩猎、督察的管制、乱党的骚动、滚石的炮火
- **手法积累**：英雄的道路、护卫的刚韧、凶手的执意、亡者的谕示、救星的援手、证人的裁决
- **重案回顾**（永恒与瞬息）：需编队，**不可自动开战**。

**Multi-Task Chaining**:
- Combine multiple activities into **one** plan (`DailyUnifiedTask` + optional `TrainingTask` / `CoffeeTask` / `VineTask`), using `continue_on_error=True` when a pre-existing scoped pending lock (e.g. `achievement`) could mark `DailyUnifiedTask` as `uncertain` even though it finishes cleanly on main menu.
- If the user asks "刷日常 + 清体力 + 刷单个副本"，优先直接用单个 `DailyUnifiedTask` + `all_dungeons: ["<副本名>"]` + `允许消耗精力领奖: true`。

### Step 3: Dry-Run Cost Check
- For any step spending **精力** or **空闲行程**, run `oksp_configure(task, updates={...}, dry_run=True)` first (note param name is `updates`, not `overrides`).
- Confirm `warnings == []` (or expected reason), exact `diff`, and cost estimate.

### Step 4: Launch Detached & Monitor (Non-Blocking)
1. **Launch**:
   - Normal path (when MCP server is fresh): `oksp_run_plan(steps=[...], gui=False, enable_mcp=True, continue_on_error=True, restore_configs_after=True)`.
   - CLI fallback (when MCP server is stale or needs new `agent_bridge` features): **do NOT** spawn `pythonw.exe` via bare `Start-Process -Verb RunAs` inside `run_command` — the terminal Job Object reaps it on exit. Build the plan via `build_plan_file(...)`, then launch `D:\ok-sp\python\pythonw.exe D:\ok-sp\src\agent_bridge\runner.py run-plan --plan "<plan_path>" --mcp-port 8765` via a temporary elevated **Interactive Scheduled Task** (`New-ScheduledTaskPrincipal -UserId $realUser -LogonType Interactive -RunLevel Highest` -> `Start-ScheduledTask` -> immediate `Unregister-ScheduledTask`). If the game window was minimized, restore `hwnd` in that interactive session right before launching `pythonw.exe`.
   - Remind the user briefly: 游戏窗口将切到前台，运行期间请勿遮挡或操作键鼠，按住 **F10** 可急停。
2. **Event-Driven Callback Wait（优先，零定时轮询）**：
   - 无需再用原始的 `schedule(DurationSeconds=60)` 盲猜间隔！启动后立即用**内核事件回调**挂起等待，完成瞬间自动唤醒（`0% CPU`、`<1s` 延迟，并自动过滤 `FeatureSet:read_from_json ` 噪音）：
     ```powershell
     & 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner wait-run --run-id <rid> --timeout 600
     ```
     调用 `run_command` 时传 `WaitMsBeforeAsync=500, NotificationTimeoutSeconds=630`，然后直接结束回合等待系统自动回调通知。
   - 若仅做临时进度查看，才调 `oksp_poll_run(run_id=..., verbose=False)`。
   - 若不得不用 `schedule`（如脱离宿主启动无 PID 记录的异步任务），**同轮必须实际调用 `schedule(..., TimerCondition='never')`**。

### Step 5: Report & Visual Error Triage
- Summarize per-step outcomes concisely: duration, verified rounds/actions, stamina before -> after, headline, and whether original config was restored.
- **If any step stopped/failed**:
  1. Read `final_screenshot` and the newest `*_boxed.png` (and `*_original.png` if needed) via `read_file`.
  2. Inspect filtered logs (`oksp_poll_run` compact mode or `oksp_read_logs(exclude_noise=True)`).
  3. Identify the concrete root cause (e.g., new game UI state like the Lv.40 `前往突破任务` breakthrough screen, minimized window, or swallowed click), fix cleanly when authorized, verify via tests + live retest, and archive any visually-verified non-mutating pending record per §0.

## 3. Source-Code Extension & Verification (二开规范)

1. **Consult Living Manual**: Before editing `D:\ok-sp\src\`, read `D:\ok-sp\context\AI_CODEBASE_MANUAL.md`. After any structural change, local customization, or newly confirmed pitfall, update `AI_CODEBASE_MANUAL.md` per its §0 protocol.
2. **Live Dev Loop with Native `ok-script` MCP**:
   - `oksp_start_dev_runtime(gui=True, connect=False)` (or `keep_mcp_alive=True` on `oksp_run_plan`).
   - `oksp_live_screenshot()` -> `read_file(<png_path>)`.
   - `oksp_run_code("...")` for safe read-only OCR/template probes; `oksp_reload_tasks(task_ids=[...])` for hot reload.
3. **Mandatory Verification**:
   - After `agent_bridge` / `server.py` edits:
     ```powershell
     Set-Location 'D:\ok-sp'
     & 'D:\ok-sp\python\python.exe' -X utf8 -m unittest tests.test_agent_bridge tests.test_architecture tests.test_import_cycles tests.test_architecture_entries tests.test_platform_imports -v
     ```
   - After gameplay module edits (e.g., `menu_rewards.py`): run the matching unit test module (e.g., `tests.test_menu_rewards`) and verify on the real error/`final_screenshot` frame when available.
   - Clean up any temporary launcher scripts in `$env:TEMP` once done.
