"""Authoritative dynamic catalog of ok-sp tasks, dungeons, and validated option schemas.

All per-task fields, types, bounds, options, and defaults are introspected live from
each registered MANUAL_TASKS class so upstream merges never cause schema drift.
"""
from __future__ import annotations

import contextlib
from copy import deepcopy
import logging
import threading
from typing import Any

from src.config import GAME_CLASS, GAME_EXE, MANUAL_TASKS, VERSION

_SINGLE_RATE = '单倍（30精力）'
_DOUBLE_RATE = '双倍（60精力）'
_AUTO_RATE = '自动选择'
_QUEUE_KEY = '历练队列'
_QUEUE_MAX_ITEMS = 8
_SCHEMA_CACHE_LOCK = threading.Lock()
_SCHEMA_CACHE: dict[tuple[str, str, bool], dict[str, Any]] = {}

TASK_ALIASES: dict[str, str] = {
    'daily': 'DailyUnifiedTask',
    'dailyunifiedtask': 'DailyUnifiedTask',
    '一键日常': 'DailyUnifiedTask',
    '日常': 'DailyUnifiedTask',
    '1': 'DailyUnifiedTask',
    'combat': 'CombatTask',
    'combattask': 'CombatTask',
    '自动战斗': 'CombatTask',
    '战斗': 'CombatTask',
    '6': 'CombatTask',
    'weekly': 'WeeklyReviewTask',
    'weeklyreview': 'WeeklyReviewTask',
    'weeklyreviewtask': 'WeeklyReviewTask',
    '自动重案回顾': 'WeeklyReviewTask',
    '重案回顾': 'WeeklyReviewTask',
    'training': 'TrainingTask',
    'trainingtask': 'TrainingTask',
    '自动历练': 'TrainingTask',
    '历练': 'TrainingTask',
    '刷本': 'TrainingTask',
    '7': 'TrainingTask',
    'coffee': 'CoffeeTask',
    'coffeetask': 'CoffeeTask',
    '咖啡工坊': 'CoffeeTask',
    '咖啡': 'CoffeeTask',
    '3': 'CoffeeTask',
    'coffeeidle': 'CoffeeIdleTask',
    'coffeeidletask': 'CoffeeIdleTask',
    '速清咖啡': 'CoffeeIdleTask',
    '速清空闲行程': 'CoffeeIdleTask',
    '速清': 'CoffeeIdleTask',
    'vine': 'VineTask',
    'vinetask': 'VineTask',
    '红藤秘弈': 'VineTask',
    '红藤': 'VineTask',
    '4': 'VineTask',
    'hotel': 'HotelTask',
    'hoteltask': 'HotelTask',
    '希尔伯特旅馆': 'HotelTask',
    '希尔伯特旅馆（实验）': 'HotelTask',
    '旅馆': 'HotelTask',
    '8': 'HotelTask',
    'bounty': 'BountyTask',
    'bountytask': 'BountyTask',
    '自动悬赏': 'BountyTask',
    '悬赏': 'BountyTask',
    'streethunt': 'StreetHuntTask',
    'streethunttask': 'StreetHuntTask',
    '自动刷狼人': 'StreetHuntTask',
    '刷狼人': 'StreetHuntTask',
    '狼人': 'StreetHuntTask',
    'gather': 'GatherTask',
    'gathertask': 'GatherTask',
    '自动采集': 'GatherTask',
    '采集': 'GatherTask',
    'herd': 'HerdTask',
    'herdtask': 'HerdTask',
    '自动刷怪': 'HerdTask',
    '刷怪': 'HerdTask',
    '刷材料': 'HerdTask',
    'workshoproute': 'WorkshopRouteTask',
    'workshoproutetask': 'WorkshopRouteTask',
    'route': 'WorkshopRouteTask',
    '独立跑图': 'WorkshopRouteTask',
    '跑图': 'WorkshopRouteTask',
    'thoughtexp': 'ThoughtExperimentTask',
    'thoughtexperiment': 'ThoughtExperimentTask',
    'thoughtexperimenttask': 'ThoughtExperimentTask',
    '假想实验': 'ThoughtExperimentTask',
    '长期课题': 'ThoughtExperimentTask',
}

CANONICAL_TASKS: tuple[str, ...] = tuple(cls_name for _, cls_name in MANUAL_TASKS)
_TASK_ENTRY_MAP: dict[str, tuple[str, str]] = {
    cls_name: (mod_name, cls_name) for mod_name, cls_name in MANUAL_TASKS
}

RATE_ALIASES: dict[str, str] = {
    '单倍': _SINGLE_RATE,
    '1': _SINGLE_RATE,
    '1x': _SINGLE_RATE,
    '30': _SINGLE_RATE,
    _SINGLE_RATE: _SINGLE_RATE,
    '双倍': _DOUBLE_RATE,
    '2': _DOUBLE_RATE,
    '2x': _DOUBLE_RATE,
    '60': _DOUBLE_RATE,
    _DOUBLE_RATE: _DOUBLE_RATE,
    '自动': _AUTO_RATE,
    'auto': _AUTO_RATE,
    _AUTO_RATE: _AUTO_RATE,
}

_SHORTHAND_KEYS: dict[str, dict[str, str]] = {
    'DailyUnifiedTask': {
        'only_modules': '仅启用指定日常模块（数组或逗号分隔，其余自动关闭），如 ["roam"] 或 "roam,mail"',
        'skip_modules': '仅关闭指定日常模块（数组或逗号分隔），如 ["estate","assist"]',
        'dungeon': '快捷指定历练副本名（自动联动 历练目标 与 分类副本字段）',
        'all_dungeons': '快捷指定「全部消耗」副本名列表，如 ["英雄的道路"]（自动开启 自动历练 与 60→30 清空精力）',
        'rate': '快捷指定倍率：单倍/30、双倍/60 或 自动选择/auto',
        'spend_energy': '允许消耗精力领奖 (bool)',
        'use_goal': '按培养目标选副本 (bool)',
        'timeout': '总超时（秒）(int)',
    },
    'TrainingTask': {
        'dungeon': '快捷指定单目标副本名（自动关闭队列并设置 历练目标 + 分类副本）',
        'queue': '快捷指定多副本队列，如 [{"dungeon":"动机分析","rounds":2}]',
        'rate': '快捷指定倍率：单倍/30 或 双倍/60（不支持 自动选择）',
        'rounds': '连续挑战上限（场，1~8；未传 budget 时按倍率自动算预算）',
        'budget': '本轮精力预算（0仅单场）(int)',
        'spend_energy': '允许消耗精力领奖 (bool)',
        'use_goal': '按培养目标选副本 (bool)',
        'potions': '体力药上限（每次运行，0不用）(int)',
        'reserve': '预留精力（0不预留）(int)',
        'timeout': '总超时（秒）(int)',
    },
}

TRAINING_DROPS: dict[str, str] = {
    '实战锻炼': '角色/仿生品经验书',
    '动机分析': '武器/动机经验',
    '资金筹集': '古董币',
    '燃烧实验': '燃烧潜质突破材料',
    '凝结实验': '凝结潜质突破材料',
    '电激实验': '电激潜质突破材料',
    '重力实验': '重力潜质突破材料',
    '辐射实验': '辐射潜质突破材料',
    '纯化实验': '纯化潜质突破材料',
    '腐化实验': '腐化潜质突破材料',
    '狼王的狩猎': '行装：火与烬 / 城市的螺丝',
    '督察的管制': '行装/装备（督察）',
    '乱党的骚动': '行装：服务与保护 / 精英主义',
    '滚石的炮火': '行装：天授君权 / Illusion of Life',
    '英雄的道路': '英雄职业技能/动机升格书',
    '护卫的刚韧': '护卫职业技能/动机升格书',
    '凶手的执意': '凶手职业技能/动机升格书',
    '亡者的谕示': '亡者职业技能/动机升格书',
    '救星的援手': '救星职业技能/动机升格书',
    '证人的裁决': '证人职业技能/动机升格书',
}

# List fields whose full options_available are too huge to inline (validated natively instead).
_COMPACT_LIST_HINTS: dict[str, dict[str, Any]] = {
    _QUEUE_KEY: {
        'max_items': _QUEUE_MAX_ITEMS,
        'format': '分类 · 副本 · 场数 场',
    },
}


def resolve_task_name(name: str) -> str:
    """Normalize a Chinese display name, short alias, legacy number, or class name."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError('任务名不能为空')
    raw = name.strip()
    if raw.startswith('src.tasks.'):
        raw = raw.rsplit('.', 1)[-1]
    if raw in CANONICAL_TASKS:
        return raw
    resolved = TASK_ALIASES.get(raw.casefold()) or TASK_ALIASES.get(raw)
    if resolved is None:
        raise ValueError(f'未知任务名：{name!r}。可用任务：{", ".join(CANONICAL_TASKS)}')
    return resolved


def resolve_rate(value: str | int) -> str:
    """Normalize training reward multiplier alias into ok-sp's exact dropdown value."""
    key = str(value).strip().casefold()
    resolved = RATE_ALIASES.get(key) or RATE_ALIASES.get(str(value).strip())
    if resolved is None:
        from src.daily_flow import consumption_plan
        raise ValueError(
            f'无效的领取倍率：{value!r}。可选：{", ".join(consumption_plan.RATE_OPTIONS)}'
        )
    return resolved


def resolve_dungeon(target: str) -> tuple[str, str]:
    """Return (group, dungeon_name) for a training dungeon, validating against live GROUPS."""
    from src.daily_flow.modules import training_catalog

    if not isinstance(target, str) or not target.strip():
        raise ValueError('副本名不能为空')
    name = target.strip()
    group = training_catalog.category(name)
    if group is None:
        all_names = [item for names in training_catalog.GROUPS.values() for item in names]
        raise ValueError(f'未知历练副本：{target!r}。可选副本：{", ".join(all_names)}')
    if group == '重案回顾':
        raise ValueError(f'「{name}」属于重案回顾（需编队），请使用 WeeklyReviewTask 或 DailyUnifiedTask 重案回顾配置')
    return group, name


class _CatalogExecStub:
    """Minimal in-memory executor stub so live task __init__ never touches disk/GUI/game."""

    config_folder = ''
    debug = False

    def __getattr__(self, _name: str) -> Any:
        return None


class _CatalogAppStub:
    def __getattr__(self, _name: str) -> Any:
        return None


def _build_field_schema(key: str, default: Any, ct: dict[str, Any] | None) -> dict[str, Any] | None:
    meta = ct if isinstance(ct, dict) else {}
    if meta.get('type') == 'button' or meta.get('hidden') is True:
        return None
    if key == '高级设置' or key.startswith('_'):
        return None

    if meta.get('type') == 'multi_selection' or isinstance(default, list):
        schema = {'type': 'list[str]', 'default': list(default) if isinstance(default, list) else []}
        if key in _COMPACT_LIST_HINTS:
            schema.update(_COMPACT_LIST_HINTS[key])
        else:
            avail = meta.get('options_available') or meta.get('options')
            if isinstance(avail, (list, tuple)) and len(avail) <= 40:
                schema['options_available'] = list(avail)
        return schema

    options = meta.get('options')
    if isinstance(options, (list, tuple)) and options:
        schema = {'type': 'enum', 'options': list(options)}
        if default in options or default is not None:
            schema['default'] = default
        return schema

    if isinstance(default, bool):
        return {'type': 'bool', 'default': default}

    if type(default) is int:
        schema = {'type': 'int'}
        if 'min' in meta:
            schema['min'] = meta['min']
        if 'max' in meta:
            schema['max'] = meta['max']
        schema['default'] = default
        return schema

    if isinstance(default, float):
        schema = {'type': 'float'}
        if 'min' in meta:
            schema['min'] = meta['min']
        if 'max' in meta:
            schema['max'] = meta['max']
        schema['default'] = default
        return schema

    if isinstance(default, str):
        return {'type': 'str', 'default': default}

    return {'type': 'any', 'default': default}


@contextlib.contextmanager
def _quiet_ok_logger():
    """Suppress ok-script INFO/DEBUG startup noise during live task schema introspection."""
    ok_logger = logging.getLogger('ok')
    tid = threading.get_ident()

    class _ThreadQuietFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            return record.thread != tid or record.levelno >= logging.ERROR

    quiet_filter = _ThreadQuietFilter()
    added_null: logging.Handler | None = None
    prev_propagate = ok_logger.propagate
    if not ok_logger.handlers:
        # Prevent ok.util.logger._ensure_default_console_logger() from binding a permanent
        # StreamHandler to the temporarily redirected sys.stdout (sys.stderr).
        added_null = logging.NullHandler()
        ok_logger.addHandler(added_null)
        ok_logger.propagate = False
    ok_logger.addFilter(quiet_filter)
    try:
        yield
    finally:
        ok_logger.removeFilter(quiet_filter)
        if added_null is not None:
            ok_logger.removeHandler(added_null)
            ok_logger.propagate = prev_propagate


def _introspect_task_schema(canonical: str, *, include_descriptions: bool = False) -> dict[str, Any]:
    """Instantiate a registered task class with stubs to read its live schema (lazy import)."""
    import importlib
    import sys

    mod_name, cls_name = _TASK_ENTRY_MAP[canonical]
    with contextlib.redirect_stdout(sys.stderr), _quiet_ok_logger():
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name)
        instance = cls(_CatalogExecStub(), _CatalogAppStub())

    default_cfg = getattr(instance, 'default_config', {}) or {}
    cfg_type = getattr(instance, 'config_type', {}) or {}
    cfg_desc = getattr(instance, 'config_description', {}) or {}

    fields: dict[str, dict[str, Any]] = {}
    descriptions: dict[str, str] = {}
    for key, default in default_cfg.items():
        schema = _build_field_schema(key, default, cfg_type.get(key))
        if schema is None:
            continue
        fields[key] = schema
        if include_descriptions and key in cfg_desc and cfg_desc[key]:
            descriptions[key] = str(cfg_desc[key])

    entry: dict[str, Any] = {
        'title': str(getattr(instance, 'name', canonical) or canonical),
        'config_file': f'configs/{canonical}.json',
        'description': str(getattr(instance, 'description', '') or ''),
        'fields': fields,
    }
    if canonical in _SHORTHAND_KEYS:
        entry['shorthand_keys'] = dict(_SHORTHAND_KEYS[canonical])
    if include_descriptions and descriptions:
        entry['field_descriptions'] = descriptions
    return entry


def _cached_task_schema(canonical: str, *, include_descriptions: bool = False) -> dict[str, Any]:
    """Cache introspected task schema per (VERSION, task, include_descriptions) and return a safe copy."""
    key = (VERSION, canonical, bool(include_descriptions))
    with _SCHEMA_CACHE_LOCK:
        cached = _SCHEMA_CACHE.get(key)
        if cached is not None:
            return deepcopy(cached)
    built = _introspect_task_schema(canonical, include_descriptions=include_descriptions)
    with _SCHEMA_CACHE_LOCK:
        _SCHEMA_CACHE[key] = built
    return deepcopy(built)


def clear_schema_cache() -> None:
    """Clear the in-process task schema cache (used when reloading tasks or in tests)."""
    with _SCHEMA_CACHE_LOCK:
        _SCHEMA_CACHE.clear()


def _summary_task_entry(canonical: str, *, include_descriptions: bool = False) -> dict[str, Any]:
    """Build a summary entry from static task_registry metadata with zero task-module imports."""
    from src import task_registry as registry

    meta = registry.TASKS.get(canonical)
    with _SCHEMA_CACHE_LOCK:
        cached = (
            _SCHEMA_CACHE.get((VERSION, canonical, bool(include_descriptions)))
            or _SCHEMA_CACHE.get((VERSION, canonical, False))
        )
    if cached is not None:
        item: dict[str, Any] = {
            'title': cached['title'],
            'config_file': cached['config_file'],
            'description': cached['description'],
            'field_count': len(cached['fields']),
        }
        if meta is not None and meta.group:
            item['group'] = meta.group
    else:
        item = {
            'title': canonical,
            'config_file': f'configs/{canonical}.json',
            'description': meta.summary if meta is not None else '',
        }
        if meta is not None and meta.group:
            item['group'] = meta.group
    if canonical in _SHORTHAND_KEYS:
        item['shorthand_keys'] = list(_SHORTHAND_KEYS[canonical].keys())
    return item


def get_catalog(
    task: str | None = None,
    *,
    summary: bool = False,
    include_descriptions: bool = False,
) -> dict[str, Any]:
    """Return a live catalog of registered ok-sp tasks, dungeons, and validated schemas."""
    if task:
        canonical = resolve_task_name(task)
        schema = _cached_task_schema(canonical, include_descriptions=include_descriptions)
        groups = None
        queue_max_items = None
        queue_max_rounds = None
        scrolled = None
        if canonical in ('DailyUnifiedTask', 'TrainingTask'):
            from src.daily_flow.modules import training_catalog

            groups = {group: list(names) for group, names in training_catalog.GROUPS.items()}
            if canonical == 'TrainingTask':
                from src.daily_flow.modules import training_queue

                queue_max_items = training_queue.MAX_ITEMS
                queue_max_rounds = training_queue.MAX_ROUNDS
                scrolled = training_queue.SCROLLED
        return {
            'version': VERSION,
            'task': canonical,
            'schema': schema,
            'training_groups': groups,
            'training_drops': dict(TRAINING_DROPS) if canonical in ('DailyUnifiedTask', 'TrainingTask') else None,
            'training_queue_max_items': queue_max_items,
            'training_queue_max_rounds_per_item': queue_max_rounds,
            'special_scroll_dungeon': scrolled,
        }

    from src.daily_flow.modules import training_catalog

    groups = {group: list(names) for group, names in training_catalog.GROUPS.items()}

    if summary:
        from src.daily_flow import char_catalog

        tasks = {
            canonical: _summary_task_entry(canonical, include_descriptions=include_descriptions)
            for canonical in CANONICAL_TASKS
        }
        character_classes = {
            c.zh_name: f'{c.class_zh}/{c.element_zh}'
            for c in char_catalog.CHARACTERS
        }
        return {
            'version': VERSION,
            'game_exe': GAME_EXE,
            'game_class': GAME_CLASS,
            'tasks': tasks,
            'training_groups': groups,
            'training_drops': dict(TRAINING_DROPS),
            'character_classes': character_classes,
            'hint': '传入 --task <name> 获取完整字段 schema（加 --verbose 含字段说明与队列限制）。',
        }

    from src.daily_flow.modules import training_queue

    tasks = {
        canonical: _cached_task_schema(canonical, include_descriptions=include_descriptions)
        for canonical in CANONICAL_TASKS
    }
    return {
        'version': VERSION,
        'game_exe': GAME_EXE,
        'game_class': GAME_CLASS,
        'tasks': tasks,
        'training_groups': groups,
        'training_drops': dict(TRAINING_DROPS),
        'training_queue_max_items': training_queue.MAX_ITEMS,
        'training_queue_max_rounds_per_item': training_queue.MAX_ROUNDS,
        'special_scroll_dungeon': training_queue.SCROLLED,
    }
