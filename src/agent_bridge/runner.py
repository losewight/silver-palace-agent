"""CLI & elevated runtime entrypoint for Antigravity <-> ok-sp deep integration."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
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
    normalize_updates,
)
PLAN_ENV = 'OK_SP_AGENT_PLAN'
RUN_FILE_ENV = 'OK_SP_AGENT_RUN_FILE'


def _now_tag() -> str:
    return datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + secrets.token_hex(3)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _emit_json(data: Any) -> None:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _update_run_file(run_file: Path, patch: dict[str, Any]) -> None:
    rec = json.loads(run_file.read_text(encoding='utf-8')) if run_file.exists() else {}
    rec.update(patch)
    tmp = run_file.with_suffix(run_file.suffix + '.tmp')
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(run_file)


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
        'pid': None,
        'state': 'queued',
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
        'summary': '已入队，等待提权进程启动并连接游戏',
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
        return 2

    if cancel_file.exists():
        _update_run_file(run_file, {
            'state': 'cancelled',
            'finished_at': _now_iso(),
            'summary': '在连接游戏前收到取消指令，已退出',
        })
        return 0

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


def _tail_clean_lines(path: Path, limit: int = 20) -> list[str]:
    if not path.is_file():
        return []
    raw = path.read_bytes()
    text = raw.decode('utf-16', errors='replace') if raw.startswith((b'\xff\xfe', b'\xfe\xff')) or (b'\x00' in raw[:512]) else raw.decode('utf-8', errors='replace')
    lines = [ln for ln in text.splitlines() if 'FeatureSet:read_from_json ' not in ln]
    return lines[-max(1, min(limit, 200)):]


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
    return {
        'run_id': record.get('run_id', run_file.stem),
        'state': record.get('state'),
        'timed_out': timed_out,
        'pid': record.get('pid'),
        'started_at': record.get('started_at'),
        'finished_at': record.get('finished_at'),
        'summary': record.get('summary'),
        'final_screenshot': record.get('final_screenshot'),
        'error': record.get('error'),
        'steps': steps_out,
        'ok_script_log_tail': _tail_clean_lines(root / 'logs' / 'ok-script.log', limit=20),
    }


def wait_for_run(root: Path, run_id: str = '', *, timeout: float = 600.0) -> tuple[int, dict[str, Any]]:
    """Block efficiently via OS kernel events (process handle + directory change) until run finishes."""
    root = Path(root)
    runs_dir = root / 'reports' / 'agent' / 'runs'
    if run_id:
        run_file = runs_dir / f'{run_id}.json'
    else:
        candidates = sorted(
            (p for p in runs_dir.glob('*.json') if not p.name.endswith('.backup.json')),
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        ) if runs_dir.is_dir() else []
        run_file = candidates[0] if candidates else None
    if run_file is None or not run_file.is_file():
        return 1, {'found': False, 'error': f'未找到运行记录：{run_id or "(latest)"}'}

    deadline = time.monotonic() + max(1.0, float(timeout))
    win_wait = os.name == 'nt'
    while True:
        try:
            rec = json.loads(run_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            rec = {}
        state = rec.get('state')
        pid = rec.get('pid')
        if state in TERMINAL_STATES:
            summary = _compact_run_summary(run_file, root, timed_out=False)
            code = 0 if state in ('succeeded', 'partial') else 2 if state == 'blocked_pending' else 1
            return code, summary

        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            return 3, _compact_run_summary(run_file, root, timed_out=True)

        if win_wait:
            import win32api
            import win32con
            import win32event
            import win32file

            handles = []
            h_proc = None
            h_dir = None
            try:
                if isinstance(pid, int) and pid > 0:
                    try:
                        h_proc = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
                        handles.append(h_proc)
                    except Exception:
                        # Process already exited between reading JSON and opening handle; re-read once
                        try:
                            rec2 = json.loads(run_file.read_text(encoding='utf-8'))
                        except (OSError, ValueError):
                            rec2 = {}
                        if rec2.get('state') in TERMINAL_STATES:
                            continue
                        if state in ('running', 'connecting', 'launching'):
                            return 1, _compact_run_summary(run_file, root, timed_out=False)
                h_dir = win32file.FindFirstChangeNotification(
                    str(run_file.parent),
                    False,
                    win32con.FILE_NOTIFY_CHANGE_LAST_WRITE | win32con.FILE_NOTIFY_CHANGE_FILE_NAME,
                )
                handles.append(h_dir)
                # Cap each kernel wait at 15s so external state transitions are always rechecked promptly
                win32event.WaitForMultipleObjects(handles, False, min(remaining_ms, 15000))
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
        else:
            time.sleep(min(0.25, remaining_ms / 1000.0))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='oksp-agent-runner')
    sub = parser.add_subparsers(dest='cmd', required=True)

    sub.add_parser('status')
    sub.add_parser('catalog')

    p_get = sub.add_parser('config-get')
    p_get.add_argument('--task')

    p_set = sub.add_parser('config-set')
    p_set.add_argument('--task', required=True)
    p_set_src = p_set.add_mutually_exclusive_group(required=True)
    p_set_src.add_argument('--json', dest='updates_json', help='JSON string or "-" to read UTF-8 JSON from stdin')
    p_set_src.add_argument('--json-file', dest='updates_json_file', help='Path to a UTF-8 JSON file')
    p_set.add_argument('--dry-run', action='store_true')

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
        _emit_json(payload)
        return 0
    if args.cmd == 'catalog':
        with contextlib.redirect_stdout(sys.stderr):
            payload = get_catalog()
        _emit_json(payload)
        return 0
    if args.cmd == 'config-get':
        with contextlib.redirect_stdout(sys.stderr):
            payload = get_task_config(WORKING_DIR, args.task)
        _emit_json(payload)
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
            payload = apply_task_config(WORKING_DIR, args.task, updates, dry_run=args.dry_run)
        _emit_json(payload)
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
        _emit_json(payload)
        return rc
    if args.cmd == 'archive-pending':
        if not args.confirmed:
            _emit_json({'archived': False, 'error': '归档必须显式传入 --confirmed（请先确认已在游戏内核对到账）'})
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
            })
            return 2
        res = archive_pending_record(matches[0], confirmed=True, journal=journal)
        _emit_json({
            'archived': True,
            'file_name': res.file_name,
            'archived_name': res.archived_name,
            'result_name': res.result_name,
        })
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
