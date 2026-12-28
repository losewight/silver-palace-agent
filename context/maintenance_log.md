# ok-sp 运行快照与维护变更日志（按需阅读）

> 从精简后的 [AI_CODEBASE_MANUAL.md](AI_CODEBASE_MANUAL.md) 拆出。变更表严格保留最近 **15 条**（超出的旧记录可从 `git log` 查回）。

## 1. 实机运行与调试规范

1. **常规刷本 / 清日常**：按权威 Skill [SKILL.md](../.agents/skills/ok-sp-automation/SKILL.md) 执行：`oksp_status()`（检 `pending` 与 `stale`）→ 必要时 `oksp_catalog()` → 消费步骤 `oksp_configure(..., dry_run=True)` → `oksp_run_plan(..., restore_configs_after=True)` → **`runner.py wait-run` 事件回调等待**（零定时轮询）→ 失败时必用 `read_file` 看 `final_screenshot` / 最新 `*_boxed.png` 诊断。
2. **零干扰实机调试循环**：`oksp_start_dev_runtime(gui=True)` 或带 `enable_mcp=True` 跑计划 → `oksp_live_screenshot()` → `oksp_run_code(...)` 测 OCR/模板 → `oksp_reload_tasks(...)` 热重载 → 跑 [AI_CODEBASE_MANUAL.md §4](AI_CODEBASE_MANUAL.md) 对应单测。

## 2. 活跃验证快照（截至 2026-12-28）

- **一键日常（不含历练）**：已合并「城市地产 + 地产协助」单趟开页并支持菜单直交接；实机 `20261228_102755_b838df` 总耗时 `42.75s`（初始 `81.2s`，累计 -47.4%）。声望 40 级突破页已识别跳过。
- **希尔伯特旅馆**：三层级当前已解锁难度已清完（辉煌岁月 I/II/III、窃语与秘辛 I/II、摩登时代 I/II，零体力）；L8 自动回大厅换层级与 `自动续打下一难度` 离线 16 组回归全绿，待按需实机验证。
- **红藤秘弈**：06 库拉蒂免费模式已 3/3 全通；L9 MC 提速与 `快速连选多张牌` 离线 803 测全绿，二倍速已统一至上游 `vine_speed.TableSpeed`。
- **已知既有差异**：`tests.test_training_reward_approach.test_driver_contract_matches_both_input_drivers` 因 `estate_live.py` 放宽 `('a',)/('d',)` 至 `0 < seconds <= 0.55` 与旧 `sim.driver_accepts()` 不一致报 1 条失败。
- **待复现核查 · `estate_assist` 一键协助后复核超时（2026-12-28）**：实机 `20261228_152323_833530`（报告 `reports/daily/2026-12-28-320f9f64.json`，截图 `reports/agent/runs/20261228_152323_833530.final.png`）中，领取仲夏夜宴会厅/滨河公园/光见教堂并点「一键协助」（`assist_again`，`15:24:03`）后，15 s 内（`15:24:18`）`counting()` 未核验出计时并保守落锁 `daily-pending-estate-assist.json`；但终态截图（`15:24:23`，`1920×1080`）ONNXOCR 实测已显示 `城市地产 / 协助总览`、`已达到协助上限: 3/3` 及三处全部计时 `11:59:40`（`召回`），行坐标与 `estate_assist_ui.py` 误差 ≤0.5 px（记录已凭截图核验归档）。已排除 `_count()` 缺 `\s*`（`gift_ui.read()` 已去空白）。因缺「协助报告」弹窗实帧，暂未改动 `estate_assist_ui.py`；下次复现时补抓报告弹窗与切页耗时，重点核对 `DONE_FACES` / `ROW_FACES` / `DONE_REWARD` / `ROW_REWARD` 的 `alike > 0.9` 匹配度及切页动画窗口。
- **后续方向**：收敛 10 套分散 BGR 几何检测器为统一掩码 + `DoorHypothesis` 模型（已沉淀 67 帧基线 + `HotelFlightRecorder`）。

## 3. 维护变更日志（最近 15 条）

| 日期 | 维护者 | 基线版本 | 变更摘要 |
| :--- | :--- | :--- | :--- |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) | 文档/上下文精简重构：`AI_CODEBASE_MANUAL.md` 47.4 KB 拆分为 ≤12 KB 核心索引 + `module_map.md` / `local_overrides.md` / `maintenance_log.md`，修正待核验口径、`test_preemptive_mode.py` 死链与 `MANUAL_TASKS` 数量为 10，精简 `SKILL.md` 并加 `.rgignore` 排除 `tasks/` |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) | 合并「城市地产 + 地产协助」单趟开页：`EstateRun`/`EstateModule`/`EstateAssistModule`/`orchestrator` 新增 `supports_estate`/`keep_estate`/`start_on_estate`，227 测全绿；实机日常 `81.2s→60.9s→42.75s`（-47.4%） |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) | 速度与回调优化：菜单直交接、`estate_assist.look` 先判 `read_estate`、`pc_cycle` 退出 Esc 复试等待 `16→6` 帧、`runner.py` 新增内核事件 `wait-run` 回调 |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) | 建立仓库权威 Skill `.agents/skills/ok-sp-automation/SKILL.md`（全权把关、待核验单次告知与工作流规范），全局副本改为重定向存根 |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) | 修复声望 40 级突破页缺口：`menu_rewards.read_reputation` 识别灰底「前往突破任务」（不点突破任务，按 `done` 续查）；`test_menu_rewards` 28/28 + 实机跳过 |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) | 加固 L10：`DailyUnifiedTask` `all_dungeons` 速写直通「全部消耗」60→30、`TrainingTask` 明确拒绝 `自动选择`、`oksp_poll_run` 精简过滤 `FeatureSet` 噪音、抑制显式 `自动历练: false` 告警 |
| 2026-12-28 | Antigravity | `upstream/main` (`b3a540f` / `v0.0.39`) | 完成 L10 调用链加固：动态内省 10 个 `MANUAL_TASKS`、`blocking_pending_for_tasks`、结构化异常、精简 `catalog`/`poll`、`stale` 探测、`final_screenshot`、`--keep-mcp-alive`、`run_tests_parallel.py` |
| 2026-12-27 | Antigravity + Claude Code | `upstream/main` (`813e9da`) + L1/L5/L6~L9 | 完成 L9 红藤全面提速（`mc_solver` 剪枝快路径、`DeckTracker` 03/06、`快速连选多张牌` 与二倍速）；43 组 `test_vine*`（803 测 0 失败） |
| 2026-12-27 | Antigravity | `upstream/main` (`813e9da`) + L1/L5/L6~L8 | 完成 L8 旅馆登记页自动回大厅换层级 + `自动续打下一难度` 与边界加固；16 组 499 测全绿；新增 MCP 缓存陷阱提示 |
| 2026-12-27 | Claude | `upstream/main` (`813e9da`) + L1/L5/L6/L7 | 旅馆三层级推进：窃语与秘辛 I/II（修复 L7 `_tier_title` 窄裁区补读）与摩登时代 I/II 12/12 通关，零体力无待核验 |
| 2026-12-27 | Claude | `upstream/main` (`813e9da`) + L1/L5/L6 | 实机收尾：06 库拉蒂免费模式 3/3 全通；旅馆辉煌岁月 `最高` 仍为 III（12/12 + 每周报酬），零体力 |
| 2026-12-26 | Claude | `upstream/main` (`813e9da`) + L1/L5/L6 | L6 实机验证 06 库拉蒂：`thrown_gone(copies=2)` / `_deck_copies()` 通过第 1 关 12/12（`PROMPT_FLOOR` 随后于 `merge 134f325` 恢复 `0.50`） |
| 2026-12-26 | Antigravity | `upstream/main` (`813e9da`) + L1/L5/D1~D3/T1 | T1 修复 `training_targets.py` 门标 OCR 上界 `y1: 214→0` 与离屏短步逼近，实机连刷 3 场双倍滚石的炮火 |
| 2026-12-26 | Antigravity | `upstream/main` (`813e9da`) + L1/L5/D1~D3 | 实机验收 `DailyUnifiedTask` `5/5 succeeded`（D1 弹窗双按钮、D2 启动自动退回主界面、D3 返回复核补读） |
| 2026-12-26 | Antigravity | `upstream/main` (`813e9da`) + L1/L5 | 完成底座升级（保留 `backup/pre-upgrade-20261226`）、迁入 `src/agent_bridge/*` 与 370 张模板并完成本地 Git 初始化（更早条目如扁平化迁移见 `git log`） |
