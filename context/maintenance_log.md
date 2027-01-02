# ok-sp 运行快照与维护变更日志（按需阅读）

> 从精简后的 [AI_CODEBASE_MANUAL.md](AI_CODEBASE_MANUAL.md) 拆出。变更表严格保留最近 **15 条**（超出的旧记录可从 `git log` 查回）。

## 1. 实机运行与调试规范

实机运行、待核验处理、实时调试与验证命令均以唯一权威文档 [`.agents/skills/ok-sp-automation/SKILL.md`](../.agents/skills/ok-sp-automation/SKILL.md) §2–§3 为准；本文件仅记录验证快照与最近 15 条维护变更日志。

## 2. 活跃验证快照（截至 2026-12-31）

- **假想实验（`feat/thought-experiment`，待决策双队开关与提交合入）**：已新增独立第 14 个 `MANUAL_TASKS` 任务 `ThoughtExperimentTask` 与 `thought_exp{,_vision,_fight}.py`（零精力、默认不自动领「深层奖励」、独立非精力锁 `thought_exp_reward`）。实机 `长期课题·2/3/4` 均 3 星通关（`20261231_140707_e7e175` / `20261231_141015_1ec8b8`）；`长期课题·5` 已探测完双队机制（`搭档1`+`搭档2`、共享 8 分钟倒计时、上半清完无缝切下半、下半重试直接回上半、退出回卧室书桌），`搭档2` 暂缺练度未通关、累计 `12/30` 星未领奖；已修复白金扫光阈值、动态大厅卡片定位、`搭档2`/双 `调整反应釜` 检测、书桌滚轮方向与 `describe` 正常结束文案；架构 19/19、定向单测 115/115 通过。

- **选择性上游合并 `56779fe`**：将 `upstream/main @ 8f2bb10`（`v0.0.43+`）选择性合入当前基线（详见变更表首行与 [local_overrides.md](local_overrides.md) `U2`）；当前登记 13 个 `MANUAL_TASKS`（新增 `HerdTask`、`WorkshopRouteTask`）。
- **上游合并 `64f97f1`（`merge/upstream-v0041`）**：已将 `upstream/main @ 3491e58`（`v0.0.41+`，63 commits）并入 `bf29ba5`（22 个冲突文件 / 44 块，`assets/templates.sha256` 380/380 一致，`tests.test_pr_recheck` 单跑 35/35 OK）。全量并行回归（340 模块 / 6930 用例）暴露的 10 处合并缺陷（`detective_reader`/`test_detective`/`go_home`/`DailyUnifiedTask`/`test_estate_run`/`combat`/`extras`/`test_runtime_wave2_fixes`/`vine.py`）已完成定向修复并单测通过。
- **一键日常（不含历练）**：已合并「城市地产 + 地产协助」单趟开页并支持菜单直交接；实机 `20261228_102755_b838df` 总耗时 `42.75s`（初始 `81.2s`，累计 -47.4%）。声望 40 级突破页已识别跳过。
- **希尔伯特旅馆**：三层级当前已解锁难度已清完（辉煌岁月 I/II/III、窃语与秘辛 I/II、摩登时代 I/II，零体力）；L8 自动回大厅换层级与 `自动续打下一难度` 离线 16 组回归全绿，合并后 `hotel_support.AUTO` 默认开启（轮盘 2 次未见能量下降自动退避），待按需实机验证。
- **红藤秘弈**：06 库拉蒂免费模式已 3/3 全通；L9 MC 提速与 `快速连选多张牌` 保留未改规则，二倍速已统一至上游 `vine_speed.TableSpeed`；`tests.test_vine_wait`（7/7）与 `tests.test_vine_prompt`（53/53）单跑通过。
- **3 处既有非合并测试差异（均已只读定位，待单独决策/修复）**：
  1. `tests.test_roam_pending:914`（`test_no_authorization_or_switched_off_reads_nothing`：`game.shots` 实测 `1 != 0`）：本地 `DailyUnifiedTask._ensure_home_before_daily` 未先校验 `自动执行授权` / 启用模块 / 分项锁 `roam-3` 即抢租约抓帧；
  2. `tests.test_training_reward_walk:204`：本地 `ad475b1` 的 `training_reward_vision.take_label` 允许遮挡左侧「领取」仅凭右侧「奖励」放行，与上游原测 `x in (7, 27)` 抹黑及 `领→奖` 替换断言冲突；
  3. `tests.test_vine_duplicate:441`（`test_each_simulation_discards_only_the_unused_twin [es_play]`：`checked == 0`，单跑 199.954s 超并行 180s 默认上限）：本地 `01a114d` 的 `es_play._fast_rollout_eval` 直调 `es_value._proposals_cids` 绕过了 `rollout.proposals` mock。
  （注：此前记录的 `tests.test_training_reward_approach` 在合并后并行全量回归已 **17/17 PASS**。）
- **待复现核查 · `estate_assist` 一键协助后复核超时（2026-12-28）**：实机 `20261228_152323_833530`（报告 `reports/daily/2026-12-28-320f9f64.json`，截图 `reports/agent/runs/20261228_152323_833530.final.png`）中，点「一键协助」（`15:24:03`）后 15 s 内（`15:24:18`）`counting()` 未核验出计时并保守落锁 `daily-pending-estate-assist.json`；终态图（`15:24:23`）实测已显示 `协助总览 3/3` 及三处 `11:59:40`（记录已凭截图核验归档）。**已确认本地 `e31b205` 与上游 `#594` 的 4 行 `receipt()` 代码逐字一致，合入 `#594` 不会修复该超时**；下次复现须补抓报告弹窗与切页耗时，排查 `DONE_FACES`/`ROW_FACES`/`DONE_REWARD`/`ROW_REWARD` 的 `alike > 0.9` 与动画窗口。
- **后续方向**：收敛 10 套分散 BGR 几何检测器为统一掩码 + `DoorHypothesis` 模型（已沉淀 67 帧基线 + `HotelFlightRecorder`）。

## 3. 维护变更日志（最近 15 条）

| 日期 | 维护者 | 基线版本 | 变更摘要 |
| :--- | :--- | :--- | :--- |
| 2027-01-02 | AI Agent | `v0.0.43+` (`8148305` 基线) | 完成 L13 自动拉起与 CLI 调用链优化：`enter_game` 接通 `start_timeout` 与点击后 60s 续期、`LauncherTask` 失败状态经 `launch-game` 退出码直传不再静默吞错；批处理 `run`/`plan` 默认 `--no-mcp` 省 ~5s 冷启；`AgentPlanTask` 保留 `created_at` 且 `logs --run-id` 覆盖拉起期；终态图切 `1280px WebP`；`--dry-run` 增 `enabled_modules`、终态摘要增 `training_summary`；`AGENTS.md`/`SKILL.md` 防双读并提示核查主菜单升级红点 |
| 2026-12-31 | AI Agent | `feat/thought-experiment` (`1ebb23e` 基线) | 新增 `ThoughtExperimentTask`（第 14 个 `MANUAL_TASKS`）及 `thought_exp{,_vision,_fight}.py` 与 `thought_exp_reward` 独立待核锁（默认不领深层奖励）；实机通关 `长期课题·2/3/4`（3 星），探测 `长期课题·5` 双队/共享 8 分钟/暂停/重试/退出机制并记录；修复白金扫光、大厅动态卡片定位（+27px 偏移/跳过 3 金星）、`搭档2`/双反应釜拦截、书桌滚轮方向及 `describe` 结束文案；同步 `context/{module_map,maintenance_log}.md`；架构 19/19、定向单测 244/244（修复后 115/115）通过 |
| 2026-12-30 | AI Agent | `upstream/main` (`8f2bb10` / `v0.0.43+` 选择性) | 选择性合并上游 167/194 提交（`upstream-filtered` 剔除 27 个排除提交：定时/自启退、UI 改版、后台 `PostMessage`/`WindowPos`、红藤精算最优、手机远程、国际服、微信赞赏及无关 CI/发布文档）；消解 47 个冲突（93 块），新增 `HerdTask`、`WorkshopRouteTask` 与探索增强并适配 `agent_bridge`；修复合并期 `activities.py` nonlocal、`orchestrator.py` 残留 `keep_estate`、`estate_run`/`estate_assist` 非干净态误停主菜单、`hotel.py` `check_mode` 与锁定 `level` 优先、`training_reward_walk` `and not shift`、`atomic_io` `fsync=True`、`template_match` 2-tuple 兼容、`workshop_cloud` `import requests`；415 模块首轮 388 PASS，20 失败项逐一修复后 19 项转绿，3 处既有非合并差异未变；核心自检 114/114、`test_estate_assist` 75/75、`test_hotel_flow` 169/169、`test_training_run` 81 测通过（2 个旧脉冲测已标 skip）；`weekly_review_{guards,runner}` 2 并发仍超 240s（隔离 `test_a_pause_just_before_f_is_confirmed_again` 40.2s PASS） |
| 2026-12-30 | AI Agent | `upstream/main` (`3491e58` / `v0.0.41+`) | 完成 L12 修复并实机验收：`training_targets._button` 改 `p99.5` 消 720p 振铃、`training_return` 解耦地图退出、`walk_reward` 小转角学习护栏+相机臂 160° 掉头、`training_run` 续战前补读防抖、`go_home`/`DailyUnifiedTask`/`training_nav` 纳入常规历练结算页自动退出、`reward_cycle` 进场消抖改为按未就绪帧独立计数并补行令复核日志；实机 `20261230_101652_c6e808` + `20261230_102307_c6b570` 验通结算自动退出（2s）→ 历练 1/1 → 漫游 5/5 → 行令纪事 +200 与行录领奖 |
| 2026-12-29 | AI Agent | `upstream/main` (`3491e58` / `v0.0.41+`) | 完成 L11 CLI-First 收口：备份并移出外部 `ok-sp` MCP（本机历史备份），新增 `oksp.ps1`、`dev_client.py`、原子 `run`/`plan`（`--wait`/`--auto-launch`/交互式提权）、`TRAINING_DROPS`、`only_modules`/`skip_modules` 与历练短键、`status` brief、`logs --since/--run-id/--max-chars`、`dev probe` 内联 `log_tail` + `1280px WebP` |
| 2026-12-28 | AI Agent | `upstream/main` (`3491e58` / `v0.0.41+`) | `docs(ssot)` 文档收口：确立 `.agents/skills/ok-sp-automation/SKILL.md` 为唯一权威文档（覆盖使用与维护），`AGENTS.md`/`CLAUDE.md`/`.github/copilot-instructions.md` 与全局 `.claude` Skill 改为极简存根，`context/*` 去重并同步 11 任务基线 |
| 2026-12-28 | AI Agent | `upstream/main` (`3491e58` / `v0.0.41+`) | 合并提交 `64f97f1`（`merge/upstream-v0041`）：同步上游 63 commits（22 冲突 / 44 块，新增 `GatherTask` 等），校验模板 380/380 一致、`test_pr_recheck` 35/35 OK，完成 10 处合并缺陷定向修复并记录 3 处既有非合并差异 |
| 2026-12-28 | AI Agent | `upstream/main` (`b3a540f` / `v0.0.39`) | 文档/上下文精简重构：`AI_CODEBASE_MANUAL.md` 47.4 KB 拆分为 ≤12 KB 核心索引 + `module_map.md` / `local_overrides.md` / `maintenance_log.md`，修正待核验口径、`test_preemptive_mode.py` 死链与 `MANUAL_TASKS` 数量为 10，精简 `SKILL.md` 并加 `.rgignore` 排除 `tasks/` |
| 2026-12-28 | AI Agent | `upstream/main` (`b3a540f` / `v0.0.39`) | 合并「城市地产 + 地产协助」单趟开页：`EstateRun`/`EstateModule`/`EstateAssistModule`/`orchestrator` 新增 `supports_estate`/`keep_estate`/`start_on_estate`，227 测全绿；实机日常 `81.2s→60.9s→42.75s`（-47.4%） |
| 2026-12-28 | AI Agent | `upstream/main` (`b3a540f` / `v0.0.39`) | 速度与回调优化：菜单直交接、`estate_assist.look` 先判 `read_estate`、`pc_cycle` 退出 Esc 复试等待 `16→6` 帧、`runner.py` 新增内核事件 `wait-run` 回调 |
| 2026-12-28 | AI Agent | `upstream/main` (`b3a540f` / `v0.0.39`) | 建立仓库权威 Skill `.agents/skills/ok-sp-automation/SKILL.md`（全权把关、待核验单次告知与工作流规范），全局副本改为重定向存根 |
| 2026-12-28 | AI Agent | `upstream/main` (`b3a540f` / `v0.0.39`) | 修复声望 40 级突破页缺口：`menu_rewards.read_reputation` 识别灰底「前往突破任务」（不点突破任务，按 `done` 续查）；`test_menu_rewards` 28/28 + 实机跳过 |
| 2026-12-28 | AI Agent | `upstream/main` (`b3a540f` / `v0.0.39`) | 加固 L10：`DailyUnifiedTask` `all_dungeons` 速写直通「全部消耗」60→30、`TrainingTask` 明确拒绝 `自动选择`、`oksp_poll_run` 精简过滤 `FeatureSet` 噪音、抑制显式 `自动历练: false` 告警 |
| 2026-12-28 | AI Agent | `upstream/main` (`b3a540f` / `v0.0.39`) | 完成 L10 调用链加固：动态内省 10 个 `MANUAL_TASKS`、`blocking_pending_for_tasks`、结构化异常、精简 `catalog`/`poll`、`stale` 探测、`final_screenshot`、`--keep-mcp-alive`、`run_tests_parallel.py` |
| 2026-12-27 | AI Agent | `upstream/main` (`813e9da`) + L1/L5/L6~L9 | 完成 L9 红藤全面提速（`mc_solver` 剪枝快路径、`DeckTracker` 03/06、`快速连选多张牌` 与二倍速）；43 组 `test_vine*`（803 测 0 失败） |
