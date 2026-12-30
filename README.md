<p align="center">
  <img src="assets/ok-sp.png" width="160" height="160" alt="ok-sp 金色侦探图标">
</p>
<h1 align="center">ok-sp</h1>

<p align="center">
  基于 <a href="https://github.com/ok-oldking/ok-script">ok-script</a> 的《白银之城》PC 日常助手<br>
  CLI-First 与 AI Agent 就绪的公开 Fork · <a href="https://github.com/Xicheng-Z/ok-sp">上游 Xicheng-Z/ok-sp</a>
</p>

<p align="center">
  <img alt="Windows x64" src="https://img.shields.io/badge/platform-Windows%20x64-3777af">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-76a9ce">
  <img alt="ok-script 3.0.26" src="https://img.shields.io/badge/ok--script-3.0.26-b56c26">
  <img alt="v0.0.43" src="https://img.shields.io/badge/baseline-v0.0.43-238636">
  <img alt="AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue">
</p>

<p align="center"><a href="docs/README.en.md">English</a> · <strong>简体中文</strong></p>
<p align="center">
  <a href="#fork-来源与修改声明">Fork 声明</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#cli-first--ai-agent-入口">CLI-First</a> ·
  <a href="#任务清单">任务清单</a> ·
  <a href="#安全护栏">安全护栏</a> ·
  <a href="docs/agent-cli.md">Agent CLI 手册</a> ·
  <a href="LICENSE">许可证</a> ·
  <a href="THIRD_PARTY.md">第三方声明</a>
</p>

---

## Fork 来源与修改声明

本仓库是 [`Xicheng-Z/ok-sp`](https://github.com/Xicheng-Z/ok-sp) 的公开 Fork，代码基线为选择性合入的 `upstream/main @ 8f2bb10`（`VERSION = 'v0.0.43'`）。

- **修改日期**：2026-12-30
- **许可证**：GNU AGPL-3.0（见 [`LICENSE`](LICENSE)），第三方代码与素材声明见 [`THIRD_PARTY.md`](THIRD_PARTY.md)。依据 AGPL-3.0 §5，本 Fork 保留原项目版权与许可声明，并在此说明修改内容。
- **仓库地址**：[`https://github.com/losewight/silver-palace-agent`](https://github.com/losewight/silver-palace-agent)

### 相对上游的改动摘要

1. **CLI-First / Agent 层**：新增 `src/agent_bridge/` 与可移植入口 `oksp.ps1`，为 AI Agent 与脚本提供 `status`、`catalog`、`config-get`、`config-set`、`run`、`plan`、`logs`、`stop`、`dev start|probe|screenshot|reload|tasks`、`archive-pending`、`wait-run` 等子命令；内置默认安全的精力护栏（`--spend-energy`、`--dry-run`、`--max-energy`）、`--restore-configs`、`--auto-launch`、`--wait` 与 JSON 输出。
2. **玩法与稳定性增强**：新增红藤秘弈蒙特卡洛求解器（`src/daily_flow/vine_engine/mc_*.py`）、希尔伯特旅馆层级/自动续打增强、地产 + 协助单次衔接、历练结算与恢复修复。
3. **选择性合并上游 `8f2bb10`（`v0.0.43+`）**，排除：定时日常/自动关机、UI 外观主题与日常预设界面改版、后台 `PostMessage`/`WindowPos` 点击、红藤秘弈「精算最优」、手机远程界面、非简体中文客户端启动器/标题页适配补丁、微信赞赏。
4. **解耦上游自动更新**：`pyappify.yml` 的 `update.sources: []`、更新源 ID 常量置空、`src/config.py` 的 `links.default.github` 与 `src/update_notice.py` 的 `RELEASES` 均已指向本 Fork 仓库；`.github/workflows/release.yml` 默认禁用（`if: vars.ENABLE_FORK_RELEASE == 'true'`）。

## 快速开始

### 环境要求

- Windows x64
- Python 3.12
- 本地已安装《白银之城》客户端与官方启动器
- 游戏窗口推荐 16:9（优先 1920×1080；接受 1280×720 至 3840×2160 之间的 16:9 尺寸）
- 登录、验证码与游戏更新需手动完成

### 从源码安装

```powershell
git clone https://github.com/losewight/silver-palace-agent.git
cd silver-palace-agent
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements.txt
```

`oksp.ps1` 会按以下顺序自动解析 Python 3.12：

1. `python\python.exe`
2. `.venv\Scripts\python.exe`
3. `py -3.12`
4. `PATH` 上的 Python 3.12（自动跳过 WindowsApps 占位程序）

> 请避免使用 Python 3.14，运行 `tests.test_architecture` 时会产生伪错。

### 启动图形界面

```powershell
.venv\Scripts\python.exe main.py
```

`main.py` 会自动设置 `OK_DISABLE_PYAPPIFY=1`。

打开游戏并停在任意可识别页面，在左侧选择「任务 → 一键日常」，勾选本轮项目后点击「运行」。游戏未打开时，助手会尝试通过官方启动器启动并连接。运行时请保持游戏窗口在前台、不要遮挡或操作键鼠；**按 F10 立即停止**。

### CLI-First 与 AI Agent 入口

`oksp.ps1` 是面向脚本与 AI Agent 的统一命令行入口，输出 JSON，适合自动化编排与回归测试：

```powershell
.\oksp.ps1 status
.\oksp.ps1 catalog --summary
.\oksp.ps1 run daily --dry-run
.\oksp.ps1 run daily --only roam --timeout 180
.\oksp.ps1 logs --run-id <run_id> --lines 80
.\oksp.ps1 archive-pending --file <file_name> --confirmed
```

完整子命令、参数与 Agent 工作流见 [`docs/agent-cli.md`](docs/agent-cli.md)。该手册是工具无关的通用指南；如需 Agent Skill 模板，可参考 `.agents/skills/ok-sp-automation/SKILL.md`。

## 任务清单

`MANUAL_TASKS`（13 个）：

| 任务类 | 名称 | 分组 / 说明 |
| --- | --- | --- |
| `DailyUnifiedTask` | 一键日常 | 日常 |
| `CombatTask` | 单场自动战斗 | CLI / 高级入口 |
| `WeeklyReviewTask` | 重案回顾 | 角色培养 |
| `TrainingTask` | 自动历练 | 角色培养 |
| `CoffeeTask` | 咖啡工坊 | 古董币获取 |
| `CoffeeIdleTask` | 咖啡速清 | 古董币获取 |
| `VineTask` | 红藤秘弈 | 古董币获取 |
| `HotelTask` | 希尔伯特旅馆 | 角色培养 |
| `BountyTask` | 自动悬赏 | 古董币获取 |
| `StreetHuntTask` | 自动刷狼人 | 古董币获取 |
| `GatherTask` | 自动采集 | 角色培养（前台运行） |
| `HerdTask` | 自动刷怪 | 角色培养 |
| `WorkshopRouteTask` | 独立跑图 | 角色培养 |

其他任务：

- `GachaTask`：`PAGE_TASKS`，抽卡总结专页
- 4 个 `ASSIST_TASKS`：`CombatAssist`、`AxisTask`、`StoryAssist`、`TravelAssist`

## 安全护栏

- **纯本地视觉 + 标准键鼠**：不读内存、不注入 DLL、不改封包、不绕过反作弊、不在实时循环中调用云端 VLM 看帧。
- **输入校验**：窗口身份、前台与 16:9 尺寸校验；任务互斥租约；**F10** 最高优先级急停；失焦/异常自动松键；画面被遮挡时拒绝点击。
- **待核验记录门禁**：`configs/daily-pending*.json` 与 `configs/estate-pending.txt` 是领奖/扣费的证据锁。不要盲目删除；先核对 JSON、日志与终态截图，确认无误后再执行：

  ```powershell
  .\oksp.ps1 archive-pending --file <file_name> --confirmed
  ```

- **精力护栏**：`run` 默认强制 `spend_energy=false`，只有显式传 `--spend-energy` 才允许消耗精力；`--dry-run` 只做预检并返回退出码 `0`，通过 JSON 的 `would_start` 判断是否放行；`--max-energy <N>` 拦截超限、含警告或无上界的计划，真实执行被拦截时返回退出码 `2`。
- **非官方工具声明**：自动化可能受游戏规则限制，使用前请核实规则与授权；反馈问题时请勿公开原始截图、日志、UID 或 `configs/`。

## 已知限制 / 社区组件说明

- **创意工坊后端仍指向上游**：`src/workshop.py` 与 `src/workshop_cloud.py` 仍使用上游公开后端（`https://ok-sp-workshop.3131763179.workers.dev` / `raw.githubusercontent.com/Xicheng-Z/ok-sp/main/workshop/catalog.json`）。插件会以助手权限执行任意 Python 代码，安装前请审阅源码，只安装可信来源。
- **抽卡总结海报二维码**：`src/gacha/poster.py` 仍编码上游地址 `https://github.com/Xicheng-Z/ok-sp`（标注为 `基于开源项目 github.com/Xicheng-Z/ok-sp`），如需改为本 Fork 地址请自行重新生成。
- **发布工作流默认禁用**：`.github/workflows/release.yml` 仅在仓库变量 `ENABLE_FORK_RELEASE == 'true'` 时运行。
- **已知未合并测试差异**：3 项记录在 [`context/maintenance_log.md`](context/maintenance_log.md)：`tests/test_roam_pending.py`（`test_no_authorization_or_switched_off_reads_nothing`）、`tests/test_training_reward_walk.py`（第 204 行）、`tests/test_vine_duplicate.py`（第 441 行）。
- **未挂接模块**：`src/daily_flow/modules/hotel_trace.py` 存在于仓库中，但当前未挂接。

## 反馈与开发

问题可以提交到本 Fork 的 Issues。开发约定见 [`AGENTS.md`](AGENTS.md)，架构说明见 [`docs/architecture.md`](docs/architecture.md)，测试记录见 [`TEST-RESULT.txt`](TEST-RESULT.txt)，依赖清单见 [`DEPENDENCIES.md`](DEPENDENCIES.md)。

## ❤️ 致谢

### 上游贡献者

以下为上游 [`Xicheng-Z/ok-sp`](https://github.com/Xicheng-Z/ok-sp) 的贡献者：

<p>
  <a href="https://github.com/Xicheng-Z"><img src="https://avatars.githubusercontent.com/u/187289357?v=4&amp;s=104" width="52" height="52" alt="@Xicheng-Z" title="Xicheng-Z"></a>
  <a href="https://github.com/yyan160"><img src="https://avatars.githubusercontent.com/u/22333122?v=4&amp;s=104" width="52" height="52" alt="@yyan160" title="yyan160"></a>
  <a href="https://github.com/kizensetsu-netizen"><img src="https://avatars.githubusercontent.com/u/364497987?v=4&amp;s=104" width="52" height="52" alt="@kizensetsu-netizen" title="kizensetsu-netizen"></a>
  <a href="https://github.com/LevelDownRefine"><img src="https://avatars.githubusercontent.com/u/83861062?v=4&amp;s=104" width="52" height="52" alt="@LevelDownRefine" title="LevelDownRefine"></a>
  <a href="https://github.com/jie200598"><img src="https://avatars.githubusercontent.com/u/247167009?v=4&amp;s=104" width="52" height="52" alt="@jie200598" title="jie200598"></a>
  <a href="https://github.com/Tofu-22"><img src="https://avatars.githubusercontent.com/u/57919677?v=4&amp;s=104" width="52" height="52" alt="@Tofu-22" title="Tofu-22"></a>
  <a href="https://github.com/xuan06zyx"><img src="https://avatars.githubusercontent.com/u/126635659?v=4&amp;s=104" width="52" height="52" alt="@xuan06zyx" title="xuan06zyx"></a>
  <a href="https://github.com/MAXture0716"><img src="https://avatars.githubusercontent.com/u/336318350?v=4&amp;s=104" width="52" height="52" alt="@MAXture0716" title="MAXture0716"></a>
  <a href="https://github.com/2-07665"><img src="https://avatars.githubusercontent.com/u/239072401?v=4&amp;s=104" width="52" height="52" alt="@2-07665" title="2-07665"></a>
  <a href="https://github.com/HouV001"><img src="https://avatars.githubusercontent.com/u/127182387?v=4&amp;s=104" width="52" height="52" alt="@HouV001" title="HouV001"></a>
  <a href="https://github.com/MirrorChyanDesu"><img src="https://avatars.githubusercontent.com/u/277286474?v=4&amp;s=104" width="52" height="52" alt="@MirrorChyanDesu" title="MirrorChyanDesu"></a>
</p>

感谢每一位提交代码、补充文档、参与实测和反馈问题的朋友。[查看上游贡献记录](https://github.com/Xicheng-Z/ok-sp/graphs/contributors)

### 特别感谢

- [ok-oldking/ok-script](https://github.com/ok-oldking/ok-script) 提供任务调度、窗口捕获、画面识别和键鼠操作框架。
- [Gloaming02/silverpalace-auto](https://github.com/Gloaming02/silverpalace-auto) 提供红藤秘弈的策略、识别和自动挑战流程，以及部分咖啡工坊逻辑。
- `SilverPalaceGachaStats` 提供抽卡记录统计相关参考。

### 第三方项目

- [PyAppify](https://github.com/ok-oldking/pyappify) 用于 Windows 打包、启动和更新。
- [OpenCV](https://opencv.org/) 用于图像处理与模板匹配。
- [onnxocr-ppocrv6](https://pypi.org/project/onnxocr-ppocrv6/) 提供本地文字识别模型。

## 📄 许可证

本项目自有且有权授权的代码采用 [AGPL-3.0](LICENSE) 许可证开源。第三方代码、依赖和游戏素材不因本项目的许可而改变授权范围，详见[版权与第三方声明](THIRD_PARTY.md)。
