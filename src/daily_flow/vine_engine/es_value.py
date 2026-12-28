# silverpalace-auto/es_value.py @ 4adeadae3c4447825361ec185c0d352c5e1f01ca
# b796ac5d 的知情者由本项目补充估值。
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Production E_s shop valuation, frozen six-round horizon."""
from functools import lru_cache
import random
from . import advise
from . import market
from . import mc_adapter
from . import mc_models
from . import mc_solver
from . import rollout as mc

_R_STR = '23456789TJQKA'
_S_STR = 'RSFM'
_CARD_TO_CID = {r + s: (i << 2) | j for i, r in enumerate(_R_STR) for j, s in enumerate(_S_STR)}
_CID_TO_CARD = tuple(r + s for r in _R_STR for s in _S_STR)
_GAME_SUIT_ORDER = mc_solver._GAME_SUIT_ORDER
_SMEARED_SUIT_IDX = mc_solver._SMEARED_SUIT_IDX
_STRAIGHT_MASKS_SET = mc_solver._STRAIGHT_MASKS_SET
_JUMP_MASKS_SET = mc_solver._JUMP_MASKS_SET
_PAIR_HTS = frozenset((1, 2, 3, 6, 7))
_KNOWN_SCORING_NAMES = frozenset(
    set(mc_adapter.ITEM_TO_RULE) | set(mc_adapter.LOCAL_RULES) | set(mc_adapter.CROWN_FLAGS)
    | {'特权', '白银生长'}
)


def _order_cid(cid):
    return (-(cid >> 2), _GAME_SUIT_ORDER[cid & 3])


def _five_alike_cids(cids):
    if len(cids) != 5:
        return False
    r0 = cids[0] >> 2
    return all((c >> 2) == r0 for c in cids[1:])


def _proposals_cids(hand_cids, alliance, jump):
    """Exact integer-CID equivalent of rollout.proposals(hand, owned)."""
    ranks = {}
    suits = {}
    for c in hand_cids:
        r = c >> 2
        g = ranks.get(r)
        if g is None:
            ranks[r] = [c]
        else:
            g.append(c)
        s = c & 3
        sk = (0 if s in (0, 3) else 1) if alliance else s
        sg = suits.get(sk)
        if sg is None:
            suits[sk] = [c]
        else:
            sg.append(c)
    out = [hand_cids[:1]]
    out.append(hand_cids[:4] if _five_alike_cids(hand_cids[:5]) else hand_cids[:5])
    pairs = []
    for g in ranks.values():
        gl = len(g)
        if gl >= 2:
            pairs.append(g)
            out.append((g[0], g[1]))
            if gl > 2:
                out.append(tuple(g[:4]))
    npairs = len(pairs)
    for i in range(npairs):
        a = pairs[i]
        a2 = (a[0], a[1])
        a3 = (a[0], a[1], a[2]) if len(a) >= 3 else None
        for j in range(i + 1, npairs):
            b = pairs[j]
            b2 = (b[0], b[1])
            out.append(a2 + b2)
            if a3 is not None:
                out.append(a3 + b2)
            if len(b) >= 3:
                out.append(a2 + (b[0], b[1], b[2]))
    for sg in suits.values():
        if len(sg) >= 5 and not _five_alike_cids(sg[:5]):
            out.append(tuple(sg[:5]))
    high = [g[0] for g in ranks.values()]
    nh = len(high)
    step = 8 if jump else 4
    for start in range(nh - 4):
        if (high[start] >> 2) - (high[start + 4] >> 2) <= step:
            out.append(tuple(high[start:start + 5]))
    if 12 in ranks and nh >= 5:
        gap = 2 if jump else 1
        prev = -1
        ok = True
        for c in reversed(high[-4:]):
            rv = c >> 2
            if rv - prev > gap:
                ok = False
                break
            prev = rv
        if ok:
            out.append((high[0], *high[-4:]))
    return tuple(out)


def _classify_cids(cids, smeared, jump, splash):
    """Exact integer-CID equivalent of advise.evaluate's hand/scoring-card selection."""
    k = len(cids)
    rmask = 0
    rcnt = [0] * 13
    s0 = _SMEARED_SUIT_IDX[cids[0] & 3] if smeared else (cids[0] & 3)
    is_flush = (k == 5)
    c1 = c2 = 0
    c1_ri = -1
    for cid in cids:
        ri = cid >> 2
        c = rcnt[ri] + 1
        rcnt[ri] = c
        rmask |= (1 << ri)
        if c > c1:
            if ri != c1_ri:
                c2 = c1
            c1 = c
            c1_ri = ri
        elif c > c2:
            c2 = c
        if is_flush:
            sg = _SMEARED_SUIT_IDX[cid & 3] if smeared else (cid & 3)
            if sg != s0:
                is_flush = False
    is_straight = (k == 5 and (rmask in _STRAIGHT_MASKS_SET or (jump and rmask in _JUMP_MASKS_SET)))
    dr = rmask.bit_count()
    if is_flush and is_straight:
        return 8, cids, True, 0
    if c1 == 4:
        sc = cids if splash else tuple(c for c in cids if rcnt[c >> 2] == 4)
        return 7, sc, False, 0 if splash else k - len(sc)
    if c1 == 3 and c2 == 2:
        return 6, cids, False, 0
    if is_flush:
        return 4, cids, dr == 5, 0
    if is_straight:
        return 5, cids, True, 0
    if c1 == 3:
        sc = cids if splash else tuple(c for c in cids if rcnt[c >> 2] == 3)
        return 3, sc, False, 0 if splash else k - len(sc)
    if c1 == 2 and c2 == 2:
        sc = cids if splash else tuple(c for c in cids if rcnt[c >> 2] == 2)
        return 2, sc, False, 0 if splash else k - len(sc)
    if c1 == 2:
        sc = cids if splash else tuple(c for c in cids if rcnt[c >> 2] == 2)
        return 1, sc, False, 0 if splash else k - len(sc)
    if splash:
        return 0, cids, len(cids) >= 2, 0
    hi = cids[0]
    hi_ri = hi >> 2
    for c in cids[1:]:
        ri = c >> 2
        if ri > hi_ri:
            hi = c
            hi_ri = ri
    return 0, (hi,), False, k - 1


def _can_use_fast_scorer(st):
    knowers = st['knowers']
    names = {k.get('name', '') for k in knowers}
    ids = {k.get('id') for k in knowers}
    # 孪生之冠在含重复牌或同盟的同族下也会 +50（_FastHandScorer 只认 _HT_IS_PAIR）；苦修涉浮点 +1e-9 舍入。
    if '孪生之冠' in names or '苦修' in names:
        return False
    if ('同盟' in names) != ('alliance' in ids) or ('辐射' in names) != ('radiate' in ids):
        return False
    for k in knowers:
        nm = k.get('name', '')
        if nm not in _KNOWN_SCORING_NAMES:
            return False
        blue = k.get('blue', 0) or 0
        red = k.get('red', 0) or 0
        mult = k.get('mult', 1)
        joy = k.get('joy', 1)
        if (isinstance(blue, bool) or isinstance(red, bool) or isinstance(mult, bool)
                or not float(blue).is_integer() or not float(red).is_integer()
                or mult != 1 or joy not in (1, 1.5)):
            return False
    for h, v in (st.get('levels') or {}).items():
        if h not in mc_adapter.BASE and h not in mc_adapter.HAND_ALIASES:
            return False
        if not isinstance(v, (list, tuple)) or len(v) != 2:
            return False
        if not float(v[0]).is_integer():
            return False
    return True


def _build_fast_scorer(st, discards, plays_left):
    """Return mc_solver._FastHandScorer when bit-exact with advise.evaluate (offline_eval/enhanced), else None."""
    if not _can_use_fast_scorer(st):
        return None
    mods = mc_adapter.build_modifiers(st['knowers'], st.get('levels'), discards)
    return mc_solver._FastHandScorer(mods, discards_left=discards, plays_left=plays_left)

TARGETS = (150,225,300,1500,2250,3000,4000,6000,8000,10000,15000,20000,25000,37500)
CORE = {'双射之冠', '饱和集'}
MODELED = set('储君之冠 偶合之冠 首秀 上流阶层 加冕 金月之冠 霜雪之冠 血蔷之冠 长风之冠 奇数至上 偶数至上 安可 穷途之冠 '
              '节俭 同谋 双子之冠 双射之冠 孪生之冠 默契之冠 二进之冠 同乐之冠 镜中之冠 血亲之冠 亲与爱 顺与从 流淌之冠 '
              '公信之冠 孤行之冠 稳定结构 群像 奇巧之冠 众者之冠 '
              '承继之冠 最后一战 饱和集 弃子之冠 互斥集 辐射 同盟 跳跃 苦修 特权 白银生长'.split())
IDS = {'穷途之冠': 'qiongtu', '同盟': 'alliance', '辐射': 'radiate', '苦修': 'kuxiu'}
# 红蔷薇和劳伦各取 16 回合，每回合 4 手。单带孤行有 156 张未计分，单带稳定有 10 手恰好两张未计分。
GROWTH = {'双射之冠': ('red', 8 * 1.5), '饱和集': ('red', 4 * 1.0), '苦修': ('mult', .3 * .5),
          '孤行之冠': ('red', 4 * 156 / 32), '稳定结构': ('red', 10 * 10 / 32)}


@lru_cache(maxsize=32)
def probe_hands(hand_size, plays, discards, rounds, no_face=False):
    deck = mc.unseen([], {'no_face': no_face})
    rng = random.Random('value-policy-probes-v1')
    size = min(len(deck), hand_size + min(2, discards))
    return tuple(tuple(sorted(rng.sample(deck, size), key=mc.order)) for _ in range(rounds * plays))


@lru_cache(maxsize=64)
def _probe_proposals_cids(hand_size, plays, discards, rounds, no_face, alliance, jump):
    hands = probe_hands(hand_size, plays, discards, rounds, no_face)
    return tuple(
        _proposals_cids(tuple(_CARD_TO_CID[c] for c in h), alliance, jump)
        for h in hands
    )


def knower_key(st):
    return tuple((k['name'], k.get('red', 0), k.get('blue', 0), k.get('mult', 1), k.get('joy', 1)) for k in st['knowers'])


class ValueShop:
    def __init__(self, st, money, rnd, targets):
        self.st = dict(st, offline_eval=True)
        self.money, self.rnd, self.targets = money, rnd, targets
        self._cache = {}
        self.hand = st.get('base_hand', 8)
        self.p = dict(lam=.01, mu=.004, sigma=.02, reserve=25, rmax=2, horizon=6,
                      weights=(1, .8, .6, .5, .4, .3), rounds=16)

    def hand_size_of(self, st):
        return self.hand + sum(k['name'] == '特权' for k in st['knowers'])

    def round_scores(self, st):
        key = (knower_key(st), tuple(sorted((h, tuple(v)) for h, v in st['levels'].items())))
        if key in self._cache:
            return self._cache[key]
        plays = st['max_plays']
        d = st['max_disc']
        hand_sz = self.hand_size_of(st)
        no_face = st.get('no_face', False)
        owned = {k['name'] for k in st['knowers']}
        scorer_mid = _build_fast_scorer(st, d, 2)
        scorer_last = _build_fast_scorer(st, d, 1) if scorer_mid is not None else None
        out, s = [], 0
        if scorer_mid is not None and scorer_last is not None:
            alliance = scorer_mid.has_tong_meng
            jump = scorer_mid.jump
            splash = scorer_mid.has_fu_she
            all_props = _probe_proposals_cids(hand_sz, plays, d, self.p['rounds'], no_face, alliance, jump)
            score_mid = scorer_mid.eval_cids
            score_last = scorer_last.eval_cids
            for i, props in enumerate(all_props, 1):
                is_last = (i % plays == 0)
                eval_fn = score_last if is_last else score_mid
                best = 0
                for cids in props:
                    ht, sc_cids, ok, unsc = _classify_cids(cids, alliance, jump, splash)
                    val = eval_fn(ht, sc_cids, ok, unsc)
                    if val > best:
                        best = val
                s += best
                if is_last:
                    out.append(s)
                    s = 0
        else:
            hands = probe_hands(hand_sz, plays, d, self.p['rounds'], no_face)
            for i, h in enumerate(hands, 1):
                state = dict(st, last_play=(i % plays == 0))
                s += max(advise.evaluate(c, state, discards=d)['分数'] for c in mc.proposals(h, owned))
                if i % plays == 0:
                    out.append(s)
                    s = 0
        self._cache[key] = out
        return out

    def project(self, st, j):
        if not j or not any(k['name'] in GROWTH and not k.get('static') for k in st['knowers']):
            return st
        ks = []
        for k in st['knowers']:
            k = dict(k)
            if k['name'] in GROWTH and not k.get('static'):
                field, step = GROWTH[k['name']]
                k[field] = k.get(field, 1 if field == 'mult' else 0) + step * j
            ks.append(k)
        return dict(st, knowers=ks)

    def value(self, st):
        targets = self.targets; nxt = self.rnd  # index of the next round's target
        v = 0.0
        for j, w in enumerate(self.p['weights'][:self.p['horizon']]):
            if nxt + j >= len(targets):
                break
            scores = self.round_scores(self.project(st, j))
            t = targets[nxt + j]
            capped = sum(min(s / t, 1.0) for s in scores) / len(scores)
            v += w * capped
        return v

    def rec_for(self, item):
        n = item['name']; desc = item.get('desc', '')
        rec = dict(id=IDS.get(n, 'named'), name=n, paid=item['price'], fated=market.sale_status(item) is False)
        if '恐惧' in desc: rec['blue'] = 50
        if '狡猾' in desc: rec['red'] = 10
        if '愉悦' in desc or '怵悦' in desc: rec['joy'] = 1.5
        return rec

    @staticmethod
    def refund(k):
        if (k.get('fated') is not False or k.get('name') in CORE or k.get('name') not in MODELED
                or type(k.get('paid')) is not int or not 1 <= k['paid'] <= 18):
            return None
        return k['paid'] // 2

    def candidates(self, shop):
        st = self.st; held = {k['name'] for k in st['knowers']}
        free = st['slots'] - len(st['knowers'])
        for slot, item in enumerate(shop):
            if not item:
                continue
            n = item['name']
            if n in market.LAGER:
                h, b, r = market.LAGER[n]; a, c = st['levels'].get(h, advise.BASE[h])
                yield ('buy', slot, None, dict(st, levels=dict(st['levels'], **{h: [a + b, c + r]})), item['price'], 0)
            elif n in MODELED and n not in held and market.matches_effect(n, item.get('desc', '')):
                if st.get('no_face') and n in ('加冕', '上流阶层', '首秀', '安可'):
                    continue
                rec = self.rec_for(item)
                if free > 0:
                    if not market.compatible(n, held):
                        continue
                    yield ('buy', slot, None, dict(st, knowers=st['knowers'] + [rec]), item['price'], 1)
                else:
                    for i, k in enumerate(st['knowers']):
                        credit = self.refund(k)
                        if credit is None or not market.compatible(n, held - {k['name']}):
                            continue
                        after = [x for j, x in enumerate(st['knowers']) if j != i] + [rec]
                        yield ('swap', slot, i, dict(st, knowers=after), item['price'] - credit, 0)

    def score_action(self, base, kind, slot, new_st, cost, uses_slot, shop):
        p = self.p; left = len(self.targets) - self.rnd
        gain = self.value(new_st) - base
        name = shop[slot]['name']
        if name == '白银生长':
            gain += 4 * max(0, left - 1) * p['lam'] * (left > 2)  # income, priced in coins
        last = left == 1
        lam = 0.0 if last else p['lam'] * min(left, 8) / 8
        m = self.money
        lost_interest = min(5, m // 5) - min(5, max(0, m - cost) // 5)
        pen = 0.0 if last else p['mu'] * lost_interest
        free = self.st['slots'] - len(self.st['knowers'])
        if uses_slot and not last:
            pen += p['sigma'] / max(free, 1)
        return gain - lam * cost - pen + (1e6 if name in CORE else 0), gain


    def choose(self, shop, rerolls):
        base = self.value(self.st)
        best = None
        for kind, slot, i, new_st, cost, uses in self.candidates(shop):
            if cost > self.money:
                continue
            score, _ = self.score_action(base, kind, slot, new_st, cost, uses, shop)
            if score > 0 and (best is None or score > best[0]):
                best = (score, kind, slot, i)
        if best:
            return best[1:]
        left = len(self.targets) - self.rnd
        room = (self.st['slots'] > len(self.st['knowers'])
                or any(self.refund(k) is not None for k in self.st['knowers']))
        reserve = 0 if left == 1 else self.p['reserve']
        if left > 0 and room and rerolls < self.p['rmax'] and self.money - (4 + rerolls) >= reserve:
            return 'reroll', None, None
        return 'leave', None, None
