"""Deterministic paired shop rollouts. All gains are in projected seconds."""
from dataclasses import dataclass
from functools import lru_cache
import math
import random
import time
from typing import NamedTuple

from . import advise, es_value, market
from .precision_core import (
    CompiledScorer,
    GROW_NAMES,
    GROW_STEP,
    add_growth,
    build_pool,
    economy_for_role,
    sort_codes,
    stable_seed,
)
from .precision_play import rollout_from_state

# All modeled knowers supported by advise.evaluate + market
MODELED = es_value.MODELED
TARGETS_14 = es_value.TARGETS


@dataclass(frozen=True, slots=True)
class ShopPlan:
    kind: str                 # 'buy', 'swap', 'reroll', 'leave'
    slot: int | None = None   # index in offers list
    sell_index: int | None = None
    refund: int | None = None
    gain: float = 0.0
    reason: str = ''


def project_targets(round_no: int, total_rounds: int, role: int | None, cur_target: int | None) -> tuple[int, ...]:
    """Return tuple of future round targets (index 0 = next round = round_no + 1)."""
    left = max(0, total_rounds - round_no)
    if left == 0:
        return ()
    # Exact 14-round Red Rose / Lauren curve
    if total_rounds == 14 and role in (1, 3, None):
        return TARGETS_14[round_no:]

    # Smooth log-interpolated curve calibrated to observed cur_target (or default scale)
    log_t = [math.log(t) for t in TARGETS_14]

    def interp_log(frac: float) -> float:
        pos = max(0.0, min(1.0, frac)) * 13.0
        lo = int(pos)
        hi = min(13, lo + 1)
        alpha = pos - lo
        return log_t[lo] * (1.0 - alpha) + log_t[hi] * alpha

    denom = max(1, total_rounds - 1)
    cur_f = (round_no - 1) / denom
    base_log = interp_log(cur_f)
    anchor = cur_target if (cur_target and cur_target >= 100) else int(round(math.exp(base_log)))
    out = []
    for r_next in range(round_no + 1, total_rounds + 1):
        nf = (r_next - 1) / denom
        est = int(round(anchor * math.exp(interp_log(nf) - base_log)))
        out.append(max(150, est))
    return tuple(out)


def refund_for(k: dict) -> int | None:
    """Strict safe refund calculation (never sells fated, unverified, or 特权)."""
    name = k.get('name')
    if (
        k.get('fated') is not False
        or not isinstance(k.get('description'), str) or not k['description'].strip()
        or market.sale_status({'desc': k['description'], 'sellable': k.get('sellable')}) is False
        or not isinstance(name, str) or name == '特权'
        or name not in MODELED
        or type(k.get('paid')) is not int
        or not 2 <= k['paid'] <= 18
    ):
        return None
    return k['paid'] // 2


def _apply_round_growth(knowers: list[dict], scorer: CompiledScorer, grown: tuple[int, ...], kuxiu_triggered: bool) -> list[dict]:
    """Return new knower list with observed round growth applied (never mutates input)."""
    out = [dict(k) for k in knowers]
    if grown and scorer.active_grows:
        for d_pos, d in enumerate(scorer.active_grows):
            inc = grown[d_pos] * GROW_STEP[d]
            if inc:
                gname = GROW_NAMES[d]
                for k in out:
                    if k.get('name') == gname:
                        k['red'] = k.get('red', 0) + inc
    if kuxiu_triggered:
        for k in out:
            if k.get('name') == '苦修':
                k['mult'] = round(k.get('mult', 1) + 0.3, 2)
    return out


def _project_knowers(knowers: list[dict], avg_red_per_round: dict[str, float], avg_kuxiu_per_round: float, delta_rounds: int) -> list[dict]:
    """Project measured per-round growth forward by delta_rounds."""
    if delta_rounds <= 0:
        return knowers
    out = [dict(k) for k in knowers]
    for k in out:
        name = k.get('name', '')
        r_inc = avg_red_per_round.get(name, 0.0)
        if r_inc > 0:
            k['red'] = k.get('red', 0) + r_inc * delta_rounds
        if name == '苦修' and avg_kuxiu_per_round > 0:
            k['mult'] = round(k.get('mult', 1) + 0.3 * avg_kuxiu_per_round * delta_rounds, 2)
    return out


# rollout_from_state reports counts but not masks. Use the measured median
# durations there. Campaign timing uses the actual number of cards selected.
PLAY, DISCARD = 13.56, 5.31
BUY, SELL, REROLL = 5.1, 4.5, 6.5
SCREEN = 3
SYNERGIES = (
    {'同盟', '亲与爱', '血亲之冠', '同乐之冠', '同心拉格'},
    {'跳跃', '流淌之冠', '顺与从', '五月拉格'},
    {'双射之冠', '双子之冠', '孪生之冠', '二进之冠', '琥珀拉格'},
    {'默契之冠', '镜中之冠', '双料拉格'},
    {'群像', '首秀', '上流阶层', '安可', '加冕'},
    {'孤行之冠', '弃子之冠', '稳定结构', '二进之冠'},
    {'奇巧之冠', '奇数至上'},
)


@dataclass(frozen=True, slots=True)
class _Path:
    loss: float = 0.0
    extra: float = 0.0
    won: bool = False
    survived: bool = True
    one: bool = False
    coverage: float = 0.0


@dataclass(slots=True)
class _PathAcc:
    loss: float = 0.0
    extra: float = 0.0
    won: bool = False
    survived: bool = True
    one: bool = False
    coverage: float = 0.0


class _Candidate(NamedTuple):
    kind: str
    slot: int
    sold: int | None
    state: dict
    cost: int
    uses_slot: bool
    credit: int


@dataclass(frozen=True, slots=True)
class _Scenario:
    """Immutable cache keys let consecutive scans reuse identical CRN blocks."""
    role: int | None
    round_no: int
    total_rounds: int
    targets: tuple[int, ...]
    full_deck: tuple[int, ...]
    max_plays: int
    max_disc: int
    play_income: float
    disc_income: float = 0.0

    @property
    def left(self):
        return len(self.targets)

    @lru_cache(maxsize=128)
    def _get_decks(self, n_decks, salt):
        rng = random.Random(stable_seed('precision_shop_v1', self.role, self.round_no, self.total_rounds, salt))
        decks = []
        for _ in range(n_decks):
            d = list(self.full_deck)
            rng.shuffle(d)
            decks.append(tuple(d))
        return tuple(decks)

    @lru_cache(maxsize=64)
    def _horizons(self):
        # Linear quadrature over the unsampled rounds. Later shops can still
        # repair the build, so discount their contribution to today's decision.
        steps = sorted({0, min(1, self.left - 1), self.left - 1})
        if self.left > 5:
            steps.insert(2, 4)
        weights = dict.fromkeys(steps, 0.0)
        for j, step in enumerate(steps):
            prev = steps[j - 1] if j else 0
            weights[step] += .86 ** step
            for r in range(prev + 1, step):
                share = (r - prev) / (step - prev)
                weights[prev] += (1 - share) * .86 ** r
                weights[step] += share * .86 ** r
        return tuple(weights.items())

    @lru_cache(maxsize=256)
    def simulate(self, key, hand_sz, start, stop, rollout):
        """One paired observation per deck, including the cost of the first loss."""
        cards, levels, _ = key
        st = dict(knowers=[dict(id=k, name=n, red=r, blue=b, mult=m, joy=j)
                           for k, n, r, b, m, j in cards], levels=dict(levels))
        scorer = CompiledScorer(st)
        horizons = self._horizons()
        alive = list(range(stop - start))
        engines = [scorer] * len(alive)
        held = [st['knowers']] * len(alive)
        observed = [()] * len(alive)
        kuxiu_hits = [0] * len(alive)
        paths = [_PathAcc() for _ in alive]
        tail = sum(w for _, w in horizons)
        for j, (step, weight) in enumerate(horizons):
            if not alive:
                break
            tail -= weight
            salt = 101 * (step + 1) if step <= 1 else 303 + step
            decks = self._get_decks(stop, salt=salt)
            target = self.targets[step] + 1
            survivors = []
            cache = {}
            for i in alive:
                engine = engines[i]
                deck = decks[start + i]
                won, p, d, growth, score = rollout(
                    sort_codes(deck[:hand_sz]), list(deck[hand_sz:]), self.max_plays,
                    self.max_disc, target, engine, engine.slot_growth_weights())
                path = paths[i]
                extra = (self.max_plays - p - 1) * PLAY + (self.max_disc - d) * DISCARD
                path.loss += weight * extra
                if step == 0:
                    path.won = bool(won)
                    path.coverage = score / (score + target)
                    path.one = won and p == self.max_plays - 1
                    if won:
                        path.loss -= p * self.play_income + d * self.disc_income
                if not won:
                    # At fixed throughput, losing forfeits the time invested
                    # through this round plus a restart. Count that only once.
                    # Future shops make distant failures less predictive.
                    retry = 18 + (self.round_no + step + 1) * (14.2 + 1.6 * PLAY)
                    path.loss += retry / (1 + 1.35 * step) ** 1.5
                    path.loss += tail * (self.max_plays - 1) * PLAY
                    path.loss += weight * PLAY * max(0, 1 - score / target)
                    path.survived = False
                    continue
                path.extra += weight * extra
                survivors.append(i)
                if j + 1 == len(horizons) or not (scorer.active_grows or scorer.has_kuxiu):
                    continue
                kx = scorer.has_kuxiu and d >= 3
                observed[i] = add_growth(observed[i], growth)
                kuxiu_hits[i] += int(kx)
                sig = (engine, observed[i], kuxiu_hits[i], growth, kx)
                if sig not in cache:
                    ks = _apply_round_growth(held[i], scorer, growth, kx)
                    skipped = horizons[j + 1][0] - step - 1
                    if skipped:
                        rate = .85 / (j + 1)
                        red = {GROW_NAMES[dim]: rate * GROW_STEP[dim] * val
                               for dim, val in zip(scorer.active_grows, observed[i])}
                        ks = _project_knowers(ks, red, rate * kuxiu_hits[i], skipped)
                    cache[sig] = ks, CompiledScorer(dict(st, knowers=ks))
                held[i], engines[i] = cache[sig]
            alive = survivors
        return tuple(_Path(p.loss, p.extra, p.won, p.survived, p.one, p.coverage) for p in paths)


class PrecisionShop:
    """Compare action costs with discounted play time and restart risk."""

    def __init__(
        self,
        st: dict,
        money: int,
        round_no: int,
        total_rounds: int,
        *,
        role: int | None = None,
        cur_target: int | None = None,
    ):
        self.st = dict(st, enhanced=True, no_face=st.get('no_face', role == 3))
        self.money = int(money)
        self.round_no = int(round_no)
        self.total_rounds = int(total_rounds)
        self.role = role
        self.left = max(0, total_rounds - round_no)
        self.econ = economy_for_role(role)
        self.targets = project_targets(round_no, total_rounds, role, cur_target)

        # Clean base_hand (caller must pass base_hand WITHOUT 特权; safeguard >= 1)
        self.base_hand = max(1, int(st.get('base_hand', 10 if role == 5 else 8)))
        self.max_plays = max(1, int(st.get('max_plays', 3 if role == 2 else 4)))
        self.max_disc = max(0, int(st.get('max_disc', 3)))

        # Build base deck for this role once
        pool_st = dict(
            suits=st.get('suits') or ('MF' if role == 6 else 'MRSF'),
            copies=st.get('copies', 2 if role == 6 else 1),
            no_face=bool(st.get('no_face', role == 3)),
            seen=(),
        )
        self.full_deck = list(build_pool((), pool_st).cards)
        self._scenario = _Scenario(role, round_no, total_rounds, self.targets, tuple(self.full_deck),
                                   self.max_plays, self.max_disc,
                                   self._coin_value() * self.econ.remaining_play_income,
                                   self._coin_value() * self.econ.remaining_discard_income)
        self._paths = {}
        self._val_cache = {}
        self._survivors = {}

    def _get_decks(self, n_decks: int, salt: int = 0) -> list[list[int]]:
        return [list(d) for d in self._scenario._get_decks(n_decks, salt)]

    def _hand_size(self, st: dict) -> int:
        return self.base_hand + sum(1 for k in st['knowers'] if k.get('name') == '特权')

    def _state_key(self, st: dict, n_decks: int):
        ks = tuple(
            (k.get('id'), k.get('name'), k.get('red', 0), k.get('blue', 0),
             k.get('mult', 1), k.get('joy', 1))
            for k in st['knowers']
        )
        lv = tuple(sorted((h, tuple(v)) for h, v in st['levels'].items() if v))
        return (ks, lv, n_decks)

    def _simulate(self, st, start, stop):
        return self._scenario.simulate(self._state_key(st, 0), self._hand_size(st),
                                       start, stop, rollout_from_state)

    def _samples(self, st, n):
        key = self._state_key(st, 0)
        rows = self._paths.setdefault(key, [])
        # Fetch along canonical chunk stops so prefer / sell_pair / should_refresh
        # reuse identical cached prefix blocks across consecutive shop scans.
        for stop in (3, 8, 12, 28, 36):
            if len(rows) < stop <= n:
                rows.extend(self._simulate(st, len(rows), stop))
        if len(rows) < n:
            rows.extend(self._simulate(st, len(rows), n))
        return rows[:n]

    def evaluate_loadout(self, st: dict, n_decks: int = 10) -> tuple[float, float, float]:
        """Return negative projected seconds lost, next survival and coverage."""
        if not self.targets:
            return 0.0, 1.0, 1.0
        if n_decks <= 0:
            raise ValueError('n_decks must be positive')
        key = self._state_key(st, n_decks)
        if key not in self._val_cache:
            paths = self._samples(st, n_decks)
            alive = frozenset(i for i, row in enumerate(paths) if row.won)
            self._survivors[key] = alive
            self._val_cache[key] = (-sum(r.loss for r in paths) / n_decks,
                                    len(alive) / n_decks,
                                    sum(r.coverage for r in paths) / n_decks)
        return self._val_cache[key]

    def _coin_value(self):
        # A clue can finance part of a later upgrade. No resale value at the end.
        return .72 * min(1, max(0, self.left - 1) / 4) * min(1, 25 / max(1, self.money))

    def _economic_penalty(self, cost: int, uses_slot: int) -> float:
        m = self.money
        cap = self.econ.interest_cap
        lost = min(cap, m // 5) - min(cap, (m - cost) // 5) if self.econ.interest_enabled else 0
        free = self.st['slots'] - len(self.st['knowers'])
        # Filling the last slot loses the option to take a later engine,
        # especially for roles where sell_pair is unavailable.
        slot_cost = (20 if self.role == 1 else 46) * min(1, max(0, self.left - 1) / 5)
        return (cost + 2 * lost) * self._coin_value() + sum(
            slot_cost / (free - i) for i in range(uses_slot))

    def _income_bonus(self, name: str) -> float:
        if name != '白银生长':
            return 0.0
        return 4 * (self.left - 1) * self._coin_value() * .75

    def candidates(self, items: list[dict], allow_sale: bool = True):
        """Yield all legal (kind, slot, sell_index, new_st, cost, uses_slot, refund)."""
        yield from self._candidates(self.st, self.money, items, allow_sale)

    def _candidates(self, st, money, items, allow_sale):
        held_names = {k['name'] for k in st['knowers']}
        free = st['slots'] - len(st['knowers'])

        for slot, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            n = item.get('name')
            price = item.get('price')
            if not isinstance(n, str) or type(price) is not int or not 1 <= price <= 18:
                continue
            if not isinstance(item.get('desc', ''), str):
                continue
            if n in market.LAGER:
                if price > money:
                    continue
                h, b, r = market.LAGER[n]
                a, c = st['levels'].get(h, advise.BASE[h])
                new_lv = dict(st['levels'])
                new_lv[h] = [a + b, c + r]
                yield _Candidate('buy', slot, None, dict(st, levels=new_lv), price, False, 0)
            elif n in MODELED and n not in held_names:
                indices = [None] if free > 0 else (range(len(st['knowers'])) if allow_sale and free == 0 else ())
                for i in indices:
                    credit = 0 if i is None else refund_for(st['knowers'][i])
                    if credit is None or price > money + credit:
                        continue
                    remaining = [k for j, k in enumerate(st['knowers']) if j != i]
                    # Use the same effect recognition and slot eligibility as bought().
                    rated = market.rate(dict(st, knowers=remaining), n, item.get('desc') or '')
                    if not rated or not rated[1]:
                        continue
                    rec = dict(rated[1], paid=price, description=item.get('desc'), fated=market.sale_status(item) is False)
                    new_st = dict(st, knowers=remaining + [rec])
                    if i is not None:
                        ceiling = CompiledScorer(new_st).round_upper_bound(
                            self.full_deck, self._hand_size(new_st), self.max_plays, self.max_disc)
                        if not self.targets or ceiling <= self.targets[0]:
                            continue
                    yield _Candidate('buy' if i is None else 'swap', slot, i, new_st, price - credit, i is None, credit)

    def _net_gain(self, candidate, items, value_delta, second=None):
        actions = (candidate, second) if second else (candidate,)
        income = sum(self._income_bonus(items[a.slot]['name']) for a in actions)
        if candidate.sold is not None:
            income -= self._income_bonus(self.st['knowers'][candidate.sold]['name'])
        seconds = BUY * len(actions) + SELL * (candidate.sold is not None)
        penalty = self._economic_penalty(sum(a.cost for a in actions), sum(a.uses_slot for a in actions))
        return value_delta + income - seconds - penalty

    def _pairs(self, ranked, items):
        """Try both orders for complementary knowers. Swaps must come first."""
        seen = set()
        for i, (_, first) in enumerate(ranked):
            name = items[first.slot]['name']
            if i > 1 and (first.sold is not None or not any(name in g for g in SYNERGIES)):
                continue
            for second in self._candidates(first.state, self.money - first.cost, items, False):
                if first.slot == second.slot:
                    continue
                other = items[second.slot]['name']
                if not (i == 0 and len(ranked) > 1 and second.slot == ranked[1][1].slot
                        or any(name in g and other in g for g in SYNERGIES)):
                    continue
                # A Lager commutes with a knower. Keep the stronger first step.
                key = self._state_key(second.state, 0), first.sold, first.cost + second.cost
                if key not in seen:
                    seen.add(key)
                    yield first, second
                    if len(seen) == 3:
                        return

    def _safe(self, state, n, swap):
        before_all = self._survivors[self._state_key(self.st, n)]
        after_all = self._survivors[self._state_key(state, n)]
        if len(after_all) < len(before_all):
            return False
        if not swap:
            return True
        if not after_all:
            return False
        # Exclude the screening decks from the independent confirmation test.
        before = before_all.difference(range(SCREEN))
        after = after_all.difference(range(SCREEN))
        if not after or len(after) < len(before):
            return False
        if before_all == after_all:
            return True
        if len(before_all) == len(after_all):
            return False
        any_loss_all = bool(before_all - after_all)
        lost = len(before - after)
        rescued = len(after - before)
        if not any_loss_all:
            return True
        # Whenever any baseline win was lost (including in screening decks),
        # require net rescues on the independent confirmation slice at p <= 0.10.
        if rescued <= lost:
            return False
        changed = lost + rescued
        return sum(math.comb(changed, i) for i in range(lost + 1)) / 2**changed <= .10

    def _confirm(self, first, second, items, expired):
        swap = first.sold is not None
        state = (second or first).state
        first_confirmed = None
        if second and swap:
            # The caller only executes one step then re-reads the shop.
            # Never depend on a second offer to make a sale independently worthwhile.
            first_confirmed = self._confirm(first, None, items, expired)
            if first_confirmed is None:
                return None
        for n in (8, 36 if swap else 28):
            if expired():
                return None
            base, survival, cover = self.evaluate_loadout(self.st, n)
            value, _, new_cover = self.evaluate_loadout(state, n)
            net = self._net_gain(first, items, value - base, second)
            a = self._samples(self.st, n)
            b = self._samples(state, n)
            se = math.sqrt(sum((x.loss - y.loss - (value - base)) ** 2
                               for x, y in zip(a, b)) / (n * (n - 1)))
            margin = 3.0 if swap else 0.0
            # Use paired SE for pruning, not as a nominal confidence interval.
            if n == 8:
                # With no baseline win, eight decks can miss rare rescues.
                if survival == 0 and new_cover > cover + .02:
                    continue
                if net + 1.5 * se <= margin:
                    return None
                if swap or net < margin + 1.2 * se:
                    continue
            if net <= margin + (.8 if swap else .4) * se or not self._safe(state, n, swap):
                return None
            if second:
                if swap:
                    if net <= first_confirmed:
                        return None
                else:
                    first_value = self.evaluate_loadout(first.state, n)[0]
                    if not self._safe(first.state, n, False):
                        return None
                    single = self._net_gain(first, items, first_value - base)
                    if net <= single:
                        return None
            return net
        return None

    def _refresh_gain(self, price, count, allow_sale):
        if (not self.targets or type(count) is not int or count not in (0, 1)
                or type(price) is not int or not 4 <= price <= 4 + count or self.money - price < 3):
            return 0.0
        paths = self._samples(self.st, 12)
        survival = sum(p.survived for p in paths) / len(paths)
        next_s = sum(p.won for p in paths) / len(paths)
        one = sum(p.one for p in paths) / len(paths)
        excess = sum(p.extra for p in paths) / len(paths)
        if survival >= .99 and one >= .90 and excess < BUY + REROLL:
            return 0.0
        free = self.st['slots'] - len(self.st['knowers'])
        can_swap = not free and allow_sale and any(refund_for(k) for k in self.st['knowers'])
        lager_only = (free <= 0 and not can_swap)
        # Approximate the useful fraction of a new shelf. At three clues
        # only a Lager is normally affordable. Discount a second search.
        knower = .18 + .04 * min(free, 4) if free > 0 else (.14 if can_swap else 0)
        if self.role == 6 and knower > 0:
            knower *= .72  # Kulati bans EFFECTS + R/S suit crowns
        chance = (.18 + min(1, (self.money - price - 3) / 4) * knower) * (1 - .10 * count)
        risk = (1 - next_s) + (next_s - survival) / (1 + self.left * .55)
        retry = 18 + self.round_no * (14.2 + 1.6 * PLAY)
        # excess already includes step 0 extra plays; avoid double-counting (1 - one).
        upside = risk * retry + .50 * excess + .35 * (1 - one) * PLAY
        if lager_only:
            # With full slots and no swap, a reroll can only buy a single Lager,
            # which has smaller upside than adding/swapping a core knower.
            upside *= .50
        purchase = BUY + (SELL if can_swap else 0)
        return chance * (upside - purchase) - REROLL - self._economic_penalty(price, False)

    def should_refresh(self, price: int, count: int, *, allow_sale: bool = True) -> bool:
        return self._refresh_gain(price, count, allow_sale) > 0

    def choose(
        self,
        items: list[dict],
        *,
        allow_sale: bool = True,
        allow_refresh: bool = False,
        refreshes: int = 0,
        refresh_price: int | None = None,
        deadline_ms: float | None = None,
    ) -> ShopPlan:
        """Return one verified action. Default work limits depend only on state."""
        if not self.targets:
            return ShopPlan('leave', reason='no_future_round')
        start = time.perf_counter() if deadline_ms is not None else 0.0

        def expired():
            return deadline_ms is not None and (time.perf_counter() - start) * 1000 >= deadline_ms

        timeout = ShopPlan('leave', reason='deadline_hit')
        if expired():
            return timeout
        cands = list(self.candidates(items, allow_sale=allow_sale))
        best = ShopPlan('leave', reason='no_positive_offer')
        if cands:
            n = SCREEN
            base, survival, _ = self.evaluate_loadout(self.st, n)
            if expired():
                return timeout
            if all(p.survived and not p.extra for p in self._samples(self.st, n)) and all(
                    p.survived and not p.extra for p in self._samples(self.st, 8)):
                return timeout if expired() else ShopPlan('leave', reason='one_shot')
            ranked = []
            for cand in cands:
                if expired():
                    return timeout
                value = self.evaluate_loadout(cand.state, n)[0]
                ranked.append((self._net_gain(cand, items, value - base), cand))
            ranked.sort(key=lambda r: -r[0])
            finalists = [(net, c, None) for net, c in ranked[:2] if net > -2 or survival == 0]
            pairs = []
            for first, second in self._pairs(ranked, items):
                if expired():
                    return timeout
                value = self.evaluate_loadout(second.state, n)[0]
                gain = self._net_gain(first, items, value - base, second)
                if gain > max(0, ranked[0][0]):
                    pairs.append((gain, first, second))
            if pairs:
                finalists.append(max(pairs, key=lambda x: x[0]))
            if expired():
                return timeout
            for _, first, second in finalists:
                if expired():
                    return timeout
                gain = self._confirm(first, second, items, expired)
                if gain is not None and gain > best.gain:
                    reason = f'{first.kind}:{items[first.slot]["name"]}'
                    if second:
                        reason += '+' + items[second.slot]['name']
                    best = ShopPlan(first.kind, first.slot, first.sold, first.credit or None,
                                    round(gain, 4), reason)
        if expired():
            return timeout
        if best.kind == 'leave' and allow_refresh and type(refreshes) is int:
            price = 4 + refreshes if refresh_price is None else refresh_price
            gain = self._refresh_gain(price, refreshes, allow_sale)
            if expired():
                return timeout
            if gain > 0:
                return ShopPlan('reroll', gain=round(gain, 4), reason='refresh_positive')
        return best
