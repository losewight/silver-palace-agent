"""Safe config management, cost estimation, pending inspection, and runtime status."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from src.agent_bridge.catalog import (
    CANONICAL_TASKS,
    _cached_task_schema,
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
        max_runs = est.max_runs
        max_energy: int | None = est.max_energy
        unbounded_energy = False
        if consumption_plan.new_plan_active(cfg):
            mode = cfg.get(consumption_plan.TRAIN_MODE_KEY)
            plan = consumption_plan.training_plan(cfg)
            if plan.ok:
                if cfg.get(training_run.ALLOW) is not True:
                    reason = f'未授权消耗精力（「{training_run.ALLOW}」未开启）'
                else:
                    reason = None
                    if mode == consumption_plan.MODE_ALL:
                        max_energy = None
                        unbounded_energy = True
                    elif mode == consumption_plan.MODE_COUNT:
                        entries = consumption_plan.training_count_entries_from_config(cfg) or ()
                        max_energy = sum(e for _, e in entries)
                        max_runs = sum(c for _, c in plan.allocations)
        out: dict[str, Any] = {
            'text': est.text(),
            'planned_runs': est.runs,
            'max_runs': max_runs,
            'max_energy': max_energy,
            'cost_per_run': est.cost,
            'budget': est.budget,
            'reserve': est.reserve,
            'reason': reason,
            'target': training_options.selected(cfg, daily=True),
        }
        if unbounded_energy:
            out['unbounded_energy'] = True
        return out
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


def get_task_config(
    root: Path,
    task_name: str | None = None,
    *,
    include_estimate: bool = True,
) -> dict[str, Any]:
    root = Path(root)
    if task_name is not None:
        canonical = resolve_task_name(task_name)
        path = config_path(root, canonical)
        cfg = _read_json(path)
        entry: dict[str, Any] = {
            'task': canonical,
            'path': str(path),
            'exists': path.exists(),
            'config': cfg,
        }
        if include_estimate:
            entry['estimate'] = _estimate_for_task(canonical, cfg)
        return entry
    result: dict[str, Any] = {}
    for canonical in CANONICAL_TASKS:
        path = config_path(root, canonical)
        cfg = _read_json(path)
        item: dict[str, Any] = {
            'path': str(path),
            'exists': path.exists(),
            'config': cfg,
        }
        if include_estimate:
            item['estimate'] = _estimate_for_task(canonical, cfg)
        result[canonical] = item
    return result


DAILY_MODULE_TOGGLES: tuple[str, ...] = (
    '城市地产',
    '地产协助',
    '邮件',
    '声望奖励',
    '成就奖励',
    '城中漫游/足迹',
    '侦探行令',
    '每日送礼',
    '自动历练',
    '自动重案回顾',
    '咖啡工坊',
    '速清空闲行程',
    '红藤秘弈',
    '自动刷狼人',
    '希尔伯特旅馆',
    '自动悬赏',
)

DAILY_MODULE_ALIASES: dict[str, str] = {
    'estate': '城市地产',
    '城市地产': '城市地产',
    '地产': '城市地产',
    'assist': '地产协助',
    'estate_assist': '地产协助',
    '地产协助': '地产协助',
    '协助': '地产协助',
    'mail': '邮件',
    '邮件': '邮件',
    'reputation': '声望奖励',
    '声望': '声望奖励',
    '声望奖励': '声望奖励',
    'achievement': '成就奖励',
    '成就': '成就奖励',
    '成就奖励': '成就奖励',
    'roam': '城中漫游/足迹',
    '漫游': '城中漫游/足迹',
    '足迹': '城中漫游/足迹',
    '城中漫游/足迹': '城中漫游/足迹',
    'detective': '侦探行令',
    '行令': '侦探行令',
    '侦探行令': '侦探行令',
    'gift': '每日送礼',
    '送礼': '每日送礼',
    '每日送礼': '每日送礼',
    'training': '自动历练',
    '历练': '自动历练',
    '自动历练': '自动历练',
    'weekly': '自动重案回顾',
    '重案回顾': '自动重案回顾',
    '自动重案回顾': '自动重案回顾',
    'coffee': '咖啡工坊',
    '咖啡': '咖啡工坊',
    '咖啡工坊': '咖啡工坊',
    'coffee_idle': '速清空闲行程',
    'coffeeidle': '速清空闲行程',
    '速清': '速清空闲行程',
    '速清空闲行程': '速清空闲行程',
    'vine': '红藤秘弈',
    '红藤': '红藤秘弈',
    '红藤秘弈': '红藤秘弈',
    'street': '自动刷狼人',
    'streethunt': '自动刷狼人',
    '狼人': '自动刷狼人',
    '自动刷狼人': '自动刷狼人',
    'hotel': '希尔伯特旅馆',
    '旅馆': '希尔伯特旅馆',
    '希尔伯特旅馆': '希尔伯特旅馆',
    'bounty': '自动悬赏',
    '悬赏': '自动悬赏',
    '自动悬赏': '自动悬赏',
}

_SCALAR_SHORTHAND_MAP: tuple[tuple[str, str], ...] = (
    ('spend_energy', '允许消耗精力领奖'),
    ('use_goal', '按培养目标选副本'),
    ('potions', '体力药上限（每次运行，0不用）'),
    ('reserve', '预留精力（0不预留）'),
    ('budget', '本轮精力预算（0仅单场）'),
    ('timeout', '总超时（秒）'),
)


def resolve_daily_module(name: str) -> str:
    """Resolve an English/Chinese DailyUnifiedTask module alias to its exact config key."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError('日常模块名不能为空')
    raw = name.strip()
    resolved = DAILY_MODULE_ALIASES.get(raw.casefold()) or DAILY_MODULE_ALIASES.get(raw)
    if resolved is None:
        valid = ', '.join(sorted(k for k in DAILY_MODULE_ALIASES if k.isascii()))
        raise ValueError(f'未知日常模块：{name!r}。可选别名：{valid}（或对应中文开关名）')
    return resolved


def _parse_module_list(raw: Any, field_name: str) -> list[str]:
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(',') if part.strip()]
    elif isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        items = [x.strip() for x in raw if x.strip()]
    else:
        raise ValueError(f'{field_name} 必须是字符串列表或逗号分隔字符串')
    return [resolve_daily_module(item) for item in items]


def normalize_updates(canonical: str, current: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """Validate and expand ergonomic shorthands into exact ok-sp config fields."""
    if not isinstance(updates, dict):
        raise ValueError('updates 必须是字典（JSON 对象）')
    from src.daily_flow import consumption_plan
    from src.daily_flow.modules import training_options, training_queue, training_run

    fields = _cached_task_schema(canonical)['fields']
    merged = dict(current)
    # Seed defaults for missing keys so ok-sp estimators have complete dicts
    for k, meta in fields.items():
        if k not in merged and 'default' in meta:
            merged[k] = meta['default']

    expanded = dict(updates)

    # Shorthand: only_modules / skip_modules (DailyUnifiedTask only)
    has_only = 'only_modules' in expanded
    has_skip = 'skip_modules' in expanded
    if has_only and has_skip:
        raise ValueError('only_modules 与 skip_modules 不能同时使用')
    if has_only or has_skip:
        if canonical != 'DailyUnifiedTask':
            bad_key = 'only_modules' if has_only else 'skip_modules'
            raise ValueError(f'{canonical} 不支持 {bad_key} 参数（仅 DailyUnifiedTask 支持）')
        if has_only:
            targets = _parse_module_list(expanded.pop('only_modules'), 'only_modules')
            if not targets:
                raise ValueError('only_modules 不能为空')
            for mod_key in DAILY_MODULE_TOGGLES:
                if mod_key in fields and mod_key not in updates:
                    expanded[mod_key] = False
            for mod_key in targets:
                if mod_key in fields:
                    expanded[mod_key] = True
            # Preserve 自动历练=True when caller also requests all_dungeons or dungeon
            raw_all_peek = updates.get('all_dungeons')
            raw_dun_peek = updates.get('dungeon')
            wants_training = (
                raw_all_peek not in (None, [], False)
                or (
                    raw_dun_peek is not None
                    and str(raw_dun_peek).strip() not in ('', '关闭', '不刷', 'off')
                )
            )
            if wants_training and updates.get(training_options.AUTO) is not False:
                expanded[training_options.AUTO] = True
        else:
            targets = _parse_module_list(expanded.pop('skip_modules'), 'skip_modules')
            for mod_key in targets:
                if mod_key in fields:
                    expanded[mod_key] = False

    # Shorthand: rate -> 领取倍率
    if 'rate' in expanded:
        if canonical not in ('DailyUnifiedTask', 'TrainingTask'):
            raise ValueError(f'{canonical} 不支持 rate 参数')
        expanded[training_run.RATE] = resolve_rate(expanded.pop('rate'))

    # Shorthand: scalar ergonomic keys -> exact Chinese config keys
    for short_key, zh_key in _SCALAR_SHORTHAND_MAP:
        if short_key in expanded:
            if zh_key not in fields:
                raise ValueError(f'{canonical} 不支持 {short_key} 参数')
            short_val = expanded.pop(short_key)
            if zh_key in expanded and expanded[zh_key] != short_val:
                raise ValueError(f'{short_key} 与 {zh_key} 同时传入且取值冲突')
            expanded[zh_key] = short_val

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
            expanded.setdefault(training_options.GOAL, False)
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
            expanded.setdefault(training_options.GOAL, False)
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

    # Shorthand: rounds -> 连续挑战上限（场） (+ auto-budget when budget omitted)
    if 'rounds' in expanded:
        if canonical != 'TrainingTask':
            raise ValueError(f'{canonical} 不支持 rounds 参数（仅 TrainingTask 支持固定场数）')
        rounds_val = expanded.pop('rounds')
        if type(rounds_val) is not int or not 1 <= rounds_val <= 8:
            raise ValueError(f'rounds 必须是 1~8 的整数，收到：{rounds_val!r}')
        rounds_key = '连续挑战上限（场）'
        if rounds_key in expanded and expanded[rounds_key] != rounds_val:
            raise ValueError(f'rounds 与 {rounds_key} 同时传入且取值冲突')
        expanded[rounds_key] = rounds_val
        budget_key = '本轮精力预算（0仅单场）'
        if 'budget' not in updates and budget_key not in updates:
            eff_rate = expanded.get(training_run.RATE, merged.get(training_run.RATE))
            cost = 60 if eff_rate == '双倍（60精力）' else 30
            expanded[budget_key] = min(480, rounds_val * cost)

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
    include_config: bool = True,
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
    result: dict[str, Any] = {
        'task': canonical,
        'path': str(path),
        'dry_run': dry_run,
        'changed_keys': list(diff.keys()),
        'diff': diff,
        'estimate': est,
        'warnings': warnings,
    }
    if include_config:
        result['config'] = after
    return result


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
    from src.daily_flow.journal import _SCOPES, blocks_all_inputs, list_pending_records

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
    'VineTask': ('vine',),
    'HotelTask': ('hotel', 'hotel_perks'),
    'BountyTask': (),
    'StreetHuntTask': ('street',),
    'GatherTask': ('daily',),
    'HerdTask': ('daily',),
    'WorkshopRouteTask': ('daily',),
    'ThoughtExperimentTask': ('thought_exp_reward',),
    'AutoEstateTask': ('estate',),
    'EstateTask': ('estate',),
}


def filter_blocking_pending(
    pending_info: dict[str, Any],
    task_names: list[str] | tuple[str, ...],
) -> dict[str, Any]:
    """Pure filter over an inspect_pending() payload using upstream journal scope rules."""
    if not pending_info.get('has_pending'):
        return pending_info
    from src.daily_flow.journal import affects

    needed_scopes: set[str] = set()
    for t in task_names:
        needed_scopes.update(_TASK_PENDING_SCOPES.get(t, ('daily',)))
    records = pending_info.get('records', ())
    blocking: list[dict[str, Any]] = []
    for rec in records:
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
        'scoped_ignored': len(records) - len(blocking),
    }


def blocking_pending_for_tasks(root: Path, task_names: list[str] | tuple[str, ...]) -> dict[str, Any]:
    """Check whether pending records block the given task(s) using upstream journal scope rules."""
    return filter_blocking_pending(inspect_pending(root), task_names)


def discover_local_mcp_servers(
    project_directories: list[Path | str] | tuple[Path | str, ...] | Path | str | None = None,
    *,
    artifact_directory: str = 'logs/mcp',
) -> list[dict[str, Any]]:
    """Read live ok-script LocalMcpServer records using stdlib + psutil only.

    Avoids importing ok.core.mcp_server (~500-730 ms cold-start tax that pulls in
    ok, cv2, and numpy plus emits startup INFO logging). Mirrors ok-script's
    connection-file validation, PID create_time check, and loopback TCP check.
    """
    if project_directories is None:
        dirs = [Path.cwd()]
    elif isinstance(project_directories, (str, os.PathLike)):
        dirs = [Path(project_directories)]
    else:
        dirs = [Path(p) for p in project_directories]

    candidates: list[tuple[Path, Path, dict[str, Any], int]] = []
    for project in dirs:
        directory = (project / artifact_directory).resolve()
        paths: list[Path] = []
        conns_dir = directory / 'connections'
        try:
            with os.scandir(conns_dir) as entries:
                names = sorted(e.name for e in entries if e.name.endswith('.json') and e.is_file())
            paths.extend(conns_dir / name for name in names)
        except OSError:
            pass
        legacy = directory / 'connection.json'
        if legacy.is_file():
            paths.append(legacy)
        for path in paths:
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
                url = urlsplit(record['url'])
                pid = record['pid']
                token = record['token']
                if (
                    url.scheme != 'http'
                    or url.hostname != '127.0.0.1'
                    or url.path != '/mcp'
                    or not url.port
                    or url.username
                    or url.password
                    or url.query
                    or url.fragment
                    or type(pid) is not int
                    or pid <= 0
                    or not isinstance(token, str)
                    or not token
                ):
                    continue
                candidates.append((project, path, record, int(url.port)))
            except (OSError, ValueError, KeyError, TypeError):
                continue

    if not candidates:
        return []

    import psutil

    servers: dict[tuple[int, str], dict[str, Any]] = {}
    for project, path, record, port in candidates:
        pid = record['pid']
        try:
            process = psutil.Process(pid)
            if 'process_start_time' in record and record['process_start_time'] != process.create_time():
                continue
            if not any(
                conn.status == psutil.CONN_LISTEN
                and conn.laddr.ip == '127.0.0.1'
                and conn.laddr.port == port
                for conn in process.net_connections(kind='tcp')
            ):
                continue
            servers.setdefault(
                (pid, record['url']),
                {
                    **record,
                    'project_directory': record.get('project_directory', str(project.resolve())),
                    'connection_file': str(path),
                },
            )
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            continue
    return list(servers.values())


def _collect_processes(*, include_game: bool = True) -> dict[str, Any]:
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
            if include_game and low == GAME_EXE.casefold():
                game_procs.append({'pid': pid, 'name': name})
            elif include_game and low in ('silverpalacelaunchercn.exe', 'launcher.exe'):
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
                    is_active_runner = (
                        'agent_bridge.runner' in cmd_low
                        or 'agent_bridge\\runner.py' in cmd_low
                        or 'agent_bridge/runner.py' in cmd_low
                    ) and (' run-plan' in cmd_low or ' serve-mcp' in cmd_low)
                    if is_main or is_active_runner:
                        oksp_procs.append({'pid': pid, 'name': name, 'cmdline': cmdline[:220]})
        except (psutil.Error, OSError):
            continue
    return {
        'game_processes': game_procs,
        'launcher_processes': launcher_procs,
        'oksp_processes': oksp_procs,
    }


def list_oksp_processes() -> list[dict[str, Any]]:
    """Lightweight check for running ok-sp / active agent_bridge runner processes (no GUI/pending/log scans)."""
    return _collect_processes(include_game=False)['oksp_processes']


def _latest_dir_entries(
    folder: Path,
    *,
    suffix: str,
    exclude_suffix: str = '',
    limit: int,
) -> list[Path]:
    ranked: list[tuple[float, Path]] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = entry.name
                if not name.endswith(suffix):
                    continue
                if exclude_suffix and name.endswith(exclude_suffix):
                    continue
                try:
                    if not entry.is_file():
                        continue
                    mtime = entry.stat().st_mtime
                except OSError:
                    continue
                ranked.append((mtime, folder / name))
    except OSError:
        return []
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in ranked[:limit]]


def _inspect_windows_and_processes() -> dict[str, Any]:
    procs = _collect_processes(include_game=True)
    game_procs = procs['game_processes']
    launcher_procs = procs['launcher_processes']
    oksp_procs = procs['oksp_processes']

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


def restore_minimized_game_windows(*, wait_seconds: float = 2.0) -> list[dict[str, Any]]:
    """Restore minimized SilverPalace game windows via SW_RESTORE without altering foreground/size guards."""
    if os.name != 'nt':
        return []
    info = _inspect_windows_and_processes()
    targets = [
        w for w in info.get('game_windows', ())
        if isinstance(w, dict) and isinstance(w.get('hwnd'), int) and w.get('minimized')
    ]
    if not targets:
        return []
    import time
    import win32con
    import win32gui

    restored: list[dict[str, Any]] = []
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    for win in targets:
        hwnd = win['hwnd']
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        except Exception as exc:
            restored.append({'hwnd': hwnd, 'pid': win.get('pid'), 'restored': False, 'error': str(exc)})
            continue
        w = h = 0
        while True:
            try:
                _, _, w, h = win32gui.GetClientRect(hwnd)
            except Exception:
                break
            if w > 0 and h > 0 or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        restored.append({
            'hwnd': hwnd,
            'pid': win.get('pid'),
            'restored': True,
            'client_width': w,
            'client_height': h,
        })
    return restored


def inspect_status(root: Path, *, brief: bool = False) -> dict[str, Any]:
    """Comprehensive read-only snapshot of game, ok-sp runtime, pending locks, reports, and screenshots.

    When brief=True, omits historical daily reports and error screenshot lists and returns only the
    single most recent agent run to keep CLI/LLM payloads compact (< 800 bytes typically).
    """
    root = Path(root)
    proc_info = _inspect_windows_and_processes()
    pending = inspect_pending(root)

    # Discover live ok-script native LocalMcpServer instances without importing ok/cv2/numpy
    live_mcp: list[dict[str, Any]] = []
    try:
        for srv in discover_local_mcp_servers([root]):
            live_mcp.append({
                'url': srv['url'],
                'pid': srv['pid'],
                'project_directory': srv.get('project_directory'),
                'connection_file': srv.get('connection_file'),
            })
    except Exception:
        pass

    # Latest agent runs (exclude *.backup.json snapshots)
    runs_dir = root / 'reports' / 'agent' / 'runs'
    run_limit = 1 if brief else 5
    latest_agent_runs: list[dict[str, Any]] = []
    for p in _latest_dir_entries(runs_dir, suffix='.json', exclude_suffix='.backup.json', limit=run_limit):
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

    if brief:
        return {
            'ok_sp_version': VERSION,
            'working_dir': str(root),
            'brief': True,
            **proc_info,
            'native_mcp_servers': live_mcp,
            'pending': pending,
            'latest_agent_runs': latest_agent_runs,
        }

    # Latest daily reports (os.scandir reuses cached mtime on Windows)
    daily_dir = root / 'reports' / 'daily'
    latest_daily: list[dict[str, Any]] = []
    for p in _latest_dir_entries(daily_dir, suffix='.json', limit=3):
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

    # Latest error screenshots
    err_dir = root / 'screenshots' / 'error'
    latest_errors = [
        str(p) for p in _latest_dir_entries(err_dir, suffix='.png', limit=8)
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


_ACTIVE_RUN_STATES = frozenset({'running', 'queued', 'connecting', 'launching', 'launching_game'})
_DIAGNOSTIC_RUN_STATES = frozenset({'failed', 'blocked_pending', 'partial'})
_FINAL_SHOT_SUFFIXES = ('.final.webp', '.final.png')
_RUN_SUFFIXES = ('.events.jsonl', '.console.log', '.backup.json', *_FINAL_SHOT_SUFFIXES, '.cancel', '.json')


def _run_stem(name: str) -> str | None:
    for suffix in _RUN_SUFFIXES:
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return None


def _is_pid_alive(pid: int) -> bool:
    """Return True if pid exists (conservative True on probe error so live runs are never pruned)."""
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except Exception:
        return True


def prune_agent_runs(
    runs_dir: Path,
    *,
    keep_runs: int = 30,
    keep_final_pngs: int = 10,
    keep_diagnostic: int = 20,
    protect: str | None = None,
) -> list[Path]:
    """Bounded retention for agent run artifacts inside runs_dir (never touches configs/)."""
    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return []
    groups: dict[str, list[Path]] = {}
    pngs: list[tuple[float, str, Path]] = []
    for entry in runs_dir.iterdir():
        if not entry.is_file() or entry.name.endswith('.tmp'):
            continue
        stem = _run_stem(entry.name)
        if not stem:
            continue
        groups.setdefault(stem, []).append(entry)
        if entry.name.endswith(_FINAL_SHOT_SUFFIXES):
            try:
                pngs.append((entry.stat().st_mtime, stem, entry))
            except OSError:
                continue

    removed: list[Path] = []
    # 1. Cap .final.png files first (they dominate disk usage at ~3 MB each)
    pngs.sort(key=lambda item: (item[0], item[1]), reverse=True)
    kept_pngs = 0
    for _mtime, stem, path in pngs:
        if stem == protect or kept_pngs < max(0, keep_final_pngs):
            kept_pngs += 1
            continue
        try:
            path.unlink(missing_ok=True)
            removed.append(path)
        except OSError:
            pass

    # 2. Cap run records while preserving active runs and recent diagnostic runs
    ranked: list[tuple[float, str, list[Path]]] = []
    for stem, files in groups.items():
        mtimes = []
        for fp in files:
            try:
                mtimes.append(fp.stat().st_mtime)
            except OSError:
                continue
        ranked.append((max(mtimes, default=0.0), stem, files))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)

    kept_normal = 0
    kept_diag = 0
    for _mtime, stem, files in ranked:
        if stem == protect:
            kept_normal += 1
            continue
        if kept_normal < max(0, keep_runs):
            kept_normal += 1
            continue
        state = ''
        meta_pid: Any = None
        meta_path = runs_dir / f'{stem}.json'
        if meta_path.is_file():
            try:
                meta_data = json.loads(meta_path.read_text(encoding='utf-8'))
                state = str(meta_data.get('state') or '')
                meta_pid = meta_data.get('pid')
            except (OSError, ValueError):
                state = 'failed'  # keep unreadable metadata conservatively
        if state in _ACTIVE_RUN_STATES:
            # Recycle strictly inside runs_dir ONLY when a recorded positive PID is confirmed dead.
            # Records without a PID stay preserved conservatively.
            if not (type(meta_pid) is int and meta_pid > 0 and not _is_pid_alive(meta_pid)):
                continue
        if state in _DIAGNOSTIC_RUN_STATES and kept_diag < max(0, keep_diagnostic):
            kept_diag += 1
            continue
        for fp in files:
            try:
                fp.unlink(missing_ok=True)
                removed.append(fp)
            except OSError:
                pass
    return removed
