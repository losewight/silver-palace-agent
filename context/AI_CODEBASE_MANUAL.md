# ok-sp AI 代码库手册与长期维护基线（AI-Only Living Manual）

> **目标读者**：接手本仓库进行排障、自动化运行或二次开发的 AI Agent。
> **文档定位**：全仓代码地图、关键调用链、不变量红线、本机二开台账与定向测试索引。**不替代** `AGENTS.md`（长期规范）与 `context/decisions.md`（历史决策记录），而是作为 AI 快速定位源码与增量维护的总控手册。

```yaml
doc_version: 2.1
upstream_baseline: ok-sp upstream/main @ b3a540f (v0.0.39)
last_verified_date: 2026-12-28
working_root: D:\ok-sp
embedded_python: D:\ok-sp\python\python.exe
external_mcp_server: %USERPROFILE%\.gemini\config\mcp_servers\ok-sp-agent\server.py
authoritative_skill: D:\ok-sp\.agents\skills\ok-sp-automation\SKILL.md
global_skill_pointer: %USERPROFILE%\.gemini\config\skills\ok-sp-automation\SKILL.md
```

---

## 0. 长期维护协议（AI 每次改动必读）

本手册是**活文档（Living Document）**，凡触发以下变更的会话，**必须在提交/收尾前同步更新对应章节**，并在文末「§10 维护变更日志」追加一行（仅保留最近 15 条，过期条目归档或裁剪）：

1. **触发更新条件**：
   - 新增、删除、拆分或重命名 `src/` 下的模块，或改动公共协议（`contracts.py`、`actions.py`、`journal.py`、`estate_live.py`、`frame_gate.py`）。
   - 新增或修改任何**本机二开功能 / 全局开关 / 配置字段**（必须登记到「§6 本机二开改动台账」）。
   - 上游 `ok-sp` 版本升级（如 `v0.0.35 → v0.0.36`）并完成本机二开冲突核对后（更新顶部 `upstream_baseline` 与台账状态）。
   - 踩到新的高复用框架坑或实机识别坑（记录到「§8 高频陷阱与排障速查」）。
2. **编写纪律**：
   - **只写经源码或测试核实过的事实**；不确定时直接读源码，不猜字段名、不抄旧假设。
   - **不贴大段源码、整帧截图、个人账号/UID/原始日志**（保持高信息密度与脱敏安全）。
   - 若某条目已过时或被上游合入，**原地替换或删除**，不要无限追加废话。

---

## 1. 30 秒任务路由表（想改什么 → 直接看哪几个文件）

| 任务场景 | 首选入口文件 | 核心依赖 / 配套测试 |
| :--- | :--- | :--- |
| 应用启动、CLI `-t` 路由、全局配置 `高级` | `main.py`, `src/config.py` | `tests/test_main_cli_routing.py`, `tests/test_core.py` |
| 游戏启动器拉起、标题页点击进大世界 | `src/launcher.py`, `src/game_start.py` | `tests/test_launcher.py`, `tests/test_game_start.py` |
| 窗口绑定、WGC 捕获、前台切换、DPI/分辨率 | `src/windows.py`, `src/resolution.py`, `src/startup_resize.py`, `src/wgc_compat.py` | `tests/test_windows_reconnect.py`, `tests/test_viewport_mapping.py`, `tests/test_window_sizes.py` |
| 前台键鼠派发、**抢占式前台模式**、F10 急停 | `src/estate_live.py`, `src/estate_input.py`, `src/daily_flow/window_retry.py` | `tests/test_preemptive_mode.py`, `tests/test_daily_resume.py`, `tests/test_windows_reconnect.py` |
| 一键日常编排、模块协议、输入网关、待核验锁 | `src/tasks/DailyUnifiedTask.py`, `src/daily_flow/orchestrator.py`, `src/daily_flow/actions.py`, `src/daily_flow/journal.py` | `tests/test_daily_flow.py`, `tests/test_pending_records.py`, `tests/test_architecture_interfaces.py` |
| 城市地产（收益/里程碑/协助续派） | `src/daily_flow/modules/estate.py`, `src/estate_run.py`, `src/estate_reader.py`, `src/daily_flow/estate_runner.py` | `tests/test_estate_entry.py`, `tests/test_estate_assist.py`, `tests/test_estate_run.py` |
| 邮件 / 城中漫游·足迹 / 侦探行令 / 签到 | `src/daily_flow/modules/{mail,roam,roam_paging,detective,signin,pc_cycle,pc_ui,reward_cycle}.py` | `tests/test_mail.py`, `tests/test_roam_list.py`, `tests/test_detective.py`, `tests/test_pc_cycle.py` |
| 自动战斗 & 自动历练（单本 / 多本队列） | `src/tasks/{CombatTask,TrainingTask}.py`, `src/daily_flow/modules/{combat,training_run,training_queue,training_*}.py` | `tests/test_combat.py`, `tests/test_training_run.py`, `tests/test_training_queue.py` |
| 咖啡工坊 & 红藤秘弈（含 `E_s` 策略引擎） | `src/tasks/ActivityTask.py`, `src/daily_flow/activities.py`, `src/daily_flow/modules/{coffee*,vine*}.py`, `src/daily_flow/vine_engine/` | `tests/test_coffee.py`, `tests/test_vine.py`, `tests/test_vine_strategy.py` |
| 希尔伯特旅馆（选人/选卡/3D 寻门/战斗/退房） | `src/tasks/HotelTask.py`, `src/daily_flow/modules/hotel*.py`, `src/daily_flow/{char_catalog,char_recog}.py` | `tests/test_hotel_entry.py`, `tests/test_hotel_door.py`, `tests/test_hotel_flow.py`, `tests/test_hotel_roster_and_strategy.py` |
| Windows 子会话隔离（可选特性，默认关） | `src/child_session_runtime.py`, `src/child_session_agent.py`, `src/child_session_guard.py` | `tests/test_child_session_runtime.py`, `tests/test_child_agent_e2e.py` |
| Agent 自然语言编排、MCP 桥接、配置/状态 API | `src/agent_bridge/{catalog,config_manager,plan_task,runner,headless_stub}.py` | `tests/test_agent_bridge.py` |
| 探索小地图定位（只读实验） | `src/daily_flow/modules/exploration/{geo,locate,pack,replay}.py` | `tests/test_explore_locate.py`, `tests/test_explore_map.py` |
| 模板缩放、OCR 封装、失败摘要、Qt 总览/归档 UI | `src/template_scale.py`, `src/daily_flow/{ocr,template_match,failure,stop_outcome,report}.py`, `src/overview.py` | `tests/test_template_scales.py`, `tests/test_failure_messages.py`, `tests/test_stop_outcome.py` |

---

## 2. 运行环境与目录边界

### 2.1 本机部署结构（已去打包化并扁平化至 `D:\ok-sp`）
```text
D:\ok-sp\
├── python\python.exe               # 内嵌 Python 3.12（含 ok-script 3.0.26, opencv, onnxocr-ppocrv6, pywin32, mcp）
├── main.py                         # 主入口
├── src\                            # 全部业务源码（含本地二开 src\agent_bridge\）
├── assets\                         # 模板 PNG（.gitignore 忽略）+ features.json + templates.sha256
├── cache\                          # onnxruntime / openvino 推理缓存 + hotel_bench_baseline.json
├── configs\                        # 本地配置与待核验锁（不入库）
├── context\                        # AI 与维护者共享的轻量架构/决策文档
├── docs\                           # 功能说明书与实机联调记录
├── reports\                        # 日常报告 reports\daily\、Agent 计划/运行记录 reports\agent\
├── screenshots\                    # 运行截图与错误诊断图 screenshots\error\（不入库）
├── logs\                           # ok-script.log / startup.log / logs\mcp\（不入库）
├── tasks\                          # 上游按 Issue 编号管理的 TASK.md / HANDOFF.md
├── tests\                          # 离线单测与合成回放套件
└── tools\                          # 打包、发布校验、回放、合成窗口与 Linux Docker 测试工具
```

### 2.2 关键环境红线
- **已启用本地 Git 管理（`main` 分支）**：2026-12-26 已在 `main.py` 中无条件设置 `OK_DISABLE_PYAPPIFY=1` 并在 `.gitignore` 中忽略 `/python/`（以及 `configs/`、`logs/`、`reports/`、`screenshots/`、`cache/` 等），可正常使用 Git 版本控制而不会触发 PyAppify 更新检查。
- **已移除 PyAppify 打包与更新器并扁平化**：2026-12-26 已删除 `ok-sp.exe`、`pyappify-launcher.exe`、`pyappify-package.json`、`app.json`、`update-settings.json`，并将原 `data\apps\ok-sp\working\*` 与 `data\apps\ok-sp\python` 整体上提至 `D:\ok-sp\`；`pyappify.is_package_install()` 返回 `False`，`main.py` 自动启用 `OK_DISABLE_PYAPPIFY=1`。
- **不入库 / 脱敏目录**：`configs/`、`logs/`、`screenshots/`、`reports/`、`cache/` 均可能含账号/UID/个人配置，绝不公开贴原文或提交。
- **跨平台导入纪律**：新业务模块**不得在顶层**导入 `win32api`/`win32gui`/`psutil`/`ok`/`PySide6`，统一改为函数内延迟导入（除非列入 `tests/test_platform_imports.py` 的 `NEEDS_PLATFORM`），否则 Linux/WSL 离线测试会导入失败。

---

## 3. 核心架构与四条主调用链

### 3.1 架构分层原则（核心设计哲学）
`ok-sp` 严格遵循 **「纯视觉识别 / 决策」与「受护栏保护的输入派发」分离** 的分层设计：
1. **识别与决策层（纯函数/无副作用）**：`estate_reader.py`、`vine_engine/*`、`hotel_{entry,door,cards,roster,strategy,special}.py`、`training_{catalog,level,combat_nav,queue}.py`、`roam_paging.py`、`char_recog.py`、`exploration/*` 等——输入归一化后的 `1920×1080` BGR 帧或状态，只输出下一步意图，**不直接操作键鼠或读写账号状态**。
2. **协议与编排层（`src/daily_flow/`）**：`contracts.py` 定义 `EvidenceLevel` / `ModuleStatus` / `ActionPlan` / `ModuleResult`；`DailyOrchestrator` 串联模块、窗口恢复与计数交接；`ActionGateway` 是唯一动作提交点。
3. **安全护栏层**：四大不可绕过守门员——`WindowLeaseManager`（单飞互斥）、`ActionJournal`（提交前落盘待核验）、`FrameGate`（拒收旧帧/共用内存帧/分辨率突变）、`LiveInput` / `EstateInput`（F10 急停 + 窗口身份 + 前台/遮挡核验 + 坐标复核）。
4. **入口与外部桥接层**：`main.py`（GUI / CLI）、`src/tasks/*.py`（6 大 OK `BaseTask`）、`src/agent_bridge/*`（自然语言编排 + MCP Server 对接）。

### 3.2 四条核心调用链

#### A. 启动与连接链
```text
GUI 启动:    main.py -> windows.game_config() -> create_app() -> OK(config).start()
             └─ windows.install_game_start() -> _start_game_device()（官方启动器校验 + WGC 稳定等待）

CLI 任务:    main.py -t <Task|LegacyNum> [--headless] [--mcp]
             -> resolve_task_args()（保留 v0.0.33 旧编号映射，拒绝已下线 -t 2 独立地产 / -t 5 骑术）
             -> ensure_task_admin()（非管理员则 UAC 提权并等待退出码）
             -> launcher.connect_task()（start_game 验签拉起 -> 等 8s 窗口稳定 -> connect_game 绑定 -> install_task_entry 挂钩）
             -> TaskExecutor._prepare_task_for_run -> focus_game() -> launcher.enter_game()（标题页复核点击 -> 双帧确认大世界/主菜单）

Agent 编排:  MCP(oksp_run_plan) -> runner.build_plan_file() -> 提权启动 runner.py run-plan --plan <json>
             -> 预检 pending（有锁直接 blocked_pending）
             -> 注册 AgentPlanTask 标题页钩子 -> connect_task() -> create_app(headless + mcp:8765)
             -> AgentPlanTask.run() 逐步骤: 检 pending -> 应用/同步配置 -> 置 _enabled=True -> 执行子 BaseTask -> 采集报告/错误图 -> finally 还原配置
```

#### B. 动作提交与四大安全护栏链
```text
Module 决策 -> ActionGateway.dispatch(ActionPlan, lease, driver, observe_fresh, target_ok)
  ├─ 1. WindowLease.assert_valid()         # 进程内非阻塞单飞锁，防并发抢窗口
  ├─ 2. ActionJournal.assert_clear()       # 存在未核验/保护记录即硬拒（Fail-Closed）
  ├─ 3. observe_fresh() -> FrameGate       # 拒绝同一对象/共用内存视图/非严格递增时间戳/布局变化
  ├─ 4. target_ok(view, boxes)             # 同帧确认目标唯一且属于 expected_page
  ├─ 5. mutating=True -> journal.begin()   # 动作发出前先 fsync 落盘待核验记录
  ├─ 6. driver.send() / click_client()     # LiveInput/EstateInput 执行 F10、身份、前台、光标、遮挡核验
  └─ 7. 动作后新帧核验: 成功 -> confirm/unlink；失败或不明 -> 保留 pending 并停止，绝不盲目重试
```

#### C. 一键日常编排链（`DailyUnifiedTask`）
```text
DailyUnifiedTask.run()
  -> build_modules(): [EstateModule, MailModule, (可选 DailyTraining), RoamModule, DetectiveModule]
  -> DailyOrchestrator.run()
     ├─ 严格布尔/超时配置校验（字符串 "false" 等非法值直接整轮拒绝）
     ├─ 逐模块 _run_resumable()：
     │   ├─ INTERRUPTIONS.hard_stop != None  -> 立即终止整轮（F10 / 明确接管 / 子会话结果不明）
     │   ├─ WindowTemporarilyBlocked         -> 最多恢复 MAX_RESUMES=2 次（wait_window_ready 连续 2s 就绪）
     │   └─ has_pending() / UNCERTAIN        -> 立即停止后续模块，保留 pending 供人工核对
     └─ DailyReport.save() -> reports/daily/YYYY-MM-DD-<id>.json + 统一结果摘要（failure.py / report.py）
```

#### D. 6 大对外手动任务（`src/config.py:MANUAL_TASKS`）
| 任务类 | 中文名 | 旧编号 | 核心委托模块 | 消费开关与预算 |
| :--- | :--- | :---: | :--- | :--- |
| `DailyUnifiedTask` | 一键日常 | `-t 1` | `DailyOrchestrator` + 5 模块 | `自动历练` + `允许消耗精力领奖` + 预算/预留 |
| `CombatTask` | 自动战斗 | `-t 6` | `daily_flow/modules/combat.py` | 0 消耗（仅接管限时战斗） |
| `TrainingTask` | 自动历练 | `-t 7` | `training_run.py` + `training_queue.py` | `允许消耗精力领奖` + 单/双倍 + 场数/预算/预留/队列 |
| `CoffeeTask` | 咖啡工坊 | `-t 3` | `activities.py` + `coffee*.py` | `领取次数`（0=免费，>0 为 20 空闲行程/次） |
| `VineTask` | 红藤秘弈 | `-t 4` | `activities.py` + `vine*.py` + `vine_engine/` | `领取次数`（0=免费，>0 为 5 空闲行程/次，失败也领） |
| `HotelTask` | 希尔伯特旅馆（实验） | `-t 8` | `hotel*.py` + `char_recog.py` + `combat.py` | 0 精力（辉煌岁月，自动选人默认关闭） |

---

## 4. 安全不变量与待核验锁（不可削弱的底线）

1. **纯视觉 + 标准键鼠**：严禁读游戏内存、DLL 注入、改封包、绕过反作弊；不调用在线模型实时识图。
2. **F10 最高优先级急停**：虚拟键码 `0x79`，贯穿启动等待、前台抢占、光标归位、持键循环与窗口复核；按下立刻 `hard_stop`，**抢占式模式下亦绝对不可屏蔽或延迟**。
3. **窗口身份绑定**：`Window.identify()` 校验 `hwnd / pid / create_time / exe(SilverPalaceClient-Win64-Shipping.exe) / class(UnrealWindow) / title(SilverPalace) / client_size / WGC capture_hwnd`；非 16:9 或偏差超 0.5%（`200·|9w−16h| ≤ 16h`）或超出 `1280×720..3840×2160` 禁止输入。
4. **绝不盲点遮挡物**：发点击前 `WindowFromPoint` 必须命中已绑定游戏 `hwnd`；抢占模式仅通过把游戏窗口拉回前台消除非置顶遮挡，若仍被置顶窗口遮挡则抛出 `WindowTemporarilyBlocked` 暂缓，绝不穿透盲点。
5. **待核验账本（Hard Pending Gate）**：
   - `configs/daily-pending.json`（通用日常/历练）
   - `configs/estate-pending.txt`（旧版/地产领取）
   - `configs/daily-pending-coffee.json`（仅锁咖啡领奖，不阻一键日常）
   - `configs/daily-pending-vine-shop.json`（仅锁红藤桌边商店，不阻一键日常）
   - `configs/daily-pending-blocked-*.json` / `configs/daily-pending-archiving-*.json`（归档异常保护锁，全局生效）
   - **铁律**：任何 Agent 或模块**严禁自动删除、修改或绕过**上述文件，必须交由用户在游戏内核账并通过 `ok-sp` UI「待核验记录」（`src/overview.py`）归档。
6. **帧独立性与隐私脱敏**：`FrameGate` 拒绝复用缓冲区视图（`np.may_share_memory`）与非严格递增时间戳；截图脱敏 `blur_area` 遮挡左下 UID，无法确认无黑边时输出占位图（见 `context/decisions.md`）。

---

## 5. 全仓模块职责地图（完整索引）

### 5.1 顶层 `src/`（基础设施、窗口、只读解析与 UI）
- **配置与入口辅助**：`config.py`（任务清单/窗口过滤/blur_area）、`task_settings.py`（首屏常用项 + 默认收起「高级设置」）、`wgc_compat.py`（修补 ok-script 3.0.26 WGC 判定）。
- **启动与窗口输入**：`launcher.py`（CLI 启动器发现/验签/进标题页）、`game_start.py`（官方启动器快捷方式与 UIA 按钮触发）、`windows.py`（自动重连/WGC 等待/`focus_game`/`地产前台键鼠`）、`estate_live.py`（`LiveInput`、窗口身份校验、**抢占式前台模式**）、`estate_input.py`（`EstateInput` + `estate-pending.txt` 独占锁）、`startup_resize.py`（启动调窗状态机）。
- **分辨率与视觉工具**：`resolution.py`（`Viewport`/16:9 归一化/坐标双向映射/黑边检测）、`template_scale.py`（非 1080p 模板缩放补偿）、`vision.py`（OCR 清理）。
- **只读检查与离线/UI 工具**：`connection_check.py`（#67 只读自检）、`overview.py`（Qt 总览与待核验归档窗口）、`preview.py`（结果展示桥接）、`offline.py`（离线看图与识别）、`estate_local.py` & `estate_window.py`（本地回放测试窗）、`estate.py`/`estate_reader.py`/`estate_run.py`（地产状态机与识图）、`daily.py`/`read_daily.py`/`mail.py`/`signin.py`/`rewards.py`/`training.py`/`rounds.py`/`inspection.py`（历史与共用的只读解析器）。
- **Windows 子会话（可选，默认关闭）**：`child_session_paths.py`、`child_session_guard.py`、`child_session_agent.py`、`child_session_runtime.py`。

### 5.2 `src/daily_flow/`（公共编排层与各玩法模块）
- **核心骨架**：`contracts.py`、`actions.py`、`orchestrator.py`、`journal.py`、`journal_parse.py`、`frame_gate.py`、`window_retry.py`、`key_runtime.py`、`ocr.py`、`template_match.py`、`local_profile.py`、`battle_mode.py`、`camera_turn.py`、`reward_budget.py`、`failure.py`、`stop_outcome.py`、`report.py`、`estate_runner.py`、`activities.py`、`daily_plan.py`。
- **角色系统**：`char_catalog.py`（角色静态档案与流派元数据）、`char_recog.py`（纯视觉队伍/选人识别引擎）。
- **日常奖励模块（`modules/`）**：`estate.py`、`mail.py`、`roam.py`、`roam_paging.py`、`detective.py`、`pass_xp.py`、`signin.py`、`pc_ui.py`、`pc_cycle.py`、`reward_ui.py`、`reward_cycle.py`、`unavailable.py`。
- **战斗与历练模块（`modules/`）**：`combat.py`（普攻长按看门狗 `AttackHold` / 时缓格挡 / 闪避 / E·Q 技能证据）、`daily_training.py`、`training_run.py`（核心主循环）、`training_queue.py`（多副本队列）、`training_{catalog,options,targets,nav,level,return,vision,combat_nav,reward_search,reward_vision}.py`。
- **咖啡工坊模块（`modules/`）**：`activity_nav.py`、`coffee.py`、`coffee_business.py`、`coffee_nav.py`、`coffee_order.py`、`coffee_reward.py`。
- **红藤秘弈模块（`modules/` + `vine_engine/`）**：
  - 交互与识别：`vine.py`、`vine_nav.py`、`vine_roles.py`、`vine_progress.py`、`vine_recog.py`、`vine_plan.py`、`vine_rules.py`、`vine_sale.py`、`vine_shop.py`、`vine_shop_goods.py`、`vine_reward.py`、`vine_skip.py`。
  - 纯策略引擎（移植自 `silverpalace-auto`，见 `docs/silverpalace-auto.md`）：`vine_engine/{score,advise,es_play,es_value,market,planner,rollout,strategy,target_guard}.py`。
  - 本机 MC 求解内核（移植自本地 `D:\project\redvine_auto`）：`vine_engine/{mc_models,mc_scoring,mc_solver,mc_adapter}.py`；出牌策略选项 `本机 MC 求解`（`vine_plan.MC_POLICY`），商店/出售沿用 E_s，`tests/test_vine_mc.py` 校验。
- **希尔伯特旅馆模块（`modules/`）**：`hotel.py`（主控循环）、`hotel_entry.py`、`hotel_difficulty.py`、`hotel_roster.py`、`hotel_cards.py`、`hotel_catalog.py`、`hotel_policy.py`、`hotel_strategy.py`、`hotel_door.py`、`hotel_progress.py`、`hotel_special.py`。
- **探索定位（只读实验，未接自动移动）**：`modules/exploration/{geo,locate,pack,replay}.py`。
- **已下线历史代码（入口已禁用）**：`modules/riding*.py`（骑术任务已在 v0.0.34+ 移除入口）。

### 5.3 `src/agent_bridge/` 与外部 Agent/MCP 生态（本机核心二开）
- `src/agent_bridge/catalog.py`：动态内省全部 10 个 `MANUAL_TASKS`（含 `WeeklyReviewTask` 与 `CoffeeIdleTask.部分领取次数`）、别名/副本/倍率解析；支持 `summary=True`、`task='<name>'`、`include_descriptions=True` 按需返回精简 schema。
- `src/agent_bridge/config_manager.py`：原子读写配置、`dry_run` 消耗估算、配置快照/回滚、只读 pending 与运行态巡检（`inspect_status`），以及 `read_disk_version` / `read_git_head` 供长驻 MCP 检测代码陈旧。
- `src/agent_bridge/plan_task.py`：`AgentPlanTask`（多任务串联执行器、每步前按 `blocking_pending_for_tasks` 硬检 pending、自动收集每日报告与诊断截图、退出前保存脱敏终态截图 `final_screenshot`、支持 `restore_configs_after`）。
- `src/agent_bridge/runner.py`：CLI 与提权运行入口（`status` / `catalog` / `config-get` / `config-set --json -|--json-file` / `run-plan --keep-mcp-alive` / `serve-mcp`），支持 `.cancel` 协作取消哨兵与原生 `LocalMcpServer`（默认端口 `8765`）。
- `src/agent_bridge/headless_stub.py`：无 Qt 环境下替代 `src.preview.Preview`。
- `tools/run_tests_parallel.py`：多进程并发单测运行器（按模块隔离运行并输出最慢模块排行），供 AI 迭代快速回归。
- **外部与工作区 Skill 入口**：
  - MCP Server：`%USERPROFILE%\.gemini\config\mcp_servers\ok-sp-agent\server.py`（注册名 `ok-sp`，工具 `oksp_*`）
  - **权威工作区 Skill（Priority #1）**：`D:\ok-sp\.agents\skills\ok-sp-automation\SKILL.md`（全局 `%USERPROFILE%\.gemini\config\skills\ok-sp-automation\SKILL.md` 仅作重定向存根）

### 5.4 `tools/` 辅助工具
- 发布与校验：`build_portable.py`、`verify_release.py`（含 `assets/templates.sha256` 写死哈希）、`pr_recheck.py`。
- 离线回放与调试：`offline_replay.py`、`combat_replay.py`、`explore_replay.py`、`training_signals.py`、`check_local_input.py`、`mail_synthetic_window.py`、`signin_synthetic_window.py`、`linux_tests/`（Docker 限内存跑离线单测）。

---

## 6. 本机二开改动台账（相对于上游 `ok-sp v0.0.35`）

> ⚠️ **上游升级自查表**：若 PyAppify 从 `v0.0.35` 升级到新版，须逐行核对以下改动是否已被上游合入或需要重新移植。

| 编号 | 功能模块 | 日期 | 涉及文件 | 开关 / 行为说明 | 验证测试 |
| :---: | :--- | :--- | :--- | :--- | :--- |
| U1 | **上游底座升级 `v0.0.35 → upstream/main (813e9da)`** | 2026-12-26 | 全仓底座（保留 `main` 与标签 `backup/pre-upgrade-20261226` 可回滚） | 吸收 `v0.0.36~v0.0.38` + 92 个新提交（含旅馆 `hotel_sight/walk/gate/perks/free/shop/event_strategy/lineup/team`、地产协助、`estate_run._post_clear_regrowth_ok`、`journal.affects/blocks_all_inputs`、`estate_live` 失焦抢回焦点与后台 `_PostDevice`、`training_reward_walk`、`energy_refill`、`coffee_idle`、`bounty`、`street_hunt`、`gacha`、`look` 新 UI 与 14 张新模板） | 550+ 回归测试全绿 |
| L1 | Agent Bridge & MCP 深度集成（已适配 9 任务 & 上游 `journal` / `windows.game_config`） | 2026-12-24~26 | `src/agent_bridge/*`, `main.py` (`--mcp`/`--mcp-port` + 无条件 `OK_DISABLE_PYAPPIFY=1`), `tests/test_agent_bridge.py`, `tests/test_platform_imports.py` | 覆盖全部 9 个 `MANUAL_TASKS`（含 `CoffeeIdleTask`/`BountyTask`/`StreetHuntTask`），待核验预检复用上游 `blocks_all_inputs`/`affects` + `for_module()`，`runner.py` 保留 `archive-pending --confirmed` | `tests.test_agent_bridge` |
| L3→U | 前台失焦恢复（切至上游安全版 + 可选开启） | 2026-12-26 | `configs/高级.json` (`"失焦自动抢回焦点": true`) | 改用上游 `失焦自动抢回焦点`（失焦/非置顶遮挡自动拉回并 2s 新帧核对，手动键鼠/光标偏移仍停手）及实验 `_PostDevice` 后台战斗；原激进抢占补丁留存于 `backup/pre-upgrade-20261226` | `tests.test_windows_startup_binding` |
| L5 | 旅馆飞行记录器 & 离线基准（已迁入待挂接） | 2026-12-26 | `src/daily_flow/modules/hotel_trace.py`, `tools/hotel_replay_bench.py` | 已零冲突保留，后续按需挂接到上游 `hotel_sight`/`hotel_walk` | 待挂接 |
| L6 | **红藤「本机 MC 求解」策略 + 亮底继续提示下限 + 06 双份牌组回执** | 2026-12-26 | `src/daily_flow/vine_engine/mc_{models,scoring,solver,adapter}.py`, `src/daily_flow/modules/{vine_plan,vine_sale,vine_prompt,vine_rules,vine}.py`, `src/tasks/ActivityTask.py`, `tests/test_vine_mc.py`, `tests/test_vine_prompt.py`, `tests/test_vine_duplicate.py` | 分支 `feat/vine-mc-policy`：移植 redvine_auto 求解内核（含跳跃顺/加冕/版本倍率/五同点屏蔽），新增策略选项「本机 MC 求解」（`MC_POLICY`），商店/出售沿用 E_s；遮牌与角色 3/6 退回上游经典策略。`vine_prompt.PROMPT_FLOOR` `.50→.15`：06 库拉蒂胜利页亮色手套底图整块仅 .25～.32，原下限进不了笔画核对。`vine_rules.thrown_gone(copies=2)` + `vine.Player._deck_copies()`（仅角色 6）：06 每面 2 张，补回同牌面按新补进处理；标准牌组与角色未知时行为不变 | `tests.test_vine_mc`, `tests.test_vine_prompt`, `tests.test_vine_duplicate` |
| L7 | **旅馆「难度 II」标题 OCR 补读（窃语与秘辛 / 摩登时代登记页）** | 2026-12-27 | `src/daily_flow/modules/hotel_entry.py` (`_tier_title`), `tests/test_hotel_entry.py` | 实机 openvino/NPU OCR 把「难度 II」读成「难度ⅡI」（NFKC 后同为「难度III」），原两个宽裁区补读仍读错，`_registration` 返回 None → 整页「页面未识别」。`selected=='II'` 且宽裁区补读仍非 `难度II` 时，再补读窄裁区 `(1430,136,1524,169)`（实机截图读回 `难度II`）；最终仍须 `two_bars` 笔画校验 + `title_matches` 通过，真实第三条竖线仍拒绝 | `tests.test_hotel_entry`（新增 `test_registration_rechecks_ii_read_as_roman_two`；旅馆 8 组 248 测试全绿） |
| L8 | **旅馆登记页自动回大厅换层级 + 最高难度自动续打下一档** | 2026-12-27 | `src/daily_flow/modules/{hotel,hotel_progress,hotel_difficulty}.py`, `src/tasks/HotelTask.py`, `src/daily_flow/failure.py`, `src/agent_bridge/catalog.py`, `docs/combat.md`, `tests/{test_hotel_flow,test_stop_outcome,test_agent_bridge}.py` | ① 登记页层级与 `旅馆层级` 不符时（排除续订页与已提交态），实帧先核对右上返回键 `hotel_free._button(frame)=='back'`（未确认时停等、不回落错误层级登记），点击 `返回旅馆大厅` 后重置 `entry_stage<=5` 并清理 stage≥6 的 `entry_sent`，回大厅改选设置层级；房间内与续订页启动仍打画面层级。② 新增布尔项 `自动续打下一难度`（默认 `False`）：仅 `旅馆难度=最高` 且未开 `四层速刷` 时生效；退房回本设置层级登记页读取 `read_slots`（淡入期 `None` 最多补看 2.5s），最高解锁档高于本轮档则记录 `HotelRound.next_tier` 自动加打一轮（不计入 `刷取次数`，结束文案同步 `failure.py`） | `tests.test_hotel_flow`, `tests.test_stop_outcome`, `tests.test_agent_bridge`, `tests.test_failure_messages`（16 组 499 项离线单测全绿） |
| L9 | **红藤 MC 求解器提速 + 角色 3/6 牌堆追踪 + 多牌连选与自动二倍速** | 2026-12-27 | `src/daily_flow/vine_engine/{mc_solver,mc_adapter}.py`, `src/daily_flow/modules/{vine_plan,vine,vine_recog}.py`, `src/daily_flow/activities.py`, `src/tasks/ActivityTask.py`, `src/agent_bridge/catalog.py`, `tests/{test_vine_mc,test_vine_speedup,test_agent_bridge}.py` | ① `mc_solver.py`：新增 `_straight_matches`/`_jump_matches` 位段缓存剪枝、`has_ordered_card_phase`（加冕+逐张加可信度）纳入快路径 `best_score()` 与 `cap` 早退；8 张弱牌 128 采样 `加冕+首秀` `396.8→6.29ms`（63×）、`跳跃` `114.3→16.27ms`（7×）、9 张 `加冕+首秀` `374.4→10.18ms`（37× 且恢复满 128 采样）。② 移植 `DeckTracker(no_face, deck_mode)` 支持 `standard`/`no_face`（03 劳伦 40 张）/`kuladi`（06 库拉蒂 26M+26F 双份），`MC_POLICY` 对 03/06 启用不再回退经典策略（灰纹牌仍回退）。③ 新增默认开启项 `快速连选多张牌`（首张完整悬停复核、其余经 `guard()`+`click_client` 40ms 间隔连点，提交前仍整手 `selection_matches(batch_clicked=...)` + `own_raised` + 双帧复核；丢点自动补选、异牌立即拦截、失焦保留已点记录）与 `自动开启二倍速`（牌桌无选牌时读左上 `SPEED_BOX=(168,33,240,81)`，两帧+悬停复核确认 `1.0x` 后点 `(206,58)` 一次；已 `2.0x` 则首手即停检零开销） | 全量 43 组 `tests/test_vine*.py`（803 用例 0 失败，3 既有跳过）+ 协调者终验 9 组 243/243 全绿（含 320 手模糊对齐与 8192 掩码全检） |
| L10 | **AI 自动化调用链全面加固（动态目录/异常透传/作用域统一/精简轮询/终态截图/保活/并发单测/全部消耗速写/日志降噪）** | 2026-12-28 | `src/agent_bridge/{catalog,config_manager,plan_task,runner}.py`, `tools/run_tests_parallel.py`, `tests/test_agent_bridge.py`, 外部 `ok-sp-agent/server.py`, `ok-sp-automation/SKILL.md` | ① `catalog.py` 改为运行期内省全部 10 个 `MANUAL_TASKS`（补齐 `WeeklyReviewTask`、`DailyUnifiedTask` 34 个缺失键、修正 `CoffeeIdleTask.部分领取次数`、补 `auto`/`自动选择` 倍率别名），支持 `summary=True` 与 `task` 单任务查询。② `server.py` 统一改用 `blocking_pending_for_tasks`、`_safe_call` 透传结构化异常、`oksp_poll_run` 默认精简摘要并过滤 `FeatureSet:read_from_json` 噪音（`verbose=True` 保留原始全量）、`oksp_read_logs` 支持 `exclude_noise=True`、`oksp_status` 输出 `mcp_bridge.stale`。③ `config_manager.py` 新增 `DailyUnifiedTask` `all_dungeons` 速写（及 `dungeon`+`rate="自动选择"` 自动联动 `_历练全部消耗清单` + `全部消耗` 60→30 清空体力，且不自动开消费开关），`TrainingTask` 传 `自动选择` 时抛出指向 `all_dungeons` 的明确提示，`全部消耗` 有效计划不再误报 `warnings`；`runner.py` 显式传 `自动历练: False` 时抑制 `历练未启用` 冗余提示。④ `plan_task.py` 退出前自动保存 UID 模糊脱敏终态截图 `final_screenshot`；`runner.py` 支持 `--keep-mcp-alive` 与 `config-set --json -/--json-file`。⑤ 修复 `SKILL.md` 参数名、`TrainingTask` 倍率说明、陈旧 MCP 探测与 `schedule` 轮询提醒；新增 `tools/run_tests_parallel.py` | `tests.test_agent_bridge` + 4 项架构/导入自检全绿 |

---

## 7. 定向测试命令矩阵（改完必跑）

所有命令均在 `D:\ok-sp` 下用内嵌 Python 执行：

```powershell
Set-Location 'D:\ok-sp'
$PY = 'D:\ok-sp\python\python.exe'

# 1. 抢占模式 + 窗口输入 + 启动 + 日常恢复 + 桥接核心回归（约 11s，222 tests）
& $PY -X utf8 -m unittest tests.test_preemptive_mode tests.test_agent_bridge tests.test_windows_reconnect tests.test_launcher tests.test_daily_resume tests.test_estate_entry tests.test_training_scroll tests.test_combat tests.test_main_cli_routing

# 2. 希尔伯特旅馆全套回归
& $PY -X utf8 -m unittest tests.test_hotel_entry tests.test_hotel_flow tests.test_hotel_roster_and_strategy tests.test_hotel_cards tests.test_hotel_door tests.test_hotel_special tests.test_hotel_buff_visibility tests.test_hotel_combat_regression

# 3. 历练与队列回归
& $PY -X utf8 -m unittest tests.test_training tests.test_training_run tests.test_training_queue tests.test_training_energy_reserve tests.test_daily_training

# 4. 模板清单、跨平台导入与架构契约检查
& $PY -X utf8 -m unittest tests.test_architecture_interfaces tests.test_platform_imports tests.test_distribution tests.test_pending_records

# 5. 全量离线单测（大改动或发版前）
& $PY -X utf8 -m unittest discover -s tests
```

---

## 8. 高频陷阱与排障速查（Known Gotchas）

1. **`object.__new__(LiveInput)` 绕过 `__init__`**：多处既有单元测试直接 `object.__new__(LiveInput)` 造替身；给 `LiveInput` 新增任何实例属性时，**必须在类体声明同名类属性默认值**（例如 `_preemptive = False`），否则离线单测批量报 `AttributeError`。
2. **`PynputInteraction.move()` 内部回调 `clickable()`**：严禁在 `LiveInput.clickable()` 内调用 `self.move()` 归位光标，否则会触发无限递归；必须直接设置底层光标位置（如 `_set_cursor_screen(target_screen)`）并复核。
3. **离线单测与运行态全局配置隔离**：`preemptive_enabled()` 在无环境变量时仅读取已初始化的 `og.global_config.get_config('高级')`，未初始化时返回 `False`，确保 200+ 既有礼让模式离线单测不被本机 `configs/高级.json` 污染。
4. **`AgentPlanTask` 调用子任务必须设 `_enabled = True`**：`ok-script` 的 `TaskExecutor.check_enabled()` 检查 `executor.current_task._enabled`，忘记置 `True` 会导致子任务刚启动即抛 `TaskDisabledException`。
5. **`AgentPlanTask` 对 `DailyUnifiedTask` 的 `uncertain` 状态归类（已在 L4 修复）**：`plan_task.py:_classify_non_exception_status` 现已包含 `'uncertain'` 并归类为 `failed`；排查时仍建议顺手核查 `step.pending_after.has_pending`。
6. **城市地产领取后暗场/收益动画触发 `estate-pending.txt`**：领取后若结算动画超过核验窗口（如 `暗场或收益动画，累计 1.3s`），即使余额与冷却已实际变化，保守机制仍会写下 `configs/estate-pending.txt` 并停机——**必须由人工核账后在 `ok-sp` UI 归档，严禁脚本擅自删锁**。
7. **测试切忌用 `Mock` 接 1080p 整帧**：`unittest.mock.Mock` 会缓存每次调用实参（单帧 ~6MB），循环数百帧会吃爆数 GB 内存；改用普通函数 + `patch.object(..., new=fn)`。
8. **PP-OCRv6 裁区过宽易误读罗马数字/短词**：例如旅馆 `难度II` 宽裁区易误识为 `难度III`，需配合窄裁区补读 + 几何特征（笔画/高亮槽）交叉验证。
9. **模板文件变动必同步两处校验**：新增/替换 `assets/templates/*.png` 后，必须更新 `assets/templates.sha256` 及 `tools/verify_release.py` 中的清单哈希，再跑 `tests.test_distribution`。
10. **`test_platform_imports` 跨平台约束（已在 L4 后续清理转绿）**：`PLAN_ENV`/`RUN_FILE_ENV` 已迁入 `src/agent_bridge/runner.py`（`plan_task.py` 复用导入），使 `runner.py` 保持纯可移植；`src/agent_bridge/plan_task.py` 因继承 `ok.BaseTask` 已正式登记进 `tests/test_platform_imports.py` 的 `NEEDS_PLATFORM`。
11. **`run_command` Job Object 会回收 `ShellExecuteEx` 子进程**：从 `run_command` 直接拉起 `pythonw.exe` 或 `cmd.exe`（即使带 `lpVerb='runas'`）在命令返回时会被回收；脱离宿主启动后台提权任务请使用 `New-ScheduledTaskPrincipal -LogonType Interactive -RunLevel Highest`（临时注册 → 启动 → 立即注销）。另外提权 `cmd` 下建议传脚本绝对路径而非 `-m src.agent_bridge.runner`。
12. **`check_overlay_close` 同样检查 `legacy_path`**：开启 `局部待核验隔离` 后，除 `has_pending` / `pending_message` 外，`journal.check_overlay_close` 也必须放行 `estate-pending.txt`，否则漫游领礼盒弹出 `已获得` 后会在关闭弹层前抛 `PendingOperationError`（已在 L4 修复）。
13. **`enable_mcp=True` 计划启动偶发 pydantic 循环导入崩溃**：`ok.core.mcp_server.create_mcp_app` 首次导入 `mcp.server` → `pydantic._internal._validators` 时，若恰逢 `shibokensupport` 的 `_mod_uses_pyside` 触发 `inspect.getsource`，会报 `ImportError: cannot import name 'import_string' ... (most likely due to a circular import)`，进程在 `connecting` 阶段直接退出、运行记录停留在 `connecting`、游戏窗口留在运行状态。属启动时序偶发（2026-12-27 01:33 一次，重试即成功），重试 `oksp_run_plan` 即可，不要手改运行记录。
14. **常驻 `ok-sp` stdio MCP 进程会缓存启动时的模块与版本**：会话中途更新仓库或切换提交后，`oksp_status` 现已输出 `mcp_bridge: {loaded_version, disk_version, loaded_head, disk_head, stale}`；若 `stale=true`，需重启 MCP 服务或通过独立进程 `D:\ok-sp\python\python.exe -X utf8 -m src.agent_bridge.runner ...`（支持 `--json -` / `--json-file`）调用。

---

## 9. 实机运行与调试工作流（AI 执行规范）

1. **常规刷本 / 清日常**：严格按外部 skill `ok-sp-automation` 执行：`oksp_status()`（硬检 `pending`）→ `oksp_configure(..., dry_run=True)`（核验消费上限）→ `oksp_run_plan(..., restore_configs_after=True)` → 定时器唤醒 `oksp_poll_run()` → 失败时必用 `read_file` 看最新 `*_boxed.png` 诊断。
2. **零干扰实机调试循环**：`oksp_start_dev_runtime(gui=True)` 或带 `enable_mcp=True` 跑计划 → `oksp_live_screenshot()` 截实时画面 → `oksp_run_code(...)` 测 OCR/模板命中 → 改代码后 `oksp_reload_tasks(...)` 热重载 → 跑 §7 对应单测。
3. **已知待继续验证项（截至 2026-12-26）**：
   - 希尔伯特旅馆 **难度 I / II / III 均已全自动通关并领齐首通奖励**（难度 IV / V 当前仍锁定，零体力已拿满）；`configs/HotelTask.json` 已恢复 `"旅馆难度": "最低"`，无待核验记录。2026-12-27 11:35 以 `旅馆难度=最高` 实机复打：大厅读数最高已解锁仍为 `III`（IV/V 锁定），12/12 通关并领取每周报酬（「积分兑换入口没认准，未领取」），零体力。
   - **三层级进度（2026-12-27）**：辉煌岁月 I/II/III 已通（IV/V 锁）；**窃语与秘辛** I（11:59）、II（12:21，修复 L7 后）12/12 通关，III+ 仍锁定；**摩登时代** I（12:35，积分兑换已领取）、II（12:46，808.9s）12/12 通关，III+ 仍锁定。三层级当前已解锁难度全部清完，继续推进需游戏侧解锁更高难度。L8 已实现「登记页层级与设置不符时自动点返回键回大厅改选设置层级（房间内/续订页仍打画面层级）」与「`自动续打下一难度`（配合`最高`且未开四层速刷）」，离线 16 组回归全绿，待按需实机验证。
   - **06 库拉蒂已 3/3 全通**（2026-12-27 免费模式实机：01:22 第 2 关 12/12、01:32 第 3 关 14/14 竞秘成功；01:32 因窗口失焦检测到手动键鼠安全停机于胜利总结页；11:35 复核轮播「已通关 3/3」，VineTask 以「已到最后一个挑战角色，不重复循环」正常结束）。
   - **后续框架演进方向**（已沉淀 67 帧基线 + `HotelFlightRecorder`）：将 10 套分散 BGR 几何检测器收敛为统一单帧掩码 + `DoorHypothesis` 置信度模型，把门标文字（`战斗/首领/补给/事件`）提升为主锚点、仅在门标离屏 `y<0` 后才切光幕。
   - **既有跨模块差异**：`tests.test_training_reward_approach.test_driver_contract_matches_both_input_drivers` 因 `estate_live.py` 放宽 `('a',)/('d',)` 至 `0 < seconds <= 0.55` 与旧 `sim.driver_accepts()` 不一致而报 1 条失败（本轮未改 `estate_live.py`）。

---

## 10. 维护变更日志（仅保留最近 15 条）

| 日期 | 维护者 | 基线版本 | 变更摘要 |
| :--- | :--- | :--- | :--- |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) + L1/L5/L6~L10 | 合并「城市地产 + 地产协助」单趟开页：`EstateRun`/`EstateModule`/`EstateAssistModule`/`orchestrator` 新增 `supports_estate`/`keep_estate`/`start_on_estate`（独立待核验锁不变，异常回退普通导航），227 项单测全绿；实机 `20261228_102755_b838df` 日常总耗时 `81.2s→60.9s→42.75s`（-47.4%） |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) + L1/L5/L6~L10 | 速度与回调优化：`EstateRun`/`EstateModule`/`EstateAssistModule` 支持 `keep_menu` 菜单直交接（`orchestrator` 允许 `SKIPPED_COOLDOWN` 菜单交接）、`estate_assist.look` 先判 `read_estate` 避免主界面/菜单/城中动向每帧多做 2 次 OCR 并增 `协助耗时` 日志、`pc_cycle` 履迹/成就被吞 Esc 复试等待 `16→6` 帧、`runner.py` 新增内核事件驱动 `wait-run` 回调（零轮询）并同步 `SKILL.md` |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) + L1/L5/L6~L10 | 建立仓库权威工作区 Skill `D:\ok-sp\.agents\skills\ok-sp-automation\SKILL.md`（沉淀全权把关/待核验记录证据核验与单次告知规则、`all_dungeons` 清体力、最小化恢复、计划任务脱离宿主、强制 `schedule` 轮询与日志降噪），全局副本改为重定向存根 |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) + L1/L5/L6~L10 | 实机复测发现并修复声望 40 级突破页缺口：`menu_rewards.read_reputation` 新增识别灰底「前往突破任务」且右侧徽章致 `selected=None` 的状态（不点突破任务，按 `done` 继续核对更低等级）；`test_menu_rewards` 28/28 全绿，实机 `20261228_094248_8c312d` 声望奖励正常跳过、`历练 · 全部消耗 · 英雄的道路` 完成、`侦探行令` 完成 |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) + L1/L5/L6~L10 | 实机调用复盘加固 L10：新增 `DailyUnifiedTask` `all_dungeons`（与 `dungeon`+`rate="自动选择"`）速写直通「全部消耗」60→30 自动清体力、`TrainingTask` 明确拒绝 `自动选择` 并提示用法、`oksp_poll_run` 精简模式过滤 `FeatureSet:read_from_json` 刷屏日志、抑制显式 `自动历练: false` 冗余告警，同步更新 `SKILL.md` 轮询/陈旧 MCP 纪律与 `test_agent_bridge.py` |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) + L1/L5/L6~L10 | 完成 L10 AI 自动化调用链加固：动态内省全部 10 个 `MANUAL_TASKS`、统一 `oksp_run_plan` 作用域待核验拦截、结构化异常透传、精简 `oksp_catalog`/`oksp_poll_run` 返回、`oksp_status` 陈旧代码检测、脱敏终态截图 `final_screenshot`、`--keep-mcp-alive`、`config-set --json -/--json-file`、修复 `SKILL.md` 参数名，并新增 `tools/run_tests_parallel.py` 并发单测入口 |
| 2026-12-27 | Antigravity + Claude Code (ds4.1) | `upstream/main` (`813e9da`) + L1/L5/D1~D3/T1/L6~L9 | 完成 L9 红藤全面提速（`mc_solver` 热点剪枝与有序快路径、`DeckTracker` 03 劳伦/06 库拉蒂接入 `MC_POLICY`、`快速连选多张牌` 与 `自动开启二倍速`），离线验证全量 43 组 `test_vine*`（803 用例 0 失败）与 9 组核心回归 243/243 全绿；待实机验收与按需提交 |
| 2026-12-27 | Antigravity | `upstream/main` (`813e9da`) + L1/L5/D1~D3/T1/L6/L7/L8 | 完成 L8 旅馆「登记页自动回大厅换层级 + 自动续打下一难度」收尾与边界加固：修复 `test_hotel_flow` 3 帧确认用例，补齐实帧返回键校验（未见返回键停等不误登错误层级）、返回大厅后重置 `entry_stage/entry_sent`、`next_unlocked_tier` 仅对设置层级生效与 2.5s 淡入补读，补充 `test_agent_bridge` 目录字段断言；16 组 499 项离线单测全绿，实机只读探针确认客户端当前停在积分兑换页且返回键像素判定稳定；新增陷阱 #14（常驻 MCP 进程缓存 `catalog.py`） |
| 2026-12-27 | Claude | `upstream/main` (`813e9da`) + L1/L5/D1~D3/T1/L6/L7 | 旅馆三层级推进：窃语与秘辛 难度 I（11:59，12/12）→ 难度 II 启动时「页面未识别」，离线复现为 openvino OCR 把「难度 II」读成「难度ⅡI」→ 新增 L7 `_tier_title` 窄裁区补读，实机 12:21 难度 II 12/12 通关（III+ 仍锁）。经 dev runtime 受护栏点击登记页返回键回大厅，12:35 以 `旅馆层级=摩登时代` 通关难度 I（12/12，积分兑换已领取）；12:46 摩登时代难度 II 12/12 通关（808.9s），III+ 仍锁定。三层级已解锁难度全部清完，全程零体力、无待核验 |
| 2026-12-27 | Claude | `upstream/main` (`813e9da`) + L1/L5/D1~D3/T1/L6 | 实机收尾：06 库拉蒂免费模式全通 3/3（第 2 关 01:22 竞秘成功 12/12，第 3 关 01:32 竞秘成功 14/14；01:32 窗口失焦+手动键鼠触发安全停机，非缺陷；11:35 复核轮播 3/3 后按「已到最后一个挑战角色」正常结束）。随后 `HotelTask` `旅馆难度=最高`：大厅最高已解锁仍为 III（IV/V 锁定），12/12 通关、每周报酬已领取，零体力；无待核验记录。新增陷阱 #13（MCP 启动偶发 pydantic 循环导入） |
| 2026-12-26 | Claude | `upstream/main` (`813e9da`) + L1/L5/D1~D3/T1/L6 | L6 实机验证 06 库拉蒂：`PROMPT_FLOOR` `.50→.15` 让亮色手套底胜利提示可确认；`thrown_gone(copies=2)`/`_deck_copies()`（仅角色 6）接受补回同牌面的新手牌，标准牌组不变。实机续局打完第 1 关 12/12（`竞秘成功` 奖励页），停在跳过奖励处（光标归位偏移安全停机），第 2/3 关未推进；`configs/vine-resume.json` 已清理，无待核验记录 |
| 2026-12-26 | Antigravity | `upstream/main` (`813e9da`) + L1/L5/D1~D3/T1 | T1 修复 `training_targets.py` 门标 OCR 上界 `y1: 214→0` 与 `training_run.py` 副本入口门标离屏有界短步逼近（最多 `6×0.25s`），实机连刷 3 场双倍「滚石的炮火」（第 2 阶，`180` 精力）至余 `16/240` |
| 2026-12-26 | Antigravity | `upstream/main` (`813e9da`) + L1/L5/D1~D3 | 实机全链路验收 `DailyUnifiedTask` `5/5 succeeded`（`0` pending）：D1 修复 `detective.read_promo_overlay` 双按钮「获得道具+确认」弹窗（实机点击核验按钮变灰 `228.1/225.9`）；D2 新增 `DailyUnifiedTask._ensure_home_before_daily` 启动自动退回已知子页面（实机通过旅馆/行令/协助总览/城中动向）；D3 修复 `estate_runner.py` 返回复核 `UNKNOWN` 3 次有限复读及 `plan_task.py` 非 `completed` 状态归类。已知待续查：`estate_assist` 3 行「协助报告」像素核验坐标待下次协助完成时实测 |
| 2026-12-26 | Antigravity | `upstream/main` (`813e9da`) + L1/L5 | 在 `upgrade/upstream-main` 分支完成底座升级（保留 `backup/pre-upgrade-20261226`），迁入并适配 `src/agent_bridge/*`（9 任务 + `ActionJournal.for_module`/`blocks_all_inputs` + `windows.game_config`）、无条件 `OK_DISABLE_PYAPPIFY=1`、`--mcp`/`--mcp-port`、`hotel_trace.py` 与 `hotel_replay_bench.py`，落位 370 张上游模板 |
| 2026-12-26 | Antigravity | `v0.0.35` + L1~L5 | 初始化本地 Git 仓库（`main` 分支）：`main.py` 无条件设置 `OK_DISABLE_PYAPPIFY=1`，`.gitignore` 新增 `/python/`，提交首版基线 |
| 2026-12-26 | Antigravity | `v0.0.35` + L1~L5 | 目录扁平化：合并 `cache\`，将 `data\apps\ok-sp\working\*` 与 `python\` 整体上提至 `D:\ok-sp\` 并同步更新 `mcp_config.json`、`server.py`、`SKILL.md` 及文档 |
