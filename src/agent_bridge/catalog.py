"""Authoritative catalog of ok-sp tasks, dungeons, and validated option schemas."""
from __future__ import annotations

from src.config import GAME_CLASS, GAME_EXE, MANUAL_TASKS, VERSION
from src.daily_flow import extras
from src.daily_flow.modules import (
    combat,
    energy_refill,
    estate_assist,
    hotel_difficulty,
    hotel_fight,
    hotel_free,
    hotel_perks,
    hotel_policy,
    hotel_roster,
    hotel_special,
    training_catalog,
    training_goal,
    training_options,
    training_queue,
    training_run,
    vine,
    vine_plan,
    vine_roles,
    vine_sale,
    vine_shop,
    vine_speed,
)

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
}

CANONICAL_TASKS: tuple[str, ...] = tuple(cls_name for _, cls_name in MANUAL_TASKS)

RATE_ALIASES: dict[str, str] = {
    '单倍': training_run.SINGLE,
    '1': training_run.SINGLE,
    '1x': training_run.SINGLE,
    '30': training_run.SINGLE,
    training_run.SINGLE: training_run.SINGLE,
    '双倍': training_run.DOUBLE,
    '2': training_run.DOUBLE,
    '2x': training_run.DOUBLE,
    '60': training_run.DOUBLE,
    training_run.DOUBLE: training_run.DOUBLE,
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
        raise ValueError(
            f'无效的领取倍率：{value!r}。可选：{training_run.SINGLE} 或 {training_run.DOUBLE}'
        )
    return resolved


def resolve_dungeon(target: str) -> tuple[str, str]:
    """Return (group, dungeon_name) for a training dungeon, validating against live GROUPS."""
    if not isinstance(target, str) or not target.strip():
        raise ValueError('副本名不能为空')
    name = target.strip()
    group = training_catalog.category(name)
    if group is None:
        all_names = [item for names in training_catalog.GROUPS.values() for item in names]
        raise ValueError(f'未知历练副本：{target!r}。可选副本：{", ".join(all_names)}')
    if group == '重案回顾':
        raise ValueError(f'「{name}」属于重案回顾（需编队），ok-sp 当前不支持自动开战')
    return group, name


def get_catalog() -> dict:
    """Return a structured catalog of all tasks, dungeons, options, and defaults."""
    groups = {
        group: list(names)
        for group, names in training_catalog.GROUPS.items()
    }
    tasks = {
        'DailyUnifiedTask': {
            'title': '一键日常',
            'config_file': 'configs/DailyUnifiedTask.json',
            'description': '从大世界或主菜单开始，依次处理城市地产、邮件、可选自动历练、城中漫游/足迹和侦探行令。',
            'shorthand_keys': {
                'dungeon': '快捷指定历练副本名（自动联动 历练目标 与 分类副本字段）',
                'rate': '快捷指定倍率：单倍/30 或 双倍/60',
            },
            'fields': {
                training_options.AUTO: {'type': 'bool', 'default': False, 'desc': '是否在一键日常内执行自动历练'},
                '城市地产': {'type': 'bool', 'default': True},
                estate_assist.ENABLED: {'type': 'bool', 'default': False},
                '邮件': {'type': 'bool', 'default': True},
                '城中漫游/足迹': {'type': 'bool', 'default': True},
                '侦探行令': {'type': 'bool', 'default': True},
                training_run.ALLOW: {'type': 'bool', 'default': False, 'desc': '允许消耗精力领奖（消费开关）'},
                training_run.RATE: {'type': 'enum', 'options': [training_run.SINGLE, training_run.DOUBLE], 'default': training_run.SINGLE},
                training_run.BUDGET: {'type': 'int', 'min': 0, 'max': 480, 'default': 180},
                training_run.RESERVE: {'type': 'int', 'min': 0, 'max': training_run.RESERVE_MAX, 'default': 0},
                energy_refill.LIMIT: {'type': 'int', 'min': 0, 'max': energy_refill.LIMIT_MAX, 'default': 0},
                training_options.TARGET: {'type': 'enum', 'options': list(groups), 'default': training_options.DEFAULT_GROUP},
                **{group: {'type': 'enum', 'options': [training_options.CHOOSE, *names]} for group, names in groups.items()},
                combat.ATTACK: {'type': 'bool', 'default': True},
                combat.OPTIONAL['parry']: {'type': 'bool', 'default': True},
                combat.OPTIONAL['dodge']: {'type': 'bool', 'default': True},
                combat.FINISH: {'type': 'bool', 'default': False},
                **{key: {'type': 'bool', 'default': False} for key in extras.TASKS},
                '保存执行报告': {'type': 'bool', 'default': True},
                '总超时（秒）': {'type': 'int', 'min': 60, 'max': 3600, 'default': 600},
            },
        },
        'TrainingTask': {
            'title': '自动历练',
            'config_file': 'configs/TrainingTask.json',
            'description': '自动打最高已解锁难度。支持单目标连续挑战，或开启「启用历练队列」按顺序刷多个副本（最多 8 项，每项 1~8 场）。',
            'shorthand_keys': {
                'dungeon': '快捷指定单目标副本名（自动关闭队列并设置 历练目标 + 分类副本）',
                'queue': '快捷指定多副本队列，如 [{"dungeon":"动机分析","rounds":2},{"dungeon":"资金筹集","rounds":1}]（自动开启 启用历练队列）',
                'rate': '快捷指定倍率：单倍/30 或 双倍/60',
            },
            'fields': {
                training_options.TARGET: {'type': 'enum', 'options': list(groups), 'default': training_options.DEFAULT_GROUP},
                **{group: {'type': 'enum', 'options': [training_options.CHOOSE, *names]} for group, names in groups.items()},
                training_goal.GOAL: {'type': 'bool', 'default': True},
                training_goal.ONLY: {'type': 'bool', 'default': False},
                training_run.ALLOW: {'type': 'bool', 'default': False, 'desc': '允许消耗精力领奖（消费开关）'},
                training_run.RATE: {'type': 'enum', 'options': [training_run.SINGLE, training_run.DOUBLE], 'default': training_run.SINGLE},
                training_run.RUNS: {'type': 'int', 'min': 1, 'max': training_queue.MAX_ROUNDS, 'default': 1},
                training_run.BUDGET: {'type': 'int', 'min': 0, 'max': 480, 'default': 180},
                training_run.RESERVE: {'type': 'int', 'min': 0, 'max': training_run.RESERVE_MAX, 'default': 0},
                energy_refill.LIMIT: {'type': 'int', 'min': 0, 'max': energy_refill.LIMIT_MAX, 'default': 0},
                training_queue.ENABLE: {'type': 'bool', 'default': False},
                training_queue.QUEUE: {'type': 'list[str]', 'max_items': training_queue.MAX_ITEMS, 'format': '分类 · 副本 · 场数 场'},
                combat.ATTACK: {'type': 'bool', 'default': True},
                combat.OPTIONAL['parry']: {'type': 'bool', 'default': True},
                combat.OPTIONAL['dodge']: {'type': 'bool', 'default': True},
                combat.LOCK_ONCE: {'type': 'bool', 'default': False},
                combat.FINISH: {'type': 'bool', 'default': False},
                '大招 Q': {'type': 'bool', 'default': False},
                '技能 E': {'type': 'bool', 'default': False},
                '总超时（秒）': {'type': 'int', 'min': 10, 'max': 900, 'default': 300},
            },
        },
        'CombatTask': {
            'title': '自动战斗',
            'config_file': 'configs/CombatTask.json',
            'description': '进入限时战斗后运行，自动检查简化模式、普攻长按、时缓化解格挡与 Shift 闪避。',
            'fields': {
                combat.ATTACK: {'type': 'bool', 'default': True},
                combat.OPTIONAL['parry']: {'type': 'bool', 'default': True},
                combat.OPTIONAL['dodge']: {'type': 'bool', 'default': True},
                combat.LOCK_ONCE: {'type': 'bool', 'default': False},
                combat.SINGLE: {'type': 'bool', 'default': False},
                '大招 Q': {'type': 'bool', 'default': False},
                '技能 E': {'type': 'bool', 'default': False},
                '总超时（秒）': {'type': 'int', 'min': 10, 'max': 900, 'default': 300},
            },
        },
        'CoffeeTask': {
            'title': '咖啡工坊',
            'config_file': 'configs/CoffeeTask.json',
            'description': '从大世界、主菜单、咖啡机、营业列表或制作中启动，支持免费连关或消耗空闲行程（20/次）领奖。',
            'fields': {
                '领取次数': {'type': 'int', 'min': 0, 'max': 10, 'default': 0, 'desc': '0 为免费不领奖，每次消耗 20 空闲行程'},
                '通关后进入下一关': {'type': 'bool', 'default': True},
                '当前关为末关': {'type': 'bool', 'default': False},
                '末关额外次数': {'type': 'int', 'min': 0, 'max': 30, 'default': 0},
                '总超时（秒）': {'type': 'int', 'min': 30, 'max': 7200, 'default': 1800},
            },
        },
        'VineTask': {
            'title': '红藤秘弈',
            'config_file': 'configs/VineTask.json',
            'description': '从大世界、主菜单或关卡/牌局启动，优先续局。支持 E_s 策略、线索升级、自动出售换卡、换角色与连关。',
            'fields': {
                '领取次数': {'type': 'int', 'min': 0, 'max': 10, 'default': 0, 'desc': '0 为免费不领奖，每次消耗 5 空闲行程（失败结算也会领）'},
                vine_plan.POLICY_OPTION: {'type': 'enum', 'options': list(vine_plan.POLICIES), 'default': vine_plan.ES_POLICY},
                vine_shop.OPTION: {'type': 'bool', 'default': True},
                vine_sale.SALE_OPTION: {'type': 'bool', 'default': True},
                vine_roles.AUTO_ROLE_OPTION: {'type': 'bool', 'default': True},
                vine.PAID_ADVANCE_OPTION: {'type': 'bool', 'default': True},
                vine.RETRY_OPTION: {'type': 'int', 'min': 0, 'max': 4, 'default': 3},
                vine.BATCH_SELECT_OPTION: {'type': 'bool', 'default': True},
                vine_speed.OPTION: {'type': 'bool', 'default': True},
                '通关后进入下一关': {'type': 'bool', 'default': True},
                '当前关为末关': {'type': 'bool', 'default': False},
                '末关额外次数': {'type': 'int', 'min': 0, 'max': 30, 'default': 0},
                '总超时（秒）': {'type': 'int', 'min': 30, 'max': 7200, 'default': 7200},
            },
        },
        'HotelTask': {
            'title': '希尔伯特旅馆（实验）',
            'config_file': 'configs/HotelTask.json',
            'description': '实验功能。从大世界、主菜单或旅馆大厅启动，不购买、不重新挑战。',
            'fields': {
                hotel_difficulty.LEVEL: {'type': 'enum', 'options': list(hotel_difficulty.LEVELS), 'default': hotel_difficulty.LEVELS[0]},
                hotel_difficulty.MODE: {'type': 'enum', 'options': list(hotel_difficulty.OPTIONS), 'default': hotel_difficulty.OPTIONS[0]},
                hotel_difficulty.OFFSET: {'type': 'int', 'min': 1, 'max': len(hotel_difficulty.TIERS) - 1, 'default': 1},
                '刷取次数': {'type': 'int', 'min': 1, 'max': 99, 'default': 1},
                '自动续打下一难度': {'type': 'bool', 'default': False},
                hotel_perks.CFG_PERKS: {'type': 'bool', 'default': True},
                hotel_free.CFG_FREE: {'type': 'bool', 'default': True},
                hotel_special.CFG_CLAIM_REWARD: {'type': 'bool', 'default': False},
                hotel_special.CFG_REWARD_MULT: {'type': 'enum', 'options': list(hotel_special.REWARD_MULT_OPTIONS), 'default': hotel_special.REWARD_MULT_SINGLE},
                hotel_special.CFG_FOUR_FLOOR: {'type': 'bool', 'default': False},
                hotel_roster.CFG_AUTO_ROSTER: {'type': 'bool', 'default': False},
                hotel_roster.CFG_LINEUP: {'type': 'str', 'default': ''},
                hotel_roster.CFG_ELEMENT: {'type': 'enum', 'options': list(hotel_roster._ELEMENT_CHOICES), 'default': '自动'},
                hotel_roster.CFG_STYLE: {'type': 'enum', 'options': list(hotel_roster._STYLE_CHOICES), 'default': '自动'},
                hotel_roster.CFG_AUTO_REGISTER: {'type': 'bool', 'default': True},
                hotel_policy.MODE: {'type': 'enum', 'options': list(hotel_policy.OPTIONS), 'default': hotel_policy.OPTIONS[0]},
                hotel_policy.TRACK: {'type': 'enum', 'options': ['通用', *hotel_policy.TRACKS], 'default': '通用'},
                hotel_policy.WISHLIST: {'type': 'str', 'default': ''},
                '旅馆智能选卡': {'type': 'bool', 'default': True},
                combat.ATTACK: {'type': 'bool', 'default': True},
                combat.LOCK_ONCE: {'type': 'bool', 'default': False},
                combat.OPTIONAL['parry']: {'type': 'bool', 'default': True},
                hotel_fight.DODGE: {'type': 'bool', 'default': True},
                '总超时（秒）': {'type': 'int', 'min': 60, 'max': 5400, 'default': 1800},
            },
        },
        'CoffeeIdleTask': {
            'title': '速清空闲行程（咖啡工坊）',
            'config_file': 'configs/CoffeeIdleTask.json',
            'description': '每轮做满五杯提前结算，每次消耗 20 点空闲行程领取 20000 古董币。',
            'fields': {
                '消耗模式': {'type': 'enum', 'options': ['全部', '部分'], 'default': '全部'},
                '领取次数': {'type': 'int', 'min': 0, 'max': 99, 'default': 0},
                '总超时（秒）': {'type': 'int', 'min': 60, 'max': 7200, 'default': 3600},
            },
        },
        'BountyTask': {
            'title': '自动悬赏',
            'config_file': 'configs/BountyTask.json',
            'description': '自动接取并完成告示板悬赏。',
            'fields': {
                '总超时（秒）': {'type': 'int', 'min': 60, 'max': 3600, 'default': 900},
            },
        },
        'StreetHuntTask': {
            'title': '自动刷狼人（实验）',
            'config_file': 'configs/StreetHuntTask.json',
            'description': '在街上按高危人员地图寻找伪装者并战斗，可选消耗空闲行程领取古董币。',
            'fields': {
                '领取次数': {'type': 'int', 'min': 0, 'max': 99, 'default': 0},
                '总超时（秒）': {'type': 'int', 'min': 60, 'max': 3600, 'default': 1800},
            },
        },
    }
    return {
        'version': VERSION,
        'game_exe': GAME_EXE,
        'game_class': GAME_CLASS,
        'tasks': tasks,
        'training_groups': groups,
        'training_queue_max_items': training_queue.MAX_ITEMS,
        'training_queue_max_rounds_per_item': training_queue.MAX_ROUNDS,
        'special_scroll_dungeon': training_queue.SCROLLED,
    }
