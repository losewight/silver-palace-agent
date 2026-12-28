"""第 2 波 D4（vine_engine）与 D5（exploration/locate）等价性与回退回归测试。"""
import random
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules.exploration.locate import Matcher, MinimapSpec, Tracker, GROUND
from src.daily_flow.vine_engine import advise, es_play, es_value, market, mc_models, mc_scoring, mc_solver, rollout, strategy


class VineEngineWave2Tests(unittest.TestCase):
    def test_proposals_cids_matches_rollout_proposals(self):
        rng = random.Random(101)
        deck = [r + s for r in es_value._R_STR for s in es_value._S_STR]
        for alliance in (False, True):
            for jump in (False, True):
                owned = set()
                if alliance:
                    owned.add('同盟')
                if jump:
                    owned.add('跳跃')
                for _ in range(40):
                    hand = tuple(sorted(rng.choices(deck, k=rng.randint(5, 10)), key=strategy.order))
                    hand_cids = tuple(es_value._CARD_TO_CID[c] for c in hand)
                    expected = [tuple(p) for p in rollout.proposals(hand, owned)]
                    actual = [tuple(es_value._CID_TO_CARD[c] for c in p)
                              for p in es_value._proposals_cids(hand_cids, alliance, jump)]
                    self.assertEqual(actual, expected)

    def test_fast_scorer_parity_and_guards(self):
        rng = random.Random(2026)
        deck = [r + s for r in es_value._R_STR for s in es_value._S_STR]
        pool = sorted(es_value.MODELED - {'特权', '白银生长'})
        checked = 0
        for _ in range(180):
            chosen = rng.sample(pool, rng.randint(0, 5))
            knowers = []
            for nm in chosen:
                k = {'id': 'alliance' if nm == '同盟' else 'radiate' if nm == '辐射' else 'named', 'name': nm}
                if rng.random() < 0.25:
                    k['blue'] = 50
                if rng.random() < 0.25:
                    k['red'] = 10
                if rng.random() < 0.25:
                    k['joy'] = 1.5
                if nm == '苦修':
                    k['mult'] = 1.3
                knowers.append(k)
            levels = dict(advise.BASE)
            for nm_l in rng.sample(list(market.LAGER), 2):
                h, db, dr = market.LAGER[nm_l]
                b, r = levels[h]
                levels[h] = (b + db, r + dr)
            disc = rng.randint(0, 3)
            last = rng.choice((False, True))
            st = {'levels': levels, 'knowers': knowers, 'offline_eval': True, 'last_play': last}
            scorer = es_value._build_fast_scorer(st, disc, 1 if last else 2)
            if '孪生之冠' in chosen or '苦修' in chosen:
                self.assertIsNone(scorer)
                continue
            self.assertIsNotNone(scorer)
            for _ in range(8):
                combo = tuple(rng.choices(deck, k=rng.randint(1, 5)))
                if advise.five_alike(combo):
                    continue
                ref = advise.evaluate(combo, st, discards=disc)['分数']
                cids = tuple(es_value._CARD_TO_CID[c] for c in combo)
                ht, sc_cids, ok, unsc = es_value._classify_cids(
                    cids, scorer.has_tong_meng, scorer.jump, scorer.has_fu_she
                )
                self.assertEqual(scorer.eval_cids(ht, sc_cids, ok, unsc), ref)
                checked += 1
        self.assertGreater(checked, 800)
        # 浮点成长栈必须回退 advise.evaluate（不截断为 int）。
        st_float = {'levels': dict(advise.BASE), 'knowers': [{'id': 'named', 'name': '孤行之冠', 'red': 19.5}]}
        self.assertIsNone(es_value._build_fast_scorer(st_float, 2, 2))

    def test_es_play_fast_path_matches_fallback(self):
        cases = [
            (['AM', 'KM', 'QS', 'JR', '9R', '8R', '6S', '4F', '3M', '2F'],
             {'levels': dict(advise.BASE), 'knowers': [
                 {'id': 'named', 'name': '跳跃'},
                 {'id': 'alliance', 'name': '同盟'},
                 {'id': 'named', 'name': '加冕'},
                 {'id': 'named', 'name': '双射之冠'},
             ], 'slots': 5, 'plays': 2, 'disc': 2, 'cur_round': '4/12', 'money': 18, 'seen': ['3R', '5S', '7F', 'TM']},
             4000),
            (['AM', 'AS', '3R', '4S', '5F', '7M', '9R', 'TM'],
             {'levels': dict(advise.BASE), 'knowers': [
                 {'id': 'named', 'name': '饱和集'},
                 {'id': 'named', 'name': '双射之冠'},
                 {'id': 'named', 'name': '储君之冠'},
             ], 'slots': 5, 'plays': 2, 'disc': 2, 'cur_round': '6/14', 'money': 20, 'seen': ['2R', '2S']},
             2200),
        ]
        for cards, st, need in cases:
            with self.subTest(cards=cards):
                fast = es_play.choose(cards, st, need)
                with patch.object(es_play, '_fast_rollout_eval', return_value=None):
                    ref = es_play.choose(cards, st, need)
                self.assertEqual(fast, ref)

    def test_es_value_fast_path_matches_fallback(self):
        shop = [
            {'name': '双子之冠', 'price': 8, 'desc': '成对+8红'},
            {'name': '血亲之冠', 'price': 10, 'desc': '同族+60蓝'},
            {'name': '安可', 'price': 10, 'desc': '人头再触发'},
            {'name': '加冕', 'price': 8, 'desc': 'KQ乘2'},
        ]
        base_st = {
            'levels': dict(advise.BASE),
            'knowers': [
                {'id': 'named', 'name': '双射之冠', 'paid': 8, 'fated': False},
                {'id': 'named', 'name': '偶合之冠', 'paid': 6, 'fated': False},
                {'id': 'named', 'name': '储君之冠', 'paid': 6, 'fated': False},
            ],
            'slots': 3, 'max_plays': 4, 'max_disc': 3, 'base_hand': 8,
        }
        fast = es_value.ValueShop(base_st, money=25, rnd=4, targets=es_value.TARGETS).choose(shop, rerolls=0)
        with patch.object(es_value, '_build_fast_scorer', return_value=None):
            ref = es_value.ValueShop(base_st, money=25, rnd=4, targets=es_value.TARGETS).choose(shop, rerolls=0)
        self.assertEqual(fast, ref)

    def test_mc_solver_exact_matches_brute_force(self):
        hand = [mc_models.Card(r, s, slot=i) for i, (r, s) in enumerate(
            [('A', 'M'), ('K', 'S'), ('Q', 'F'), ('J', 'R'), ('9', 'M'), ('8', 'S'), ('6', 'F'), ('4', 'R')], 1)]
        for mods in (
            mc_models.ModifierState(
                owned_rules={'qi_zi_crown': 1, 'chu_jun_crown': 1, 'jia_mian': 1},
                insider_slots=[{'name': '弃子之冠', 'rule': 'qi_zi_crown'},
                               {'name': '储君之冠', 'rule': 'chu_jun_crown'},
                               {'name': '加冕', 'rule': 'jia_mian'}],
                insider_count=3,
            ),
            mc_models.ModifierState(
                owned_rules={'fu_she': 1, 'gu_xing_crown': 1, 'tong_meng': 1},
                insider_slots=[{'name': '辐射', 'rule': 'fu_she'},
                               {'name': '孤行之冠', 'rule': 'gu_xing_crown'},
                               {'name': '同盟', 'rule': 'tong_meng'}],
                insider_count=3, jump=True,
            ),
        ):
            sc = mc_solver._FastHandScorer(mods, discards_left=2, plays_left=2)
            cids = [mc_solver._card_to_cid(c) for c in hand]
            # 对照 best_play（调用权威 mc_scoring.score_hand）核验满分完全一致。
            _, ev = mc_solver.best_play(hand, mods, remaining_needed=10**9, discards_left=2, plays_left=2)
            self.assertEqual(sc._best_score_exact(cids), ev.score)


class LocateWave2Tests(unittest.TestCase):
    def test_angle_hint_matches_full_search_and_falls_back_on_large_turn(self):
        rng = np.random.default_rng(42)
        ground = cv2.resize(rng.integers(40, 220, (256, 256), np.uint8), (2048, 2048), interpolation=cv2.INTER_CUBIC)
        for _ in range(40):
            x, y = int(rng.integers(100, 1948)), int(rng.integers(100, 1948))
            cv2.rectangle(ground, (x, y), (x + 60, y + 40), int(rng.integers(0, 255)), -1)
        m = Matcher(ground, MinimapSpec(2.0, 70.0, 8.0, True, 'camera'))
        crop = cv2.resize(ground[860:1140, 860:1140], (140, 140), interpolation=cv2.INTER_AREA)
        g = m.locate(crop)
        self.assertTrue(g.ok)
        full_loc = m.locate(crop, near=g.position, radius=21.0)
        hint_loc = m.locate(crop, near=g.position, radius=21.0, angle_hint=g.rotation)
        self.assertEqual(hint_loc, full_loc)
        # 角度提示偏差 90° 时必须自动回退全角搜索并仍正确锁定。
        fallback_loc = m.locate(crop, near=g.position, radius=21.0, angle_hint=(g.rotation + 90.0) % 360.0)
        self.assertEqual(fallback_loc, full_loc)


if __name__ == '__main__':
    unittest.main()
