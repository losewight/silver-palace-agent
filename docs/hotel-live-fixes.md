# 希尔伯特旅馆（ok-sp）实机调试与修复记录

> 基于 `ok-sp v0.0.35` 在《白银之城》实机（`1920×1080` / 125% DPI / 辉煌岁月层级 · 难度 I · 零体力）开展的 5 轮联调、根因定位、修复实现与回归测试记录。

## 1. 当前联调进度

| 阶段 / 环节 | 状态 | 说明 |
| :--- | :--- | :--- |
| 辉煌岁月层级切难度（`II → I`） | 已实机验证 | 修复空阵容 `配置阵容` 按钮与 `难度II` 宽裁区误读 |
| 登记入住 & 进 1/8 房 | 已实机验证 | 难度 I 已有保存阵容直接进房；空阵容开自动选人后可进选人页 |
| 1/8、2/8 房自动战斗与结算 | 已实机验证 | 识别战斗胜利横幅安全交回 |
| 左下轮盘识别 & 智能选卡 | 已实机验证 | 识别主控 `侦探`，第 1、2 房催化剂均优先选 `发烟硫` |
| 1/8 → 2/8 房 3D 寻门穿门 | 已实机验证 | 锁战斗门 → 比例转向 → 半程校正 → 穿门换房 |
| 2/8 房贴门近景穿门（横移/脱困） | 已修复，待实机复测 | 修复 `portal_until=0` 秒断、`光幕` 贴脸转镜头、补齐单次 `S` 后退脱困 |
| 3/8 ~ 8/8 房（补给/事件/首领/退房） | 待下一轮实机验证 | 游戏当前停在 2/8 房门前，零体力消耗，无待核验记录 |

## 2. 已定位并修复的 6 项核心 Bug

1. **空阵容登记页按钮文案为「配置阵容」导致超时**（`src/daily_flow/modules/hotel_entry.py`、`src/daily_flow/modules/hotel.py`）
   - 默认高亮最高解锁档（如 `难度 II`）未配队时按钮为 `配置阵容`，原代码硬判 `!= '登记入住'` 导致无法切回 `难度 I` 或进入选人页。
   - 修复：`_registration()` 同时支持 `登记入住` 与 `配置阵容`；未开「旅馆自动选人」时通过 `registration_reject_reason()` 给出明确提示；开启自动选人后先切目标难度再点 `配置阵容难度<tier>`，透传 `expected / authorized` 给选人页。
2. **`难度II` 宽裁区误读为 `难度III`**（`src/daily_flow/modules/hotel_entry.py`）
   - PP-OCRv6 宽裁区 `(1430, 132, 1565, 174)` 会将 `难度II` 读成 `难度III`，原窄裁区补读仅覆盖 `III`。
   - 修复：将窄裁区补读扩展至 `I / II / III`，仍保留 OCR + 逐列笔画 + 唯一高亮槽三方一致校验。
3. **近门步行漏跟 `_floor_portals` 与同轴判距过严**（`src/daily_flow/modules/hotel_door.py`）
   - `DoorTrack.follow(walking=True)` 在 `top >= 610` 分支未调用 `_floor_portals(frame)`；人物半身遮挡门槛左半侧后重心偏开 ~95px 被 `<= 80` 拒判。
   - 修复：步行跟踪补齐 `[*_threshold_openings(frame), *_floor_portals(frame)]`；新增 `_coaxial_portal()` 在脚下门槛（`top >= 610`）允许门洞半宽内偏移（`<= min(125, width // 2 + 15)`）并校验新旧门洞连续性。
4. **双开门流光波谷导致 `_panel_openings` 漏检**（`src/daily_flow/modules/hotel_door.py`）
   - 金色竖边流光动画暗谷落在上段 230px 内时覆盖率跌至 0.452（< 0.65）。
   - 修复：补充全高竖边（`bottom..610` 覆盖率 `>= 0.45`）判断，仍要求门楣 + 暗门芯 + 竖边 + 脚下大面积金光四重同时成立。
5. **`横移对准门洞` 将 `portal_until` 清零导致 0.03s 秒断**（`src/daily_flow/modules/hotel_door.py`、`src/daily_flow/modules/hotel.py`）
   - `_portal_direction()` 返回 `横移对准门洞` 前置 `self.portal_until = 0.`，进入 `W + A/D` 步行第 1 帧即触发 `monotonic() > 0.0` 强行松键；且原 `duration` 使用了 `6.0s`。
   - 修复：返回 `横移对准门洞` 时设置 `self.portal_until = monotonic() + 1.2`；`hotel.py` 改为 `0.22~0.38s` 有界短脉冲（`STRAFE_SECONDS = 0.38`）；`follow(..., strafe=side)` 在向中线收敛期间保持按键，进入 `±15px` 立即松开横移防过冲。
6. **贴门 `光幕` 原地转镜头挡死门洞 + 缺少后退脱困**（`src/daily_flow/modules/hotel_door.py`、`src/daily_flow/modules/hotel.py`）
   - 贴近脚下门槛（`top >= 610`）时 `光幕` 原先发 `left_small / right_small` 转动镜头，会把敞开的门板转到镜头与门洞之间；丢目标后原地连丢 8 帧即停机。
   - 修复：贴近脚下门槛（`top >= 610`）的 `光幕` 改走短横移 `A/D`；新增每房最多 1 次的有界单次后退脱困（`BACKOFF_SECONDS = 0.75`，`MAX_BACKOFFS = 1`），仅在曾确认脚下近门光幕且同房连续丢失 4 帧后经三帧复核触发短按 `S` 后退半步并重置 `DoorTrack`。
7. **Agent 桥接层补强**（`src/agent_bridge/plan_task.py`）
   - `HotelTask` 存在 `旅馆停止` 时正确归类为 `partial`（已进房）或 `failed`（未进房），并在停止后自动收集 `screenshots/*_旅馆待接手_*.png` 至 `diagnostic_screenshots`。

## 3. 测试验证

```powershell
Set-Location <repo>
& python -X utf8 -m unittest tests.test_hotel_entry tests.test_hotel_flow tests.test_hotel_roster_and_strategy tests.test_hotel_cards tests.test_hotel_door tests.test_hotel_special tests.test_hotel_buff_visibility tests.test_hotel_combat_regression tests.test_agent_bridge tests.test_estate_assist -v
```

- 结果：`Ran 216 tests in 11.486s — OK`（全部通过）。

## 4. 注意事项与续测计划

- 原 PyAppify 启动器及更新配置（`app.json` 等）已于 2026-12-26 移除并扁平化至仓库根目录。
- 下一轮直接从当前 2/8 房续跑 `HotelTask`（`旅馆难度: "最低"`，零体力）验证：① 2/8 房贴门脱困与横移穿门；② 3/8 ~ 8/8 房补给跳过、事件电话、首领战、退房离店与结算退出；③ 后续再测 `难度 II` 空阵容自动选人全链路。

## 5. 2026-12-26 v2 可观测性框架升级与难度 III 全通实测

### 5.1 整体进度
- **难度 I / II / III**：均已全自动通关并领齐全部零体力首通奖励（难度 III 末局 Run `20261226_134354_d8fa98` 耗时 `281.75s`，`44` 次格挡提示 / `9` 次闪避提示，自动完成 `退房离店 → 关闭奖励弹窗 → 退出退房结算`，状态 `succeeded`）。
- **难度 IV / V**：截至大厅复核仍处于锁定状态；`configs/HotelTask.json` 已恢复 `"旅馆难度": "最低"`，无待核验锁。

### 5.2 本轮新增框架与修复
1. **飞行记录器与静止超时**（`src/daily_flow/modules/hotel_trace.py`）：内存环形缓冲（最近 80 条去重事件 + 10 张 UID 脱敏 720p JPEG 关键帧），仅在停止时落盘 `reports/hotel_traces/`；`StuckTracker` 在非加载静止画面满 `12s` 提前收束（Run `131617` 实测从 `75s` 缩至 `33.44s`）。（注：`hotel_trace.py` 当前存在于 `src/daily_flow/modules/`，但尚未被运行时模块导入挂接，处于未挂接状态。）
2. **导航状态收敛与阻尼横移控制器**（历史设计；`src/daily_flow/modules/hotel_nav_state.py` **当前仓库中并不存在**，疑为未合入或已移除）：当时设计将 18 个散落 `nonlocal` 变量收口为 `NavState`，并新增 `StrafeController`（初始 `3000px/s` 在线标定 + 翻转阻尼 + 突破直行），配合 `close_label_action()` 在 `ly <= 35` 时放宽死区至 `±140px`，消除 `6/12` 门前 `530 ↔ 1080` 左右极限环振荡。
3. **离线 67 帧 CV 回归基准**（`tools/hotel_replay_bench.py`）：覆盖全部纯视觉检测器（本地基线 `cache/hotel_bench_baseline.json`），支持 `--compare` 输出增益/回归与帧耗时对比。
4. **门标拒判遥测与选卡去刷屏**（`hotel_door.py` / `hotel_cards.py` / `hotel_special.py`）：`DoorTrack.last_rejected` 记录 `no_marker` 坐标；选卡策略日志按原因去重。
5. **5 项实机根因修复**：
   - 半透明 HUD 被 3D 门标穿透遮挡（`选择一扇门进战卡·房间` / `难度山`）：新增 `_is_door_prompt()` 与 `triple_tier_bar()`（65 帧扫描 `I=9 / II=33 / III=3 / 冲突=0`）。
   - `label_guided` 未经 `lock()` 导致 `template_reads` `AttributeError`：补全 `DoorTrack` 类默认值与 `door_action()` 防护，及 `hotel.py` 对 `track.x is None` 的回退。
   - `CLOSE_PORTAL → TRACK_LABEL` 回退边（`ly > 165` 且唯一同型门标在原门洞 `±220px` 内解除过期光幕锁），消除后退半步后看着清晰 `战斗` 门标死锁的 bug。
   - 首领门远距 `_gold_door_below()`（`strong>=600 & dark>=0.55`），修复壁灯间距 `<440px` 时被拒判 20 次。
   - `_TurnController.px_per_unit` 下限提高至 `0.35`、`abs(offset)<=220` 步长封顶 `380`，且 `last_rejected` 含同型门标时禁止按过期坐标盲转。

### 5.3 验证结果
- 9 组旅馆单测（含新增 `tests.test_hotel_framework`）：**`244/244 OK`**。
- 15 组联合回归（`307 tests`）：`306/307 OK`，唯一 1 条失败为既有差异 `test_training_reward_approach.test_driver_contract_matches_both_input_drivers`（`estate_live.py` 允许 `('a',)/('d',)` 至 `0.55s` 与旧模拟规则 `sim.driver_accepts()` 不一致，本轮未改 `estate_live.py`）。
- 67 帧离线 CV 回归基准对比：`Detector diffs: 0`（零回归）。

### 5.4 下一步框架演进建议
- 将 10 套分散 BGR 几何检测器统一收口为单帧共享掩码 + `DoorHypothesis(kind, bbox, source, confidence, reject_reason)`，并将清晰门标文字扶正为唯一主航向路标（仅在 `y < 0` 离屏后交接光幕）。
