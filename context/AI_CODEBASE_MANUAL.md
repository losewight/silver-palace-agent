# ok-sp AI 代码库手册（精简核心索引）

> **目标读者**：接手排障、运行或二开的 AI Agent。本文件控制在 **≤12 KB（单次 `read_file` 可完整读完）**，只留路由、代码安全锚点、测试矩阵与活跃陷阱；**所有使用与维护规则的唯一权威源是 [`.agents/skills/ok-sp-automation/SKILL.md`](../.agents/skills/ok-sp-automation/SKILL.md)**，历史决策见 [decisions.md](decisions.md)。

```yaml
doc_version: 3.3
upstream_baseline: ok-sp upstream/main @ 8f2bb10 (v0.0.43+, selective merge)
last_verified_date: 2027-01-02
working_root: <repo>
embedded_python: python (Python 3.12; python\python.exe / .venv\Scripts\python.exe / py -3.12)
cli_entry: oksp.ps1 (src.agent_bridge.runner)
authoritative_skill: .agents/skills/ok-sp-automation/SKILL.md
```

**按需扩展阅读**（不要默认全读）：
- [module_map.md](module_map.md)：架构分层、4 条核心调用链、14 个 `MANUAL_TASKS` 清单、全仓模块职责地图。
- [local_overrides.md](local_overrides.md)：本机二开改动台账（`U1`–`U2` / `L1`–`L13`）与上游升级自查表。
- [maintenance_log.md](maintenance_log.md)：实机运行规范、阶段验证快照与最近 15 条维护变更日志。

---

## 0. 维护协议

触发以下改动时同步更新对应分卷：新增/删除/重命名 `src/` 模块或改公共协议 → [module_map.md](module_map.md)；新增/修改本机二开或配置字段、升级上游基线 → [local_overrides.md](local_overrides.md)；阶段收尾 → [maintenance_log.md](maintenance_log.md)（变更表仅留最近 15 条）；新踩高频坑 → 本文件 §5。

纪律：只写经源码/测试核实的事实；不贴大段源码、整帧截图、账号/UID/原始日志；本文件保持 **≤12 KB**。

---

## 1. 30 秒任务路由表

| 任务场景 | 首选入口 | 配套测试（均在 `tests/`） |
| :--- | :--- | :--- |
| 启动、CLI `-t` 路由、全局配置 | `main.py`, `src/config.py`, `src/task_registry.py` | `test_main_cli_routing.py`, `test_core.py` |
| 启动器拉起、标题页进大世界 | `src/launcher.py`, `src/game_start.py` | `test_launcher.py`, `test_game_start.py` |
| 窗口绑定、WGC、DPI/分辨率 | `src/{windows,resolution,startup_resize,wgc_compat}.py` | `test_windows_reconnect.py`, `test_windows_startup_binding.py`, `test_viewport_mapping.py`, `test_window_sizes.py` |
| 键鼠派发、失焦恢复、F10 急停 | `src/{estate_live,estate_input}.py`, `src/daily_flow/window_retry.py` | `test_windows_startup_binding.py`, `test_window_lease.py`, `test_daily_resume.py` |
| 一键日常编排、网关、待核验锁 | `src/tasks/DailyUnifiedTask.py`, `src/daily_flow/{orchestrator,actions,journal}.py` | `test_daily_flow.py`, `test_pending_records.py`, `test_architecture_interfaces.py` |
| 城市地产（收益/协助单趟交接） | `src/daily_flow/modules/{estate,estate_assist}.py`, `src/{estate_run,estate_reader}.py` | `test_estate_entry.py`, `test_estate_assist.py`, `test_estate_run.py` |
| 邮件/漫游/行令/声望·成就/签到 | `src/daily_flow/modules/{mail,roam,roam_paging,detective,detective_reader,menu_rewards,pc_cycle,signin}.py` | `test_mail.py`, `test_roam_list.py`, `test_detective.py`, `test_menu_rewards.py`, `test_pc_cycle.py` |
| 战斗、打轴、历练（单本/队列） | `src/tasks/{CombatTask,AxisTask,TrainingTask}.py`, `src/daily_flow/modules/{combat,training_run,training_queue}.py` | `test_combat.py`, `test_combat_entries.py`, `test_axis_task.py`, `test_training_run.py`, `test_training_queue.py` |
| 咖啡/速清 & 红藤（MC / E_s） | `src/tasks/ActivityTask.py`, `src/daily_flow/modules/{coffee*,vine*}.py`, `src/daily_flow/vine_engine/` | `test_coffee.py`, `test_vine.py`, `test_vine_strategy.py`, `test_vine_mc.py`, `test_vine_speedup.py` |
| 旅馆（选人/选卡/寻门/退房） | `src/tasks/HotelTask.py`, `src/daily_flow/modules/hotel*.py`, `src/daily_flow/{char_catalog,char_recog}.py` | `test_hotel_entry.py`, `test_hotel_door.py`, `test_hotel_flow.py`, `test_hotel_roster_and_strategy.py` |
| 悬赏 / 狼人 / 自动采集 / 群猎 / 工坊路线 / 抽卡专页 | `src/tasks/{BountyTask,StreetHuntTask,GatherTask,HerdTask,WorkshopRouteTask,GachaTask}.py` | `test_bounty.py`, `test_gather.py`, `test_architecture_entries.py` |
| Agent 编排、CLI-First、实时调试、配置 API | `oksp.ps1`, `src/agent_bridge/{catalog,config_manager,dev_client,plan_task,runner,headless_stub}.py` | `test_agent_bridge.py` |
| 探索小地图定位（只读实验） | `src/daily_flow/modules/exploration/{geo,locate,pack,replay}.py` | `test_explore_locate.py`, `test_explore_map.py` |
| 模板缩放、OCR、失败摘要、UI | `src/{template_scale,overview}.py`, `src/daily_flow/{ocr,template_match,failure,stop_outcome,report}.py` | `test_template_scales.py`, `test_failure_messages.py`, `test_stop_outcome.py` |

---

## 2. 运行环境与目录红线

- **工作目录 / Python**：`<repo>`；使用 Python 3.12（`python\python.exe`、`.venv\Scripts\python.exe`、`py -3.12` 或 `python`；避免 Python 3.14，`test_architecture` 会报 `__conditional_annotations__` 伪错）。项目内嵌 Python 含 `ok-script 3.0.26`、`mcp`、`cv2`、`onnxocr-ppocrv6`、`pywin32`、`openvino`。
- **本仓库已扁平化并启用 Git（`main`）**：`main.py` 设置 `OK_DISABLE_PYAPPIFY=1`；源码态已移除 `ok-sp.exe` 与 PyAppify 更新器。
- **不入库 / 脱敏目录**（已 `.gitignore`）：`python/`、`configs/`、`logs/`、`screenshots/`、`reports/`、`cache/`（可能含账号/UID/个人配置，禁公开或提交）。
- **跨平台导入纪律**：新模块**不得在顶层**导入 `win32api`/`win32gui`/`psutil`/`ok`/`PySide6`，改为函数内延迟导入（除非列入 `tests/test_platform_imports.py` 的 `NEEDS_PLATFORM`）。
- **搜索降噪**：根目录 `.rgignore` 默认排除 `tasks/`（不删除原文件）；需查旧任务卡用 `rg --no-ignore`。

---

## 3. 安全不变量与待核验锁（不可削弱）

1. **纯视觉 + 标准键鼠**：禁读内存、DLL 注入、改封包、绕过反作弊；不调用在线模型实时识图。
2. **F10 最高优先级急停**：虚拟键码 `0x79`，贯穿启动等待、失焦拉回、光标归位、持键与复核；按下立即 `hard_stop`。
3. **窗口身份绑定**：校验 `hwnd / pid / create_time / exe(SilverPalaceClient-Win64-Shipping.exe) / class(UnrealWindow) / title(SilverPalace) / client_size`；仅 16:9（偏差 ≤0.5%，`200·|9w−16h| ≤ 16h`）且 `1280×720..3840×2160` 允许输入。
4. **绝不盲点遮挡物**：点击前 `WindowFromPoint` 必须命中已绑定 `hwnd`；非置顶遮挡仅按安全配置尝试拉回前台，置顶遮挡抛 `WindowTemporarilyBlocked` 暂缓。
5. **待核验锁文件**（`configs/daily-pending.json`、`estate-pending.txt`、`daily-pending-{coffee,vine-shop,achievement,reputation,estate-assist}.json`、`daily-pending-{blocked,archiving}-*.json`）：归档/授权/局内作用域规则见唯一权威文档 [SKILL.md §0](../.agents/skills/ok-sp-automation/SKILL.md)，本索引不复写细则。
6. **帧独立性与隐私脱敏**：`FrameGate` 拒收复用缓冲区（`np.may_share_memory`）与非递增时间戳；`blur_area` 遮挡左下 UID，无法确认无留边时输出占位图。

---

## 4. 定向测试命令矩阵（改完必跑）

```powershell
Set-Location <repo>
$PY = 'python'  # Python 3.12：python\python.exe / .venv\Scripts\python.exe / py -3.12

# 1. Agent 桥接 + 架构/循环/冷启动/跨平台自检（改 agent_bridge 或依赖必跑）
& $PY -X utf8 -m unittest tests.test_agent_bridge tests.test_architecture tests.test_import_cycles tests.test_architecture_entries tests.test_platform_imports -v

# 2. 窗口输入 + 启动 + 日常恢复 + 地产 + 战斗核心回归
& $PY -X utf8 -m unittest tests.test_windows_reconnect tests.test_windows_startup_binding tests.test_window_lease tests.test_launcher tests.test_daily_resume tests.test_estate_entry tests.test_estate_assist tests.test_training_scroll tests.test_combat tests.test_main_cli_routing

# 3. 希尔伯特旅馆回归
& $PY -X utf8 -m unittest tests.test_hotel_entry tests.test_hotel_flow tests.test_hotel_roster_and_strategy tests.test_hotel_cards tests.test_hotel_door tests.test_hotel_special tests.test_hotel_buff_visibility tests.test_hotel_combat_regression

# 4. 历练与队列回归 / 模板清单
& $PY -X utf8 -m unittest tests.test_training tests.test_training_run tests.test_training_queue tests.test_training_energy_reserve tests.test_daily_training
& $PY -X utf8 -m unittest tests.test_architecture_interfaces tests.test_distribution tests.test_pending_records

# 5. 全量或并发单测（大改动/发版前）
& $PY -X utf8 tools/run_tests_parallel.py
& $PY -X utf8 -m unittest discover -s tests
```

---

## 5. 高频陷阱与排障速查（活跃项）

1. **`object.__new__(LiveInput)` 绕过 `__init__`**：新增实例属性须在类体声明同名默认值，否则离线单测批量 `AttributeError`。
2. **`PynputInteraction.move()` 回调 `clickable()`**：严禁在 `clickable()` 内调用 `self.move()`（无限递归）；须直接设底层光标并复核。
3. **离线单测与全局配置隔离**：无环境变量且 `og.global_config` 未初始化时，前台恢复类开关应安全退回默认值，勿让本机 `configs/` 污染单测。
4. **`AgentPlanTask` 调子任务须设 `_enabled = True`**：否则 `TaskExecutor.check_enabled()` 抛 `TaskDisabledException`；退出时已按 `uncertain` 归类 `failed`（仍建议复核 `step.pending_after.has_pending`）。
5. **地产领取动画超时触发 `estate-pending.txt`**：结算动画超核验窗时仍会保守落锁停机；无足够未扣费/未领奖证据时严禁脚本删锁，交由人工核账后经 UI 归档。
6. **单测禁用 `Mock` 接 1080p 整帧**：`Mock` 缓存实参（单帧 ~6 MB），循环数百帧会吃爆内存；改用 `patch.object(..., new=fn)`。
7. **PP-OCRv6 宽裁区易误读罗马数字/短词**：如旅馆 `难度II` 误读 `难度III`，需窄裁区补读 + 几何笔画交叉验证。
8. **模板变更同步两处校验**：新增/替换 `assets/templates/*.png` 后同步 `assets/templates.sha256` 与 `tools/verify_release.py`，再跑 `tests.test_distribution`。
9. **`test_platform_imports` 约束**：`src/agent_bridge/runner.py` 保持纯可移植；`plan_task.py` 继承 `ok.BaseTask` 已登记 `NEEDS_PLATFORM`。
10. **脱离宿主提权与自动拉起**：`runner.py run`/`plan` 内置临时交互式最高权限计划任务脱离 `run_command` Job Object，并默认 `--auto-launch`（游戏未开时经隔离 `LauncherTask` 子进程拉起）；`oksp.ps1` 会临时切换 `$OutputEncoding` 为 UTF-8 防 PS 5.1 管道中文乱码。
11. **`check_overlay_close` 也检查 `legacy_path`**：局部待核验隔离须同时在 `has_pending`、`pending_message`、`check_overlay_close` 放行 `estate-pending.txt`。
12. **`enable_mcp=True` 偶发 pydantic 循环导入**：`create_mcp_app` 启动时序偶发（进程停在 `connecting`），直接重试 `.\oksp.ps1 run`/`plan`，勿手改运行记录。
13. **外部 `ok-sp` MCP 已退役归档（CLI-First）**：原 `ok-sp-agent/server.py` 与配置项已归档（本机历史备份），统一使用 `.\oksp.ps1` 杜绝 stale 缓存与忘挂 waiter。
14. **勿用 Python 3.14 跑架构自检**：`tests.test_architecture` 在 Python 3.14 会报 `catalog.py:0 ['__conditional_annotations__']` 伪错，统一用 Python 3.12（`.\oksp.ps1` / `python\python.exe` / `.venv\Scripts\python.exe` / `py -3.12`）。
