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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='oksp-agent-runner')
    sub = parser.add_subparsers(dest='cmd', required=True)

    sub.add_parser('status')
    sub.add_parser('catalog')

    p_get = sub.add_parser('config-get')
    p_get.add_argument('--task')

    p_set = sub.add_parser('config-set')
    p_set.add_argument('--task', required=True)
    p_set.add_argument('--json', required=True, dest='updates_json')
    p_set.add_argument('--dry-run', action='store_true')

    p_run = sub.add_parser('run-plan')
    p_run.add_argument('--plan', required=True)
    p_run.add_argument('--gui', action='store_true')
    p_run.add_argument('--no-mcp', action='store_true')
    p_run.add_argument('--mcp-port', type=int, default=8765)

    p_mcp = sub.add_parser('serve-mcp')
    p_mcp.add_argument('--headless', action='store_true')
    p_mcp.add_argument('--connect', action='store_true')
    p_mcp.add_argument('--port', type=int, default=8765)

    p_arch = sub.add_parser('archive-pending')
    p_arch.add_argument('--file', default='', dest='file_name')
    p_arch.add_argument('--confirmed', action='store_true')

    args = parser.parse_args(argv)
    if args.cmd == 'status':
        _emit_json(inspect_status(WORKING_DIR))
        return 0
    if args.cmd == 'catalog':
        _emit_json(get_catalog())
        return 0
    if args.cmd == 'config-get':
        _emit_json(get_task_config(WORKING_DIR, args.task))
        return 0
    if args.cmd == 'config-set':
        updates = json.loads(args.updates_json)
        _emit_json(apply_task_config(WORKING_DIR, args.task, updates, dry_run=args.dry_run))
        return 0
    if args.cmd == 'run-plan':
        return run_plan_in_process(
            Path(args.plan),
            gui=args.gui,
            enable_mcp=not args.no_mcp,
            mcp_port=args.mcp_port,
        )
    if args.cmd == 'serve-mcp':
        return serve_mcp_in_process(
            gui=not args.headless,
            port=args.port,
            connect=args.connect,
        )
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
