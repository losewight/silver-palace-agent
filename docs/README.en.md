<p align="center"><img src="../assets/ok-sp.png" width="160" height="160" alt="ok-sp"></p>
<h1 align="center">ok-sp</h1>
<p align="center">A CLI-First, AI-Agent-ready public fork of <a href="https://github.com/Xicheng-Z/ok-sp">Xicheng-Z/ok-sp</a> — a visual daily assistant for Silver Palace on Windows, built with <a href="https://github.com/ok-oldking/ok-script">ok-script</a>.</p>
<p align="center"><strong>English</strong> · <a href="../README.md">简体中文</a></p>
<p align="center">
  <a href="#fork-origin-and-agpl-30-notice">Fork Notice</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#cli-first--ai-agent-entry">CLI-First</a> ·
  <a href="#tasks">Tasks</a> ·
  <a href="#safety-guardrails">Safety</a> ·
  <a href="agent-cli.md">Agent CLI Manual</a> ·
  <a href="../LICENSE">License</a> ·
  <a href="../THIRD_PARTY.md">Third-Party Notices</a>
</p>

This unofficial project is for study and personal use. Use it at your own risk. Check the game rules and the scope of your authorization before use. Automated input may result in account penalties.

## Fork origin and AGPL-3.0 notice

This repository is a public fork of [`Xicheng-Z/ok-sp`](https://github.com/Xicheng-Z/ok-sp). The codebase is selectively synced against `upstream/main @ 8f2bb10` (`VERSION = 'v0.0.43'`).

- **Modification date**: 2026-12-30
- **License**: GNU AGPL-3.0 ([`LICENSE`](../LICENSE)); third-party code and asset notices are in [`THIRD_PARTY.md`](../THIRD_PARTY.md). Under AGPL-3.0 §5, this fork retains the upstream copyright and license notices and documents its changes here.
- **Repository URL**: [`https://github.com/losewight/silver-palace-agent`](https://github.com/losewight/silver-palace-agent)

### Summary of changes from upstream

1. **CLI-First / Agent layer**: added `src/agent_bridge/` and the portable `oksp.ps1` entry point with subcommands `status`, `catalog`, `config-get`, `config-set`, `run`, `plan`, `logs`, `stop`, `dev start|probe|screenshot|reload|tasks`, `archive-pending`, and `wait-run`, plus safe-by-default energy guardrails (`--spend-energy`, `--dry-run`, `--max-energy`), `--restore-configs`, `--auto-launch`, `--wait`, and JSON output.
2. **Gameplay and stability fixes**: Monte Carlo Vine solver (`src/daily_flow/vine_engine/mc_*.py`), hotel tier / auto-continue enhancements, single-pass estate + assist handoff, and training settlement / recovery fixes.
3. **Selective merge of upstream `8f2bb10` (`v0.0.43+`)**, excluding: scheduled daily / auto-shutdown, UI appearance and daily preset UI redesign, background `PostMessage`/`WindowPos` clicks, Vine "optimal" solver, phone remote UI, non-Simplified-Chinese client launcher/title patches, and WeChat appreciation.
4. **Decoupled upstream auto-update**: `pyappify.yml` `update.sources: []`, empty update-source ID constant, and `src/config.py` `links.default.github` / `src/update_notice.py` `RELEASES` updated to point to this fork; `.github/workflows/release.yml` is disabled by default (`if: vars.ENABLE_FORK_RELEASE == 'true'`).

## Quick start

### Requirements

- Windows x64
- Python 3.12
- A locally installed Silver Palace client and official launcher
- A 16:9 game window is recommended (1920×1080 preferred; 1280×720 to 3840×2160 accepted)
- Login, captcha, and game updates are manual

### Install from source

```powershell
git clone https://github.com/losewight/silver-palace-agent.git
cd silver-palace-agent
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements.txt
```

`oksp.ps1` resolves Python 3.12 automatically in this order:

1. `python\python.exe`
2. `.venv\Scripts\python.exe`
3. `py -3.12`
4. Python 3.12 on `PATH` (skips the WindowsApps stub)

> Avoid Python 3.14; `tests.test_architecture` reports a false error under it.

### Launch the GUI

```powershell
.venv\Scripts\python.exe main.py
```

`main.py` sets `OK_DISABLE_PYAPPIFY=1` automatically.

Open the game on any recognizable screen, choose **一键日常** (Daily tasks) under **任务**, select the modules to run, then click **运行** (Run). If the game is not running, the assistant tries to launch and connect through the official launcher. Keep the game in the foreground and do not cover the window or touch keyboard/mouse while running; press **F10** to stop immediately.

### CLI-First & AI Agent entry

`oksp.ps1` is the unified CLI for scripts and AI Agents, producing JSON output:

```powershell
.\oksp.ps1 status
.\oksp.ps1 catalog --summary
.\oksp.ps1 run daily --dry-run
.\oksp.ps1 run daily --only roam --timeout 180
.\oksp.ps1 logs --run-id <run_id> --lines 80
.\oksp.ps1 archive-pending --file <file_name> --confirmed
```

See [`agent-cli.md`](agent-cli.md) for the full tool-neutral manual (written in Chinese with English command blocks). An optional Agent Skill template lives at `.agents/skills/ok-sp-automation/SKILL.md`.

## Tasks

`MANUAL_TASKS` (13):

| Task class | Name | Group / notes |
| --- | --- | --- |
| `DailyUnifiedTask` | 一键日常 | 日常 |
| `CombatTask` | 单场自动战斗 | CLI / advanced entry |
| `WeeklyReviewTask` | 重案回顾 | 角色培养 |
| `TrainingTask` | 自动历练 | 角色培养 |
| `CoffeeTask` | 咖啡工坊 | 古董币获取 |
| `CoffeeIdleTask` | 咖啡速清 | 古董币获取 |
| `VineTask` | 红藤秘弈 | 古董币获取 |
| `HotelTask` | 希尔伯特旅馆 | 角色培养 |
| `BountyTask` | 自动悬赏 | 古董币获取 |
| `StreetHuntTask` | 自动刷狼人 | 古董币获取 |
| `GatherTask` | 自动采集 | 角色培养 (foreground only) |
| `HerdTask` | 自动刷怪 | 角色培养 |
| `WorkshopRouteTask` | 独立跑图 | 角色培养 |

Also `GachaTask` (`PAGE_TASKS`, gacha summary page) and 4 `ASSIST_TASKS` (`CombatAssist`, `AxisTask`, `StoryAssist`, `TravelAssist`).

## Safety guardrails

- **Local vision + standard keyboard/mouse only**: no memory reading, DLL injection, packet editing, anti-cheat bypass, or live cloud VLM frames.
- **Input validation**: window identity, foreground, and 16:9 checks; task mutex lease; **F10** emergency stop; automatic key release on focus loss; click rejection when occluded.
- **Pending-record gatekeeping**: `configs/daily-pending*.json` and `configs/estate-pending.txt` are evidence locks for claims/charges. Do not delete them blindly; inspect the JSON, logs, and final screenshot first, then archive only when proven:

  ```powershell
  .\oksp.ps1 archive-pending --file <file_name> --confirmed
  ```

- **Energy guardrails**: `run` forces `spend_energy=false` unless `--spend-energy` is passed explicitly; `--dry-run` returns exit code `0` with a `would_start` preview; `--max-energy <N>` blocks overflow or unbounded plans (exit code `2` on a real run).
- **Unofficial tool**: automation may be restricted by game rules; verify rules and authorization before use. Do not publish raw screenshots, logs, UIDs, or `configs/` when reporting issues.

## Known limitations / community components

- **Workshop backend still points to upstream**: `src/workshop.py` and `src/workshop_cloud.py` use the upstream public backend (`https://ok-sp-workshop.3131763179.workers.dev` / `raw.githubusercontent.com/Xicheng-Z/ok-sp/main/workshop/catalog.json`). Plugins execute arbitrary Python with the assistant's privileges — review source before installing.
- **Gacha summary poster QR**: `src/gacha/poster.py` still encodes upstream `https://github.com/Xicheng-Z/ok-sp` (labeled `基于开源项目 github.com/Xicheng-Z/ok-sp`) until regenerated for your fork URL.
- **Release workflow disabled**: `.github/workflows/release.yml` runs only when the repository variable `ENABLE_FORK_RELEASE == 'true'`.
- **Known non-merge test differences**: 3 items recorded in [`context/maintenance_log.md`](../context/maintenance_log.md): `tests/test_roam_pending.py` (`test_no_authorization_or_switched_off_reads_nothing`), `tests/test_training_reward_walk.py` (line 204), and `tests/test_vine_duplicate.py` (line 441).
- **Unhooked module**: `src/daily_flow/modules/hotel_trace.py` exists in the repo but is currently unhooked.

## Credits

Thanks to the upstream [`Xicheng-Z/ok-sp`](https://github.com/Xicheng-Z/ok-sp) contributors — see the [contributor block](../README.md#上游贡献者) and [contribution history](https://github.com/Xicheng-Z/ok-sp/graphs/contributors).

Special thanks to [ok-oldking/ok-script](https://github.com/ok-oldking/ok-script), [Gloaming02/silverpalace-auto](https://github.com/Gloaming02/silverpalace-auto), `SilverPalaceGachaStats`, [OpenCV](https://opencv.org/), and [onnxocr-ppocrv6](https://pypi.org/project/onnxocr-ppocrv6/).

## License

Code owned by this project is licensed under [AGPL-3.0](../LICENSE). Third-party code, dependencies, and game assets keep their own licenses; see [`THIRD_PARTY.md`](../THIRD_PARTY.md).
