# ok-sp 架构分层、调用链与全仓模块地图（按需阅读）

> 从精简后的 [AI_CODEBASE_MANUAL.md](AI_CODEBASE_MANUAL.md) 拆出；仅在跨模块定位或修改公共边界时按需阅读。架构边界与依赖禁令见 [docs/architecture.md](../docs/architecture.md)。

## 1. 架构分层原则

`ok-sp` 严格分离 **「纯视觉识别 / 决策」与「受护栏保护的输入派发」**：

1. **识别与决策层（纯函数/无副作用）**：`estate_reader.py`、`vine_engine/*`、`hotel_{entry,door,cards,roster,strategy,special}.py`、`training_{catalog,level,combat_nav,queue}.py`、`roam_paging.py`、`char_recog.py`、`exploration/*`——输入归一化 `1920×1080` BGR 帧或状态，仅输出下一步意图。
2. **协议与编排层（`src/daily_flow/`）**：`contracts.py` 定义 `EvidenceLevel` / `ModuleStatus` / `ActionPlan` / `ModuleResult`；`DailyOrchestrator` 串联模块、恢复与交接；`ActionGateway` 是唯一动作提交点。
3. **安全护栏层**：四大守门员——`WindowLeaseManager`（单飞互斥）、`ActionJournal`（提交前 fsync 落盘待核验）、`FrameGate`（拒收旧帧/共用内存帧/分辨率突变）、`LiveInput` / `EstateInput`（F10 + 身份 + 前台/遮挡核验）。
4. **入口与外部桥接层**：`main.py`（GUI/CLI）、`src/tasks/*.py`（14 大 `MANUAL_TASKS`）、`src/agent_bridge/*`（自然语言编排 + CLI 对接）。

## 2. 四条核心调用链

### A. 启动与连接链
```text
GUI 启动:    main.py -> windows.game_config() -> create_app() -> OK(config).start()
             └─ windows.install_game_start() -> _start_game_device()（官方启动器校验 + WGC 稳定等待）

CLI 任务:    main.py -t <Task|LegacyNum> [--headless] [--mcp]
             -> resolve_task_args()（保留旧编号映射，拒绝已下线 -t 2 独立地产 / -t 5 骑术）
             -> ensure_task_admin()（非管理员则 UAC 提权并等待退出码）
             -> launcher.connect_task() -> TaskExecutor._prepare_task_for_run -> focus_game() -> enter_game()

Agent 编排:  .\oksp.ps1 run/plan (默认 --wait --auto-launch --restore-configs)
             -> 预检 pending/进程/max_energy -> build_plan_file()
             -> 临时提权交互式计划任务拉起 pythonw.exe runner.py run-plan --plan <json>
             -> 游戏未开时隔离 LauncherTask 子进程拉起 -> 注册 AgentPlanTask -> 子 BaseTask
             -> 报告/终态图 -> finally 还原 -> wait_for_run 内核事件回传紧凑终态 JSON
```

### B. 动作提交与四大安全护栏链
```text
Module 决策 -> ActionGateway.dispatch(ActionPlan, lease, driver, observe_fresh, target_ok)
  ├─ 1. WindowLease.assert_valid()         # 进程内非阻塞单飞锁
  ├─ 2. ActionJournal.assert_clear()       # 存在未核验/保护记录即硬拒（Fail-Closed）
  ├─ 3. observe_fresh() -> FrameGate       # 拒绝同一对象/共用内存视图/非递增时间戳/布局变化
  ├─ 4. target_ok(view, boxes)             # 同帧确认目标唯一且属于 expected_page
  ├─ 5. mutating=True -> journal.begin()   # 动作前 fsync 落盘待核验记录
  ├─ 6. driver.send() / click_client()     # F10、身份、前台、光标、遮挡核验
  └─ 7. 动作后新帧核验: 成功 -> confirm/unlink；失败/不明 -> 保留 pending 并停止
```

### C. 一键日常编排链（`DailyUnifiedTask`）
```text
DailyUnifiedTask.run()
  -> build_modules(): [EstateModule, EstateAssistModule, MailModule, (可选 DailyTraining), RoamModule, DetectiveModule]
  -> DailyOrchestrator.run()
     ├─ 严格布尔/超时配置校验
     ├─ 逐模块 _run_resumable()：hard_stop 立即终止；WindowTemporarilyBlocked 最多恢复 2 次；
     │   has_pending()/UNCERTAIN 停止后续模块；地产与协助支持单趟开页与菜单直交接
     └─ DailyReport.save() -> reports/daily/YYYY-MM-DD-<id>.json
```

### D. 14 大对外手动任务（`src/task_registry.py:57-71` / `src/config.py:MANUAL_TASKS`）
| 任务类 | 分组 | 旧编号 | 说明（实时字段以 `.\oksp.ps1 catalog` 为准） |
| :--- | :--- | :---: | :--- |
| `DailyUnifiedTask` | 日常 | `-t 1`（原普通入口） | 一键日常（含地产/协助/邮件/声望/成就/漫游/侦探行令/可选自动历练与 `all_dungeons`） |
| `CombatTask` | — | `-t 6` | 自动战斗（接管限时战斗，0 消耗；在 `CombatAssist` 高级设置内启动） |
| `WeeklyReviewTask` | 角色培养 | — | 检查并挑战重案回顾（每周，需编队） |
| `TrainingTask` | 角色培养 | `-t 7` | 自动历练（单本或队列，单/双倍倍率，支持场数/预算/预留） |
| `CoffeeTask` | 古董币获取 | `-t 3` | 咖啡工坊（`ActivityTask`，`领取次数` 0=免费，>0 耗空闲行程） |
| `CoffeeIdleTask` | 古董币获取 | — | 速清空闲行程（`ActivityTask`，20 点/次领 20000 古董币） |
| `VineTask` | 古董币获取 | `-t 4` | 红藤秘弈（`ActivityTask`，0=免费，>0 耗空闲行程，含 E_s / MC / 高分稳过策略） |
| `HotelTask` | 其他/培养 | `-t 8` | 希尔伯特旅馆（实验；自动登记、选卡、战斗、退房，0 精力） |
| `BountyTask` | 古董币获取 | — | 自动悬赏（接取并完成告示板悬赏） |
| `StreetHuntTask` | 古董币获取 | — | 自动刷狼人（在街上寻找伪装者） |
| `GatherTask` | 角色培养 | — | 自动采集（实验；仅前台运行，自录路线沿途捡材料） |
| `HerdTask` | 角色培养 | — | 按培养目标逐处打怪，统计掉落 |
| `WorkshopRouteTask` | 角色培养 | — | 工坊路线回放（回放自己录制或工坊下载的路线） |
| `ThoughtExperimentTask` | 角色培养 | — | 假想实验 / 长期课题自动推层（默认不领深层奖励；双队 5 层起安全停止） |

> 另有专页任务 `GachaTask`（`PAGE_TASKS`，不计入 `MANUAL_TASKS`）与常驻辅助 `CombatAssist` / `AxisTask` / `StoryAssist` / `TravelAssist`（`ASSIST_TASKS`）；旧独立地产与骑术入口已下线拒绝启动。

## 3. 全仓目录与模块职责地图

### 3.1 顶层结构
`python/`（内嵌 Python 3.12）、`main.py`、`src/`、`assets/`（`features.json` + `templates.sha256` + 被忽略的 PNG）、`cache/`、`configs/`、`context/`、`docs/`、`reports/`（`daily/`、`agent/`）、`screenshots/`（含 `error/`）、`logs/`（含 `mcp/`）、`tasks/`（上游 Issue 记录，`.rgignore` 默认排除搜索）、`tests/`、`tools/`。

### 3.2 顶层 `src/`
- **配置与入口**：`config.py`（`VERSION`/`GAME_EXE`/`GAME_CLASS`/`blur_area`）、`task_registry.py`（13 `MANUAL` 登记单源）、`task_settings.py`、`wgc_compat.py`。
- **启动与窗口输入**：`launcher.py`、`game_start.py`、`windows.py`、`estate_live.py`（`LiveInput`/身份校验/失焦拉回）、`estate_input.py`（`estate-pending.txt` 独占锁）、`startup_resize.py`。
- **视觉与分辨率**：`resolution.py`、`template_scale.py`、`vision.py`。
- **只读/UI/离线**：`connection_check.py`、`overview.py`（Qt 总览与待核验归档）、`preview.py`、`offline.py`、`estate_local.py`、`estate_window.py`、`estate.py`/`estate_reader.py`/`estate_run.py`、`daily.py`/`read_daily.py`/`mail.py`/`signin.py`/`rewards.py`/`training.py`/`rounds.py`/`inspection.py`。
- **Windows 子会话（可选默认关）**：`child_session_paths.py`、`child_session_guard.py`、`child_session_agent.py`、`child_session_runtime.py`、`child_start.py`、`child_title.py`、`start_queue.py`、`title_readonly.py`。

### 3.3 `src/daily_flow/`
- **核心骨架**：`contracts.py`、`actions.py`、`orchestrator.py`、`journal.py`、`journal_parse.py`、`frame_gate.py`、`window_retry.py`、`key_runtime.py`、`ocr.py`、`template_match.py`、`local_profile.py`、`battle_mode.py`、`camera_turn.py`、`reward_budget.py`、`consumption_plan.py`、`failure.py`、`stop_outcome.py`、`report.py`、`estate_runner.py`、`activities.py`、`extras.py`、`daily_plan.py`。
- **角色系统**：`char_catalog.py`、`char_recog.py`。
- **日常奖励（`modules/`）**：`estate.py`、`estate_assist.py`、`mail.py`、`roam.py`、`roam_paging.py`、`detective.py`、`detective_reader.py`、`menu_rewards.py`、`pass_xp.py`、`signin.py`、`pc_ui.py`、`pc_cycle.py`、`reward_ui.py`、`reward_cycle.py`、`unavailable.py`。
- **战斗与历练（`modules/`）**：`combat.py`、`daily_training.py`、`energy_refill.py`、`training_run.py`、`training_queue.py`、`training_{catalog,options,targets,nav,level,return,vision,combat_nav,reward_search,reward_vision,reward_walk}.py`。
- **咖啡工坊（`modules/`）**：`activity_nav.py`、`coffee.py`、`coffee_idle.py`、`coffee_business.py`、`coffee_nav.py`、`coffee_order.py`、`coffee_reward.py`。
- **红藤秘弈（`modules/` + `vine_engine/`）**：`vine.py`、`vine_nav.py`、`vine_roles.py`、`vine_progress.py`、`vine_recog.py`、`vine_plan.py`、`vine_rules.py`、`vine_sale.py`、`vine_shop.py`、`vine_shop_goods.py`、`vine_reward.py`、`vine_skip.py`、`vine_speed.py`；策略引擎 `vine_engine/{score,advise,es_play,es_value,market,planner,rollout,strategy,target_guard}.py`；本机 MC 内核 `vine_engine/{mc_models,mc_scoring,mc_solver,mc_adapter}.py`。
- **希尔伯特旅馆（`modules/`）**：`hotel.py`、`hotel_entry.py`、`hotel_difficulty.py`、`hotel_roster.py`、`hotel_cards.py`、`hotel_catalog.py`、`hotel_policy.py`、`hotel_strategy.py`、`hotel_door.py`、`hotel_fight.py`、`hotel_progress.py`、`hotel_special.py`、`hotel_sight.py`、`hotel_walk.py`、`hotel_trace.py`。
- **假想实验（`modules/`）**：`thought_exp.py`、`thought_exp_vision.py`、`thought_exp_fight.py`（长期课题 1~4 层单队已实机通过，5 层双队已采样并暂安全停手；深层奖励锁作用域 `thought_exp_reward`）。
- **探索定位（只读实验）**：`modules/exploration/{geo,locate,pack,replay}.py`。
- （已移除的骑术玩法入口在 `src/daily_flow/modules/` 下已无 `riding*.py` 文件；旧计划仍被拒绝。）

### 3.4 `src/agent_bridge/` 与入口脚本（CLI-First）
- `oksp.ps1`：根目录薄启动器（临时切 UTF-8 `$OutputEncoding` 支持 PS 5.1 管道中文，按 `python\python.exe` → `.venv\Scripts\python.exe` → `py -3.12` → `python` 顺序回退选择 Python 3.12，`runner.py` 透传退出码）。
- `catalog.py`：动态内省全部 **13** 个 `MANUAL_TASKS`，含 `TRAINING_DROPS` 掉落映射与新短键说明。
- `config_manager.py`：原子读写、`dry_run` 估算、快照回滚、`inspect_status(brief=True)`、`only_modules`/`skip_modules` 与历练短键（`rounds` 自动算预算、`budget`/`spend_energy`/`use_goal`/`potions`/`reserve`/`timeout`）。
- `dev_client.py`：纯可移植原生 `LocalMcpServer` HTTP 客户端、`1280px WebP` 默认截图压缩、`extract_run_log_tail` 内联日志、`run_code(capture_after=...)` 与优雅停止 `stop_running`。
- `plan_task.py`：`AgentPlanTask`（多任务串联、每步 `blocking_pending_for_tasks` 硬检、脱敏 `final_screenshot`、`restore_configs_after`）。
- `runner.py`：统一权威 CLI（`status [--full]` / `catalog` / `run` / `plan` / `logs [--since/--run-id/--max-chars]` / `stop` / `dev start|probe|screenshot|reload|tasks` / `launch-game` / `config-get` / `config-set` / `run-plan` / `serve-mcp` / `archive-pending` / `wait-run`），内置交互式提权脱离 Job Object 与 `--auto-launch`。
- `headless_stub.py`：无 Qt 环境下替代 `src.preview.Preview`。
- 唯一权威文档：`.agents/skills/ok-sp-automation/SKILL.md`（原外部 MCP `ok-sp-agent/server.py` 已归档，本机历史备份）。

### 3.5 `tools/` 辅助工具
`run_tests_parallel.py`（并发单测）、`build_portable.py`、`verify_release.py`（校验 `assets/templates.sha256`）、`pr_recheck.py`、`hotel_replay_bench.py`、`offline_replay.py`、`combat_replay.py`、`explore_replay.py`、`training_signals.py`、`check_local_input.py`、`mail_synthetic_window.py`、`signin_synthetic_window.py`、`linux_tests/`。
