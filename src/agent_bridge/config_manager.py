"""Safe config management, cost estimation, pending inspection, and runtime status."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.agent_bridge.catalog import (
    CANONICAL_TASKS,
    get_catalog,
    resolve_dungeon,
    resolve_rate,
    resolve_task_name,
)
from src.config import GAME_CLASS, GAME_EXE, VERSION
from src.daily_flow.journal import ActionJournal


def read_disk_version(root: Path) -> str | None:
    """Read VERSION from src/config.py on disk without importing (detects stale MCP processes)."""
    import re

    cfg_py = Path(root) / 'src' / 'config.py'
    if not cfg_py.is_file():
        return None
    try:
        text = cfg_py.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    match = re.search(r"^VERSION\s*=\s*['\"]([^'\"]+)['\"]", text, re.MULTILINE)
    return match.group(1) if match else None


def read_git_head(root: Path) -> str | None:
    """Read current Git HEAD short hash directly from .git (zero subprocess overhead)."""
    git_dir = Path(root) / '.git'
    head_file = git_dir / 'HEAD'
    if not head_file.is_file():
        return None
    try:
        content = head_file.read_text(encoding='utf-8', errors='replace').strip()
        if content.startswith('ref: '):
            ref = content[5:].strip()
            ref_file = git_dir / ref
            if ref_file.is_file():
                return ref_file.read_text(encoding='utf-8', errors='replace').strip()[:12]
            packed = git_dir / 'packed-refs'
            if packed.is_file():
                for line in packed.read_text(encoding='utf-8', errors='replace').splitlines():
                    if line.endswith(' ' + ref) and not line.startswith('#'):
                        return line.split(' ', 1)[0][:12]
            return None
        return content[:12] if content else None
    except OSError:
        return None


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'配置文件格式异常（非 JSON 对象）：{path}')
    return data


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.agent.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding='utf-8')
    tmp.replace(path)


def config_path(root: Path, task_name: str) -> Path:
    canonical = resolve_task_name(task_name)
    return Path(root) / 'configs' / f'{canonical}.json'


def _estimate_for_task(canonical: str, cfg: dict[str, Any]) -> dict[str, Any] | None:
    if canonical == 'DailyUnifiedTask':
        from src.daily_flow import consumption_plan
        from src.daily_flow.modules import training_options, training_run

        est = training_run.estimate(cfg, daily=True)
        reason = est.reason
        if consumption_plan.new_plan_active(cfg):
            plan = consumption_plan.training_plan(cfg)
            if plan.ok:
                reason = None
        return {
            'text': est.text(),
            'planned_runs': est.runs,
            'max_runs': est.max_runs,
            'max_energy': est.max_energy,
            'cost_per_run': est.cost,
            'budget': est.budget,
            'reserve': est.reserve,
            'reason': reason,
            'target': training_options.selected(cfg, daily=True),
        }
    if canonical == 'TrainingTask':
        from src.daily_flow.modules import training_options, training_queue, training_run

        q_est = training_queue.estimate(cfg)
        if q_est is not None:
            return {
                'mode': 'queue',
                'text': q_est.text(),
                'plan_text': q_est.plan_text() if q_est.items and not q_est.reason else None,
                'reason': q_est.reason,
                'items': [
                    {'group': item.group, 'target': item.target, 'rounds': item.rounds, 'estimated_runs': count}
                    for item, count in zip(q_est.items, q_est.counts)
                ] if q_est.counts else [
                    {'group': item.group, 'target': item.target, 'rounds': item.rounds}
                    for item in q_est.items
                ],
                'max_runs': q_est.base.max_runs if q_est.base else 0,
                'max_energy': q_est.base.max_energy if q_est.base else 0,
            }
        est = training_run.estimate(cfg, daily=False)
        return {
            'mode': 'single',
            'text': est.text(),
            'planned_runs': est.runs,
            'max_runs': est.max_runs,
            'max_energy': est.max_energy,
            'cost_per_run': est.cost,
            'budget': est.budget,
            'reserve': est.reserve,
            'reason': est.reason,
            'target': training_options.selected(cfg, daily=False),
        }
    if canonical == 'CoffeeTask':
        claims = int(cfg.get('领取次数', 0) or 0)
        return {'claims': claims, 'max_stamina_cost': claims * 20, 'unit_cost': 20}
    if canonical == 'VineTask':
        claims = int(cfg.get('领取次数', 0) or 0)
        return {'claims': claims, 'max_stamina_cost': claims * 5, 'unit_cost': 5}
    return None


def get_task_config(root: Path, task_name: str | None = None) -> dict[str, Any]:
    root = Path(root)
    if task_name is not None:
        canonical = resolve_task_name(task_name)
        path = config_path(root, canonical)
        cfg = _read_json(path)
        return {
            'task': canonical,
            'path': str(path),
            'exists': path.exists(),
            'config': cfg,
            'estimate': _estimate_for_task(canonical, cfg),
        }
    result: dict[str, Any] = {}
    for canonical in CANONICAL_TASKS:
        path = config_path(root, canonical)
        cfg = _read_json(path)
        result[canonical] = {
            'path': str(path),
            'exists': path.exists(),
            'config': cfg,
            'estimate': _estimate_for_task(canonical, cfg),
        }
    return result


def normalize_updates(canonical: str, current: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """Validate and expand ergonomic shorthands into exact ok-sp config fields."""
    if not isinstance(updates, dict):
        raise ValueError('updates 必须是字典（JSON 对象）')
    from src.daily_flow import consumption_plan
    from src.daily_flow.modules import training_options, training_queue, training_run

    fields = get_catalog(task=canonical)['schema']['fields']
    merged = dict(current)
    # Seed defaults for missing keys so ok-sp estimators have complete dicts
    for k, meta in fields.items():
        if k not in merged and 'default' in meta:
            merged[k] = meta['default']

    expanded = dict(updates)

    # Shorthand: rate -> 领取倍率
    if 'rate' in expanded:
        if canonical not in ('DailyUnifiedTask', 'TrainingTask'):
            raise ValueError(f'{canonical} 不支持 rate 参数')
        expanded[training_run.RATE] = resolve_rate(expanded.pop('rate'))

    # Shorthand: all_dungeons -> DailyUnifiedTask 全部消耗清单（自动 60 优先、尾数 30）
    if 'all_dungeons' in expanded:
        if canonical != 'DailyUnifiedTask':
            raise ValueError(f'{canonical} 不支持 all_dungeons 参数（仅 DailyUnifiedTask 支持全部消耗模式）')
        raw_all = expanded.pop('all_dungeons')
        if raw_all in (None, [], False):
            merged[consumption_plan.TRAIN_ALL_PLAN_KEY] = '[]'
            expanded.setdefault(training_options.AUTO, False)
        else:
            if not isinstance(raw_all, list) or any(not isinstance(x, str) for x in raw_all):
                raise ValueError('all_dungeons 必须是副本名字符串列表')
            resolved_names = [resolve_dungeon(x)[1] for x in raw_all]
            err = consumption_plan.validate_training_all_targets(resolved_names)
            if err:
                raise ValueError(err)
            merged[consumption_plan.TRAIN_ALL_PLAN_KEY] = consumption_plan.training_all_to_config(resolved_names)
            expanded.setdefault(consumption_plan.TRAIN_MODE_KEY, consumption_plan.MODE_ALL)
            expanded.setdefault(training_options.AUTO, True)
            if expanded.get(consumption_plan.TRAIN_MODE_KEY) == consumption_plan.MODE_ALL:
                expanded.setdefault(training_run.RATE, consumption_plan.RATE_AUTO)

    # Shorthand: dungeon -> 历练目标 + <group>
    if 'dungeon' in expanded:
        if canonical not in ('DailyUnifiedTask', 'TrainingTask'):
            raise ValueError(f'{canonical} 不支持 dungeon 参数')
        dungeon_val = expanded.pop('dungeon')
        if dungeon_val is None or str(dungeon_val).strip() in ('', '关闭', '不刷', 'off'):
            if canonical == 'DailyUnifiedTask':
                expanded[training_options.AUTO] = False
        else:
            group, name = resolve_dungeon(str(dungeon_val))
            expanded[training_options.TARGET] = group
            expanded[group] = name
            if canonical == 'DailyUnifiedTask':
                expanded.setdefault(training_options.AUTO, True)
                mode_hint = expanded.get(consumption_plan.TRAIN_MODE_KEY, merged.get(consumption_plan.TRAIN_MODE_KEY))
                rate_hint = expanded.get(training_run.RATE)
                if (
                    consumption_plan.TRAIN_ALL_PLAN_KEY not in updates
                    and (
                        expanded.get(consumption_plan.TRAIN_MODE_KEY) == consumption_plan.MODE_ALL
                        or (rate_hint == consumption_plan.RATE_AUTO and mode_hint != consumption_plan.MODE_COUNT)
                    )
                ):
                    merged[consumption_plan.TRAIN_ALL_PLAN_KEY] = consumption_plan.training_all_to_config([name])
                    expanded.setdefault(consumption_plan.TRAIN_MODE_KEY, consumption_plan.MODE_ALL)
            elif canonical == 'TrainingTask' and 'queue' not in expanded and training_queue.ENABLE not in expanded:
                expanded[training_queue.ENABLE] = False

    # Shorthand: queue -> 启用历练队列 + 历练队列
    if 'queue' in expanded:
        if canonical != 'TrainingTask':
            raise ValueError(f'{canonical} 不支持 queue 参数（仅 TrainingTask 支持多副本队列）')
        raw_queue = expanded.pop('queue')
        if raw_queue in (None, [], False):
            expanded[training_queue.ENABLE] = False
            expanded[training_queue.QUEUE] = []
        else:
            if not isinstance(raw_queue, list):
                raise ValueError('queue 必须是列表')
            formatted: list[str] = []
            for idx, entry in enumerate(raw_queue, 1):
                if isinstance(entry, str):
                    if entry not in training_queue.OPTIONS:
                        raise ValueError(f'队列第 {idx} 项格式无效：{entry!r}（应为 "分类 · 副本 · N 场"）')
                    formatted.append(entry)
                elif isinstance(entry, dict):
                    d_name = entry.get('dungeon') or entry.get('target')
                    rounds = entry.get('rounds', 1)
                    if type(rounds) is not int or not 1 <= rounds <= training_queue.MAX_ROUNDS:
                        raise ValueError(f'队列第 {idx} 项 rounds 必须是 1~{training_queue.MAX_ROUNDS} 的整数')
                    group, name = resolve_dungeon(str(d_name))
                    formatted.append(training_queue.label(group, name, rounds))
                else:
                    raise ValueError(f'队列第 {idx} 项必须是字符串或对象')
            expanded[training_queue.ENABLE] = True
            expanded[training_queue.QUEUE] = formatted

    # Normalize 领取倍率 if passed directly with alias
    if training_run.RATE in expanded:
        expanded[training_run.RATE] = resolve_rate(expanded[training_run.RATE])
        if canonical == 'TrainingTask' and expanded[training_run.RATE] == consumption_plan.RATE_AUTO:
            raise ValueError(
                'TrainingTask 仅支持固定倍率「单倍（30精力）」或「双倍（60精力）」，不支持「自动选择」。'
                '如需按剩余精力自动先双倍(60)后单倍(30)清完体力，请使用 DailyUnifiedTask 并传 '
                'all_dungeons=["副本名"]、历练精力消耗="全部消耗"、rate="自动选择"、允许消耗精力领奖=true。'
            )

    # Validate each field against schema
    for key, value in expanded.items():
        if key not in fields:
            raise ValueError(f'{canonical} 不存在配置项：{key!r}。合法字段：{", ".join(fields)}')
        meta = fields[key]
        ftype = meta['type']
        if ftype == 'bool':
            if type(value) is not bool:
                raise ValueError(f'{canonical}.{key} 必须是布尔值 (true/false)，收到：{value!r}')
        elif ftype == 'int':
            if type(value) is not int:
                raise ValueError(f'{canonical}.{key} 必须是整数，收到：{value!r}')
            if 'min' in meta and value < meta['min']:
                raise ValueError(f'{canonical}.{key} 最小值为 {meta["min"]}，收到：{value}')
            if 'max' in meta and value > meta['max']:
                raise ValueError(f'{canonical}.{key} 最大值为 {meta["max"]}，收到：{value}')
        elif ftype == 'str':
            if not isinstance(value, str):
                raise ValueError(f'{canonical}.{key} 必须是字符串，收到：{value!r}')
        elif ftype == 'enum':
            if value not in meta['options']:
                raise ValueError(f'{canonical}.{key} 必须是 {meta["options"]} 之一，收到：{value!r}')
        elif ftype == 'float':
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f'{canonical}.{key} 必须是数字，收到：{value!r}')
            if 'min' in meta and value < meta['min']:
                raise ValueError(f'{canonical}.{key} 最小值为 {meta["min"]}，收到：{value}')
            if 'max' in meta and value > meta['max']:
                raise ValueError(f'{canonical}.{key} 最大值为 {meta["max"]}，收到：{value}')
        elif ftype == 'list[str]':
            if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
                raise ValueError(f'{canonical}.{key} 必须是字符串列表')
            opts = meta.get('options_available')
            if isinstance(opts, list) and opts:
                invalid = [x for x in value if x not in opts]
                if invalid:
                    raise ValueError(f'{canonical}.{key} 含无效选项：{invalid}。可选：{", ".join(opts)}')
        merged[key] = value

    # Cross-field validation using ok-sp's native validators
    if canonical == 'TrainingTask' and merged.get(training_queue.ENABLE):
        training_queue.read(merged)  # raises QueueError on invalid queue / scrolled-dungeon rule

    return merged


def apply_task_config(
    root: Path,
    task_name: str,
    updates: dict[str, Any],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    root = Path(root)
    canonical = resolve_task_name(task_name)
    path = config_path(root, canonical)
    before = _read_json(path)
    after = normalize_updates(canonical, before, updates)
    diff = {
        k: {'before': before.get(k), 'after': after.get(k)}
        for k in after
        if before.get(k) != after.get(k)
    }
    if not dry_run:
        _write_json_atomic(path, after)
    est = _estimate_for_task(canonical, after)
    warnings: list[str] = []
    if isinstance(est, dict) and est.get('reason'):
        warnings.append(str(est['reason']))
    return {
        'task': canonical,
        'path': str(path),
        'dry_run': dry_run,
        'changed_keys': list(diff.keys()),
        'diff': diff,
        'config': after,
        'estimate': est,
        'warnings': warnings,
    }


def snapshot_configs(root: Path, task_names: list[str] | tuple[str, ...]) -> dict[str, str | None]:
    root = Path(root)
    snap: dict[str, str | None] = {}
    for name in task_names:
        canonical = resolve_task_name(name)
        path = config_path(root, canonical)
        snap[canonical] = path.read_text(encoding='utf-8') if path.exists() else None
    return snap


def restore_configs(root: Path, snapshot: dict[str, str | None]) -> list[str]:
    root = Path(root)
    restored: list[str] = []
    for canonical, content in snapshot.items():
        path = config_path(root, canonical)
        if content is None:
            path.unlink(missing_ok=True)
        else:
            tmp = path.with_suffix(path.suffix + '.restore.tmp')
            tmp.write_text(content, encoding='utf-8')
            tmp.replace(path)
        restored.append(canonical)
    return restored


def inspect_pending(root: Path) -> dict[str, Any]:
    """Read-only inspection of all ok-sp pending / blocker records (never mutates)."""
    from src.daily_flow.journal import _SCOPES, affects, blocks_all_inputs, list_pending_records

    root = Path(root)
    cfg_dir = root / 'configs'
    journal = ActionJournal(
        path=cfg_dir / 'daily-pending.json',
        legacy_path=cfg_dir / 'estate-pending.txt',
    )
    items: list[dict[str, Any]] = []
    seen: set[Path] = set()
    scopes = [('daily', journal)] + [
        (kind, journal.for_module(kind)) for kind in _SCOPES
    ]
    blockers = journal.blocker_paths()
    candidates: list[tuple[str, Path]] = []
    for scope, j in scopes:
        candidates.append((scope, j.path))
        candidates.append((scope, j.legacy_path))
    for bp in blockers:
        candidates.append(('blocker', bp))
    for scope, p in candidates:
        if p in seen or not p.exists():
            continue
        seen.add(p)
        raw = ''
        parsed: Any = None
        try:
            raw = p.read_text(encoding='utf-8', errors='replace')
            if p.suffix.lower() == '.json':
                parsed = json.loads(raw)
        except Exception:
            pass
        items.append({
            'scope': scope,
            'file': p.name,
            'path': str(p),
            'parsed': parsed,
            'preview': raw[:500] if parsed is None else None,
        })
    # Attach upstream scope metadata without mutating files (skip extra scan when clean)
    if items:
        try:
            listed = {r.file_name: r for r in list_pending_records(journal)}
            for item in items:
                rec = listed.get(item['file'])
                if rec is not None:
                    item['kind'] = rec.kind
                    item['blocks_all_inputs'] = blocks_all_inputs(rec)
                    item['archivable'] = bool(getattr(rec, 'archivable', True))
                else:
                    item['blocks_all_inputs'] = True
        except Exception:
            for item in items:
                item.setdefault('blocks_all_inputs', True)
    _ = affects  # referenced by blocking_pending_for_tasks
    return {
        'has_pending': bool(items),
        'count': len(items),
        'records': items,
    }


# achievement/reputation 等独立分项锁 intentionally 不列入 DailyUnifiedTask 的硬拦截作用域：
# DailyUnifiedTask 内部会单独跳过被锁分项并继续执行其余日常模块，避免单笔分项锁阻塞整轮日常。
_TASK_PENDING_SCOPES: dict[str, tuple[str, ...]] = {
    'DailyUnifiedTask': ('daily', 'estate', 'estate_assist', 'mail', 'signin', 'roam', 'detective', 'gift', 'training'),
    'WeeklyReviewTask': ('weekly_review',),
    'TrainingTask': ('training',),
    'CombatTask': (),
    'CoffeeTask': ('coffee',),
    'CoffeeIdleTask': ('coffee',),
    'VineTask': ('vine', 'vine_shop'),
    'HotelTask': ('hotel', 'hotel_perks'),
    'BountyTask': (),
    'StreetHuntTask': ('street',),
    'AutoEstateTask': ('estate',),
    'EstateTask': ('estate',),
}


def blocking_pending_for_tasks(root: Path, task_names: list[str] | tuple[str, ...]) -> dict[str, Any]:
    """Check whether pending records block the given task(s) using upstream journal scope rules."""
    from src.daily_flow.journal import affects, blocks_all_inputs

    info = inspect_pending(root)
    if not info['has_pending']:
        return info
    needed_scopes: set[str] = set()
    for t in task_names:
        needed_scopes.update(_TASK_PENDING_SCOPES.get(t, ('daily',)))
    blocking: list[dict[str, Any]] = []
    for rec in info['records']:
        if rec.get('blocks_all_inputs', True):
            blocking.append(rec)
            continue
        kind = rec.get('kind')
        if not kind or any(affects(kind, sc) for sc in needed_scopes):
            blocking.append(rec)
    return {
        'has_pending': bool(blocking),
        'count': len(blocking),
        'records': blocking,
        'scoped_ignored': len(info['records']) - len(blocking),
    }


def _inspect_windows_and_processes() -> dict[str, Any]:
    import os
    import psutil

    self_pid = os.getpid()
    game_procs: list[dict[str, Any]] = []
    launcher_procs: list[dict[str, Any]] = []
    oksp_procs: list[dict[str, Any]] = []
    for proc in psutil.process_iter(['pid', 'name']):
        try:
            pid = proc.info['pid']
            if pid == self_pid:
                continue
            name = proc.info['name'] or ''
            low = name.casefold()
            if low == GAME_EXE.casefold():
                game_procs.append({'pid': pid, 'name': name})
            elif low in ('silverpalacelaunchercn.exe', 'launcher.exe'):
                launcher_procs.append({'pid': pid, 'name': name})
            elif low in ('ok-sp.exe', 'pyappify-launcher.exe'):
                try:
                    cmdline = ' '.join(proc.cmdline() or [])
                except (psutil.Error, OSError):
                    cmdline = ''
                oksp_procs.append({'pid': pid, 'name': name, 'cmdline': cmdline[:220]})
            elif low in ('python.exe', 'pythonw.exe'):
                cmdline = ' '.join(proc.cmdline() or [])
                cmd_low = cmdline.casefold()
                if 'ok-sp-agent' not in cmd_low:
                    is_main = 'ok-sp' in cmd_low and ('main.py' in cmd_low or ' -m ok ' in cmd_low)
                    is_active_runner = 'agent_bridge.runner' in cmd_low and (
                        ' run-plan' in cmd_low or ' serve-mcp' in cmd_low
                    )
                    if is_main or is_active_runner:
                        oksp_procs.append({'pid': pid, 'name': name, 'cmdline': cmdline[:220]})
        except (psutil.Error, OSError):
            continue

    game_windows: list[dict[str, Any]] = []
    try:
        import win32gui
        import win32process

        fg_hwnd = win32gui.GetForegroundWindow()

        def _enum_cb(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return
            try:
                cls = win32gui.GetClassName(hwnd)
                title = win32gui.GetWindowText(hwnd)
                if cls == GAME_CLASS and title.strip() == 'SilverPalace':
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    _, _, w, h = win32gui.GetClientRect(hwnd)
                    game_windows.append({
                        'hwnd': hwnd,
                        'pid': pid,
                        'title': title,
                        'client_width': w,
                        'client_height': h,
                        'minimized': bool(win32gui.IsIconic(hwnd)),
                        'foreground': hwnd == fg_hwnd,
                    })
            except Exception:
                pass

        win32gui.EnumWindows(_enum_cb, None)
    except Exception as exc:
        game_windows.append({'error': str(exc)})

    return {
        'game_running': bool(game_procs),
        'game_processes': game_procs,
        'game_windows': game_windows,
        'launcher_running': bool(launcher_procs),
        'launcher_processes': launcher_procs,
        'oksp_processes': oksp_procs,
    }


def inspect_status(root: Path) -> dict[str, Any]:
    """Comprehensive read-only snapshot of game, ok-sp runtime, pending locks, reports, and screenshots."""
    root = Path(root)
    proc_info = _inspect_windows_and_processes()
    pending = inspect_pending(root)

    # Discover live ok-script native LocalMcpServer instances
    live_mcp: list[dict[str, Any]] = []
    try:
        from ok.core.mcp_server import discover_mcp_servers

        for srv in discover_mcp_servers([root]):
            live_mcp.append({
                'url': srv['url'],
                'pid': srv['pid'],
                'project_directory': srv.get('project_directory'),
                'connection_file': srv.get('connection_file'),
            })
    except Exception:
        pass

    # Latest daily reports
    daily_dir = root / 'reports' / 'daily'
    latest_daily: list[dict[str, Any]] = []
    if daily_dir.is_dir():
        for p in sorted(daily_dir.glob('*.json'), key=lambda x: x.stat().st_mtime, reverse=True)[:3]:
            try:
                data = json.loads(p.read_text(encoding='utf-8'))
                latest_daily.append({
                    'file': str(p),
                    'run_id': data.get('run_id'),
                    'started_at': data.get('started_at'),
                    'finished_at': data.get('finished_at'),
                    'overall_status': data.get('overall_status'),
                    'pending': data.get('pending'),
                    'action_count': data.get('action_count'),
                    'verified_count': data.get('verified_count'),
                })
            except Exception:
                latest_daily.append({'file': str(p)})

    # Latest agent runs (exclude *.backup.json snapshots)
    runs_dir = root / 'reports' / 'agent' / 'runs'
    latest_agent_runs: list[dict[str, Any]] = []
    if runs_dir.is_dir():
        run_files = [p for p in runs_dir.glob('*.json') if not p.name.endswith('.backup.json')]
        for p in sorted(run_files, key=lambda x: x.stat().st_mtime, reverse=True)[:5]:
            try:
                data = json.loads(p.read_text(encoding='utf-8'))
                latest_agent_runs.append({
                    'run_id': data.get('run_id'),
                    'state': data.get('state'),
                    'started_at': data.get('started_at'),
                    'finished_at': data.get('finished_at'),
                    'current_step': data.get('current_step'),
                    'total_steps': len(data.get('steps', [])),
                    'summary': data.get('summary'),
                    'file': str(p),
                })
            except Exception:
                latest_agent_runs.append({'file': str(p)})

    # Latest error screenshots
    err_dir = root / 'screenshots' / 'error'
    latest_errors: list[str] = []
    if err_dir.is_dir():
        latest_errors = [
            str(p)
            for p in sorted(err_dir.glob('*.png'), key=lambda x: x.stat().st_mtime, reverse=True)[:8]
        ]

    return {
        'ok_sp_version': VERSION,
        'working_dir': str(root),
        **proc_info,
        'native_mcp_servers': live_mcp,
        'pending': pending,
        'latest_daily_reports': latest_daily,
        'latest_agent_runs': latest_agent_runs,
        'latest_error_screenshots': latest_errors,
    }
