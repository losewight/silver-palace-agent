# ok-sp Agent CLI 手册（CLI-First · 工具无关）

本文档面向脚本与 AI Agent，说明 `oksp.ps1` 命令行入口的安装、子命令、参数与标准工作流。本文档不绑定特定 Agent 框架；如果你使用的 Agent 支持 Skill 模板，可参考仓库内的 `.agents/skills/ok-sp-automation/SKILL.md`（基于本文档构建的可选模板）。

## 1. 快速开始与 Python 解析链

`oksp.ps1` 位于仓库根目录，负责设置 UTF-8 管道编码并以 Python 3.12 执行 `-X utf8 -m src.agent_bridge.runner`。它按以下顺序自动解析 Python 3.12：

1. `python\python.exe`
2. `.venv\Scripts\python.exe`
3. `py -3.12`
4. `PATH` 上的 Python 3.12（自动跳过 WindowsApps 占位程序）

从源码准备环境：

```powershell
git clone https://github.com/losewight/silver-palace-agent.git
cd silver-palace-agent
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements.txt
```

> 避免 Python 3.14：运行 `tests.test_architecture` 时会产生 `__conditional_annotations__` 伪错。

所有子命令均输出 JSON；可加 `--pretty` 格式化输出。游戏窗口需为 16:9（优先 1920×1080，接受 1280×720 至 3840×2160）；登录、验证码与游戏更新需手动完成。

## 2. 子命令一览

| 子命令 | 作用 | 常用参数 |
| --- | --- | --- |
| `status` | 预检：进程、待核验锁、最近一次运行 | `--full`（含历史日常报告、最近 5 次 Agent 运行、错误截图） |
| `catalog` | 列出任务、历练掉落或单任务配置 schema | `--summary`（零导入的静态总览）；`--task <name> [--verbose]` |
| `config-get` | 读取已保存的任务配置与可选体力估算 | `--task <name>`；`--no-estimate` |
| `config-set` | 校验并更新任务配置文件 | `--task <name>` 必填；`--json <json\|->` 或 `--json-file <path>`；`--dry-run`；`--include-config` |
| `run` | 扁平参数启动单任务并原子等待 | `<task>`；`--only` / `--skip`；`--dungeon`；`--all-dungeons`；`--rate`；`--rounds`；`--budget`；`--potions`；`--reserve`；`--spend-energy` / `--no-spend-energy`；`--use-goal` / `--no-use-goal`；`--timeout`；`--set key=value`（可重复）；`--json` / `--json-file`；`--note`；以及下方通用执行参数 |
| `plan` | 多步骤计划启动并原子等待 | `--stdin`（从 stdin 读步骤 JSON 数组）或 `--json` 或 `--file`；通用执行参数 |
| `logs` | 过滤噪声后的日志读取 | `--source ok-script\|startup\|mcp-daemon`；`--lines <N>`；`--grep <regex>`；`--since <HH:MM:SS>`；`--until <HH:MM:SS>`；`--from-start`；`--run-id <rid>`；`--raw`；`--max-chars <N>` |
| `stop` | 优雅停止运行中的计划或原生 MCP 运行时 | `--run-id <rid>`；`--force`；`--reason <text>` |
| `dev start` | 启动带原生 LocalMcpServer 的 ok-sp 运行时 | `--gui`；`--port <n>`（默认 8765）；`--wait-seconds <n>` |
| `dev probe` | 在运行中的 ok-sp 内执行实时 Python 探针 | `--code <py>` / `--stdin` / `--file <path>`；`--capture`；`--max-width <n>`；`--format webp`；`--quality <n>`；`--wait-seconds <n>`；`--max-log-chars <n>` |
| `dev screenshot` | 从运行中的游戏截取实时帧 | `--region x,y,w,h`；`--max-width <n>`；`--format webp`；`--quality <n>`；`--if-changed-since <token>`；`--out <path>` |
| `dev reload` | 热重载运行实例中的任务模块 | `--tasks <id,id>`；`--wait-seconds <n>` |
| `dev tasks` | 列出运行实例中已加载的任务 | — |
| `archive-pending` | 归档已核验的待核验记录（必须 `--confirmed`） | `--file <name> --confirmed` |
| `wait-run` | 等待已分离的运行进入终态 | `--run-id <rid>`；`--timeout <seconds>`（默认 600） |

`run` 与 `plan` 通用执行参数：

| 参数 | 说明 |
| --- | --- |
| `--dry-run` | 仅预检，始终返回退出码 `0`，以 JSON 的 `would_start` 判断是否放行 |
| `--max-energy <N>` | 精力硬上限；超限、含 `warnings` 或无上界（如全部消耗）计划直接拦截，真实执行返回退出码 `2` |
| `--wait` / `--no-wait` | 默认 `--wait`：原子启动并等待终态 |
| `--wait-timeout <seconds>` | 覆盖等待超时；默认 `900s`，若步骤内传了 `--timeout` 则自动抬高为 `max(900, sum(step timeouts) + 120)`，上限 `7200s` |
| `--continue-on-error` / `--stop-on-error` | 默认 `--continue-on-error` |
| `--restore-configs` / `--no-restore-configs` | 默认 `--restore-configs` |
| `--auto-launch` / `--no-auto-launch` | 默认 `--auto-launch`：游戏未开时自动经隔离启动流程拉起并进入大世界 |
| `--launch-timeout <seconds>` | 默认 `240` |
| `--gui`；`--mcp` / `--no-mcp`；`--mcp-port <n>`；`--keep-mcp-alive` | 运行时控制（批处理 `run`/`plan` 默认 `--no-mcp` 省 ~5s 启动；传 `--keep-mcp-alive` 时自动开启 MCP） |

> 内部辅助子命令 `run-plan`、`launch-game`、`serve-mcp` 存在，用于 `runner.py` 内部编排，一般无需直接调用。

## 3. Agent 3 步标准循环

### 第 1 步：Preflight（预检）

```powershell
.\oksp.ps1 status
.\oksp.ps1 catalog --summary
```

- `status` 返回当前进程、待核验锁（`pending`）与最近运行信息；需要历史报告或错误截图时加 `--full`。
- `catalog --summary` 零导入列出全部任务、`training_drops`（副本掉落，含已核实行装套装名）与 `character_classes`（角色职业/属性映射），无需联网猜测；单任务 schema 用 `catalog --task <name> [--verbose]`。

### 第 2 步：Launch + Wait（原子启动与等待）

```powershell
# 预览，不真正启动
.\oksp.ps1 run daily --dry-run

# 单任务：仅跑指定模块
.\oksp.ps1 run daily --only roam --timeout 180

# 显式允许消耗精力，并设定硬上限
.\oksp.ps1 run daily --all-dungeons 英雄的道路 --spend-energy --max-energy 240 --timeout 1200

# 多步骤串联（零转义 stdin）
'[{"task":"training","overrides":{"dungeon":"英雄的道路","rate":"2x","rounds":4,"spend_energy":true}},{"task":"daily","overrides":{"only_modules":["roam"],"timeout":180}}]' | .\oksp.ps1 plan --stdin
```

- `run` / `plan` 默认 `--wait` + `--auto-launch` + `--restore-configs` + `--continue-on-error`，无需再单独调用 `wait-run`。
- 未显式传 `--spend-energy`（或未在 `--set` / `--json` 中指定）时，执行 `DailyUnifiedTask` / `TrainingTask` 会强制关闭「允许消耗精力领奖」，防止误继承本地配置中的 `true`。
- 运行期间提醒用户不要遮挡游戏窗口或操作键鼠；**按 F10 立即停止**。
- 终止态 JSON 包含 `1280px WebP` `final_screenshot`、`daily_modules`、`training_summary` 与错误截图路径等；`--dry-run` 预览日常任务时自动附带 `enabled_modules`。
- `logs --run-id <rid>` 默认从 `created_at` 起算，完整覆盖自动拉起游戏（`LauncherTask`）与任务执行阶段。

### 第 3 步：Triage（复盘与排障）

终态非 `succeeded` 或存在待核验锁时：

```powershell
.\oksp.ps1 logs --run-id <run_id> --lines 80 --max-chars 5000
```

- 查看 `final_screenshot` 与最新 `*_boxed.png`，结合日志定位。
- 待核验记录（`configs/daily-pending*.json`、`configs/estate-pending.txt`）严禁盲删盲改。先核对 JSON、日志与终态截图；**已证实未发生领奖/扣费**或锁为误报时，执行：

  ```powershell
  .\oksp.ps1 archive-pending --file <file_name> --confirmed
  ```

- 证据不足时保留锁定，不伪造归档；`blocks_all_inputs: false` 的分项锁不阻断其他模块。

## 4. 任务与模块别名

`DailyUnifiedTask` 的 `--only` / `--skip` 模块别名：

`estate`、`assist`、`mail`、`reputation`、`achievement`、`roam`、`detective`、`gift`、`training`、`weekly`、`coffee`、`coffee_idle`、`vine`、`street`、`hotel`、`bounty`

（亦支持中文原键名。）

### 常用任务注意点

- **`TrainingTask`**：仅支持固定倍率 `1x` / `2x`（不支持 `auto`）；传 `--rounds` 且未传 `--budget` 时自动按倍率推算预算。
- **`DailyUnifiedTask`**：`仅显示当前危情等级所需材料` 默认 `True`（**会同步修改游戏内设置且结束后不改回**）；传 `all_dungeons` / `dungeon` 时自动关闭 `按培养目标选副本`（`use_goal: false`）。
- **`GatherTask`**：仅前台运行。
- **`HotelTask`**：`自动放支援技` 默认 `True`（连续 2 次未见能量下降自动退避），`自动续打下一难度` 默认 `False`。

## 5. 实时调试（dev）

```powershell
.\oksp.ps1 dev start --gui
.\oksp.ps1 dev tasks
.\oksp.ps1 dev probe --code "self.frame; get_task('src.tasks.TrainingTask.TrainingTask')" --capture
.\oksp.ps1 dev screenshot --region 0,0,1920,1080 --max-width 1280
.\oksp.ps1 dev reload --tasks <task_id>
```

`dev probe` 约定：

- `self` 为 `BaseTask`，常用 `self.frame`、`self.ocr()`、`get_task('<task_id>')`（`<task_id>` 取自 `dev tasks`）。
- 最后一行表达式的 `repr` 直接写入 `result`；`print()` 输出自动内联在 `log_tail`，无需再单独读取 `run.log`。
- 加 `--capture` 会在同一轮保存 `1280px WebP` 截图并返回路径。

## 6. 测试与验证

使用 Python 3.12 执行：

```powershell
python -S -m unittest tests.test_architecture tests.test_import_cycles tests.test_architecture_entries -v
python -X utf8 -m unittest tests.test_agent_bridge tests.test_platform_imports tests.test_distribution -v
python -X utf8 tools/run_tests_parallel.py --jobs 6 --timeout 180
```

## 7. 安全与隐私提醒

- 纯本地视觉 + 标准键鼠；不读内存、不注入 DLL、不改封包、不绕过反作弊、不在实时循环中调用云端 VLM 看帧。
- 窗口身份/前台/16:9 校验、任务互斥租约、**F10** 急停、失焦松键、遮挡拒点均为不可削弱的护栏。
- 反馈问题前请勿公开原始截图、日志、UID 或个人 `configs/`。
- 本仓库是 `Xicheng-Z/ok-sp` 的公开 Fork，采用 AGPL-3.0（见 `LICENSE`），第三方声明见 `THIRD_PARTY.md`。
