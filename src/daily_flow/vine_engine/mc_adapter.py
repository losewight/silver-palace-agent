"""ok-sp 红藤已核实状态与 MC 策略内核之间的转换。

只做两件事：把 ok-sp 的知情者列表/牌型等级/已见牌换算成内核的 `ModifierState` 与 `DeckTracker`；
调用 `mc_solver.decide_move` 后把牌位和诊断换算回 ok-sp 的格式。纯函数，不读写文件或发送输入。
"""
from src.daily_flow.vine_engine.market import LAGER
from src.daily_flow.vine_engine.mc_models import Card, HandTypeStats, ModifierState
from src.daily_flow.vine_engine.mc_scoring import ITEM_TO_RULE, score_hand
from src.daily_flow.vine_engine.mc_solver import DeckTracker, best_play, decide_move

# ok-sp 牌型名 -> 内核牌型名。
HAND_ALIASES = {'族中秘闻': '同花顺', '四家族': '四条', '三方': '三条'}
REV_HAND_ALIASES = {v: k for k, v in HAND_ALIASES.items()}
_LAGER_STEP = {HAND_ALIASES.get(kind, kind): (db, dr) for kind, db, dr in LAGER.values()}
# 内核牌型的基础分值（传闻, 可信度）。须与 ok-sp vine_rules.VALUES 一致，由 tests/test_vine_mc.py 核对。
BASE = {
    '散证': (10, 1), '成对': (30, 2), '双发': (40, 2), '三条': (40, 3), '同族': (50, 6),
    '连环': (40, 4), '三二互证': (60, 6), '四条': (80, 8), '同花顺': (100, 10),
}
# ok-sp 知情者名 -> 内核标记（按名称与槽位顺序结算，不占规则份数）。
CROWN_FLAGS = {'血亲之冠': 'bloodline_crown', '孪生之冠': 'twin_crown', '默契之冠': 'tacit_crown',
               '承继之冠': 'inherit_crown', '互斥集': 'mutual_exclusion', '同谋': 'conspirator'}
# ok-sp 知情者名 -> 内核成长累计。ok-sp 把累计成长记在知情者的 red 字段，内核按规则栈结算，二者只取一处。
GROWTH_STACKS = {'双射之冠': 'shuang_she_crown', '饱和集': 'bao_he_ji',
                 '孤行之冠': 'gu_xing_crown', '稳定结构': 'wen_ding_jie_gou'}
# ok-sp 商店可买、内核原项目没有对应规则的三名知情者。
LOCAL_RULES = {'苦修': 'ku_xiu', '节俭': 'jie_jian', '跳跃': 'tiao_yue'}
VALID_RANKS = frozenset('23456789TJQKA')
VALID_SUITS = 'MRSF'


def _card(text, slot=-1):
    """ok-sp convert() 后的牌面（如 'AM'、'TR'）转成内核 Card。"""
    if not isinstance(text, str) or len(text) != 2 or text[0] not in VALID_RANKS or text[1] not in VALID_SUITS:
        raise ValueError('红藤 MC 求解收到无效牌面')
    return Card('10' if text[0] == 'T' else text[0], text[1], slot)


def _ok_card(card):
    """内核 Card 转回 ok-sp 的牌面写法（10 记作 T）。"""
    return ('T' if card.rank == '10' else card.rank) + card.suit


def _has_joy(value):
    if isinstance(value, bool):
        return value
    return isinstance(value, (int, float)) and value > 1


def build_modifiers(knowers, levels, discards_left=0):
    """把已核实的知情者与牌型等级换算成内核修正状态。"""
    mods = ModifierState()
    mods.hand_levels = {name: HandTypeStats(name, blue, red) for name, (blue, red) in BASE.items()}
    for name, value in (levels or {}).items():
        target = HAND_ALIASES.get(name, name)
        stats = mods.hand_levels.get(target)
        if stats is None or not isinstance(value, (tuple, list)) or len(value) != 2:
            continue
        blue, red = value
        if (isinstance(blue, (int, float)) and isinstance(red, (int, float))
                and not isinstance(blue, bool) and not isinstance(red, bool)):
            stats.base_rumor = int(blue)
            stats.base_cred = float(red)
            base_b, base_r = BASE[target]
            step = _LAGER_STEP.get(target)
            if step and step[0] > 0 and stats.base_rumor >= base_b:
                diff_b = stats.base_rumor - base_b
                if diff_b % step[0] == 0:
                    up = diff_b // step[0]
                    if abs(stats.base_cred - (base_r + up * step[1])) < 1e-6:
                        stats.level = 1 + up
    slots, owned, stacks = [], {}, {}
    for k in knowers or ():
        if not isinstance(k, dict):
            continue
        name = k.get('name')
        if not isinstance(name, str) or not name:
            continue
        rule = ITEM_TO_RULE.get(name) or LOCAL_RULES.get(name)
        slot = {'name': name, 'rule': rule,
                'edition_rumor': int(k.get('blue', 0) or 0),
                'edition_cred': float(k.get('red', 0) or 0),
                'edition_euphoria': _has_joy(k.get('joy'))}
        if name in GROWTH_STACKS:
            stacks[GROWTH_STACKS[name]] = stacks.get(GROWTH_STACKS[name], 0) + int(k.get('red', 0) or 0)
            slot['edition_cred'] = 0.0
        if name == '苦修':
            mult = k.get('mult', 1)
            ok = isinstance(mult, (int, float)) and not isinstance(mult, bool) and mult > 0
            slot['edition_cred_mult'] = float(mult) if ok else 1.0
        if name == '跳跃':
            mods.jump = True
        flag = CROWN_FLAGS.get(name)
        if flag:
            setattr(mods, flag, True)
        if rule:
            owned[rule] = owned.get(rule, 0) + 1
        slots.append(slot)
    mods.insider_slots = slots
    mods.owned_rules = owned
    mods.rule_stacks = stacks
    mods.insider_count = len(slots)
    return mods


def build_deck(seen, *, deck_mode='standard'):
    """已消耗牌（ok-sp convert() 写法）换算成本局剩余牌堆。无法解析的旧记录跳过。"""
    deck = DeckTracker(deck_mode=deck_mode)
    cards = []
    for text in seen or ():
        try:
            cards.append(_card(text))
        except ValueError:
            continue
    deck.mark_consumed(cards)
    return deck


def choose(cards, discards, plays, needed, knowers, levels, seen=(), *, deck_mode='standard'):
    """为当前手牌选择出牌或弃牌。

    cards 为 ok-sp convert() 后的牌面，按牌位顺序排列；返回 action、0 起牌位、估分与诊断。
    同一手牌与状态的结果固定（采样种子只由手牌和次数决定）。
    """
    hand = [_card(text, slot=i) for i, text in enumerate(cards)]
    mods = build_modifiers(knowers, levels, discards)
    deck = build_deck(seen, deck_mode=deck_mode)
    plan = decide_move(hand, mods, 0, needed, plays, discards, deck)
    slots = [int(s) for s in plan.slots]
    if (plan.action not in ('play', 'discard') or not 1 <= len(slots) <= 5 or len(set(slots)) != len(slots)
            or any(not 0 <= s < len(hand) for s in slots)):
        raise ValueError('红藤 MC 求解返回了无效动作')
    if plan.action == 'play':
        ev = score_hand([hand[s] for s in slots], mods, discards_left=discards, plays_left=plays)
        chips, cred, used = ev.rumor_total, ev.cred_total, ev.scoring_cards
        ok_hand = REV_HAND_ALIASES.get(ev.hand_name, ev.hand_name)
        kind = 'played_combo'
    else:
        _, ev = best_play(hand, mods, max(0, needed), discards_left=discards, plays_left=plays)
        chips, cred, used = ev.rumor_total, ev.cred_total, ev.scoring_cards
        ok_hand = plan.hand_name
        kind = 'current_hand_preview'
    trace = dict(chips=int(chips), multiplier=round(float(cred), 2),
                 scoring_cards=[_ok_card(c) for c in used],
                 estimate=int(round(plan.expected_score)), estimate_kind=kind,
                 scoring_mode='enhanced', hand=plan.hand_name, reason=plan.reason)
    return dict(action=plan.action, slots=slots, estimate=float(plan.expected_score),
                hand=plan.hand_name, ok_hand=ok_hand, trace=trace)
