---
name: ok-sp-automation
description: >-
  Single Source of Truth (SSoT) for operating and maintaining ok-sp
  Silver Palace (白银之城) PC automation. Covers daily natural-language usage,
  pending-record gatekeeping, live troubleshooting, upstream merges, architecture
  boundaries, testing, and template/doc maintenance. Activate for any ok-sp task.
---

# ok-sp 唯一权威文档（CLI-First · 使用与维护 · SSoT）

> **说明**：本文件是可选 Agent Skill 模板（适用于任何支持 Skill/指令文件的 Coding Agent）；工具无关的通用 CLI 指南见 [docs/agent-cli.md](../../../docs/agent-cli.md)。
>
> **SSoT 声明**：本文件（`.agents/skills/ok-sp-automation/SKILL.md`）是 `ok-sp` 仓库的**唯一权威文档**，统一覆盖**日常使用**与**项目维护**。
> 本项目提供 CLI-First 自动化入口与 Agent 协作规范：**CLI-First（单一仓库内 CLI，零外部 MCP、零 stale 缓存），由 AI Agent 按规范闭环操作与维护，用户用自然语言描述即可**。`AGENTS.md`、`CLAUDE.md`、`.github/copilot-instructions.md`、`context/*` 及全局存根均不构成第二套规范；**任何冲突一律以本文件为准**。

## 0. 运营授权、待核验与不可省略的底线

1. **纯本地实时循环 + Agent 闭环维护**：
   - 游戏运行中的实时决策、识图与键鼠控制**仅使用纯本地视觉与标准键鼠**（禁读内存、DLL 注入、改封包、绕过反作弊、实时调在线模型看帧）。
   - 停机复盘、终态截图/日志诊断、配置编排、源码修复、合并上游与回归测试由 AI Agent 闭环完成。
2. **输入安全护栏（不可削弱）**：保留窗口身份、前台与 16:9 尺寸校验、任务互斥租约、**F10** 最高优先级急停、失焦/异常松键与遮挡拒点；仅在已确认页面和唯一目标上输入，未知/冲突/遮挡时立即停按。
3. **异常自诊自修**：异常停机后**停止盲按**，由 AI Agent 读取日志与截图自行定位、修复代码并跑测试闭环。仅在需要登录/密码/验证码/真钱交易或待核验**证据不足**时找用户。
4. **待核验记录（证据核验 + 单次告知）**：
   - 严禁盲删、盲改或绕过 `configs/daily-pending*.json`、`configs/estate-pending.txt` 及保护锁（`daily-pending-blocked-*.json` / `daily-pending-archiving-*.json`）。
   - 先核查 JSON + 日志 + `final_screenshot` / 错误截图：
     - **已证实未发生领奖/扣费**（或已通过终态图证实动作已完成且锁为误报）：经受支持 CLI 归档并继续：
       `.\oksp.ps1 archive-pending --file <file_name> --confirmed`
     - **证据不足或结果不明**：**保留锁定不伪造归档**；`blocks_all_inputs: false` 的分项锁不阻断其他模块。
   - 同一笔记录**只通知用户一次**，后续轮次静默沿用结论。有效局内 `vine_shop` 属于 `_IN_GAME_SCOPES`，不阻断一键日常编排。
5. **自然语言授权与默认保护**：收到“刷日常/清体力/刷本/修好再测”后直接预检、校验、执行、监控与核验；未提消费保持免费模式，明确授权消费时先 `--dry-run` 或 `--max-energy <N>` 校验再执行；默认 `--restore-configs`（`True`）、`--continue-on-error`（`True`）、`--auto-launch`（`True`）。

## 1. 环境与 CLI 入口（基线：`v0.0.43+ / 8f2bb10` 选择性合入，14 个 `MANUAL_TASKS`）

- 工作目录：`<repo>`（仓库根目录）；**推荐使用 Python 3.12**（项目内嵌 `python\python.exe`、虚拟环境 `.venv\Scripts\python.exe`、或系统 `py -3.12` / `python` 均可）。**勿用 Python 3.14**（会在 `test_architecture` 报 `__conditional_annotations__` 伪错）。
- 统一入口：`.\oksp.ps1 <cmd>`（自动切 UTF-8 管道编码并调用 Python 3.12 `-X utf8 -m src.agent_bridge.runner`，按 `python\python.exe` → `.venv\Scripts\python.exe` → `py -3.12` → `python` 顺序回退）；外部 `ok-sp` MCP 已退役归档（本机历史备份）。

### 命令速查表

| 场景 | 命令（`.\oksp.ps1 ...`） |
| :--- | :--- |
| **极简预检（<800B）** | `.\oksp.ps1 status`（含历史报告/错图加 `--full`） |
| **任务与副本掉落目录** | `.\oksp.ps1 catalog --summary`（含 `training_drops` 与 `character_classes`；单任务 `--task <name> [--verbose]`） |
| **一键日常 + 清空体力** | `.\oksp.ps1 run daily --all-dungeons 英雄的道路 --spend-energy --timeout 1200` |
| **日常跳过/仅跑指定模块** | `.\oksp.ps1 run daily --skip "estate,assist" --all-dungeons 英雄的道路 --spend-energy` / `.\oksp.ps1 run daily --only roam --timeout 180` |
| **单本固定倍率刷历练** | `.\oksp.ps1 run training --dungeon 英雄的道路 --rate 2x --rounds 4 --spend-energy`（自动算预算 240、关 `use_goal`） |
| **消费预览 / 硬上限保护** | 加 `--dry-run` 只预检（日常自动带 `enabled_modules`）；或加 `--max-energy 240`（超限、有 `warnings` 或无上界 `全部消耗` 计划均直接拦截） |
| **多步串联（零转义 stdin）** | `'[{"task":"training","overrides":{"dungeon":"英雄的道路","rate":"2x","rounds":4,"spend_energy":true}},{"task":"daily","overrides":{"only_modules":["roam"],"timeout":180}}]' \| .\oksp.ps1 plan --stdin` |
| **日志检索（防爆上下文）** | `.\oksp.ps1 logs --run-id <rid> --lines 80 --max-chars 5000`（默认从 `created_at` 起算覆盖拉起期；支持 `--since`/`--until HH:MM:SS`、`--from-start`、`--grep <regex>`、`--source startup\|mcp-daemon`、`--raw`） |
| **归档已核验待核验锁** | `.\oksp.ps1 archive-pending --file <file_name> --confirmed` |
| **优雅停止 / 强停** | `.\oksp.ps1 stop [--run-id <rid>] [--force]` |
| **实时调试（dev）** | `dev start [--gui]` → `dev probe --code "..." [--capture]` → `dev screenshot [--region x,y,w,h]` → `dev reload [--tasks ...]` → `dev tasks` |

> **`dev probe` 约定**：`self` 为 `BaseTask`（常用 `self.frame`、`self.ocr()`、`get_task('<task_id>')`，其中 `<task_id>` 取自 `dev tasks`，如 `src.tasks.TrainingTask.TrainingTask`）。**最后一行表达式 `repr` 直接写入 `result`，且 `print()` 日志自动内联在 `log_tail`**（无需再单独 `read_file(run.log)`）；加 `--capture` 同轮顺手保存 `1280px WebP` 并返路径。

**高频任务注意点（`v0.0.41+` 基线）**：
- `run` 执行 `DailyUnifiedTask` / `TrainingTask` 时，若未显式传 `--spend-energy`（或在 `--set`/`--json` 中指定），默认强制关闭 `允许消耗精力领奖`（防误继承本地配置里的 `true`）；`--dry-run` 仅作预检始终返回退出码 `0`（以 JSON 的 `would_start` 判读是否放行），真实执行触发护栏时返回 `2`。
- `run` 和 `plan` 默认关闭原生 MCP（`--no-mcp`，每次冷启省 ~5s；需联调时传 `--mcp` 或 `--keep-mcp-alive`）；未显式传 `--wait-timeout` 时默认 `900s`，步骤内传了 `--timeout` 会自动抬高为 `max(900, sum(step timeouts) + 120)` 秒（上限 `7200s`）。
- `DailyUnifiedTask`：`仅显示当前危情等级所需材料` 默认 `True`（**会同步改游戏内设置且结束后不改回**）；传 `all_dungeons`/`dungeon` 时自动关闭 `按培养目标选副本`（`use_goal: false`）。
- `TrainingTask`：仅支持固定倍率 `1x`/`2x`（不支持 `auto`）；传 `rounds` 且未传 `budget` 时自动按倍率推算预算。
- `GatherTask` **仅前台运行**；`HotelTask` 的 `自动放支援技` 默认 `True`（连续 2 次未见能量下降自动退避），`自动续打下一难度` 默认 `False`。

## 2. 日常使用 3 步原子工作流（零忘等）

1. **Preflight**：跑 `.\oksp.ps1 status`（确认 `pending` 与 `oksp_processes`）+ 按需 `catalog --summary`（`training_drops` 直接查副本掉落，不必联网猜）。
2. **Launch + Wait（原子单命令，严禁拆步）**：
   - `run` 和 `plan` 默认 **`--wait` + `--auto-launch` + `--restore-configs` + `--continue-on-error`**（内置临时交互式最高权限计划任务脱离 Job Object；游戏未开时自动经隔离 `LauncherTask` 子进程拉起并进大世界）。
   - **直接以异步后台任务执行**：`run_command(..., WaitMsBeforeAsync=500, NotificationTimeoutSeconds=<wait_timeout+30>)`。结束后系统自动回调唤醒并回传紧凑终态 JSON（含 `1280px WebP` `final_screenshot` / `daily_modules` / `training_summary` / 错图路径），**结构上杜绝“忘挂 wait-run”**；全绿场景无需再补跑 `status` 或 `logs`。
   - 提醒用户勿遮挡游戏窗口/动键鼠，按住 **F10** 急停。
3. **复盘与排障**：`read_file` 核验 `final_screenshot` 时同步检查主菜单是否有因本轮升级新亮起的红点（如声望升级红点，可顺手提示或补跑 `--only reputation`）；终态非 `succeeded` 或需核对锁时，再结合最新 `*_boxed.png` + `.\oksp.ps1 logs --run-id <rid>` 排障；符合 §0.4 证据的锁经 `archive-pending --confirmed` 归档。

**常用日常模块别名**（`--only` / `--skip`）：`estate`、`assist`、`mail`、`reputation`、`achievement`、`roam`、`detective`、`gift`、`training`、`weekly`、`coffee`、`coffee_idle`、`vine`、`street`、`hotel`、`bounty`（亦支持中文原键名）。

## 3. 项目维护与二开规范

1. **按需读索引**：改 `src/` 前读 [context/AI_CODEBASE_MANUAL.md](../../../context/AI_CODEBASE_MANUAL.md)（≤12 KB 路由索引）；跨模块/台账/历史经 `context/INDEX.md` 按需读分卷并按 §0 同步更新。
2. **架构与边界**：动手前查 `docs/architecture.md` 与实际调用方。界面展示、任务编排、玩法判断、共享能力参数注入；禁公共核心反向导入新玩法、按任务名分支或加玩法专用开关；优先复用 `ok-script` 原生接口与 `run_combat`；旅馆独立于小地图；`src/agent_bridge/{catalog,config_manager,runner,dev_client,headless_stub}.py` 顶层禁导 `win32*`/`psutil`/`ok`/`PySide6`/`PIL`/`cv2`/`numpy`。
3. **模板与隐私纪律**：只保留并发布写入 `assets/templates.sha256` 的脱敏模板；严禁将整帧截图、录屏、日志、账号名、UID、密钥、个人 `configs/`、待核验记录、`reports/`、`screenshots/`、`cache/`、`python/` 提交进 Git。
4. **证据分层（诚实表述）**：严格区分「代码已实现 / 合成测试 / 录像回放 / 离屏界面测试 / 实机操作 / 到账证据」；不编造机制、模板、坐标或结果。
5. **必跑验证（使用 Python 3.12）**：
   ```powershell
   Set-Location <repo>
   $PY = 'python'  # Python 3.12：python\python.exe / .venv\Scripts\python.exe / py -3.12
   & $PY -S -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -v
   & $PY -X utf8 -m unittest tests.test_agent_bridge tests.test_platform_imports tests.test_distribution -v
   # 大改动 / 合并上游后全量并行回归
   & $PY -X utf8 tools/run_tests_parallel.py --jobs 6 --timeout 180
   ```
   合并上游前先打本地备份分支/标签，保持可回滚。
