"""CLI & elevated runtime entrypoint for AI Agent <-> ok-sp deep integration."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
import traceback
from typing import Any

# Ensure working dir is on sys.path even when invoked from another cwd
WORKING_DIR = Path(__file__).resolve().parents[2]
if str(WORKING_DIR) not in sys.path:
    sys.path.insert(0, str(WORKING_DIR))

from src.agent_bridge.catalog import get_catalog, resolve_task_name
from src.agent_bridge.config_manager import (
    DAILY_MODULE_TOGGLES,
    _inspect_windows_and_processes,
    apply_task_config,
    blocking_pending_for_tasks,
    discover_local_mcp_servers,
    get_task_config,
    inspect_pending,
    inspect_status,
    list_oksp_processes,
    restore_minimized_game_windows,
)
PLAN_ENV = 'OK_SP_AGENT_PLAN'
RUN_FILE_ENV = 'OK_SP_AGENT_RUN_FILE'
_LOG_PREFIX_RE = re.compile(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+[A-Z]+\s+\S+\s+')
_TOP_ERROR_MAX_CHARS = 400


def _now_tag() -> str:
    return datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + secrets.token_hex(3)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _emit_json(data: Any, *, pretty: bool = False) -> None:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if pretty:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(data, ensure_ascii=False, separators=(',', ':')))


def _update_run_file(run_file: Path, patch: dict[str, Any]) -> None:
    rec = json.loads(run_file.read_text(encoding='utf-8')) if run_file.exists() else {}
    rec.update(patch)
    tmp = run_file.with_suffix(run_file.suffix + '.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(run_file)


def update_run_meta(run_file: Path, patch: dict[str, Any]) -> None:
    """Public atomic metadata patch helper for external callers."""
    _update_run_file(Path(run_file), patch)


def _best_effort_prune(run_file: Path) -> None:
    try:
        from src.agent_bridge.config_manager import prune_agent_runs

        prune_agent_runs(run_file.parent, protect=run_file.stem)
    except Exception:
        pass


def _register_agent_plan_title_entry() -> None:
    """Ensure ok-sp's launcher focuses the game and clicks through the title screen for AgentPlanTask."""
    from src import child_title

    mod = 'src.agent_bridge.plan_task'
    if mod not in child_title.TITLE_ENTRY_TASKS:
        child_title.TITLE_ENTRY_TASKS = (*child_title.TITLE_ENTRY_TASKS, mod)


def _redirect_console_log(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stream = log_path.open('a', encoding='utf-8', buffering=1)
    sys.stdout = stream
    sys.stderr = stream


def _start_cancel_watcher(cancel_file: Path, app_holder: list, stop_flag: threading.Event) -> threading.Thread:
    """Watch for cooperative .cancel sentinel file so oksp.ps1 stop works even without MCP."""
    def _watch():
        while not stop_flag.is_set():
            if cancel_file.exists():
                app = app_holder[0] if app_holder else None
                if app is not None:
                    try:
                        app.quit()
                    except Exception:
                        pass
                return
            stop_flag.wait(0.5)

    t = threading.Thread(target=_watch, name='agent-cancel-watcher', daemon=True)
    t.start()
    return t


def _evaluate_plan_steps(root: Path, steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Single source of truth for step validation, cost estimates, warnings, and explicit timeouts."""
    if not isinstance(steps, list) or not steps:
        raise ValueError('steps 必须是非空列表')
    step_tasks: list[str] = []
    validated_steps: list[dict[str, Any]] = []
    previews: list[dict[str, Any]] = []
    warnings: list[str] = []
    daily_auto_training = False
    has_standalone_training = False
    total_max_energy = 0
    has_unbounded_energy = False
    explicit_timeouts: list[int] = []

    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict) or 'task' not in step:
            raise ValueError(f'第 {idx} 步必须包含 task 字段')
        canonical = resolve_task_name(step['task'])
        step_tasks.append(canonical)
        overrides = step.get('overrides') if 'overrides' in step else step.get('updates')
        overrides = overrides or {}
        if overrides:
            res = apply_task_config(root, canonical, overrides, dry_run=True, include_config=True)
            cfg = res.get('config') or {}
            entry: dict[str, Any] = {
                'index': idx,
                'task': canonical,
                'note': str(step.get('note', '')),
                'changed_keys': res.get('changed_keys', []),
                'diff': res.get('diff', {}),
                'estimate': res.get('estimate'),
            }
        else:
            res = get_task_config(root, canonical, include_estimate=True)
            cfg = res.get('config') or {}
            entry = {
                'index': idx,
                'task': canonical,
                'note': str(step.get('note', '')),
                'changed_keys': [],
                'estimate': res.get('estimate'),
            }
        if canonical == 'DailyUnifiedTask':
            entry['enabled_modules'] = [k for k in DAILY_MODULE_TOGGLES if cfg.get(k) is True]
            if cfg.get('自动历练') is True:
                daily_auto_training = True
        if canonical == 'TrainingTask':
            has_standalone_training = True
        if (
            canonical in ('DailyUnifiedTask', 'TrainingTask')
            and cfg.get('允许消耗精力领奖') is True
            and 'spend_energy' not in overrides
            and '允许消耗精力领奖' not in overrides
        ):
            entry['inherited_spend_energy'] = True
        if 'timeout' in overrides or '总超时（秒）' in overrides:
            t_val = cfg.get('总超时（秒）')
            if type(t_val) is int and t_val > 0:
                explicit_timeouts.append(t_val)
        est = entry.get('estimate')
        if isinstance(est, dict):
            if est.get('unbounded_energy'):
                has_unbounded_energy = True
            me = est.get('max_energy')
            if type(me) is int and me > 0:
                total_max_energy += me
            if est.get('reason'):
                intentional_daily_off = (
                    canonical == 'DailyUnifiedTask'
                    and est['reason'] == '历练未启用'
                    and (
                        overrides.get('自动历练') is False
                        or (('only_modules' in overrides or 'skip_modules' in overrides) and cfg.get('自动历练') is False)
                    )
                )
                if not intentional_daily_off:
                    warnings.append(f'第 {idx} 步 ({canonical}) 预检提示：{est["reason"]}')
        validated_steps.append({
            'task': canonical,
            'overrides': overrides,
            'note': str(step.get('note', '')),
            'estimate': est,
        })
        previews.append(entry)

    if daily_auto_training and has_standalone_training:
        warnings.append('计划中同时开启了一键日常内的「自动历练」与独立的「TrainingTask」，请确认不会重复刷本或超支精力。')
    return {
        'step_tasks': step_tasks,
        'validated_steps': validated_steps,
        'previews': previews,
        'warnings': warnings,
        'total_max_energy': total_max_energy,
        'has_unbounded_energy': has_unbounded_energy,
        'explicit_timeouts': explicit_timeouts,
    }


def _resolve_wait_timeout(wait_timeout: float | None, evaluated: dict[str, Any]) -> float:
    if wait_timeout is not None:
        return max(1.0, float(wait_timeout))
    explicit = evaluated.get('explicit_timeouts') or ()
    total_step_timeout = sum(explicit)
    if total_step_timeout > 0:
        return min(7200.0, max(900.0, float(total_step_timeout) + 120.0))
    return 900.0


def build_plan_file(
    root: Path,
    steps: list[dict[str, Any]],
    *,
    continue_on_error: bool = False,
    restore_configs_after: bool = False,
    run_id: str | None = None,
    initial_pid: int | None = None,
    initial_state: str = 'queued',
    initial_summary: str | None = None,
    evaluated: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate every step in a plan, compute estimates/warnings, and persist under reports/agent/plans/."""
    ev = evaluated if evaluated is not None else _evaluate_plan_steps(root, steps)
    validated_steps = ev['validated_steps']
    warnings = ev['warnings']

    rid = run_id or _now_tag()
    plan_dir = root / 'reports' / 'agent' / 'plans'
    runs_dir = root / 'reports' / 'agent' / 'runs'
    plan_dir.mkdir(parents=True, exist_ok=True)
    runs_dir.mkdir(parents=True, exist_ok=True)

    plan_path = plan_dir / f'{rid}.json'
    run_file = runs_dir / f'{rid}.json'
    console_log = runs_dir / f'{rid}.console.log'

    payload = {
        'run_id': rid,
        'created_at': _now_iso(),
        'steps': [
            {'task': s['task'], 'overrides': s['overrides'], 'note': s['note']}
            for s in validated_steps
        ],
        'continue_on_error': bool(continue_on_error),
        'restore_configs_after': bool(restore_configs_after),
    }
    plan_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    init_run = {
        'run_id': rid,
        'plan_path': str(plan_path),
        'console_log': str(console_log),
        'pid': initial_pid,
        'state': initial_state,
        'created_at': payload['created_at'],
        'started_at': None,
        'finished_at': None,
        'current_step': 0,
        'warnings': warnings,
        'steps': [
            {
                'index': i,
                'task': s['task'],
                'note': s['note'],
                'overrides': s['overrides'],
                'estimate': s['estimate'],
                'status': 'pending',
            }
            for i, s in enumerate(validated_steps, 1)
        ],
        'summary': initial_summary if initial_summary is not None else '已入队，等待提权进程启动并连接游戏',
    }
    run_file.write_text(json.dumps(init_run, ensure_ascii=False, indent=2), encoding='utf-8')
    return {
        'run_id': rid,
        'plan_path': str(plan_path),
        'run_file': str(run_file),
        'console_log': str(console_log),
        'steps': validated_steps,
        'warnings': warnings,
    }


def launch_elevated_runner(
    args: list[str],
    *,
    working_dir: Path = WORKING_DIR,
    gui: bool = False,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Launch runner.py elevated inside the active interactive desktop session via one-shot Scheduled Task.

    Escapes terminal Job Objects so --no-wait and dev start survive after the calling shell exits.
    """
    import secrets as _secrets
    import subprocess
    import tempfile

    wd = Path(working_dir).resolve()
    py_exe = wd / 'python' / 'pythonw.exe'
    if not py_exe.is_file():
        py_exe = Path(sys.executable).resolve()
    script_path = wd / 'src' / 'agent_bridge' / 'runner.py'
    arg_line = subprocess.list2cmdline([str(script_path), *args])

    if os.name != 'nt':
        proc = subprocess.Popen([str(py_exe), str(script_path), *args], cwd=str(wd))
        return {'launched': True, 'pid': proc.pid, 'executable': str(py_exe), 'args': list(args)}

    tag = _secrets.token_hex(4)
    task_name = f'OKSP_Agent_{tag}'
    tmp_dir = Path(tempfile.gettempdir())
    trampoline = tmp_dir / f'oksp_tramp_{tag}.ps1'
    driver = tmp_dir / f'oksp_drv_{tag}.ps1'
    reg_log = tmp_dir / f'oksp_reg_{tag}.log'
    reg_done = tmp_dir / f'oksp_reg_{tag}.done'

    def _ps_sq(val: str) -> str:
        return "'" + val.replace("'", "''") + "'"

    tramp_code = (
        "$ErrorActionPreference = 'Stop'\n"
        "try {\n"
        "    $realUser = (Get-CimInstance Win32_ComputerSystem).UserName\n"
        "    if (-not $realUser) { $realUser = $env:USERNAME }\n"
        f"    $action = New-ScheduledTaskAction -Execute {_ps_sq(str(py_exe))} "
        f"-Argument {_ps_sq(arg_line)} -WorkingDirectory {_ps_sq(str(wd))}\n"
        "    $principal = New-ScheduledTaskPrincipal -UserId $realUser -LogonType Interactive -RunLevel Highest\n"
        f"    Register-ScheduledTask -TaskName {_ps_sq(task_name)} -Action $action -Principal $principal -Force | Out-Null\n"
        f"    Start-ScheduledTask -TaskName {_ps_sq(task_name)}\n"
        "    Start-Sleep -Seconds 1\n"
        f"    Unregister-ScheduledTask -TaskName {_ps_sq(task_name)} -Confirm:$false -ErrorAction SilentlyContinue\n"
        f"    'STARTED={task_name}' | Out-File -FilePath {_ps_sq(str(reg_log))} -Encoding utf8\n"
        "} catch {\n"
        f"    ('ERROR=' + $_.Exception.Message) | Out-File -FilePath {_ps_sq(str(reg_log))} -Encoding utf8\n"
        "} finally {\n"
        f"    'done' | Out-File -FilePath {_ps_sq(str(reg_done))} -Encoding utf8\n"
        "}\n"
    )
    timeout_ms = int(max(3.0, float(timeout)) * 1000)
    driver_code = (
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)\n"
        "$OutputEncoding = New-Object System.Text.UTF8Encoding($false)\n"
        f"$tramp = {_ps_sq(str(trampoline))}\n"
        f"$done = {_ps_sq(str(reg_done))}\n"
        f"$log = {_ps_sq(str(reg_log))}\n"
        "$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)\n"
        "if ($isAdmin) {\n"
        "    & powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File $tramp\n"
        "} else {\n"
        "    Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -ArgumentList \"-NoProfile -ExecutionPolicy Bypass -File `\"$tramp`\"\" | Out-Null\n"
        "}\n"
        "if (-not (Test-Path $done)) {\n"
        f"    $fsw = New-Object System.IO.FileSystemWatcher {_ps_sq(str(tmp_dir))}, {_ps_sq(reg_done.name)}\n"
        "    $fsw.NotifyFilter = [System.IO.NotifyFilters]::FileName -bor [System.IO.NotifyFilters]::LastWrite\n"
        "    $fsw.EnableRaisingEvents = $true\n"
        "    try {\n"
        "        $sw = [System.Diagnostics.Stopwatch]::StartNew()\n"
        f"        while (-not (Test-Path $done) -and $sw.ElapsedMilliseconds -lt {timeout_ms}) {{\n"
        f"            $rem = [int][Math]::Max(200, {timeout_ms} - $sw.ElapsedMilliseconds)\n"
        "            [void]$fsw.WaitForChanged([System.IO.WatcherChangeTypes]::Created -bor [System.IO.WatcherChangeTypes]::Changed, [Math]::Min($rem, 5000))\n"
        "        }\n"
        "    } finally {\n"
        "        $fsw.Dispose()\n"
        "    }\n"
        "}\n"
        "if (-not (Test-Path $log)) { throw 'Timed out registering interactive scheduled task' }\n"
        "$txt = Get-Content -Path $log -Raw -Encoding UTF8\n"
        "Write-Output $txt.Trim()\n"
    )
    try:
        trampoline.write_text(tramp_code, encoding='utf-8-sig')
        driver.write_text(driver_code, encoding='utf-8-sig')
        proc = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(driver)],
            cwd=str(wd),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=max(10.0, float(timeout) + 10.0),
        )
        out = (proc.stdout or '').strip()
        if proc.returncode != 0 or 'STARTED=' not in out:
            detail = out or (proc.stderr or '').strip()
            raise RuntimeError(f'拉起提权交互式计划任务失败：{detail[:400]}')
        return {
            'launched': True,
            'task_name': task_name,
            'executable': str(py_exe),
            'args': list(args),
        }
    finally:
        for fp in (trampoline, driver, reg_log, reg_done):
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass


def launch_game_in_process(*, timeout: int = 240) -> int:
    """Launch Silver Palace headless via ok-sp's native LauncherTask (isolated process)."""
    os.chdir(WORKING_DIR)
    if Path(sys.executable).name.casefold() == 'pythonw.exe':
        _redirect_console_log(WORKING_DIR / 'logs' / 'agent_launch_game.log')

    import main as ok_main
    from src import task_registry as registry
    from src.windows import game_config

    sys.argv = [str(WORKING_DIR / 'main.py'), '-t', 'LauncherTask', '--headless']
    config = game_config()
    config['start_timeout'] = max(30, int(timeout))
    config['gui'] = None
    config['my_app'] = ['src.agent_bridge.headless_stub', 'HeadlessPreview']
    launcher, = registry.entries(registry.LAUNCH)
    config['onetime_tasks'] = [list(launcher), *config['onetime_tasks']]

    app = ok_main.create_app(config)
    try:
        app.start()
        tasks = getattr(getattr(app, 'task_executor', None), 'onetime_tasks', ()) or ()
        launcher_task = next((t for t in tasks if type(t).__name__ == 'LauncherTask'), None)
        if launcher_task is not None and not getattr(launcher_task, 'launch_succeeded', False):
            err = getattr(launcher_task, 'launch_error', '') or 'LauncherTask 未确认进入大世界或主菜单'
            print(f'LAUNCH_FAILED: {err}', file=sys.stderr)
            return 1
        return 0
    finally:
        try:
            app.quit()
        except Exception:
            pass


def _maybe_auto_launch_game(
    root: Path,
    run_file: Path,
    *,
    auto_launch: bool,
    launch_timeout: int,
    cancel_file: Path,
) -> tuple[bool, str | None]:
    """Auto-launch game via isolated LauncherTask subprocess when no game window is present."""
    if not auto_launch:
        return True, None
    status = _inspect_windows_and_processes()
    if status.get('game_windows'):
        return True, None
    launcher_cfg = Path(root) / 'configs' / 'official_launcher.txt'
    if not launcher_cfg.is_file():
        return True, None
    if cancel_file.exists():
        return False, 'cancelled'

    import subprocess

    _update_run_file(run_file, {
        'state': 'launching_game',
        'summary': '未检测到游戏窗口，正在通过 LauncherTask 自动拉起游戏',
    })
    print('未检测到游戏窗口，正在通过 LauncherTask 子进程自动拉起游戏...')
    py_exe = Path(sys.executable)
    console_py = py_exe.with_name('python.exe')
    child_exe = console_py if (py_exe.name.casefold() == 'pythonw.exe' and console_py.is_file()) else py_exe
    kwargs: dict[str, Any] = {
        'cwd': str(root),
        'capture_output': True,
        'text': True,
        'encoding': 'utf-8',
        'errors': 'replace',
        'timeout': max(45, int(launch_timeout) + 30),
    }
    if os.name == 'nt':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)

    log_path = run_file.with_suffix('.launch.log')
    deadline = time.monotonic() + max(45, int(launch_timeout) + 30)
    rc: int | None = None
    try:
        with log_path.open('w', encoding='utf-8', errors='replace') as out_fh:
            proc = subprocess.Popen(
                [str(child_exe), '-X', 'utf8', str(Path(__file__).resolve()), 'launch-game', '--timeout', str(int(launch_timeout))],
                stdout=out_fh,
                stderr=subprocess.STDOUT,
                cwd=str(root),
                **({'creationflags': kwargs['creationflags']} if 'creationflags' in kwargs else {}),
            )
            while True:
                rc = proc.poll()
                if rc is not None:
                    break
                if cancel_file.exists():
                    try:
                        proc.terminate()
                        proc.wait(timeout=3.0)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=2.0)
                        except Exception:
                            pass
                    return False, 'cancelled'
                if time.monotonic() >= deadline:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3.0)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=2.0)
                        except Exception:
                            pass
                    return False, f'自动拉起游戏超时（{int(launch_timeout) + 30}s），请检查官方启动器是否需要登录或更新。'
                time.sleep(0.5)
    except Exception as exc:
        return False, f'自动拉起游戏子进程异常：{exc}'

    detail = ''
    try:
        if log_path.is_file():
            detail = log_path.read_text(encoding='utf-8', errors='replace').strip()[-300:]
    except OSError:
        pass
    finally:
        try:
            log_path.unlink(missing_ok=True)
        except OSError:
            pass

    if rc != 0:
        return False, (
            f'LauncherTask 失败（rc={rc}）'
            + (f'：{detail}' if detail else '，未确认进入大世界或主菜单，请检查启动器是否需要登录或更新。')
        )

    after = _inspect_windows_and_processes()
    if after.get('game_windows'):
        _update_run_file(run_file, {
            'state': 'connecting',
            'summary': '游戏窗口已就绪，正在初始化并连接任务执行器',
        })
        return True, None
    return False, (
        f'LauncherTask 结束（rc={rc}）但仍未检测到游戏窗口'
        + (f'：{detail}' if detail else '，请检查启动器是否需要登录或更新。')
    )


def run_plan_in_process(
    plan_path: Path,
    *,
    gui: bool = False,
    enable_mcp: bool = False,
    mcp_port: int = 8765,
    keep_mcp_alive: bool = False,
    auto_launch: bool = True,
    launch_timeout: int = 240,
    console_log: Path | None = None,
) -> int:
    os.chdir(WORKING_DIR)
    plan_path = plan_path.resolve()
    plan = json.loads(plan_path.read_text(encoding='utf-8'))
    run_id = str(plan['run_id'])
    run_file = WORKING_DIR / 'reports' / 'agent' / 'runs' / f'{run_id}.json'
    cancel_file = run_file.with_suffix('.cancel')
    if console_log is None:
        console_log = WORKING_DIR / 'reports' / 'agent' / 'runs' / f'{run_id}.console.log'
    if not sys.stdout or getattr(sys.stdout, 'closed', False) or Path(sys.executable).name.casefold() == 'pythonw.exe':
        _redirect_console_log(console_log)

    os.environ[PLAN_ENV] = str(plan_path)
    os.environ[RUN_FILE_ENV] = str(run_file)

    # Immediately record live elevated PID and connecting phase so wait_for_run / status tracks liveness accurately
    _update_run_file(run_file, {
        'pid': os.getpid(),
        'state': 'connecting',
        'summary': '提权进程已启动，正在检测待核验记录并连接游戏窗口',
    })

    # Hard check pending BEFORE launching game or touching UI (uses upstream journal scope rules).
    step_tasks = [resolve_task_name(s['task']) for s in plan.get('steps', ())]
    pending = blocking_pending_for_tasks(WORKING_DIR, step_tasks)
    if pending.get('scoped_ignored'):
        print(f'已按上游待核验作用域隔离 {pending["scoped_ignored"]} 笔互不影响的分项记录。')
    if pending['has_pending']:
        err = f'启动被拦截：存在 {pending["count"]} 笔待核验记录，请先在游戏内核对并归档。'
        _update_run_file(run_file, {
            'state': 'blocked_pending',
            'error': err,
            'pending': pending,
            'finished_at': _now_iso(),
            'summary': err,
        })
        print(err)
        _best_effort_prune(run_file)
        return 2

    if cancel_file.exists():
        _update_run_file(run_file, {
            'state': 'cancelled',
            'finished_at': _now_iso(),
            'summary': '在连接游戏前收到取消指令，已退出',
        })
        _best_effort_prune(run_file)
        return 0

    try:
        restored = restore_minimized_game_windows()
        if restored:
            print(f'检测到最小化游戏窗口，已尝试恢复：{restored}')
    except Exception as exc:
        print(f'恢复最小化游戏窗口时出现警告：{exc}')

    launch_ok, launch_err = _maybe_auto_launch_game(
        WORKING_DIR,
        run_file,
        auto_launch=auto_launch,
        launch_timeout=launch_timeout,
        cancel_file=cancel_file,
    )
    if not launch_ok:
        if launch_err == 'cancelled':
            _update_run_file(run_file, {
                'state': 'cancelled',
                'finished_at': _now_iso(),
                'summary': '自动拉起游戏前收到取消指令，已退出',
            })
            _best_effort_prune(run_file)
            return 0
        _update_run_file(run_file, {
            'state': 'failed',
            'error_type': 'AutoLaunchError',
            'error': launch_err,
            'finished_at': _now_iso(),
            'summary': launch_err or '自动拉起游戏失败',
        })
        print(launch_err)
        _best_effort_prune(run_file)
        return 1

    app_holder: list[Any] = [None]
    stop_watcher = threading.Event()
    _start_cancel_watcher(cancel_file, app_holder, stop_watcher)

    app = None
    try:
        from main import create_app
        from src.windows import game_config

        _register_agent_plan_title_entry()
        sys.argv = [str(WORKING_DIR / 'main.py'), '-t', 'AgentPlanTask']
        if not gui:
            sys.argv.append('--headless')

        config = game_config()
        if cancel_file.exists():
            _update_run_file(run_file, {
                'state': 'cancelled',
                'finished_at': _now_iso(),
                'summary': '连接游戏后收到取消指令，未执行任务',
            })
            _best_effort_prune(run_file)
            return 0

        config['onetime_tasks'] = [
            *config['onetime_tasks'],
            ['src.agent_bridge.plan_task', 'AgentPlanTask'],
        ]
        if enable_mcp:
            config['mcp'] = {'enabled': True, 'port': int(mcp_port), 'artifact_directory': 'logs/mcp'}
        if not gui:
            config['gui'] = None
            # Critical: avoid instantiating Qt QObject Preview in headless mode while keeping og.my_app.ready.emit intact
            config['my_app'] = ['src.agent_bridge.headless_stub', 'HeadlessPreview']

        app = create_app(config)
        app_holder[0] = app
        app.start()
        if (
            keep_mcp_alive
            and enable_mcp
            and not gui
            and not cancel_file.exists()
            and not app.exit_event.is_set()
            and getattr(app, '_mcp_server', None) is not None
        ):
            _update_run_file(run_file, {'mcp_kept_alive': True})
            print(f'Agent 计划已结束，按 --keep-mcp-alive 保留原生 MCP Server（端口 {mcp_port}），调用 oksp.ps1 stop 可优雅退出。')
            while not app.exit_event.wait(0.5):
                if cancel_file.exists():
                    break
            _update_run_file(run_file, {'mcp_kept_alive': False})
        return 0
    except BaseException as exc:
        tb = traceback.format_exc()
        print(tb)
        rec = json.loads(run_file.read_text(encoding='utf-8')) if run_file.exists() else {'run_id': run_id}
        if rec.get('state') in (None, 'queued', 'launching', 'launching_game', 'connecting', 'running'):
            _update_run_file(run_file, {
                'state': 'failed',
                'error_type': type(exc).__name__,
                'error': str(exc),
                'traceback': tb[-2500:],
                'finished_at': _now_iso(),
                'summary': f'启动或运行阶段异常：{exc}',
            })
        _best_effort_prune(run_file)
        return 1
    finally:
        stop_watcher.set()
        if app is not None:
            # Critical: in headless run_task mode, OK.start() returns without stopping LocalMcpServer or quitting!
            try:
                app.quit()
            except Exception:
                pass
            srv = getattr(app, '_mcp_server', None)
            if srv is not None:
                try:
                    srv.join(timeout=5)
                except Exception:
                    pass


def serve_mcp_in_process(*, gui: bool = True, port: int = 8765, connect: bool = False) -> int:
    """Start ok-sp with ok-script's native LocalMcpServer enabled for live probing & hot reload."""
    os.chdir(WORKING_DIR)
    if Path(sys.executable).name.casefold() == 'pythonw.exe':
        _redirect_console_log(WORKING_DIR / 'logs' / 'agent_mcp_daemon.log')

    from main import create_app
    from src.windows import game_config

    _register_agent_plan_title_entry()
    sys.argv = [str(WORKING_DIR / 'main.py')]
    if not gui:
        sys.argv.append('--headless')

    config = game_config()
    config['onetime_tasks'] = [
        *config['onetime_tasks'],
        ['src.agent_bridge.plan_task', 'AgentPlanTask'],
    ]
    config['mcp'] = {'enabled': True, 'port': int(port), 'artifact_directory': 'logs/mcp'}
    if not gui:
        config['gui'] = None
        config['my_app'] = ['src.agent_bridge.headless_stub', 'HeadlessPreview']

    app = create_app(config)
    try:
        app.start()
        return 0
    finally:
        try:
            app.quit()
        except Exception:
            pass
        srv = getattr(app, '_mcp_server', None)
        if srv is not None:
            try:
                srv.join(timeout=5)
            except Exception:
                pass


TERMINAL_STATES = frozenset({'succeeded', 'partial', 'failed', 'cancelled', 'blocked_pending'})


def is_noisy_log_line(line: str) -> bool:
    """True for high-volume non-actionable loader spam lines."""
    return 'FeatureSet:read_from_json ' in line


def log_line_dedup_key(line: str) -> str:
    """Normalize a log line by stripping leading timestamp/level/thread for duplicate folding."""
    if not line:
        return ''
    return _LOG_PREFIX_RE.sub('', line, count=1)


def collapse_duplicate_log_lines(lines: list[str]) -> list[str]:
    """Collapse consecutive duplicate log lines (ignoring timestamp/level/thread) with [xN] suffix."""
    if not lines:
        return []
    out: list[str] = []
    cur_line = lines[0]
    cur_key = log_line_dedup_key(cur_line)
    cur_count = 1
    for line in lines[1:]:
        key = log_line_dedup_key(line)
        if key and key == cur_key:
            cur_count += 1
        else:
            out.append(f'{cur_line} [x{cur_count}]' if cur_count > 1 else cur_line)
            cur_line = line
            cur_key = key
            cur_count = 1
    out.append(f'{cur_line} [x{cur_count}]' if cur_count > 1 else cur_line)
    return out


def _detect_log_encoding(fh) -> tuple[str, bool]:
    head = fh.read(512)
    if head.startswith(b'\xfe\xff'):
        return 'utf-16-be', True
    if head.startswith(b'\xff\xfe'):
        return 'utf-16-le', True
    if b'\x00' in head:
        return 'utf-16-le', True
    return 'utf-8', False


def tail_log_lines(
    path: Path,
    limit: int = 20,
    *,
    pattern: str = '',
    exclude_noise: bool = False,
    collapse_dupes: bool = False,
    max_scan_bytes: int | None = None,
) -> list[str]:
    """Bounded EOF reverse-seek log tail reader with optional noise filtering and dupe folding."""
    path = Path(path)
    if not path.is_file():
        return []
    try:
        file_size = path.stat().st_size
    except OSError:
        return []
    if file_size <= 0:
        return []

    cap = max(1, min(int(limit), 500))
    rx = re.compile(pattern, re.IGNORECASE) if pattern else None
    scan_limit = max_scan_bytes if max_scan_bytes is not None else (512 * 1024 if rx else 256 * 1024)
    chunk_size = 64 * 1024

    # When folding duplicates, walk newest -> oldest so each run keeps its earliest timestamp + [xN].
    runs: list[list[Any]] = []  # [key, earliest_line, count]
    plain: list[str] = []
    # Collect one extra folded run so the oldest emitted line finishes merging across chunk seams.
    target_runs = cap + 1 if collapse_dupes else cap

    with path.open('rb') as fh:
        encoding, is_utf16 = _detect_log_encoding(fh)
        pos = file_size
        if is_utf16 and (pos % 2 == 1):
            pos -= 1
        carry = b''
        scanned = 0
        while pos > 0 and scanned < scan_limit:
            step = min(chunk_size, pos, scan_limit - scanned)
            if is_utf16:
                step = step if step >= 2 else 2
                step -= step % 2
                if pos - step < 0:
                    step = pos
            start = pos - step
            fh.seek(start)
            chunk = fh.read(step)
            pos = start
            scanned += len(chunk)
            data = chunk + carry
            if pos > 0:
                sep = b'\n\x00' if encoding == 'utf-16-le' else (b'\x00\n' if encoding == 'utf-16-be' else b'\n')
                split_at = data.find(sep)
                if split_at == -1:
                    carry = data
                    continue
                carry = data[:split_at]
                data = data[split_at + len(sep):]
            else:
                carry = b''
            text = data.decode(encoding, errors='replace')
            if pos == 0 and text.startswith('\ufeff'):
                text = text[1:]
            chunk_lines = text.splitlines()
            for line in reversed(chunk_lines):
                if exclude_noise and is_noisy_log_line(line):
                    continue
                if rx is not None and not rx.search(line):
                    continue
                if collapse_dupes:
                    key = log_line_dedup_key(line)
                    if runs and key and key == runs[-1][0]:
                        runs[-1][1] = line
                        runs[-1][2] += 1
                    else:
                        runs.append([key, line, 1])
                        if len(runs) > target_runs:
                            break
                else:
                    plain.append(line)
                    if len(plain) >= target_runs:
                        break
            if (collapse_dupes and len(runs) > target_runs) or (not collapse_dupes and len(plain) >= target_runs):
                break
        if carry and pos == 0 and ((collapse_dupes and len(runs) <= target_runs) or (not collapse_dupes and len(plain) < target_runs)):
            text = carry.decode(encoding, errors='replace')
            if text.startswith('\ufeff'):
                text = text[1:]
            for line in reversed(text.splitlines()):
                if exclude_noise and is_noisy_log_line(line):
                    continue
                if rx is not None and not rx.search(line):
                    continue
                if collapse_dupes:
                    key = log_line_dedup_key(line)
                    if runs and key and key == runs[-1][0]:
                        runs[-1][1] = line
                        runs[-1][2] += 1
                    else:
                        runs.append([key, line, 1])
                else:
                    plain.append(line)
                    if len(plain) >= target_runs:
                        break

    if collapse_dupes:
        selected = runs[:cap]
        selected.reverse()
        return [f'{ln} [x{cnt}]' if cnt > 1 else ln for _k, ln, cnt in selected]
    plain = plain[:cap]
    plain.reverse()
    return plain


def _tail_clean_lines(path: Path, limit: int = 20) -> list[str]:
    return tail_log_lines(path, limit=limit, exclude_noise=True, collapse_dupes=True)


def _compact_run_summary(run_file: Path, root: Path, *, timed_out: bool = False) -> dict[str, Any]:
    record = json.loads(run_file.read_text(encoding='utf-8'))
    raw_steps = record.get('steps') if isinstance(record.get('steps'), list) else []
    steps_out: list[dict[str, Any]] = []
    for s in raw_steps:
        if not isinstance(s, dict):
            continue
        item: dict[str, Any] = {
            'index': s.get('index'),
            'task': s.get('task'),
            'status': s.get('status'),
        }
        if s.get('duration_sec') is not None:
            item['duration_sec'] = s['duration_sec']
        if s.get('headline'):
            item['headline'] = str(s['headline'])[:240]
        if s.get('error'):
            item['error'] = str(s['error'])[:300]
        daily_reports = s.get('daily_reports')
        if isinstance(daily_reports, list) and daily_reports:
            last_rep = (daily_reports[-1].get('report') or {}) if isinstance(daily_reports[-1], dict) else {}
            if isinstance(last_rep.get('modules'), list):
                item['daily_modules'] = [
                    {'id': m.get('module_id'), 'status': m.get('status')}
                    for m in last_rep['modules']
                    if isinstance(m, dict)
                ]
        info_map = s.get('info')
        if isinstance(info_map, dict):
            t_sum = {
                k: info_map[k]
                for k in ('历练分配', '本轮核对场数', '历练余额', '历练停止')
                if info_map.get(k) not in (None, '')
            }
            if t_sum:
                item['training_summary'] = t_sum
        pa = s.get('pending_after')
        if isinstance(pa, dict) and pa.get('has_pending'):
            item['pending_after_files'] = [r.get('file') for r in pa.get('records', ()) if isinstance(r, dict)]
        steps_out.append(item)
    state = record.get('state')
    raw_error = record.get('error')
    out: dict[str, Any] = {
        'run_id': record.get('run_id', run_file.stem),
        'state': state,
        'timed_out': timed_out,
        'pid': record.get('pid'),
        'started_at': record.get('started_at'),
        'finished_at': record.get('finished_at'),
        'summary': record.get('summary'),
        'final_screenshot': record.get('final_screenshot'),
        'error': str(raw_error)[:_TOP_ERROR_MAX_CHARS] if raw_error else raw_error,
        'steps': steps_out,
    }
    if state != 'succeeded' or timed_out:
        out['ok_script_log_tail'] = _tail_clean_lines(root / 'logs' / 'ok-script.log', limit=20)
    return out


def _latest_run_file_scandir(runs_dir: Path) -> Path | None:
    best_mtime = -1.0
    best_path: Path | None = None
    try:
        with os.scandir(runs_dir) as entries:
            for entry in entries:
                name = entry.name
                if not name.endswith('.json') or name.endswith('.backup.json'):
                    continue
                try:
                    if not entry.is_file():
                        continue
                    mtime = entry.stat().st_mtime
                except OSError:
                    continue
                if mtime >= best_mtime:
                    best_mtime = mtime
                    best_path = runs_dir / name
    except OSError:
        return None
    return best_path


def _read_run_if_changed(
    run_file: Path,
    last_sig: tuple[int, int] | None,
) -> tuple[dict[str, Any] | None, tuple[int, int] | None]:
    try:
        st = run_file.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}, None
    if last_sig is not None and sig == last_sig:
        return None, last_sig
    try:
        return json.loads(run_file.read_text(encoding='utf-8')), sig
    except (OSError, ValueError):
        return {}, None


def _winerror_code(exc: BaseException) -> int | None:
    code = getattr(exc, 'winerror', None)
    if isinstance(code, int):
        return code
    if exc.args and isinstance(exc.args[0], int):
        return exc.args[0]
    return None


def _unclean_exit_summary(run_file: Path, root: Path, pid: int | None) -> dict[str, Any]:
    summary = _compact_run_summary(run_file, root, timed_out=False)
    summary['process_exited_without_terminal'] = True
    if not summary.get('error'):
        summary['error'] = f'进程 (pid={pid}) 已退出但未写入终态'
    return summary


_LINE_FULL_TS_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})')
_LINE_SHORT_TS_RE = re.compile(r'^(\d{2}:\d{2}:\d{2})')


def _normalize_since(since: str) -> str:
    s = (since or '').strip()
    if not s:
        return ''
    # ISO timestamp such as 2026-12-29T16:20:16+08:00 -> 2026-12-29 16:20:16
    if 'T' in s and len(s) >= 19:
        return s[:10] + ' ' + s[11:19]
    if re.fullmatch(r'\d{2}:\d{2}', s):
        return s + ':00'
    return s


def _filter_lines_window(lines: list[str], since: str = '', until: str = '') -> list[str]:
    norm_since = _normalize_since(since)
    norm_until = _normalize_since(until)
    if not norm_since and not norm_until:
        return lines
    since_has_date = bool(norm_since and re.match(r'^\d{4}-\d{2}-\d{2} ', norm_since))
    until_has_date = bool(norm_until and re.match(r'^\d{4}-\d{2}-\d{2} ', norm_until))
    latest_date = ''
    if (norm_since and not since_has_date) or (norm_until and not until_has_date):
        for ln in reversed(lines):
            m = _LINE_FULL_TS_RE.match(ln)
            if m:
                latest_date = m.group(1)
                break

    def _cmp(ts_full: str | None, ts_short: str | None, bound: str, bound_has_date: bool) -> int:
        if ts_full is not None:
            if bound_has_date:
                return -1 if ts_full < bound else (1 if ts_full > bound else 0)
            d, t = ts_full[:10], ts_full[11:19]
            if latest_date and d != latest_date:
                return -1 if d < latest_date else 1
            return -1 if t < bound else (1 if t > bound else 0)
        if ts_short is not None:
            cmp_bound = bound[11:19] if bound_has_date else bound
            return -1 if ts_short < cmp_bound else (1 if ts_short > cmp_bound else 0)
        return 0

    out: list[str] = []
    keeping = not norm_since
    for ln in lines:
        m_full = _LINE_FULL_TS_RE.match(ln)
        m_short = None if m_full else _LINE_SHORT_TS_RE.match(ln)
        if m_full or m_short:
            ts_full = f'{m_full.group(1)} {m_full.group(2)}' if m_full else None
            ts_short = m_short.group(1) if m_short else None
            after_start = True if not norm_since else (_cmp(ts_full, ts_short, norm_since, since_has_date) >= 0)
            before_end = True if not norm_until else (_cmp(ts_full, ts_short, norm_until, until_has_date) <= 0)
            keeping = after_start and before_end
        if keeping:
            out.append(ln)
    return out


def read_logs(
    root: Path,
    *,
    source: str = 'ok-script',
    lines: int = 60,
    pattern: str = '',
    since: str = '',
    until: str = '',
    run_id: str = '',
    raw: bool = False,
    from_start: bool = False,
    max_chars: int = 5000,
) -> dict[str, Any]:
    """Read tail lines of ok-sp logs with noise filtering, --since/--until/--run-id, and char cap."""
    root = Path(root)
    mapping = {
        'ok-script': root / 'logs' / 'ok-script.log',
        'startup': root / 'logs' / 'startup.log',
        'mcp-daemon': root / 'logs' / 'agent_mcp_daemon.log',
    }
    path = mapping.get(source)
    if path is None:
        raise ValueError(f'未知日志源 {source!r}，可选：{list(mapping)}')

    eff_since = since.strip()
    eff_until = until.strip()
    if (not eff_since or not eff_until) and run_id.strip():
        rf = root / 'reports' / 'agent' / 'runs' / f'{run_id.strip()}.json'
        if not rf.is_file():
            raise ValueError(f'未找到运行记录：{run_id.strip()}')
        rec = json.loads(rf.read_text(encoding='utf-8'))
        if not eff_since:
            eff_since = str(rec.get('created_at') or rec.get('started_at') or '')
        if not eff_until:
            eff_until = str(rec.get('finished_at') or '')

    req_lines = max(1, min(int(lines), 500))
    has_window = bool(eff_since or eff_until)
    fetch_limit = 500 if has_window else req_lines
    scan_bytes = (4 * 1024 * 1024) if has_window else None

    tail = tail_log_lines(
        path,
        limit=fetch_limit,
        pattern=pattern,
        exclude_noise=(not raw),
        collapse_dupes=(not raw and not has_window),
        max_scan_bytes=scan_bytes,
    )
    if has_window:
        tail = _filter_lines_window(tail, since=eff_since, until=eff_until)
        if not raw:
            tail = collapse_duplicate_log_lines(tail)
    truncated = False
    truncated_by = ''
    if len(tail) > req_lines:
        tail = tail[:req_lines] if from_start else tail[-req_lines:]
        truncated = True
        truncated_by = 'lines'

    cap = max(200, int(max_chars))
    kept: list[str] = []
    total = 0
    if from_start:
        for ln in tail:
            add = len(ln) + (1 if kept else 0)
            if kept and total + add > cap:
                truncated = True
                truncated_by = 'max_chars'
                break
            kept.append(ln)
            total += add
        if len(kept) == 1 and len(kept[0]) > cap:
            kept[0] = kept[0][:cap]
            truncated = True
            truncated_by = 'max_chars'
    else:
        for ln in reversed(tail):
            add = len(ln) + (1 if kept else 0)
            if kept and total + add > cap:
                truncated = True
                truncated_by = 'max_chars'
                break
            kept.append(ln)
            total += add
        kept.reverse()
        if len(kept) == 1 and len(kept[0]) > cap:
            kept[0] = kept[0][-cap:]
            truncated = True
            truncated_by = 'max_chars'

    out: dict[str, Any] = {
        'source': source,
        'path': str(path),
        'exists': path.is_file(),
        'count': len(kept),
        'truncated': truncated,
        'lines': kept,
    }
    if truncated and truncated_by:
        out['truncated_by'] = truncated_by
    if eff_since:
        out['since'] = _normalize_since(eff_since)
    if eff_until:
        out['until'] = _normalize_since(eff_until)
    return out


def preview_plan_steps(root: Path, steps: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]], list[str], int]:
    """Validate steps without writing any files; return (tasks, previews, warnings, total_max_energy)."""
    ev = _evaluate_plan_steps(root, steps)
    return ev['step_tasks'], ev['previews'], ev['warnings'], ev['total_max_energy']


def _execute_plan_command(
    root: Path,
    steps: list[dict[str, Any]],
    *,
    dry_run: bool = False,
    max_energy: int | None = None,
    wait: bool = True,
    wait_timeout: float | None = None,
    continue_on_error: bool = True,
    restore_configs_after: bool = True,
    auto_launch: bool = True,
    launch_timeout: int = 240,
    gui: bool = False,
    enable_mcp: bool = False,
    mcp_port: int = 8765,
    keep_mcp_alive: bool = False,
) -> tuple[int, dict[str, Any]]:
    norm_steps: list[dict[str, Any]] = []
    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict) or 'task' not in step:
            raise ValueError(f'第 {idx} 步必须包含 task 字段')
        ov = step.get('overrides') if 'overrides' in step else step.get('updates')
        norm_steps.append({
            'task': step['task'],
            'overrides': ov or {},
            'note': str(step.get('note', '')),
        })

    ev = _evaluate_plan_steps(root, norm_steps)
    step_tasks = ev['step_tasks']
    previews = ev['previews']
    warnings = ev['warnings']
    total_max_energy = ev['total_max_energy']
    has_unbounded = ev['has_unbounded_energy']
    pending = blocking_pending_for_tasks(root, step_tasks)
    oksp_procs = list_oksp_processes()

    cap_reason: str | None = None
    if max_energy is not None:
        if has_unbounded:
            cap_reason = 'unbounded_energy_with_cap'
        elif total_max_energy > max_energy:
            cap_reason = 'max_energy_exceeded'
        elif warnings:
            cap_reason = 'safety_cap_or_warning'

    if dry_run:
        would_start = (not pending['has_pending']) and (not oksp_procs) and (cap_reason is None)
        out: dict[str, Any] = {
            'dry_run': True,
            'would_start': would_start,
            'total_max_energy': total_max_energy,
            'steps': previews,
            'warnings': warnings,
        }
        if has_unbounded:
            out['has_unbounded_energy'] = True
            out['total_max_energy_note'] = '无固定上界（全部消耗模式），运行时按实读精力动态计算，非 0'
        if cap_reason is not None:
            out['reason'] = cap_reason
            out['max_energy_limit'] = max_energy
        elif pending['has_pending']:
            out['reason'] = 'pending_records_present'
            out['pending'] = pending
        elif oksp_procs:
            out['reason'] = 'oksp_already_running'
            out['oksp_processes'] = oksp_procs
        if pending.get('scoped_ignored'):
            out['scoped_ignored_pending'] = pending['scoped_ignored']
        return 0, out

    if pending['has_pending']:
        return 2, {
            'started': False,
            'reason': 'pending_records_present',
            'message': f'检测到 {pending["count"]} 笔影响目标任务的待核验记录，已拦截启动。',
            'pending': pending,
        }
    if oksp_procs:
        return 2, {
            'started': False,
            'reason': 'oksp_already_running',
            'message': '检测到已有 ok-sp 实例在运行，请先等待其结束或执行 stop。',
            'oksp_processes': oksp_procs,
        }
    if cap_reason is not None:
        return 2, {
            'started': False,
            'reason': 'safety_cap_or_warning' if cap_reason in ('max_energy_exceeded', 'safety_cap_or_warning') else cap_reason,
            'total_max_energy': total_max_energy,
            'has_unbounded_energy': has_unbounded,
            'max_energy_limit': max_energy,
            'warnings': warnings,
            'steps': previews,
        }

    built = build_plan_file(
        root,
        norm_steps,
        continue_on_error=continue_on_error,
        restore_configs_after=restore_configs_after,
        initial_state='launching',
        initial_summary='已拉起提权计划任务，等待连接游戏窗口',
        evaluated=ev,
    )
    runner_args = ['run-plan', '--plan', built['plan_path'], '--mcp-port', str(int(mcp_port))]
    if gui:
        runner_args.append('--gui')
    if enable_mcp:
        runner_args.append('--mcp')
    else:
        runner_args.append('--no-mcp')
    if keep_mcp_alive and enable_mcp and not gui:
        runner_args.append('--keep-mcp-alive')
    if not auto_launch:
        runner_args.append('--no-auto-launch')
    if int(launch_timeout) != 240:
        runner_args.extend(['--launch-timeout', str(int(launch_timeout))])

    try:
        launched = launch_elevated_runner(runner_args, working_dir=root, gui=gui)
    except BaseException as exc:
        try:
            update_run_meta(Path(built['run_file']), {
                'state': 'failed',
                'error_type': type(exc).__name__,
                'error': str(exc),
                'finished_at': _now_iso(),
                'summary': f'拉起提权计划任务失败：{exc}',
            })
        except Exception:
            pass
        raise

    if not wait:
        payload: dict[str, Any] = {
            'started': True,
            'waited': False,
            **built,
            **launched,
            'auto_launch': auto_launch,
            'restore_configs_after': restore_configs_after,
        }
        if pending.get('scoped_ignored'):
            payload['scoped_ignored_pending'] = pending['scoped_ignored']
        return 0, payload

    eff_wait_timeout = _resolve_wait_timeout(wait_timeout, ev)
    rc, summary = wait_for_run(root, built['run_id'], timeout=eff_wait_timeout)
    out = {'started': True, 'waited': True, **summary}
    if pending.get('scoped_ignored'):
        out['scoped_ignored_pending'] = pending['scoped_ignored']
    return rc, out


def _parse_kv_override(raw: str) -> tuple[str, Any]:
    if '=' not in raw:
        raise ValueError(f'--set 参数格式应为 key=value，收到：{raw!r}')
    key, val = raw.split('=', 1)
    key = key.strip()
    if not key:
        raise ValueError(f'--set 参数键名不能为空：{raw!r}')
    val_strip = val.strip()
    try:
        parsed = json.loads(val_strip)
    except ValueError:
        parsed = val
    return key, parsed


def _parse_csv_list(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    return [part.strip() for part in raw.split(',') if part.strip()]


def _parse_region(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(',')]
    if len(parts) != 4:
        raise ValueError(f'--region 必须是 x,y,w,h 四个整数，收到：{raw!r}')
    return [int(p) for p in parts]


def _load_json_dict(raw_json: str) -> dict[str, Any]:
    parsed = json.loads(raw_json)
    if not isinstance(parsed, dict):
        raise ValueError('JSON 配置覆盖必须是对象 {...}')
    return parsed


def wait_for_run(
    root: Path,
    run_id: str = '',
    *,
    timeout: float = 600.0,
    startup_timeout: float = 45.0,
) -> tuple[int, dict[str, Any]]:
    """Block efficiently via OS kernel events (process handle + directory change) until run finishes."""
    root = Path(root)
    runs_dir = root / 'reports' / 'agent' / 'runs'
    if run_id:
        run_file: Path | None = runs_dir / f'{run_id}.json'
    else:
        run_file = _latest_run_file_scandir(runs_dir)
    if run_file is None or not run_file.is_file():
        return 1, {'found': False, 'error': f'未找到运行记录：{run_id or "(latest)"}'}

    wait_started = time.monotonic()
    deadline = wait_started + max(1.0, float(timeout))
    win_wait = os.name == 'nt'
    last_sig: tuple[int, int] | None = None
    rec: dict[str, Any] = {}
    if not win_wait:
        while True:
            updated, last_sig = _read_run_if_changed(run_file, last_sig)
            if updated is not None:
                rec = updated
            state = rec.get('state')
            if state in TERMINAL_STATES:
                summary = _compact_run_summary(run_file, root, timed_out=False)
                code = 0 if state in ('succeeded', 'partial') else 2 if state == 'blocked_pending' else 1
                return code, summary
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return 3, _compact_run_summary(run_file, root, timed_out=True)
            time.sleep(min(0.25, remaining))

    import win32api
    import win32con
    import win32event
    import win32file

    h_dir = None
    h_proc = None
    h_proc_pid: int | None = None
    try:
        # Arm directory notification BEFORE first read to eliminate TOCTOU stalls when pid is None.
        try:
            h_dir = win32file.FindFirstChangeNotification(
                str(run_file.parent),
                False,
                win32con.FILE_NOTIFY_CHANGE_LAST_WRITE | win32con.FILE_NOTIFY_CHANGE_FILE_NAME,
            )
        except Exception:
            h_dir = None

        while True:
            updated, last_sig = _read_run_if_changed(run_file, last_sig)
            if updated is not None:
                rec = updated
            state = rec.get('state')
            pid = rec.get('pid')
            if state in TERMINAL_STATES:
                summary = _compact_run_summary(run_file, root, timed_out=False)
                code = 0 if state in ('succeeded', 'partial') else 2 if state == 'blocked_pending' else 1
                return code, summary

            now = time.monotonic()
            remaining_ms = int((deadline - now) * 1000)
            if remaining_ms <= 0:
                return 3, _compact_run_summary(run_file, root, timed_out=True)

            if h_dir is None:
                try:
                    h_dir = win32file.FindFirstChangeNotification(
                        str(run_file.parent),
                        False,
                        win32con.FILE_NOTIFY_CHANGE_LAST_WRITE | win32con.FILE_NOTIFY_CHANGE_FILE_NAME,
                    )
                except Exception:
                    h_dir = None

            new_pid = pid if (isinstance(pid, int) and pid > 0) else None
            if (
                state in ('queued', 'launching')
                and new_pid is None
                and startup_timeout > 0
                and (now - wait_started) >= startup_timeout
            ):
                rec2, last_sig = _read_run_if_changed(run_file, None)
                if rec2 is not None:
                    rec = rec2
                if rec.get('state') in TERMINAL_STATES:
                    continue
                if rec.get('state') in ('queued', 'launching') and not (isinstance(rec.get('pid'), int) and rec['pid'] > 0):
                    summary = _compact_run_summary(run_file, root, timed_out=False)
                    summary['startup_timed_out'] = True
                    summary['error'] = f'提权子进程在 {int(startup_timeout)}s 内未回报 PID（可能启动阶段崩溃），请检查 console_log'
                    return 1, summary

            if new_pid != h_proc_pid:
                if h_proc is not None:
                    try:
                        win32api.CloseHandle(h_proc)
                    except Exception:
                        pass
                    h_proc = None
                    h_proc_pid = None
                if new_pid is not None:
                    try:
                        h_proc = win32api.OpenProcess(win32con.SYNCHRONIZE, False, new_pid)
                        h_proc_pid = new_pid
                    except Exception as exc:
                        # Record PID so we don't retry OpenProcess on every directory wake.
                        h_proc_pid = new_pid
                        err_code = _winerror_code(exc)
                        # Only ERROR_INVALID_PARAMETER (87) confirms the PID no longer exists;
                        # ERROR_ACCESS_DENIED (5) happens when watching an elevated process
                        # from a non-elevated waiter, so fall back to directory notifications +
                        # periodic psutil.pid_exists checks on WAIT_TIMEOUT.
                        if err_code == 87:
                            rec2, last_sig = _read_run_if_changed(run_file, None)
                            if rec2 is not None:
                                rec = rec2
                            if rec.get('state') in TERMINAL_STATES:
                                continue
                            if rec.get('state') in ('running', 'connecting', 'launching', 'launching_game'):
                                return 1, _unclean_exit_summary(run_file, root, new_pid)

            handles = []
            proc_idx: int | None = None
            dir_idx: int | None = None
            if h_proc is not None:
                proc_idx = len(handles)
                handles.append(h_proc)
            if h_dir is not None:
                dir_idx = len(handles)
                handles.append(h_dir)
            if not handles:
                time.sleep(min(0.25, remaining_ms / 1000.0))
                continue

            if h_proc is None and h_proc_pid is not None:
                slice_ms = min(remaining_ms, 5000)
            elif state in ('queued', 'launching') and h_proc_pid is None and startup_timeout > 0:
                startup_rem_ms = max(200, int((wait_started + startup_timeout - time.monotonic()) * 1000))
                slice_ms = min(remaining_ms, startup_rem_ms, 5000)
            else:
                slice_ms = min(remaining_ms, 15000)

            rc = win32event.WaitForMultipleObjects(handles, False, slice_ms)
            if proc_idx is not None and rc == win32event.WAIT_OBJECT_0 + proc_idx:
                # Target process signaled exit: re-check final JSON cleanly (once after brief grace).
                rec2, last_sig = _read_run_if_changed(run_file, None)
                if rec2 is not None:
                    rec = rec2
                if rec.get('state') in TERMINAL_STATES:
                    continue
                time.sleep(0.05)
                rec3, last_sig = _read_run_if_changed(run_file, None)
                if rec3 is not None:
                    rec = rec3
                if rec.get('state') in TERMINAL_STATES:
                    continue
                if rec.get('state') in ('running', 'connecting', 'launching', 'launching_game'):
                    return 1, _unclean_exit_summary(run_file, root, h_proc_pid)
            elif dir_idx is not None and rc == win32event.WAIT_OBJECT_0 + dir_idx:
                try:
                    win32file.FindNextChangeNotification(h_dir)
                except Exception:
                    try:
                        win32file.FindCloseChangeNotification(h_dir)
                    except Exception:
                        pass
                    h_dir = None
            elif rc == win32event.WAIT_TIMEOUT:
                if h_proc is None and h_proc_pid is not None:
                    from src.agent_bridge.config_manager import _is_pid_alive

                    if not _is_pid_alive(h_proc_pid):
                        rec2, last_sig = _read_run_if_changed(run_file, None)
                        if rec2 is not None:
                            rec = rec2
                        if rec.get('state') in TERMINAL_STATES:
                            continue
                        if rec.get('state') in ('running', 'connecting', 'launching', 'launching_game'):
                            return 1, _unclean_exit_summary(run_file, root, h_proc_pid)
    finally:
        if h_dir is not None:
            try:
                win32file.FindCloseChangeNotification(h_dir)
            except Exception:
                pass
        if h_proc is not None:
            try:
                win32api.CloseHandle(h_proc)
            except Exception:
                pass


def _add_plan_exec_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--max-energy', type=int, default=None, help='Safety cap; abort with preview if max_energy exceeds limit or warnings exist')
    wait_grp = p.add_mutually_exclusive_group()
    wait_grp.add_argument('--wait', dest='wait', action='store_true', default=True)
    wait_grp.add_argument('--no-wait', dest='wait', action='store_false')
    p.add_argument('--wait-timeout', type=float, default=None, help='Override wait timeout (seconds); defaults to 900s or auto sum(step timeouts)+120s')
    err_grp = p.add_mutually_exclusive_group()
    err_grp.add_argument('--continue-on-error', dest='continue_on_error', action='store_true', default=True)
    err_grp.add_argument('--stop-on-error', dest='continue_on_error', action='store_false')
    rst_grp = p.add_mutually_exclusive_group()
    rst_grp.add_argument('--restore-configs', dest='restore_configs', action='store_true', default=True)
    rst_grp.add_argument('--no-restore-configs', dest='restore_configs', action='store_false')
    al_grp = p.add_mutually_exclusive_group()
    al_grp.add_argument('--auto-launch', dest='auto_launch', action='store_true', default=True)
    al_grp.add_argument('--no-auto-launch', dest='auto_launch', action='store_false')
    p.add_argument('--launch-timeout', type=int, default=240)
    p.add_argument('--gui', action='store_true')
    mcp_grp = p.add_mutually_exclusive_group()
    mcp_grp.add_argument(
        '--mcp', dest='enable_mcp', action='store_true', default=None,
        help='Enable native LocalMcpServer during run/plan (off by default to save ~5s startup)',
    )
    mcp_grp.add_argument(
        '--no-mcp', dest='enable_mcp', action='store_false',
        help='Disable native LocalMcpServer (default unless --keep-mcp-alive is set)',
    )
    p.add_argument('--mcp-port', type=int, default=8765)
    p.add_argument('--keep-mcp-alive', action='store_true')


def main(argv: list[str] | None = None) -> int:
    pretty_parent = argparse.ArgumentParser(add_help=False)
    pretty_parent.add_argument(
        '--pretty',
        action='store_true',
        default=argparse.SUPPRESS,
        help='Pretty-print JSON output with indent=2',
    )

    parser = argparse.ArgumentParser(prog='oksp-agent-runner')
    parser.add_argument('--pretty', action='store_true', help='Pretty-print JSON output with indent=2')
    sub = parser.add_subparsers(
        dest='cmd',
        required=True,
        metavar='{status,catalog,config-get,config-set,run,plan,logs,stop,dev,archive-pending,wait-run}',
    )

    p_status = sub.add_parser('status', parents=[pretty_parent], help='Compact preflight status (processes, pending locks, latest run)')
    p_status.add_argument('--full', action='store_true', help='Include historical daily reports, 5 agent runs, and error screenshots')

    p_cat = sub.add_parser('catalog', parents=[pretty_parent], help='List tasks, training drops, or single-task config schema')
    p_cat.add_argument('--task', default='', help='Task name or alias for single-task schema')
    p_cat.add_argument('--summary', action='store_true', help='Zero-import overview from static task_registry metadata')
    p_cat.add_argument('--verbose', action='store_true', help='Include field descriptions')

    p_get = sub.add_parser('config-get', parents=[pretty_parent], help='Read saved task config and optional stamina estimate')
    p_get.add_argument('--task')
    p_get.add_argument('--no-estimate', action='store_true', help='Skip stamina/cost estimation (avoids training_run/cv2 import)')

    p_set = sub.add_parser('config-set', parents=[pretty_parent], help='Validate and update a task config file')
    p_set.add_argument('--task', required=True)
    p_set_src = p_set.add_mutually_exclusive_group(required=True)
    p_set_src.add_argument('--json', dest='updates_json', help='JSON string or "-" to read UTF-8 JSON from stdin')
    p_set_src.add_argument('--json-file', dest='updates_json_file', help='Path to a UTF-8 JSON file')
    p_set.add_argument('--dry-run', action='store_true')
    p_set.add_argument('--include-config', action='store_true', help='Include full merged config object in output')

    p_run_flat = sub.add_parser('run', parents=[pretty_parent], help='Ergonomic flat-flag single-task launch + atomic wait')
    p_run_flat.add_argument('task', help='Task class name or alias (e.g. daily, training, hotel, vine)')
    p_run_flat.add_argument('--only', default=None, help='DailyUnifiedTask only_modules (comma-separated)')
    p_run_flat.add_argument('--skip', default=None, help='DailyUnifiedTask skip_modules (comma-separated)')
    p_run_flat.add_argument('--dungeon', default=None)
    p_run_flat.add_argument('--all-dungeons', default=None, help='Comma-separated dungeon list for DailyUnifiedTask all-consume mode')
    p_run_flat.add_argument('--rate', default=None)
    p_run_flat.add_argument('--rounds', type=int, default=None)
    p_run_flat.add_argument('--budget', type=int, default=None)
    p_run_flat.add_argument('--potions', type=int, default=None)
    p_run_flat.add_argument('--reserve', type=int, default=None)
    se_grp = p_run_flat.add_mutually_exclusive_group()
    se_grp.add_argument(
        '--spend-energy', dest='spend_energy', action='store_true', default=None,
        help='Allow spending energy to claim rewards (default: off unless explicitly set)',
    )
    se_grp.add_argument(
        '--no-spend-energy', dest='spend_energy', action='store_false', default=None,
        help='Explicitly keep free mode (disable energy spending)',
    )
    ug_grp = p_run_flat.add_mutually_exclusive_group()
    ug_grp.add_argument('--use-goal', dest='use_goal', action='store_true', default=None)
    ug_grp.add_argument('--no-use-goal', dest='use_goal', action='store_false', default=None)
    p_run_flat.add_argument('--timeout', type=int, default=None)
    p_run_flat.add_argument('--set', dest='set_items', action='append', default=[], help='Extra override key=value (repeatable)')
    p_run_src = p_run_flat.add_mutually_exclusive_group()
    p_run_src.add_argument('--json', dest='updates_json', default=None, help='Extra JSON overrides string or "-" for stdin')
    p_run_src.add_argument('--json-file', dest='updates_json_file', default=None, help='Extra UTF-8 JSON overrides file')
    p_run_flat.add_argument('--note', default='')
    _add_plan_exec_flags(p_run_flat)

    p_plan = sub.add_parser('plan', parents=[pretty_parent], help='Multi-step plan launch + atomic wait')
    p_plan_src = p_plan.add_mutually_exclusive_group(required=True)
    p_plan_src.add_argument('--stdin', action='store_true', help='Read steps JSON array from stdin')
    p_plan_src.add_argument('--json', dest='steps_json', help='Steps JSON array string')
    p_plan_src.add_argument('--file', dest='steps_file', help='Path to a UTF-8 JSON file containing steps array')
    _add_plan_exec_flags(p_plan)

    p_logs = sub.add_parser('logs', parents=[pretty_parent], help='Tail ok-sp logs with noise filtering, --since/--until/--run-id, and char cap')
    p_logs.add_argument('--source', default='ok-script', choices=('ok-script', 'startup', 'mcp-daemon'))
    p_logs.add_argument('--lines', type=int, default=60)
    p_logs.add_argument('--grep', default='', dest='pattern')
    p_logs.add_argument('--since', default='')
    p_logs.add_argument('--until', default='')
    p_logs.add_argument('--run-id', default='')
    p_logs.add_argument('--from-start', action='store_true')
    p_logs.add_argument('--raw', action='store_true')
    p_logs.add_argument('--max-chars', type=int, default=5000)

    p_stop = sub.add_parser('stop', parents=[pretty_parent], help='Gracefully stop running ok-sp plan or native MCP runtime')
    p_stop.add_argument('--reason', default='Agent requested graceful stop')
    p_stop.add_argument('--run-id', default='')
    p_stop.add_argument('--force', action='store_true')

    p_dev = sub.add_parser('dev', parents=[pretty_parent], help='Interact with ok-script native LocalMcpServer')
    dev_sub = p_dev.add_subparsers(dest='dev_cmd', required=True)

    p_dev_start = dev_sub.add_parser('start', parents=[pretty_parent], help='Start elevated ok-sp runtime with native LocalMcpServer')
    p_dev_start.add_argument('--gui', action='store_true')
    p_dev_start.add_argument('--connect', action='store_true', help=argparse.SUPPRESS)
    p_dev_start.add_argument('--port', type=int, default=8765)
    p_dev_start.add_argument('--wait-seconds', type=int, default=18)

    p_dev_probe = dev_sub.add_parser('probe', parents=[pretty_parent], help='Run live Python probe code inside ok-sp runtime')
    p_probe_src = p_dev_probe.add_mutually_exclusive_group(required=True)
    p_probe_src.add_argument('--code', dest='code')
    p_probe_src.add_argument('--stdin', action='store_true')
    p_probe_src.add_argument('--file', dest='code_file')
    p_dev_probe.add_argument('--wait-seconds', type=int, default=30)
    p_dev_probe.add_argument('--capture', action='store_true')
    p_dev_probe.add_argument('--max-width', type=int, default=1280)
    p_dev_probe.add_argument('--format', default='webp', dest='fmt')
    p_dev_probe.add_argument('--quality', type=int, default=80)
    p_dev_probe.add_argument('--max-log-chars', type=int, default=2000)

    p_dev_shot = dev_sub.add_parser('screenshot', parents=[pretty_parent], help='Capture a live frame from the running game')
    p_dev_shot.add_argument('--region', default=None, help='x,y,w,h crop box')
    p_dev_shot.add_argument('--max-width', type=int, default=1280)
    p_dev_shot.add_argument('--format', default='webp', dest='fmt')
    p_dev_shot.add_argument('--quality', type=int, default=80)
    p_dev_shot.add_argument('--if-changed-since', default='')
    p_dev_shot.add_argument('--out', default=None)

    p_dev_reload = dev_sub.add_parser('reload', parents=[pretty_parent], help='Hot-reload task modules in the running ok-sp instance')
    p_dev_reload.add_argument('--tasks', default=None, help='Comma-separated task IDs')
    p_dev_reload.add_argument('--wait-seconds', type=int, default=15)

    dev_sub.add_parser('tasks', parents=[pretty_parent], help='List loaded tasks in the running ok-sp instance')

    p_run = sub.add_parser('run-plan')
    p_run.add_argument('--plan', required=True)
    p_run.add_argument('--gui', action='store_true')
    run_mcp_grp = p_run.add_mutually_exclusive_group()
    run_mcp_grp.add_argument('--mcp', dest='enable_mcp', action='store_true', default=None)
    run_mcp_grp.add_argument('--no-mcp', dest='enable_mcp', action='store_false')
    p_run.add_argument('--mcp-port', type=int, default=8765)
    p_run.add_argument('--keep-mcp-alive', action='store_true')
    p_run.add_argument('--no-auto-launch', action='store_true')
    p_run.add_argument('--launch-timeout', type=int, default=240)

    p_launch_game = sub.add_parser('launch-game')
    p_launch_game.add_argument('--timeout', type=int, default=240)

    p_mcp = sub.add_parser('serve-mcp')
    p_mcp.add_argument('--headless', action='store_true')
    p_mcp.add_argument('--connect', action='store_true', help=argparse.SUPPRESS)
    p_mcp.add_argument('--port', type=int, default=8765)

    p_arch = sub.add_parser('archive-pending', parents=[pretty_parent], help='Archive a verified pending record (requires --confirmed)')
    p_arch.add_argument('--file', default='', dest='file_name')
    p_arch.add_argument('--confirmed', action='store_true')

    p_wait = sub.add_parser('wait-run', parents=[pretty_parent], help='Wait for an existing detached run to reach a terminal state')
    p_wait.add_argument('--run-id', default='')
    p_wait.add_argument('--timeout', type=float, default=600.0)

    args = parser.parse_args(argv)
    import contextlib

    if args.cmd == 'run-plan':
        eff_mcp = bool(args.keep_mcp_alive) if args.enable_mcp is None else bool(args.enable_mcp)
        return run_plan_in_process(
            Path(args.plan),
            gui=args.gui,
            enable_mcp=eff_mcp,
            mcp_port=args.mcp_port,
            keep_mcp_alive=args.keep_mcp_alive,
            auto_launch=not args.no_auto_launch,
            launch_timeout=args.launch_timeout,
        )
    if args.cmd == 'launch-game':
        return launch_game_in_process(timeout=args.timeout)
    if args.cmd == 'serve-mcp':
        return serve_mcp_in_process(
            gui=not args.headless,
            port=args.port,
            connect=args.connect,
        )

    try:
        if args.cmd == 'status':
            with contextlib.redirect_stdout(sys.stderr):
                payload = inspect_status(WORKING_DIR, brief=not args.full)
            _emit_json(payload, pretty=args.pretty)
            return 0
        if args.cmd == 'catalog':
            with contextlib.redirect_stdout(sys.stderr):
                payload = get_catalog(
                    args.task.strip() or None,
                    summary=args.summary,
                    include_descriptions=args.verbose,
                )
            _emit_json(payload, pretty=args.pretty)
            return 0
        if args.cmd == 'config-get':
            with contextlib.redirect_stdout(sys.stderr):
                payload = get_task_config(WORKING_DIR, args.task, include_estimate=not args.no_estimate)
            _emit_json(payload, pretty=args.pretty)
            return 0
        if args.cmd == 'config-set':
            if args.updates_json_file:
                raw_json = Path(args.updates_json_file).read_text(encoding='utf-8-sig')
            elif args.updates_json == '-':
                raw_json = sys.stdin.buffer.read().decode('utf-8-sig')
            else:
                raw_json = args.updates_json
            updates = _load_json_dict(raw_json)
            with contextlib.redirect_stdout(sys.stderr):
                payload = apply_task_config(
                    WORKING_DIR,
                    args.task,
                    updates,
                    dry_run=args.dry_run,
                    include_config=args.include_config,
                )
            _emit_json(payload, pretty=args.pretty)
            return 0
        if args.cmd == 'run':
            overrides: dict[str, Any] = {}
            if args.updates_json_file:
                overrides.update(_load_json_dict(Path(args.updates_json_file).read_text(encoding='utf-8-sig')))
            elif args.updates_json == '-':
                overrides.update(_load_json_dict(sys.stdin.buffer.read().decode('utf-8-sig')))
            elif args.updates_json:
                overrides.update(_load_json_dict(args.updates_json))
            for item in args.set_items:
                k, v = _parse_kv_override(item)
                overrides[k] = v
            if args.only is not None:
                overrides['only_modules'] = _parse_csv_list(args.only)
            if args.skip is not None:
                overrides['skip_modules'] = _parse_csv_list(args.skip)
            if args.dungeon is not None:
                overrides['dungeon'] = args.dungeon
            if args.all_dungeons is not None:
                overrides['all_dungeons'] = _parse_csv_list(args.all_dungeons)
            if args.rate is not None:
                overrides['rate'] = args.rate
            if args.rounds is not None:
                overrides['rounds'] = args.rounds
            if args.budget is not None:
                overrides['budget'] = args.budget
            if args.potions is not None:
                overrides['potions'] = args.potions
            if args.reserve is not None:
                overrides['reserve'] = args.reserve
            if args.spend_energy is not None:
                overrides['spend_energy'] = args.spend_energy
            elif (
                resolve_task_name(args.task) in ('DailyUnifiedTask', 'TrainingTask')
                and 'spend_energy' not in overrides
                and '允许消耗精力领奖' not in overrides
            ):
                overrides['spend_energy'] = False
            if args.use_goal is not None:
                overrides['use_goal'] = args.use_goal
            if args.timeout is not None:
                overrides['timeout'] = args.timeout
            steps = [{'task': args.task, 'overrides': overrides, 'note': args.note}]
            eff_mcp = bool(args.keep_mcp_alive) if args.enable_mcp is None else bool(args.enable_mcp)
            with contextlib.redirect_stdout(sys.stderr):
                rc, payload = _execute_plan_command(
                    WORKING_DIR,
                    steps,
                    dry_run=args.dry_run,
                    max_energy=args.max_energy,
                    wait=args.wait,
                    wait_timeout=args.wait_timeout,
                    continue_on_error=args.continue_on_error,
                    restore_configs_after=args.restore_configs,
                    auto_launch=args.auto_launch,
                    launch_timeout=args.launch_timeout,
                    gui=args.gui,
                    enable_mcp=eff_mcp,
                    mcp_port=args.mcp_port,
                    keep_mcp_alive=args.keep_mcp_alive,
                )
            _emit_json(payload, pretty=args.pretty)
            return rc
        if args.cmd == 'plan':
            if args.steps_file:
                raw_steps = Path(args.steps_file).read_text(encoding='utf-8-sig')
            elif args.stdin or args.steps_json == '-':
                raw_steps = sys.stdin.buffer.read().decode('utf-8-sig')
            else:
                raw_steps = args.steps_json
            steps = json.loads(raw_steps)
            if not isinstance(steps, list):
                raise ValueError('plan 输入必须是 JSON 步骤数组 [...]')
            eff_mcp = bool(args.keep_mcp_alive) if args.enable_mcp is None else bool(args.enable_mcp)
            with contextlib.redirect_stdout(sys.stderr):
                rc, payload = _execute_plan_command(
                    WORKING_DIR,
                    steps,
                    dry_run=args.dry_run,
                    max_energy=args.max_energy,
                    wait=args.wait,
                    wait_timeout=args.wait_timeout,
                    continue_on_error=args.continue_on_error,
                    restore_configs_after=args.restore_configs,
                    auto_launch=args.auto_launch,
                    launch_timeout=args.launch_timeout,
                    gui=args.gui,
                    enable_mcp=eff_mcp,
                    mcp_port=args.mcp_port,
                    keep_mcp_alive=args.keep_mcp_alive,
                )
            _emit_json(payload, pretty=args.pretty)
            return rc
        if args.cmd == 'logs':
            with contextlib.redirect_stdout(sys.stderr):
                payload = read_logs(
                    WORKING_DIR,
                    source=args.source,
                    lines=args.lines,
                    pattern=args.pattern,
                    since=args.since,
                    until=args.until,
                    run_id=args.run_id,
                    raw=args.raw,
                    from_start=args.from_start,
                    max_chars=args.max_chars,
                )
            _emit_json(payload, pretty=args.pretty)
            return 0
        if args.cmd == 'stop':
            from src.agent_bridge import dev_client

            with contextlib.redirect_stdout(sys.stderr):
                payload = dev_client.stop_running(
                    WORKING_DIR,
                    reason=args.reason,
                    run_id=args.run_id,
                    force=args.force,
                )
            _emit_json(payload, pretty=args.pretty)
            return 1 if (payload.get('actions') and not payload.get('stopped')) else 0
        if args.cmd == 'dev':
            from src.agent_bridge import dev_client

            with contextlib.redirect_stdout(sys.stderr):
                if args.dev_cmd == 'start':
                    existing = discover_local_mcp_servers([WORKING_DIR])
                    if existing:
                        payload = {
                            'already_running': True,
                            'servers': [{'url': s['url'], 'pid': s['pid']} for s in existing],
                        }
                        rc = 0
                    else:
                        s_args = ['serve-mcp', '--port', str(int(args.port))]
                        if not args.gui:
                            s_args.append('--headless')
                        if args.connect:
                            s_args.append('--connect')
                        launched = launch_elevated_runner(s_args, working_dir=WORKING_DIR, gui=args.gui)
                        deadline = time.monotonic() + max(3, min(int(args.wait_seconds), 60))
                        found: list[dict[str, Any]] = []
                        while time.monotonic() < deadline:
                            found = discover_local_mcp_servers([WORKING_DIR])
                            if found:
                                break
                            time.sleep(0.5)
                        if found:
                            payload = {
                                'started': True,
                                **launched,
                                'servers': [{'url': s['url'], 'pid': s['pid']} for s in found],
                            }
                            rc = 0
                        else:
                            payload = {
                                'started': False,
                                'message': f'已拉起进程，但在 {args.wait_seconds} 秒内未发现原生 MCP 连接文件，请检查 logs/ok-script.log 与 logs/agent_mcp_daemon.log',
                                **launched,
                            }
                            rc = 1
                elif args.dev_cmd == 'probe':
                    if args.code_file:
                        src_code = Path(args.code_file).read_text(encoding='utf-8-sig')
                    elif args.stdin:
                        src_code = sys.stdin.buffer.read().decode('utf-8-sig')
                    else:
                        src_code = args.code
                    payload = dev_client.run_code(
                        WORKING_DIR,
                        src_code,
                        wait_seconds=args.wait_seconds,
                        capture_after=args.capture,
                        capture_max_width=args.max_width,
                        capture_format=args.fmt,
                        capture_quality=args.quality,
                        max_log_chars=args.max_log_chars,
                    )
                    rc = 0 if (payload.get('run') or {}).get('state') == 'succeeded' else 1
                elif args.dev_cmd == 'screenshot':
                    payload = dev_client.live_screenshot(
                        WORKING_DIR,
                        region=_parse_region(args.region),
                        max_width=args.max_width,
                        fmt=args.fmt,
                        quality=args.quality,
                        if_changed_since=args.if_changed_since,
                        out_path=args.out,
                    )
                    rc = 0
                elif args.dev_cmd == 'reload':
                    t_ids = _parse_csv_list(args.tasks)
                    payload = dev_client.reload_tasks(WORKING_DIR, t_ids, wait_seconds=args.wait_seconds)
                    rc = 0 if (payload.get('reload') or {}).get('state') == 'succeeded' else 1
                elif args.dev_cmd == 'tasks':
                    payload = dev_client.list_runtime_tasks(WORKING_DIR)
                    rc = 0
                else:
                    return 1
            _emit_json(payload, pretty=args.pretty)
            return rc
        if args.cmd == 'wait-run':
            rc, payload = wait_for_run(WORKING_DIR, args.run_id.strip(), timeout=args.timeout)
            _emit_json(payload, pretty=args.pretty)
            return rc
        if args.cmd == 'archive-pending':
            if not args.confirmed:
                _emit_json({'archived': False, 'error': '归档必须显式传入 --confirmed（请先确认已在游戏内核对到账）'}, pretty=args.pretty)
                return 2
            with contextlib.redirect_stdout(sys.stderr):
                from src.daily_flow.journal import ActionJournal, archive_pending_record, list_pending_records
                cfg_dir = WORKING_DIR / 'configs'
                journal = ActionJournal(cfg_dir / 'daily-pending.json', cfg_dir / 'estate-pending.txt')
                records = list_pending_records(journal)
                target_name = args.file_name.strip()
                matches = [r for r in records if not target_name or r.file_name == target_name]
                if len(matches) != 1:
                    payload = {
                        'archived': False,
                        'error': f'需要唯一匹配的待核验记录（匹配到 {len(matches)} 条）',
                        'available': [r.file_name for r in records],
                    }
                    rc = 2
                else:
                    res = archive_pending_record(matches[0], confirmed=True, journal=journal)
                    payload = {
                        'archived': True,
                        'file_name': res.file_name,
                        'archived_name': res.archived_name,
                        'result_name': res.result_name,
                    }
                    rc = 0
            _emit_json(payload, pretty=args.pretty)
            return rc
    except Exception as exc:
        _emit_json({
            'ok': False,
            'error_type': type(exc).__name__,
            'error': str(exc),
        }, pretty=args.pretty)
        return 1
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
