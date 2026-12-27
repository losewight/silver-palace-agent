"""本机 MC 求解策略（红藤策略内核移植）。

覆盖：计分向量（取自 redvine_auto 的离线校验）、与 ok-sp 已核实计分的对照、
ok-sp 知情者/牌型等级/已见牌到内核状态的换算、快速位掩码估分与精确计分一致、
以及作为 `红藤出牌策略` 第四项接入 Strategy 后的动作、回退与商店分支。
"""
from collections import Counter
import random
import unittest
from itertools import combinations
from unittest.mock import patch

from src.daily_flow.modules import vine_plan, vine_rules as rules
from src.daily_flow.modules.vine_plan import (
    CLASSIC_POLICY, ES_POLICY, LOCAL_POLICY, MC_POLICY, POLICIES, Strategy, convert,
)
from src.daily_flow.modules.vine_shop import Offer
from src.daily_flow.vine_engine import advise, es_value, market, mc_adapter
from src.daily_flow.vine_engine.mc_models import Card, ModifierState
from src.daily_flow.vine_engine.mc_scoring import ITEM_TO_RULE, classify_hand, score_hand
from src.daily_flow.vine_engine.mc_solver import (
    DeckTracker, _FastHandScorer, _GAME_SUIT_ORDER, _JUMP_ONLY_WINDOWS, _card_to_cid,
    _jump_matches, best_play, decide_move,
)

RANKS = ('2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K', 'A')
DECK = [r + s for r in RANKS for s in 'RSFM']
REVERSE = {'同花顺': '族中秘闻', '四条': '四家族', '三条': '三方'}
SPECIAL_IDS = {'穷途之冠': 'qiongtu', '同盟': 'alliance', '辐射': 'radiate', '苦修': 'kuxiu'}
CARD_PHASE_KNOWERS = ('首秀', '安可', '储君之冠', '偶合之冠', '血蔷之冠',
                      '霜雪之冠', '长风之冠', '金月之冠', '上流阶层', '群像')
EXTRA_FUZZ_KNOWERS = ('跳跃', '同盟', '苦修', '双射之冠', '饱和集')


def _sorted_cards(cards):
    cids = [_card_to_cid(c) for c in cards]
    order = sorted(range(len(cards)), key=lambda i: (-(cids[i] >> 2), _GAME_SUIT_ORDER[cids[i] & 3]))
    return [Card(cards[i].rank, cards[i].suit, slot=j) for j, i in enumerate(order)]


def cards_of(*text):
    return [Card(t[:-1], t[-1]) for t in text]


def ok_knower(name, **extra):
    return dict(id=SPECIAL_IDS.get(name, 'named'), name=name, **extra)


def to_convert(card):
    return ('T' if card.rank == '10' else card.rank) + card.suit


class VineMcScoringTests(unittest.TestCase):
    def test_base_table_matches_ok_sp_values(self):
        for name, (blue, red) in rules.VALUES.items():
            rv = mc_adapter.HAND_ALIASES.get(name, name)
            self.assertEqual(mc_adapter.BASE[rv], (blue, red), name)
        self.assertEqual({mc_adapter.HAND_ALIASES.get(n, n) for n in rules.VALUES}, set(mc_adapter.BASE))

    def test_ported_vectors_legacy_rules(self):
        # 取自 redvine_auto/replay_verify.py 的规则断言（只给 owned_rules，走无槽位分支）。
        m = ModifierState(owned_rules={'shun_yu_cong': 1, 'liu_tang_crown': 1})
        self.assertEqual(score_hand(cards_of('10R', '9S', '8F', '7M', '6R'), m).score, 80 * 24)
        self.assertEqual(score_hand(cards_of('AR', 'AS'), ModifierState(owned_rules={'qi_qiao_crown': 1})).score, 228)
        self.assertEqual(score_hand(cards_of('10R', '10S'), ModifierState(owned_rules={'ou_he_crown': 1})).score, 500)
        m_bh = ModifierState(owned_rules={'bao_he_ji': 1, 'er_jin_crown': 1})
        self.assertEqual(score_hand(cards_of('10R', '9S', '8F', '7M', '6R'), m_bh).cred_total, 8.0)
        self.assertEqual(score_hand(cards_of('10R', '10S'), m_bh).cred_total, 17.0)
        m_tc = ModifierState(tacit_crown=True)
        self.assertEqual(score_hand(cards_of('10R', '10S', '4F', '4M'), m_tc).score, (40 + 60 + 28) * 2)
        self.assertEqual(score_hand(cards_of('10R', '10S'), m_tc).score, 100)
        m_face = ModifierState(owned_rules={'shou_xiu': 1, 'an_ke': 1})
        ev_face = score_hand(cards_of('KR', 'KS'), m_face)
        self.assertEqual((ev_face.rumor_total, ev_face.cred_total), (30 + 20 + 20, 2.0 + 24.0))

    def test_ported_vectors_flags_and_slots(self):
        # 取自 redvine_auto/verify_offline.py 的牌型与加成向量。
        cases = [
            (cards_of('10M', '10S'), ModifierState(), 100),
            (cards_of('2R', '2S'), ModifierState(), 68),
            (cards_of('QM', 'QF', '4M', '4F'), ModifierState(bloodline_crown=True, twin_crown=True), 236),
            (cards_of('AM', 'KM', 'JM', '5M', '3M'), ModifierState(bloodline_crown=True), 894),
            (cards_of('KR', 'KS'), ModifierState(twin_crown=True), 200),
            (cards_of('7R', '7S', '7F'), ModifierState(twin_crown=True, global_euphoria=True), 499),
            (cards_of('AM', 'KM', 'JM', '9M', '7M'),
             ModifierState(bloodline_crown=True, twin_crown=True, global_euphoria=True), 1413),
            (cards_of('JM', '10R', '9S', '8S', '7F'), ModifierState(), (40 + 44) * 4),
            (cards_of('JM', '10R', '9S', '8S', '7F'),
             ModifierState(mutual_exclusion=True, extra_cred_flat=10), (40 + 60 + 44) * 14),
        ]
        for cards, mods, expected in cases:
            with self.subTest(cards=[str(c) for c in cards]):
                self.assertEqual(score_hand(cards, mods).score, expected)
        m = ModifierState(twin_crown=True)
        m.upgrade('成对', 15, 2)
        self.assertEqual(score_hand(cards_of('10M', '10R'), m).score, 460)

    def test_adapter_maps_ok_sp_only_knowers(self):
        # 苦修：按当前倍率乘可信度。
        mods = mc_adapter.build_modifiers([ok_knower('苦修', mult=1.3)], {}, 0)
        ev = score_hand(cards_of('10R', '10S'), mods, discards_left=0, plays_left=2)
        self.assertEqual(ev.score, int((30 + 20) * (2 * 1.3) + 1e-9))
        # 节俭：每点剩余弃牌 +25 传闻。
        mods = mc_adapter.build_modifiers([ok_knower('节俭')], {}, 3)
        self.assertEqual(score_hand(cards_of('10R', '10S'), mods, discards_left=3).rumor_total, 30 + 20 + 75)
        # 跳跃：五张不同点数、相邻最多隔一档按连环计。
        cards = cards_of('3R', '5S', '6F', '8M', '9R')
        self.assertEqual(classify_hand(cards, jump=False)[0], '散证')
        mods = mc_adapter.build_modifiers([ok_knower('跳跃')], {}, 0)
        self.assertTrue(mods.jump)
        self.assertEqual(score_hand(cards, mods).hand_name, '连环')
        # 双射之冠/饱和集：ok-sp 把累计成长记在 red，换算到内核规则栈，不重复计入附加数值。
        mods = mc_adapter.build_modifiers([ok_knower('双射之冠', red=16), ok_knower('饱和集', red=8)], {}, 0)
        self.assertEqual(mods.rule_stacks, {'shuang_she_crown': 16, 'bao_he_ji': 8})
        ev = score_hand(cards_of('10R', '10S'), mods)
        self.assertEqual(ev.cred_total, 2.0 + 16 + 8 + 8)
        # 槽位标记：血亲/孪生/默契/承继/互斥/同谋。
        names = ['血亲之冠', '孪生之冠', '默契之冠', '承继之冠', '互斥集', '同谋']
        mods = mc_adapter.build_modifiers([ok_knower(n) for n in names], {}, 0)
        for flag in ('bloodline_crown', 'twin_crown', 'tacit_crown', 'inherit_crown',
                     'mutual_exclusion', 'conspirator'):
            self.assertTrue(getattr(mods, flag), flag)
        self.assertEqual(mods.insider_count, len(names))
        # 附加数值（恐惧/狡猾/愉悦）落在槽位上；中性倍率 joy=1 不触发愉悦。
        mods = mc_adapter.build_modifiers([ok_knower('加冕', blue=50, red=10, joy=1.5),
                                           ok_knower('同谋', joy=1)], {'成对': (90, 10)}, 0)
        slot = mods.insider_slots[0]
        self.assertEqual((slot['edition_rumor'], slot['edition_cred'], slot['edition_euphoria']), (50, 10.0, True))
        self.assertFalse(mods.insider_slots[1]['edition_euphoria'])
        self.assertEqual(mods.hand_levels['成对'].level, 5)
        self.assertEqual((ModifierState().hand_levels['同花顺'].base_rumor,
                          ModifierState().hand_levels['同花顺'].base_cred,
                          ModifierState().hand_levels['同花顺'].verified), (100, 10, True))

    def test_scores_match_ok_sp_verified_scoring(self):
        # 与 ok-sp 已核实的 advise.evaluate 全量对照（包含加冕与任意槽位顺序、以及 A-2-3-4-5）。
        pool = list(market.WEIGHTS)
        rng = random.Random(20261226)
        checked = 0
        for _ in range(260):
            k = rng.randint(1, 5)
            picked = rng.sample(DECK, k)
            ranks = {c[:-1] for c in picked}
            if k == 5 and len(ranks) == 1:
                continue
            cards = [Card(c[:-1], c[-1]) for c in picked]
            names = rng.sample(pool, rng.randint(0, 4))
            knowers = []
            for n in names:
                rec = ok_knower(n)
                if rng.random() < .3:
                    rec['blue'] = 50
                if rng.random() < .3:
                    rec['red'] = rec.get('red', 0) + 10
                if rng.random() < .3:
                    rec['joy'] = 1.5
                if n == '双射之冠':
                    rec['red'] = 8 * rng.randint(0, 4)
                if n == '饱和集':
                    rec['red'] = 4 * rng.randint(0, 4)
                if n == '苦修':
                    rec['mult'] = round(1 + .3 * rng.randint(0, 3), 2)
                knowers.append(rec)
            lager_by_kind = {kind: (db, dr) for kind, db, dr in market.LAGER.values()}
            levels = {}
            for hn in rng.sample(list(rules.VALUES), rng.randint(0, 3)):
                bb, br = rules.VALUES[hn]
                db, dr = lager_by_kind[hn]
                up = rng.randint(1, 5)
                levels[hn] = (bb + up * db, br + up * dr)
            discards, plays = rng.randint(0, 4), rng.randint(1, 4)
            mods = mc_adapter.build_modifiers(knowers, levels, discards)
            ev = score_hand(cards, mods, discards_left=discards, plays_left=plays)
            st = dict(levels=levels, knowers=knowers, enhanced=True, last_play=plays == 1)
            ref = advise.evaluate([to_convert(c) for c in cards], st, discards=discards)
            name = REVERSE.get(ev.hand_name, ev.hand_name)
            if name in ('同族', '族中秘闻') and '孪生之冠' in names:
                # ok-sp 在 enhanced 下对含对子的同族也给孪生之冠 +50；内核按原项目只认成对类型。
                if len({c.rank for c in ev.scoring_cards}) < len(ev.scoring_cards):
                    continue
            checked += 1
            with self.subTest(cards=picked, knowers=names, levels=levels, discards=discards, plays=plays):
                self.assertEqual(name, ref['牌型'])
                # 截断取整处内核带 +1e-9 防浮点误差，允许差 1 分。
                self.assertLessEqual(abs(ev.score - ref['分数']), 1)
        self.assertGreater(checked, 200)

    def test_jia_mian_slot_order_matches_ok_sp(self):
        # 加冕与逐张加可信度知情者按槽位从左到右逐张结算，不提前把后方平加翻倍。
        for order, expected in (
                (['加冕', '首秀'], 1300),
                (['首秀', '加冕'], 2200),
                (['加冕', '首秀', '安可'], 3500),
                (['首秀', '加冕', '安可'], 5800)):
            knowers = [ok_knower(n) for n in order]
            mods = mc_adapter.build_modifiers(knowers, {}, 0)
            cards = [Card('K', 'R', 0), Card('K', 'S', 1)]
            ev = score_hand(cards, mods, discards_left=0, plays_left=2)
            ref = advise.evaluate(['KR', 'KS'],
                                  dict(levels={}, knowers=knowers, enhanced=True, last_play=False), discards=0)
            fast = _FastHandScorer(mods, discards_left=0, plays_left=2).best_score([_card_to_cid(c) for c in cards])
            with self.subTest(order=order):
                self.assertEqual(ev.score, ref['分数'])
                self.assertEqual(fast, ev.score)
                if order in (['加冕', '首秀'], ['首秀', '加冕']):
                    self.assertEqual(ev.score, expected)

    def test_ace_low_straight_and_jump_match_ok_sp(self):
        cards = cards_of('AR', '2S', '3F', '4M', '5R')
        self.assertEqual(classify_hand(cards)[0], '连环')
        mods = mc_adapter.build_modifiers([], {}, 0)
        self.assertEqual(score_hand(cards, mods).score, 260)
        self.assertEqual(_FastHandScorer(mods, 0, 1).best_score([_card_to_cid(c) for c in cards]), 260)
        # 5 张同花 A-2-3-4-5 为同花顺（族中秘闻）。
        sf_cards = cards_of('AR', '2R', '3R', '4R', '5R')
        self.assertEqual(classify_hand(sf_cards)[0], '同花顺')
        self.assertEqual(score_hand(sf_cards, mods).score, 1250)
        self.assertEqual(_FastHandScorer(mods, 0, 1).best_score([_card_to_cid(c) for c in sf_cards]), 1250)
        # 对齐上游 #568：A-2-3-4-5 作为 260 分连环斩杀，优于手里 120 分双发。
        s = Strategy()
        s.policy, s.role, s.round, s.target = MC_POLICY, 1, '1/14', 150
        action, chosen, kind, points = s.decide(('aR', '8B', '8Y', '5G', '4R', '3B', '2Y', '2G'), 0, 1, 150, {})
        self.assertEqual((action, kind, points), ('play', '连环', 260))
        self.assertEqual(chosen, (0, 3, 4, 5, 6))
        # 跳跃同样支持低位 A（如 A-3-4-5-6、A-3-5-7-9），与 advise.evaluate 一致。
        jump_mods = mc_adapter.build_modifiers([ok_knower('跳跃')], {}, 0)
        for sample in (('AR', '3S', '4F', '5M', '6R'), ('AR', '3R', '5R', '7R', '9R'), ('AR', '2S', '3F', '5M', '6R')):
            jc = cards_of(*sample)
            ev = score_hand(jc, jump_mods)
            ref = advise.evaluate([to_convert(c) for c in jc],
                                  dict(levels={}, knowers=[ok_knower('跳跃')], enhanced=True, last_play=False),
                                  discards=0)
            self.assertEqual(REVERSE.get(ev.hand_name, ev.hand_name), ref['牌型'])
            self.assertEqual(ev.score, ref['分数'])
            self.assertEqual(_FastHandScorer(jump_mods, 0, 2).best_score([_card_to_cid(c) for c in jc]), ev.score)
        # 非低位/高位顺子仍判散证。
        bad = cards_of('AR', '4S', '5F', '6M', '7R')
        self.assertEqual(classify_hand(bad, jump=True)[0], '散证')
        # 低位顺听牌：手里 2-3-4-5 缺 A 或 6 时，_evaluate_straight_discard 应识别听牌并计入双端补位（A + 6 共 8 张）。
        from src.daily_flow.vine_engine.mc_solver import _evaluate_straight_discard
        draw_hand = [Card('2', 'R', 0), Card('3', 'S', 1), Card('4', 'F', 2), Card('5', 'M', 3),
                     Card('K', 'R', 4), Card('9', 'S', 5), Card('9', 'F', 6), Card('J', 'M', 7)]
        deck = DeckTracker()
        deck.mark_consumed(draw_hand)
        plan = _evaluate_straight_discard(draw_hand, mods, deck, discards_left=1)
        self.assertIsNotNone(plan)
        self.assertEqual(plan.hand_name, '弃牌搏连环')
        self.assertIn('池剩8/44', plan.reason)
        # A-2-3-4 缺 5 单端听牌：4 张补位。
        wheel_hand = [Card('A', 'R', 0), Card('2', 'S', 1), Card('3', 'F', 2), Card('4', 'M', 3),
                      Card('K', 'R', 4), Card('9', 'S', 5), Card('9', 'F', 6), Card('J', 'M', 7)]
        wheel_deck = DeckTracker()
        wheel_deck.mark_consumed(wheel_hand)
        wheel_plan = _evaluate_straight_discard(wheel_hand, mods, wheel_deck, discards_left=1)
        self.assertIsNotNone(wheel_plan)
        self.assertEqual(wheel_plan.hand_name, '弃牌搏连环')
        self.assertIn('差5凑连环', wheel_plan.reason)
        self.assertIn('池剩4/44', wheel_plan.reason)

    def test_jie_jian_tracks_discards_left_dynamically(self):
        mods = mc_adapter.build_modifiers([ok_knower('节俭')], {}, 3)
        cards = [Card('10', 'R', 0), Card('10', 'S', 1)]
        cids = [_card_to_cid(c) for c in cards]
        for d, expected in ((3, 250), (2, 200), (1, 150), (0, 100)):
            with self.subTest(discards_left=d):
                self.assertEqual(score_hand(cards, mods, discards_left=d).score, expected)
                self.assertEqual(_FastHandScorer(mods, discards_left=d, plays_left=2).best_score(cids), expected)

    def test_fast_scorer_finds_jump_straight_flush_with_six_suited_and_offsuit_dup(self):
        mods = mc_adapter.build_modifiers([ok_knower('跳跃')], {}, 0)
        hand = [Card('J', 'S', 0), Card('A', 'R', 1), Card('J', 'R', 2), Card('9', 'R', 3),
                Card('8', 'R', 4), Card('6', 'R', 5), Card('5', 'R', 6), Card('2', 'F', 7)]
        fast = _FastHandScorer(mods, discards_left=0, plays_left=2).best_score([_card_to_cid(c) for c in hand])
        exact = max(score_hand(list(c), mods, 0, 2).score
                    for k in range(1, 6) for c in combinations(hand, k))
        self.assertEqual(fast, exact)
        self.assertEqual(fast, 1380)

    def test_fast_scorer_does_not_score_suited_quads_or_full_house_as_flush(self):
        # 重复牌下同花 5 张仅 2 种点数时实为四条/三二互证（均高于同族），快路径不得误按同族计分。
        raw = [('A', 'F'), ('K', 'F'), ('10', 'M'), ('9', 'M'), ('9', 'M'),
               ('9', 'M'), ('9', 'M'), ('3', 'M'), ('2', 'F')]
        hand = [Card(r, s, i) for i, (r, s) in enumerate(raw)]
        knowers = [ok_knower(n) for n in ('金月之冠', '同盟', '储君之冠', '加冕', '群像', '上流阶层', '饱和集', '安可')]
        mods = mc_adapter.build_modifiers(knowers, {}, 2)
        fast = _FastHandScorer(mods, discards_left=2, plays_left=4).best_score([_card_to_cid(c) for c in hand])
        exact = max(score_hand(list(c), mods, 2, 4).score
                    for k in range(1, 6) for c in combinations(hand, k)
                    if not (k == 5 and len({x.rank for x in c}) == 1))
        self.assertEqual(fast, exact)
        self.assertEqual(fast, 27600)
        # 恰好 5 张同花三二互证（3+2）。
        fh_hand = [Card('9', 'M', 0), Card('9', 'M', 1), Card('9', 'M', 2), Card('3', 'M', 3), Card('3', 'M', 4)]
        plain = mc_adapter.build_modifiers([], {}, 0)
        self.assertEqual(_FastHandScorer(plain, 0, 2).best_score([_card_to_cid(c) for c in fh_hand]),
                         score_hand(fh_hand, plain, 0, 2).score)

    def test_fast_scorer_matches_exact_scoring(self):
        rng = random.Random(7)
        pool = list(market.WEIGHTS)
        for _ in range(80):
            hand = rng.sample(DECK, rng.randint(5, 10))
            cards = [Card(c[:-1], c[-1], slot=i) for i, c in enumerate(hand)]
            knowers = []
            for n in rng.sample(pool, rng.randint(0, 5)):
                rec = ok_knower(n)
                if rng.random() < .25:
                    rec['blue'] = 50
                if rng.random() < .25:
                    rec['red'] = rec.get('red', 0) + 10
                if rng.random() < .25:
                    rec['joy'] = 1.5
                if n == '双射之冠':
                    rec['red'] = 8 * rng.randint(0, 4)
                if n == '饱和集':
                    rec['red'] = 4 * rng.randint(0, 4)
                if n == '苦修':
                    rec['mult'] = round(1 + .3 * rng.randint(0, 3), 2)
                knowers.append(rec)
            discards, plays = rng.randint(0, 4), rng.randint(1, 4)
            mods = mc_adapter.build_modifiers(knowers, {}, discards)
            fast = _FastHandScorer(mods, discards_left=discards, plays_left=plays).best_score(
                [_card_to_cid(c) for c in cards])
            best = 0
            for size in range(1, min(5, len(cards)) + 1):
                for combo in combinations(cards, size):
                    if size == 5 and len({c.rank for c in combo}) == 1:
                        continue
                    best = max(best, score_hand(list(combo), mods, discards_left=discards, plays_left=plays).score)
            self.assertEqual(fast, best, (hand, [k['name'] for k in knowers], discards, plays))

    def test_jump_matches_matches_window_enumeration_for_all_masks(self):
        bad = []
        for mask in range(8192):
            got = _jump_matches(mask)
            want = tuple(w for wm, w in _JUMP_ONLY_WINDOWS if (mask & wm) == wm)
            if got != want:
                bad.append((mask, got, want))
        self.assertEqual(bad, [])

    def test_fast_scorer_matches_exact_scoring_on_sorted_fuzz_hands(self):
        rng = random.Random(20261227)
        standard_deck = [Card(r, s) for r in RANKS for s in 'RSFM']
        kuladi_deck = [Card(r, s) for r in RANKS for s in ('M', 'F') for _ in range(2)]
        mismatches, cap_mismatches = [], []
        seen_names = set()
        duplicate_hands = 0
        for i in range(320):
            kuladi = i % 3 == 0
            deck = kuladi_deck if kuladi else standard_deck
            size = 9 if rng.random() < .35 else 8
            if kuladi:
                raw = [rng.choice(deck) for _ in range(size)]
                if len({(c.rank, c.suit) for c in raw}) < len(raw):
                    duplicate_hands += 1
            else:
                raw = rng.sample(deck, size)
            hand = _sorted_cards(raw)
            cids = [_card_to_cid(c) for c in hand]
            names = {'加冕', CARD_PHASE_KNOWERS[i % len(CARD_PHASE_KNOWERS)],
                     EXTRA_FUZZ_KNOWERS[(i // len(CARD_PHASE_KNOWERS)) % len(EXTRA_FUZZ_KNOWERS)]}
            names.update(rng.sample(CARD_PHASE_KNOWERS, rng.randint(0, 4)))
            names.update(rng.sample(EXTRA_FUZZ_KNOWERS, rng.randint(0, 3)))
            order = list(names)
            rng.shuffle(order)
            seen_names.update(order)
            knowers = []
            for n in order:
                rec = ok_knower(n)
                if rng.random() < .25:
                    rec['blue'] = 50
                if rng.random() < .25:
                    rec['red'] = rec.get('red', 0) + 10
                if rng.random() < .2:
                    rec['joy'] = 1.5
                if n == '双射之冠':
                    rec['red'] = 8 * rng.randint(0, 4)
                if n == '饱和集':
                    rec['red'] = 4 * rng.randint(0, 4)
                if n == '苦修':
                    rec['mult'] = round(1 + .3 * rng.randint(0, 3), 2)
                knowers.append(rec)
            discards, plays = rng.randint(0, 4), rng.randint(1, 4)
            mods = mc_adapter.build_modifiers(knowers, {}, discards)
            exact = 0
            for k in range(1, min(5, len(hand)) + 1):
                for combo in combinations(hand, k):
                    if k == 5 and len({c.rank for c in combo}) == 1:
                        continue
                    score = score_hand(list(combo), mods, discards_left=discards, plays_left=plays).score
                    if score > exact:
                        exact = score
            scorer = _FastHandScorer(mods, discards_left=discards, plays_left=plays)
            fast = scorer.best_score(cids)
            if fast != exact:
                mismatches.append((i, [str(c) for c in hand], order, discards, plays, fast, exact))
                continue
            for cap in sorted({max(1, exact // 2), exact, exact + 1, exact + 13}):
                got = scorer.best_score(cids, cap=cap)
                if (got >= cap) != (exact >= cap) or (cap == exact + 1 and got != exact):
                    cap_mismatches.append(
                        (i, cap, exact, got, [str(c) for c in hand], order, discards, plays))
        self.assertEqual(mismatches, [])
        self.assertEqual(cap_mismatches, [])
        self.assertGreater(duplicate_hands, 10)
        self.assertEqual(seen_names, {'加冕', *CARD_PHASE_KNOWERS, *EXTRA_FUZZ_KNOWERS})

    def test_deck_tracker_standard_no_face_and_kuladi_modes(self):
        standard = DeckTracker()
        self.assertEqual(standard.deck_mode, 'standard')
        rem = standard.remaining()
        self.assertEqual(len(rem), 52)
        self.assertEqual({c.rank for c in rem}, set(RANKS))
        self.assertEqual({c.suit for c in rem}, set('RSFM'))
        self.assertEqual(set(Counter((c.rank, c.suit) for c in rem).values()), {1})
        standard.mark_consumed([Card('A', 'R')])
        self.assertEqual(len(standard.remaining()), 51)
        self.assertEqual(standard.remaining_suit_count('R'), 12)
        self.assertEqual(standard.remaining_rank_count('A'), 3)
        standard.mark_seen([Card('K', 'S')])
        self.assertEqual(len(standard.remaining()), 50)
        self.assertEqual(standard.remaining_suit_count('S'), 12)
        self.assertEqual(standard.remaining_rank_count('K'), 3)

        no_face = DeckTracker(no_face=True)
        self.assertEqual(no_face.deck_mode, 'no_face')
        self.assertTrue(no_face.no_face)
        self.assertEqual(DeckTracker(deck_mode='no_face').deck_mode, 'no_face')
        rem = no_face.remaining()
        self.assertEqual(len(rem), 40)
        self.assertEqual({c.rank for c in rem}, set(RANKS) - {'J', 'Q', 'K'})
        self.assertEqual({c.suit for c in rem}, set('RSFM'))
        self.assertEqual(no_face.remaining_rank_count('J'), 0)
        self.assertEqual(no_face.remaining_suit_count('S'), 10)
        self.assertEqual(no_face.remaining_rank_count('A'), 4)
        no_face.mark_consumed([Card('A', 'S'), Card('9', 'F')])
        self.assertEqual(len(no_face.remaining()), 38)
        self.assertEqual(no_face.remaining_suit_count('S'), 9)
        self.assertEqual(no_face.remaining_rank_count('A'), 3)
        self.assertEqual(no_face.remaining_rank_count('9'), 3)

        kuladi = DeckTracker(deck_mode='kuladi')
        self.assertEqual(kuladi.deck_mode, 'kuladi')
        rem = kuladi.remaining()
        self.assertEqual(len(rem), 52)
        self.assertEqual({c.suit for c in rem}, {'M', 'F'})
        counts = Counter((c.rank, c.suit) for c in rem)
        self.assertEqual(len(counts), 26)
        self.assertEqual(set(counts.values()), {2})
        self.assertEqual(kuladi.remaining_suit_count('M'), 26)
        self.assertEqual(kuladi.remaining_suit_count('F'), 26)
        self.assertEqual(kuladi.remaining_suit_count('R'), 0)
        self.assertEqual(kuladi.remaining_rank_count('A'), 4)
        kuladi.mark_consumed([Card('A', 'M'), Card('A', 'M')])
        self.assertEqual(len(kuladi.remaining()), 50)
        self.assertEqual(kuladi.remaining_suit_count('M'), 24)
        self.assertEqual(kuladi.remaining_rank_count('A'), 2)
        kuladi.mark_seen([Card('K', 'F'), Card('K', 'F')])
        self.assertEqual(len(kuladi.remaining()), 48)
        self.assertEqual(kuladi.remaining_suit_count('F'), 24)
        self.assertEqual(kuladi.remaining_rank_count('K'), 2)
        kuladi.mark_consumed([Card('Q', 'M')])
        self.assertEqual(len(kuladi.remaining()), 47)
        self.assertEqual(kuladi.remaining_suit_count('M'), 23)
        self.assertEqual(kuladi.remaining_rank_count('Q'), 3)
        self.assertEqual(kuladi.remaining_suit_count('F'), 24)
        self.assertEqual(kuladi.remaining_rank_count('K'), 2)

    def test_five_of_a_rank_is_never_played(self):
        five = [Card('K', s, slot=i) for i, s in enumerate(('F', 'F', 'R', 'S', 'M'))]
        with self.assertRaises(ValueError):
            classify_hand(five)
        hand = five + [Card('5', 'F', 5), Card('4', 'F', 6), Card('2', 'F', 7)]
        _, ev = best_play(hand, ModifierState(), 9000, discards_left=1, plays_left=1)
        self.assertFalse(len(ev.scoring_cards) == 5 and len({c.rank for c in ev.scoring_cards}) == 1)
        plan = decide_move(hand, ModifierState(), 0, 9000, 1, 1)
        self.assertFalse(plan.action == 'play' and len(plan.slots) == 5
                         and len({hand[s].rank for s in plan.slots}) == 1)
        # 0 弃牌滤牌路径同样不得打出五张同点数。
        s = Strategy()
        s.policy, s.role, s.round, s.target = MC_POLICY, 1, '5/14', 20000
        s.knowers = [ok_knower('亲与爱'), ok_knower('血亲之冠')]
        cards9 = ('aG', 'kG', 'qG', '9G', '2R', '2R', '2B', '2B', '2Y')
        action, chosen, kind, _ = s.decide(cards9, 0, 2, 20000, {})
        self.assertEqual(action, 'play')
        picked = [cards9[i] for i in chosen]
        self.assertFalse(len(picked) == 5 and len({c[0] for c in picked}) == 1)

    def test_mc_discard_requires_strict_win_not_tie(self):
        # 差额 100 需至少 101 才赢；剩余牌堆全为小牌且无法超过 100 时，不应把平分 100 计为达标并弃牌。
        hand = [Card('10', 'R', 0), Card('10', 'S', 1), Card('2', 'F', 2), Card('3', 'M', 3),
                Card('4', 'R', 4), Card('5', 'S', 5), Card('7', 'F', 6), Card('8', 'M', 7)]
        deck = DeckTracker()
        deck.mark_seen([Card(r, s) for r in ('A', 'K', 'Q', 'J', '10', '9', '8', '7', '6') for s in ('R', 'S', 'F', 'M')])
        # 留 2/3/4/5 少量牌，任意补牌都不超过 100（只能凑成对<=76 或对10=100 或2-3-4-5+无6）。
        # 保留 2R,2S,2M,3R,3S,3F,4S,4F,4M,5R,5F,5M 但去掉所有 5/4/3/2 成顺与三张的可能：只剩 5 张不同花小牌。
        deck = DeckTracker()
        deck.mark_seen([Card(r, s) for r in RANKS for s in 'RSFM'])
        for keep in (('2', 'M'), ('3', 'R'), ('4', 'S'), ('7', 'M'), ('8', 'R'), ('9', 'F')):
            deck.seen.discard(keep)
        # 弃掉非 10 的牌后最多补出小对子，最高仍是 10+10=100（平分不算赢）。
        plan = decide_move(hand, mc_adapter.build_modifiers([], {}, 1), 0, 100, 1, 1, deck)
        self.assertNotIn('达标率100%', plan.reason)


class VineMcPolicyTests(unittest.TestCase):
    CARDS = tuple('kG kG tG 9Y 9G 5G 4G 2G'.split())

    def test_mc_is_fourth_policy_and_decides_with_mc(self):
        self.assertIn(MC_POLICY, POLICIES)
        self.assertEqual(POLICIES[:3], (CLASSIC_POLICY, ES_POLICY, LOCAL_POLICY))
        s = Strategy()
        s.policy, s.role, s.round, s.target = MC_POLICY, 1, '3/12', 8000
        first = s.decide(self.CARDS, 4, 4, 8000, {})
        self.assertEqual(s.decision_trace['path'], 'local_mc')
        action, chosen, kind, points = first
        self.assertIn(action, ('play', 'discard'))
        self.assertTrue(1 <= len(chosen) <= 5 and len(set(chosen)) == len(chosen))
        self.assertTrue(all(self.CARDS[i] != rules.MASKED for i in chosen))
        if action == 'play':
            self.assertEqual((kind, points), rules.score([self.CARDS[i] for i in chosen])[:2])
        # 同一局面结果固定。
        again = s.decide(self.CARDS, 4, 4, 8000, {})
        self.assertEqual(first, again)

    def test_mc_falls_back_like_es_for_masked_cards_and_special_roles(self):
        s = Strategy()
        s.policy, s.role, s.target = MC_POLICY, 1, 8000
        masked = ('??',) + self.CARDS[1:]
        s.decide(masked, 4, 4, 8000, {})
        self.assertEqual(s.decision_trace['path'], 'upstream_classic')
        s.decide(self.CARDS, 4, 4, None, {})
        self.assertEqual(s.decision_trace['path'], 'legacy_no_score')
        for role in (3, 6):
            s.role = role
            s.decide(self.CARDS, 4, 4, 8000, {})
            self.assertEqual(s.decision_trace['path'], 'local_mc', role)
        # 灰纹牌仍按上游经典回退，不因角色牌堆模式而改变。
        s.decide(masked, 4, 4, 8000, {})
        self.assertEqual(s.decision_trace['path'], 'upstream_classic')

    def test_role_three_uses_no_face_deck_mode(self):
        s = Strategy()
        s.policy, s.role, s.round, s.target = MC_POLICY, 3, '3/12', 8000
        s.seen = ['AS', '9R']
        captured = {}
        real_decide = mc_adapter.decide_move

        def spy(hand, mods, cur, target, plays, discards, deck=None):
            captured['mode'] = deck.deck_mode
            captured['remaining_before'] = len(deck.remaining())
            plan = real_decide(hand, mods, cur, target, plays, discards, deck)
            captured['remaining_after'] = len(deck.remaining())
            return plan
        cards = ('aR', '9G', '8G', '7Y', '5G', '4G', '3G', '2G')
        with patch.object(mc_adapter, 'decide_move', side_effect=spy):
            action, chosen, kind, points = s.decide(cards, 4, 4, 8000, {})
        self.assertEqual(s.decision_trace['path'], 'local_mc')
        self.assertEqual(captured['mode'], 'no_face')
        self.assertEqual(captured['remaining_before'], 38)   # 40 - 2 consumed seen
        self.assertEqual(captured['remaining_after'], 30)    # -8 distinct hand cards
        self.assertIn(action, ('play', 'discard'))
        self.assertTrue(1 <= len(chosen) <= 5 and len(set(chosen)) == len(chosen))
        self.assertTrue(all(cards[i] != rules.MASKED for i in chosen))

    def test_role_six_uses_kuladi_deck_with_consumed_seen_and_duplicates(self):
        s = Strategy()
        s.policy, s.role, s.round, s.target = MC_POLICY, 6, '5/12', 8000
        s.seen = ['AM', 'AM', 'QF', 'QM']
        cards = ('kG', 'kG', 'tG', '9Y', '9G', '5G', '4G', '2G')
        captured = {}
        real_decide = mc_adapter.decide_move

        def spy(hand, mods, cur, target, plays, discards, deck=None):
            captured['mode'] = deck.deck_mode
            captured['remaining_before'] = len(deck.remaining())
            captured['hand'] = [(c.rank, c.suit) for c in hand]
            plan = real_decide(hand, mods, cur, target, plays, discards, deck)
            captured['remaining_after'] = len(deck.remaining())
            return plan
        with patch.object(mc_adapter, 'decide_move', side_effect=spy):
            action, chosen, kind, points = s.decide(cards, 4, 4, 8000, {})
        self.assertEqual(s.decision_trace['path'], 'local_mc')
        self.assertEqual(captured['mode'], 'kuladi')
        self.assertEqual(captured['remaining_before'], 48)    # 52 - 4 consumed seen
        self.assertEqual(captured['hand'].count(('K', 'F')), 2)  # duplicate kG -> KF twice
        self.assertEqual(captured['remaining_after'], 40)    # -8 hand cards (2 KF + 6 unique)
        self.assertIn(action, ('play', 'discard'))
        self.assertTrue(1 <= len(chosen) <= 5 and len(set(chosen)) == len(chosen))

    def test_mc_trace_reports_play_estimate_and_scoring_cards(self):
        s = Strategy()
        s.policy, s.role, s.round, s.target = MC_POLICY, 1, '3/12', 500
        s.knowers = [ok_knower('加冕')]
        action, chosen, kind, points = s.decide(self.CARDS, 0, 1, 500, {})
        trace = s.decision_trace
        self.assertEqual(trace['path'], 'local_mc')
        if action == 'play':
            self.assertEqual(trace['estimate_kind'], 'played_combo')
            self.assertEqual(trace['estimate'], points)
            self.assertTrue(set(trace['scoring_cards']) <= {convert(self.CARDS[i]) for i in chosen})
        self.assertEqual(trace['scoring_mode'], 'enhanced')

    def test_mc_shop_uses_es_paths(self):
        s = Strategy()
        s.policy, s.role, s.round, s.round_shape = MC_POLICY, 1, '2/14', (8, 3, 3)
        self.assertEqual(s.shop_round(), 2)
        offer = Offer('苦修', (0, 0), 24, (0, 0), (894, 475), price=5, category='white', name='苦修',
                      owned=0, description='按剩余弃牌次数增加可信度', capacity=6)
        with patch.object(es_value.ValueShop, 'choose', return_value=('buy', 0, None)):
            self.assertEqual(s.prefer([offer]), offer)
        with patch.object(es_value.ValueShop, 'choose', return_value=('swap', 0, 0)):
            self.assertIsNone(s.prefer([offer]))
        # 出售换卡与 E_s 一样只在 role 1 生效。
        self.assertIsNone(s.sell_pair([offer]))
        s.role = 2
        self.assertIsNone(s.shop_round())

    def test_jump_and_alliance_report_actual_hand_kind(self):
        s = Strategy()
        s.policy, s.role, s.round, s.target = MC_POLICY, 1, '1/14', 150
        s.knowers = [ok_knower('跳跃')]
        action, _, kind, points = s.decide(('9R', '8Y', '6G', '5B', '3R', '2G', '2B', '2Y'), 0, 1, 150, {})
        self.assertEqual((action, kind, points), ('play', '连环', 284))

        s2 = Strategy()
        s2.policy, s2.role, s2.round, s2.target = MC_POLICY, 1, '1/14', 150
        s2.knowers = [ok_knower('同盟')]
        action2, _, kind2, points2 = s2.decide(('aR', 'kY', 'qR', '5Y', '3R', '9B', '7G', '2B'), 0, 1, 150, {})
        self.assertEqual((action2, kind2, points2), ('play', '同族', 534))

    def test_mc_knower_table_covers_ok_sp_shop_names(self):
        missing = [n for n in market.WEIGHTS if n not in ITEM_TO_RULE
                   and n not in mc_adapter.LOCAL_RULES and n not in mc_adapter.CROWN_FLAGS
                   and n not in mc_adapter.GROWTH_STACKS]
        self.assertEqual(missing, [])


if __name__ == '__main__':
    unittest.main()
