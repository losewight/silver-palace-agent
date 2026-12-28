---
name: ok-sp-automation
description: >-
  Single Source of Truth (SSoT) for operating and maintaining ok-sp (D:\ok-sp)
  Silver Palace (白银之城) PC automation. Covers daily natural-language usage,
  pending-record gatekeeping, live troubleshooting, upstream merges, architecture
  boundaries, testing, and template/doc maintenance. Activate for any ok-sp task.
---

# ok-sp 唯一权威文档（使用与维护 · SSoT）

> **SSoT 声明**：本文件（`D:\ok-sp\.agents\skills\ok-sp-automation\SKILL.md`）是 `ok-sp`（`D:\ok-sp`）的**唯一权威文档**，统一覆盖**日常使用**（自然语言编排、执行、监控、排障、待核验处理）与**项目维护**（二开、合并上游、修 Bug、架构边界、测试、模板与文档同步）。
> 本项目**完全由大模型全权操作与维护，完全自动化，用户只用自然语言描述**（OK 原生界面仅为底层宿主与人工备用）。`AGENTS.md`、`CLAUDE.md`、`.github/copilot-instructions.md`、`context/*` 及全局存根 `%USERPROFILE%\.gemini\config\skills\ok-sp-automation\SKILL.md`、`%USERPROFILE%\.claude\skills\ok-sp-automation\SKILL.md` 均不构成第二套规范；**任何冲突一律以本文件为准**。

## 0. 运营授权、待核验与不可省略的底线

1. **纯本地实时循环 + 大模型闭环维护**：
   - 游戏运行中的实时决策、识图与键鼠控制**仅使用纯本地视觉与标准键鼠**（禁读内存、DLL 注入、改封包、绕过反作弊、实时调在线模型看帧）。
   - 停机复盘、终态截图/日志诊断、配置编排、源码修复、合并上游与回归测试由大模型全权闭环完成。
2. **输入安全护栏（不可削弱）**：保留窗口身份、前台与 16:9 尺寸校验、任务互斥租约、**F10** 最高优先级急停、失焦/异常松键与遮挡拒点；仅在已确认页面和唯一目标上输入，未知/冲突/遮挡时立即停按。
3. **异常自诊自修**：异常停机后**停止盲按**，由大模型读取日志与截图自行定位、修复代码并跑测试闭环。仅在需要登录/密码/验证码/真钱交易或待核验**证据不足**时找用户。
4. **待核验记录（证据核验 + 单次告知）**：
   - 严禁盲删、盲改或绕过 `configs/daily-pending*.json`、`configs/estate-pending.txt` 及保护锁（`daily-pending-blocked-*.json` / `daily-pending-archiving-*.json`）。
   - 先核查 JSON + 日志 + `final_screenshot` / 错误截图：
     - **已证实未发生领奖/扣费**（如仅点导航键打开突破页、零领奖输入）：经受支持 CLI 归档并继续：
       `& 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner archive-pending --file <file_name> --confirmed`
     - **证据不足或结果不明**：**保留锁定不伪造归档**；`blocks_all_inputs: false` 的分项锁不阻断其他模块。
   - 同一笔记录**只通知用户一次**，后续轮次静默沿用结论。
   - 上游 `#618/#625` 起，有效局内 `vine_shop` 属于 `_IN_GAME_SCOPES`，不阻断一键日常编排，由 `VineTask` 局内持有/归档（勿盲删）。
5. **自然语言授权与默认保护**：收到“刷日常/清体力/刷本/修好再测”后直接预检、校验、执行、监控与核验；未提消费保持免费模式，已明确授权消费时先 `dry_run` 校验再执行；不得未经授权买资源或升级地产；默认 `restore_configs_after=True`。

## 1. 环境与工具（基线：`v0.0.41+ / 3491e58`，11 个 `MANUAL_TASKS`）

- 工作目录：`D:\ok-sp`；**必须使用项目内嵌 Python**：`D:\ok-sp\python\python.exe`（3.12.10，含 `ok-script 3.0.26`、`mcp`、`cv2`、`onnxocr-ppocrv6`、`pywin32`、`openvino`）。勿用系统 `py -3`（3.14.4 会在 `test_architecture` 报 `__conditional_annotations__` 伪错）。
- **MCP `ok-sp`**（首选）：`oksp_status` / `oksp_catalog` / `oksp_get_config` / `oksp_read_logs` / `oksp_configure` / `oksp_run_plan` / `oksp_poll_run` / `oksp_wait_run` / `oksp_stop` / `oksp_start_dev_runtime` / `oksp_live_screenshot` / `oksp_list_runtime_tasks` / `oksp_reload_tasks` / `oksp_run_code`。
- **CLI 回退**（MCP 陈旧或受限时必读）：[references/cli-fallback.md](references/cli-fallback.md)。

## 2. 日常使用 4 步工作流

### Step 1: Preflight（`oksp_status()`）
1. **Stale MCP 检查**：若 `mcp_bridge.stale == true`、缺 `mcp_bridge` 或 `ok_sp_version` 落后于 `src/config.py`，提醒用户重启 `ok-sp` MCP 一次，并立即按 [references/cli-fallback.md](references/cli-fallback.md) 走新鲜 CLI。
2. **待核验门禁**：按 §0.4 处理；`blocks_all_inputs: true` 绝不绕过。
3. **单实例与窗口检查**：`oksp_processes` 非空先确认归属再决定是否 `oksp_stop`；`game_windows[0].minimized` 或 `client_width == 0` 时先在交互式桌面 `SW_RESTORE` 恢复窗口。

### Step 2: Plan（以 `oksp_catalog()` 为实时源）
不要硬背副本名或字段边界，直接调 `oksp_catalog()` 或 `oksp_catalog(task="<任务或别名>", verbose=True)` 获取全部 **11** 个 `MANUAL_TASKS`：

| 用户意图 | 任务类 | 关键提示 / 新基线注意事项 |
| :--- | :--- | :--- |
| 一键日常（地产/协助/邮件/声望/成就/漫游/行令） | `DailyUnifiedTask` | 后接独立 `TrainingTask` 时设 `自动历练: false` |
| **一键日常 + 清空全部体力（推荐）** | `DailyUnifiedTask` | `all_dungeons: ["<副本名>"]`, `允许消耗精力领奖: true`（60 优先、尾数 30）；**注意**：`按培养目标选副本` 默认 `True`，`仅显示当前危情等级所需材料` 默认 `True`（**会同步修改游戏内设置且结束后不改回**）；指定副本刷本时须确保 `按培养目标选副本: false` |
| 刷单本 / 队列历练（固定倍率） | `TrainingTask` | `dungeon` 或 `queue` + `rate: "单倍"\|"双倍"`（**不支持** `"自动选择"`） |
| 重案回顾 / 限时战斗 / 悬赏 / 狼人 | `WeeklyReviewTask` / `CombatTask` / `BountyTask` / `StreetHuntTask` | `WeeklyReviewTask` 含独立战斗开关（`attack/parry/dodge/finish`）；`BountyTask`/`StreetHuntTask` 含 `minimap_lock` 开关 |
| 自动采集（实验） | `GatherTask` | **仅前台运行**（不支持子会话），自录路线沿途捡材料；含 `采集路线`、`起点巡逻点`、`录一条新路线`、`轮数`、`minimap_lock` 开关 |
| 咖啡工坊 / 速清 / 红藤秘弈 / 旅馆 | `CoffeeTask` / `CoffeeIdleTask` / `VineTask` / `HotelTask` | `HotelTask`：`自动放支援技` 默认 `True`（轮盘连续 2 次未见能量下降该房间自动停用退避），`'大招 Q'`/`'技能 E'` 已开放，`自动续打下一难度` 默认 `False`；`VineTask`：含 `MC`/`E_s`/`高分稳过`、`快速连选多张牌` 与 `#618` 商店作用域 |

多任务串联放入同一 `steps`；有互不影响的分项锁时可设 `continue_on_error=True`。

### Step 3: Dry-Run（消费步骤必做）
消耗**精力**或**空闲行程**前先调 `oksp_configure(task, updates={...}, dry_run=True)`（参数名 `updates`，非 `overrides`），核对 `warnings`、`diff` 与消耗估算。

### Step 4: 启动、事件等待与视觉复盘
1. **启动**：新鲜 MCP 调 `oksp_run_plan(steps=[...], gui=False, enable_mcp=True, continue_on_error=True, restore_configs_after=True)`；陈旧 MCP 走 [references/cli-fallback.md](references/cli-fallback.md)（临时交互式计划任务，勿在 `run_command` 裸起 `pythonw.exe`）。提醒用户勿遮挡/动键鼠，按住 **F10** 急停。
2. **等待（零轮询）**：优先 `oksp_wait_run` 或挂起 CLI：`& 'D:\ok-sp\python\python.exe' -X utf8 -m src.agent_bridge.runner wait-run --run-id <rid> --timeout 600`（`WaitMsBeforeAsync=500, NotificationTimeoutSeconds=630`）；需 `schedule` 兜底异步脱离任务时传 `TimerCondition='any'`。
3. **汇报与排障**：简报耗时、已核验动作、精力变化与配置还原情况；失败/停机必用 `read_file` 看 `final_screenshot` 与最新 `*_boxed.png` + `oksp_read_logs(exclude_noise=True)`；符合 §0.4 未领奖/未扣费证据的锁自动归档。

## 3. 项目维护与二开规范

1. **按需读索引**：改 `D:\ok-sp\src\` 前读 [context/AI_CODEBASE_MANUAL.md](../../../context/AI_CODEBASE_MANUAL.md)（≤12 KB 路由索引）；跨模块/台账/历史再经 `context/INDEX.md` 按需读分卷并按 §0 同步更新（纯技术笔记，不复写本文件规则）。
2. **架构与边界**：动手前查 `docs/architecture.md` 与实际调用方。界面展示、任务编排、玩法判断、共享能力参数注入；禁公共核心反向导入新玩法、按任务名分支或加玩法专用开关；优先复用 `ok-script` 原生接口与 `run_combat`；旅馆独立于小地图；工坊插件安装与纯数据导入分离；保留旧命令行语义。
3. **实时调试**：`oksp_start_dev_runtime(gui=True, connect=False)`（或 `keep_mcp_alive=True`）→ `oksp_live_screenshot()` → `oksp_run_code("...")` → `oksp_reload_tasks(...)`。
4. **模板与隐私纪律**：只保留并发布已核对且写入 `assets/templates.sha256` 的脱敏识别模板（同步清单校验）；严禁将整帧截图、录屏、日志、账号名、UID、密钥、个人 `configs/`、待核验记录、`reports/`、`screenshots/`、`cache/`、`python/` 提交进 Git 或发布包。
5. **证据分层（诚实表述）**：严格区分「代码已实现 / 合成测试 / 录像回放 / 离屏界面测试 / 实机操作 / 到账证据」。按键意图、图标变暗、过场动画或模拟回执均**不能**证明实机成功/到账；不编造机制、模板、坐标或结果。
6. **必跑验证（使用项目 Python 3.12.10）**：
   ```powershell
   Set-Location 'D:\ok-sp'
   $PY = 'D:\ok-sp\python\python.exe'
   # 架构与入口冷启动自检（改依赖/公共边界/agent_bridge 必跑）
   & $PY -S -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -v
   & $PY -X utf8 -m unittest tests.test_agent_bridge tests.test_platform_imports -v
   # 大改动 / 合并上游后全量并行回归
   & $PY -X utf8 tools/run_tests_parallel.py --jobs 6 --timeout 180
   ```
   改玩法模块加跑对应单测并清理 `$env:TEMP` 临时启动脚本；合并上游前先打 `backup/*` 分支与标签，保持可回滚。
