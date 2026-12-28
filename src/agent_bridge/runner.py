"""CLI & elevated runtime entrypoint for Antigravity <-> ok-sp deep integration."""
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
    apply_task_config,
    blocking_pending_for_tasks,
    get_task_config,
    inspect_pending,
    inspect_status,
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
    """Public atomic metadata patch helper for external callers such as server.py."""
    _update_run_file(Path(run_file), patch)


def _best_effort_prune(run_file: Path) -> None:
    try:
        from src.agent_bridge.config_manager import prune_agent_runs

        prune_agent_runs(run_file.parent, protect=run_file.stem)
    except Exception:
        pass


def _register_agent_plan_title_entry() -> None:
    """Ensure ok-sp's launcher focuses the game and clicks through the title screen for AgentPlanTask."""
    from src import child_session_runtime

    mod = 'src.agent_bridge.plan_task'
    if mod not in child_session_runtime.TITLE_ENTRY_TASKS:
        child_session_runtime.TITLE_ENTRY_TASKS = (*child_session_runtime.TITLE_ENTRY_TASKS, mod)


def _redirect_console_log(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stream = log_path.open('a', encoding='utf-8', buffering=1)
    sys.stdout = stream
    sys.stderr = stream


def _start_cancel_watcher(cancel_file: Path, app_holder: list, stop_flag: threading.Event) -> threading.Thread:
    """Watch for cooperative .cancel sentinel file so oksp_stop works even without MCP."""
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
) -> dict[str, Any]:
    """Validate every step in a plan, compute estimates/warnings, and persist under reports/agent/plans/."""
    if not isinstance(steps, list) or not steps:
        raise ValueError('steps 必须是非空列表')
    validated_steps: list[dict[str, Any]] = []
    warnings: list[str] = []
    daily_auto_training = False
    has_standalone_training = False

    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict) or 'task' not in step:
            raise ValueError(f'第 {idx} 步必须包含 task 字段')
        canonical = resolve_task_name(step['task'])
        overrides = step.get('overrides') or {}
        preview = apply_task_config(root, canonical, overrides, dry_run=True) if overrides else get_task_config(root, canonical)
        est = preview.get('estimate')
        if canonical == 'DailyUnifiedTask' and preview['config'].get('自动历练') is True:
            daily_auto_training = True
        if canonical == 'TrainingTask':
            has_standalone_training = True
        if isinstance(est, dict) and est.get('reason'):
            intentional_daily_off = (
                canonical == 'DailyUnifiedTask'
                and overrides.get('自动历练') is False
                and est['reason'] == '历练未启用'
            )
            if not intentional_daily_off:
                warnings.append(f'第 {idx} 步 ({canonical}) 预检提示：{est["reason"]}')
        validated_steps.append({
            'task': canonical,
            'overrides': overrides,
            'note': str(step.get('note', '')),
            'estimate': est,
        })

    if daily_auto_training and has_standalone_training:
        warnings.append('计划中同时开启了一键日常内的「自动历练」与独立的「TrainingTask」，请确认不会重复刷本或超支精力。')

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


def run_plan_in_process(
    plan_path: Path,
    *,
    gui: bool = False,
    enable_mcp: bool = True,
    mcp_port: int = 8765,
    keep_mcp_alive: bool = False,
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

    # Immediately record live elevated PID and connecting phase so oksp_poll_run tracks liveness accurately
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
            print(f'Agent 计划已结束，按 --keep-mcp-alive 保留原生 MCP Server（端口 {mcp_port}），调用 oksp_stop 可优雅退出。')
            while not app.exit_event.wait(0.5):
                if cancel_file.exists():
                    break
            _update_run_file(run_file, {'mcp_kept_alive': False})
        return 0
    except BaseException as exc:
        tb = traceback.format_exc()
        print(tb)
        rec = json.loads(run_file.read_text(encoding='utf-8')) if run_file.exists() else {'run_id': run_id}
        if rec.get('state') in (None, 'queued', 'launching', 'connecting', 'running'):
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

    if connect:
        from src.windows import game_config
        config = game_config()
    else:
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


def wait_for_run(root: Path, run_id: str = '', *, timeout: float = 600.0) -> tuple[int, dict[str, Any]]:
    """Block efficiently via OS kernel events (process handle + directory change) until run finishes."""
    root = Path(root)
    runs_dir = root / 'reports' / 'agent' / 'runs'
    if run_id:
        run_file: Path | None = runs_dir / f'{run_id}.json'
    else:
        run_file = _latest_run_file_scandir(runs_dir)
    if run_file is None or not run_file.is_file():
        return 1, {'found': False, 'error': f'未找到运行记录：{run_id or "(latest)"}'}

    deadline = time.monotonic() + max(1.0, float(timeout))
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

            remaining_ms = int((deadline - time.monotonic()) * 1000)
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
                        # from a non-elevated waiter, so fall back to directory notifications.
                        if err_code == 87:
                            rec2, last_sig = _read_run_if_changed(run_file, None)
                            if rec2 is not None:
                                rec = rec2
                            if rec.get('state') in TERMINAL_STATES:
                                continue
                            if rec.get('state') in ('running', 'connecting', 'launching'):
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

            rc = win32event.WaitForMultipleObjects(handles, False, min(remaining_ms, 15000))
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
                if rec.get('state') in ('running', 'connecting', 'launching'):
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='oksp-agent-runner')
    parser.add_argument('--pretty', action='store_true', help='Pretty-print JSON output with indent=2')
    sub = parser.add_subparsers(dest='cmd', required=True)

    sub.add_parser('status')

    p_cat = sub.add_parser('catalog')
    p_cat.add_argument('--task', default='', help='Task name or alias for single-task schema')
    p_cat.add_argument('--summary', action='store_true', help='Zero-import overview from static task_registry metadata')
    p_cat.add_argument('--verbose', action='store_true', help='Include field descriptions')

    p_get = sub.add_parser('config-get')
    p_get.add_argument('--task')
    p_get.add_argument('--no-estimate', action='store_true', help='Skip stamina/cost estimation (avoids training_run/cv2 import)')

    p_set = sub.add_parser('config-set')
    p_set.add_argument('--task', required=True)
    p_set_src = p_set.add_mutually_exclusive_group(required=True)
    p_set_src.add_argument('--json', dest='updates_json', help='JSON string or "-" to read UTF-8 JSON from stdin')
    p_set_src.add_argument('--json-file', dest='updates_json_file', help='Path to a UTF-8 JSON file')
    p_set.add_argument('--dry-run', action='store_true')
    p_set.add_argument('--include-config', action='store_true', help='Include full merged config object in output')

    p_run = sub.add_parser('run-plan')
    p_run.add_argument('--plan', required=True)
    p_run.add_argument('--gui', action='store_true')
    p_run.add_argument('--no-mcp', action='store_true')
    p_run.add_argument('--mcp-port', type=int, default=8765)
    p_run.add_argument('--keep-mcp-alive', action='store_true')

    p_mcp = sub.add_parser('serve-mcp')
    p_mcp.add_argument('--headless', action='store_true')
    p_mcp.add_argument('--connect', action='store_true')
    p_mcp.add_argument('--port', type=int, default=8765)

    p_arch = sub.add_parser('archive-pending')
    p_arch.add_argument('--file', default='', dest='file_name')
    p_arch.add_argument('--confirmed', action='store_true')

    p_wait = sub.add_parser('wait-run')
    p_wait.add_argument('--run-id', default='')
    p_wait.add_argument('--timeout', type=float, default=600.0)

    args = parser.parse_args(argv)
    import contextlib

    if args.cmd == 'status':
        with contextlib.redirect_stdout(sys.stderr):
            payload = inspect_status(WORKING_DIR)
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
        updates = json.loads(raw_json)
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
    if args.cmd == 'run-plan':
        return run_plan_in_process(
            Path(args.plan),
            gui=args.gui,
            enable_mcp=not args.no_mcp,
            mcp_port=args.mcp_port,
            keep_mcp_alive=args.keep_mcp_alive,
        )
    if args.cmd == 'serve-mcp':
        return serve_mcp_in_process(
            gui=not args.headless,
            port=args.port,
            connect=args.connect,
        )
    if args.cmd == 'wait-run':
        rc, payload = wait_for_run(WORKING_DIR, args.run_id.strip(), timeout=args.timeout)
        _emit_json(payload, pretty=args.pretty)
        return rc
    if args.cmd == 'archive-pending':
        if not args.confirmed:
            _emit_json({'archived': False, 'error': '归档必须显式传入 --confirmed（请先确认已在游戏内核对到账）'}, pretty=args.pretty)
            return 2
        from src.daily_flow.journal import ActionJournal, archive_pending_record, list_pending_records
        cfg_dir = WORKING_DIR / 'configs'
        journal = ActionJournal(cfg_dir / 'daily-pending.json', cfg_dir / 'estate-pending.txt')
        records = list_pending_records(journal)
        target_name = args.file_name.strip()
        matches = [r for r in records if not target_name or r.file_name == target_name]
        if len(matches) != 1:
            _emit_json({
                'archived': False,
                'error': f'需要唯一匹配的待核验记录（匹配到 {len(matches)} 条）',
                'available': [r.file_name for r in records],
            }, pretty=args.pretty)
            return 2
        res = archive_pending_record(matches[0], confirmed=True, journal=journal)
        _emit_json({
            'archived': True,
            'file_name': res.file_name,
            'archived_name': res.archived_name,
            'result_name': res.result_name,
        }, pretty=args.pretty)
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
