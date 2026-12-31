"""假想实验 / 长期课题离线测试：合成画面、桩任务与临时待核记录，不连接游戏、不读写真实配置。"""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import (
    ActionJournal,
    affects,
    blocks_all_inputs,
    list_pending_records,
)
from src.daily_flow.journal_parse import record_kind
from src.daily_flow.modules import thought_exp, thought_exp_vision as vision
from src.daily_flow.modules.thought_exp_fight import ThoughtExpPlayer
from src.daily_flow.modules.thought_exp_vision import (
    DEEP_REWARD_BACK,
    LOBBY_CARD_DEFAULT_CENTERS,
    PAGE_DEEP_REWARD,
    PAGE_DESK_PROMPT,
    PAGE_PREP,
    PAGE_SETTLE_WIN,
    PAGE_UNKNOWN,
    View,
    classify_page,
    find_deep_reward_claim,
    find_desk_options,
    find_lobby_unlocked_cards,
    find_todo_card_go,
    find_todo_tab,
    has_deep_reward_dot,
    is_desk_option_selected,
    is_gold_button,
    is_two_team_prep,
    parse_stage_number,
)

HAS_OK = importlib.util.find_spec('ok') is not None and importlib.util.find_spec('PySide6') is not None


def _blank():
    return np.zeros((1080, 1920, 3), dtype=np.uint8)


def _claim_frame(marker=0):
    frame = _blank()
    frame[0, 0, 0] = marker
    frame[284:316, 410:450] = (185, 225, 238)
    frame[284:316, 490:530] = (185, 225, 238)
    return frame


class _Word:
    def __init__(self, name, x=0, y=0, width=0, height=0):
        self.name = name
        self.x = x
        self.y = y
        self.width = width
        self.height = height


class _RegionOcrTask:
    def __init__(self, banner='', left=''):
        self.banner = banner
        self.left = left

    def ocr(self, frame=None, threshold=0.8, log=False, screenshot=False, **kwargs):
        shape = frame.shape[:2]
        if shape == (380, 800):
            return [_Word(self.banner)] if self.banner else []
        if shape == (120, 440):
            return [_Word(self.left)] if self.left else []
        return []


class _DeskOcrTask:
    def ocr(self, frame=None, threshold=0.8, log=False, screenshot=False, **kwargs):
        if 'x' in kwargs:
            return [
                _Word('假想实验', 1100, 520, 100, 20),
                _Word('调查', 1100, 590, 100, 20),
            ]
        shape = frame.shape[:2]
        if shape == (260, 680):
            return [_Word('假想实验')]
        if shape == (260, 180):
            return [_Word('F')]
        return []


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class _StubLease:
    def assert_valid(self):
        return None


class _StubJournal:
    def __init__(self, pending=False):
        self._record = SimpleNamespace(has_pending=lambda: pending)

    def for_module(self, module_id):
        return self._record


class _StubNative:
    def __init__(self, window, watch_path=None):
        self.hwnd_window = window
        self.target = window.hwnd
        self.size = (1920, 1080)
        self.point = None
        self.calls = []
        self.watch_path = watch_path

    def check(self):
        return None

    def activity_keys(self, keys, seconds, guard, release_when=None):
        guard()
        self.calls.append(('activity', tuple(keys)))

    def scroll(self, x, y, delta):
        self.calls.append(('scroll', x, y, delta))

    def swipe(self, x1, y1, x2, y2, duration, interval):
        self.calls.append(('swipe', x1, y1, x2, y2))

    def click_client(self, name, point, check):
        check()
        self.calls.append(('click', name, point, bool(self.watch_path and self.watch_path.exists())))


class _StubTask:
    def __init__(self, clock, config=None, frame_factory=None):
        self.clock = clock
        self.config = dict(config or {})
        self.info = {}
        self.sleeps = []
        self.ocr = None
        self.paused = False
        self.within = None
        self.executor = SimpleNamespace(
            feature_set=None,
            method=None,
            _last_frame_time=0.0,
            check_enabled=lambda **kwargs: None,
            exit_event=None,
            paused=False,
            _simple_window=None,
        )
        self.frame_factory = frame_factory or _blank
        self.reads = 0

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock.advance(seconds)

    def info_set(self, key, value):
        self.info[key] = value

    def next_frame(self):
        self.reads += 1
        self.executor._last_frame_time += 1.0
        return self.frame_factory()


class _ViewQueue:
    def __init__(self, views, repeat_last=False):
        self.views = list(views)
        self.repeat_last = repeat_last
        self.calls = 0

    def __call__(self, frame, task, hit=None):
        self.calls += 1
        if self.calls <= len(self.views):
            return self.views[self.calls - 1]
        if self.repeat_last and self.views:
            return self.views[-1]
        return View(PAGE_UNKNOWN)


class _FrameReader:
    def __init__(self, frames):
        self.frames = list(frames) or [_blank()]
        self.i = 0

    def __call__(self):
        frame = self.frames[min(self.i, len(self.frames) - 1)]
        self.i += 1
        return frame


class _ClaimTask:
    def __init__(self, clock):
        self.clock = clock
        self.executor = SimpleNamespace(feature_set=None)
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock.advance(seconds)


def _run_thought_exp(task, native, views, *, journal=None):
    queue = views if callable(views) else _ViewQueue(views, repeat_last=True)
    with patch.object(thought_exp, 'monotonic', task.clock), \
            patch.object(thought_exp, 'check_key_runtime', lambda task: None), \
            patch.object(thought_exp, 'classify_page', queue):
        result = thought_exp.run_thought_exp(task, native, _StubLease(), journal or _StubJournal())
    return result, queue


def _run_claim(task, native, journal, views, frames):
    queue = views if callable(views) else _ViewQueue(views, repeat_last=True)
    read = _FrameReader(frames)

    def guard():
        return None

    def reward_got(frame, task):
        return int(frame[0, 0, 0]) == 1

    def ocr_boxes(frame, task, left=0, top=0, right=1920, bottom=1080, **kwargs):
        return [('领取', (470, 300), (400, 284, 540, 316))]

    with patch.object(thought_exp, 'monotonic', task.clock), \
            patch.object(thought_exp, 'classify_page', queue), \
            patch.object(thought_exp, 'is_reward_got', reward_got), \
            patch.object(thought_exp, 'ocr_boxes', ocr_boxes):
        result = thought_exp._claim_deep_rewards(task, native, _StubLease(), journal, read, guard)
    return result, queue, read


class VisionTests(unittest.TestCase):
    def test_parse_stage_number(self):
        self.assertEqual(parse_stage_number('长期课题·2'), 2)
        self.assertEqual(parse_stage_number('长期课题10'), 10)
        self.assertEqual(parse_stage_number('第3假说'), 3)
        self.assertIsNone(parse_stage_number('长期课题11'))
        self.assertIsNone(parse_stage_number('100'))

    def test_is_two_team_prep(self):
        for text in ('黑箱', '队伍一', '二队', '搭档2', '搭档二'):
            with self.subTest(text=text):
                self.assertTrue(is_two_team_prep([text]))
        self.assertTrue(is_two_team_prep(['调整反应釜', '调整反应釜']))
        for text in ('搭档1', '攻克剩余时间大于60秒', '调整反应釜'):
            with self.subTest(text=text):
                self.assertFalse(is_two_team_prep([text]))

    def test_is_gold_button(self):
        gold = _blank()
        gold[284:316, 400:540] = (185, 225, 238)
        self.assertTrue(is_gold_button(gold, 400, 284, 540, 316))

        # 实机备战页白金扫光高光帧：左翼 R-B=4.9，右翼 R-B=64.6
        shimmer = _blank()
        shimmer[970:1010, 1620:1660] = (246, 251, 251)
        shimmer[970:1010, 1810:1850] = (179, 229, 244)
        self.assertTrue(is_gold_button(shimmer, 1610, 970, 1860, 1010, min_channel=105.0))

        # 实机结算页「继续挑战」渐变：右翼 B=129.6，R-B=74.6
        grad = _blank()
        grad[965:1010, 1180:1220] = (212, 237, 246)
        grad[965:1010, 1380:1420] = (130, 184, 204)
        self.assertTrue(is_gold_button(grad, 1170, 965, 1430, 1010, min_channel=105.0))

        dark = _blank()
        dark[284:316, 400:540] = (25, 25, 28)
        self.assertFalse(is_gold_button(dark, 400, 284, 540, 316))

        row1 = _blank()
        row1[284:316, 410:450] = (173, 191, 198)
        row1[284:316, 490:530] = (119, 160, 176)
        self.assertTrue(is_gold_button(row1, 400, 284, 540, 316, min_channel=105.0, min_rg_diff=12.0))
        self.assertFalse(is_gold_button(row1, 400, 284, 540, 316))

    def test_is_desk_option_selected_and_classify_snaps_row(self):
        gold = _blank()
        gold[495:507, 1010:1320] = (150, 200, 230)
        gold[553:565, 1010:1320] = (150, 200, 230)
        self.assertTrue(is_desk_option_selected(gold, 499, 561))
        # 原始文字框只有 520..540，碰不到 ±31px 吸附行的金边。
        self.assertFalse(is_desk_option_selected(gold, 520, 540))

        dark = _blank()
        dark[495:507, 1010:1320] = (25, 25, 28)
        dark[553:565, 1010:1320] = (25, 25, 28)
        self.assertFalse(is_desk_option_selected(dark, 499, 561))

        task = _DeskOcrTask()
        with patch.object(vision, 'f_prompt', lambda frame: False):
            view = classify_page(gold, task)
            self.assertEqual(view.page, PAGE_DESK_PROMPT)
            self.assertEqual(view.detail, 'dual')
            self.assertEqual(view.point, (1150, 530))
            self.assertTrue(view.selected_target)
            self.assertFalse(classify_page(dark, task).selected_target)

    def test_find_desk_options_supports_both_orders(self):
        top = ('假想实验', (1150, 530), (1100, 520, 1200, 540))
        bottom = ('调查', (1150, 600), (1100, 590, 1200, 610))
        self.assertEqual(find_desk_options([top, bottom]), ((1100, 520, 1200, 540), True))
        flipped_top = ('调查', (1150, 530), (1100, 520, 1200, 540))
        flipped_bottom = ('假想实验', (1150, 600), (1100, 590, 1200, 610))
        self.assertEqual(find_desk_options([flipped_top, flipped_bottom]), ((1100, 590, 1200, 610), True))
        self.assertEqual(find_desk_options([top]), ((1100, 520, 1200, 540), False))

    def test_todo_tab_and_card_go_target_long_term_only(self):
        self.assertEqual(find_todo_tab([('假想实验', (900, 230), (800, 200, 1000, 260)),
                                       ('历练', (600, 230), (500, 200, 700, 260))]), (900, 230))
        self.assertIsNone(find_todo_tab([('假想实验', (900, 230), (800, 200, 1000, 260))]))
        self.assertIsNone(find_todo_tab([('假想实验', (900, 230), (800, 200, 1000, 260)),
                                         ('假想实验', (1200, 230), (1100, 200, 1300, 260)),
                                         ('历练', (600, 230), (500, 200, 700, 260))]))

        longterm = ('长期课题', (800, 560), (700, 540, 900, 580))
        storm = ('头脑风暴', (800, 470), (700, 450, 900, 490))
        go_storm = ('前往', (1600, 470), (1550, 450, 1650, 490))
        go_longterm = ('前往', (1600, 560), (1550, 540, 1650, 580))
        self.assertEqual(find_todo_card_go([longterm, storm, go_storm, go_longterm]), (1600, 560))
        self.assertIsNone(find_todo_card_go([longterm, ('头脑风暴', (800, 540), (700, 520, 900, 560)),
                                             go_storm, go_longterm]))
        self.assertIsNone(find_todo_card_go([longterm, ('头脑风暴', (800, 560), (700, 540, 900, 580)),
                                             go_storm, go_longterm]))
        self.assertIsNone(find_todo_card_go([('头脑风暴', (800, 560), (700, 540, 900, 580)),
                                             ('前往', (1600, 560), (1550, 540, 1650, 580))]))
        self.assertIsNone(find_todo_card_go([longterm, go_storm]))

    def test_has_deep_reward_dot(self):
        frame = _blank()
        frame[937:949, 282:294] = (20, 30, 240)
        self.assertTrue(has_deep_reward_dot(frame))
        self.assertFalse(has_deep_reward_dot(_blank()))

    def test_find_lobby_unlocked_cards_skips_locked(self):
        frame = _blank()
        # 模拟实测偏移 +27px 布局：284（已通关 3 金星）、518（0 星暗星已解锁）、752（带锁未解锁）
        for cx in (284, 518, 752):
            frame[565:600, cx - 73:cx + 74] = 110
            frame[600:628, cx - 20:cx + 20] = 108
            frame[640:685, cx - 55:cx + 55] = 95
        # Card 4 (284): 亮金星区（暗像素占比低）
        frame[640:685, 284 - 55:284 + 55] = (120, 200, 230)
        # Card 5 (518): 3 颗暗星
        frame[650:675, 518 - 40:518 + 40] = 25
        # Card 6 (752): 锁图标高对比条纹
        frame[600:628:2, 752 - 20:752 + 20] = 240
        self.assertEqual(find_lobby_unlocked_cards(frame), [(518, 530)])

    def test_find_deep_reward_claim_picks_topmost_enabled(self):
        frame = _blank()
        for y in (400, 500):
            frame[y - 16:y + 16, 410:450] = (185, 225, 238)
            frame[y - 16:y + 16, 490:530] = (185, 225, 238)
        boxes = [
            ('领取', (470, 300), (400, 284, 540, 316)),
            ('领取', (470, 400), (400, 384, 540, 416)),
            ('领取', (470, 500), (400, 484, 540, 516)),
        ]
        self.assertEqual(find_deep_reward_claim(frame, boxes), (470, 400))
        self.assertIsNone(find_deep_reward_claim(frame, [boxes[0]]))
        self.assertIsNone(find_deep_reward_claim(_blank(), boxes))


class FightHandoffTests(unittest.TestCase):
    def test_handoff_texts_and_empty_combat_frames(self):
        player = ThoughtExpPlayer()
        frame = _blank()
        for banner, expected in (
                ('挑战成功', '看到挑战成功，已松键，交回假想实验复核'),
                ('挑战失败', '看到挑战失败，已松键，交回假想实验复核'),
                ('即将进入下一假说', '看到即将进入下一假说，已松键，交回假想实验复核')):
            with self.subTest(banner=banner):
                self.assertEqual(player.handoff(frame, _RegionOcrTask(banner=banner)), expected)
        self.assertEqual(player.handoff(frame, _RegionOcrTask(left='开启历练')),
                         '看到开启历练，已松键，交回假想实验复核')
        self.assertIsNone(player.handoff(frame, _RegionOcrTask()))
        self.assertIsNone(player.handoff(frame, _RegionOcrTask(banner='攻击')))
        self.assertIsNone(player.handoff(np.zeros((720, 1280, 3), dtype=np.uint8),
                                         _RegionOcrTask(banner='挑战成功')))


class JournalLockTests(unittest.TestCase):
    def test_thought_exp_reward_scope_is_isolated(self):
        record = {
            'module_id': 'thought_exp_reward',
            'action_id': 'claim',
            'expected_page': '深层奖励',
            'target_key': '领取',
        }
        self.assertEqual(record_kind(record), 'thought_exp_reward')
        self.assertFalse(affects('thought_exp_reward', 'training'))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            journal = ActionJournal(root / 'daily-pending.json', root / 'estate-pending.txt')
            scope = journal.for_module('thought_exp_reward')
            plan = ActionPlan('thought_exp_reward', 'claim', '深层奖励', '领取',
                              '已获得弹窗或可领按钮消失', mutating=True)
            token = scope.begin(plan)
            self.assertTrue(token.startswith('thought_exp_reward:claim:'))
            self.assertTrue(scope.has_pending())
            self.assertTrue(journal.for_module('thought_exp_reward').has_pending())

            records = list_pending_records(journal)
            rec = next(r for r in records if r.kind == 'thought_exp_reward')
            self.assertTrue(rec.archivable)
            self.assertFalse(blocks_all_inputs(rec))
            self.assertIn('深层奖励', rec.check_hint())

            self.assertFalse(journal.for_module('training').has_pending())
            self.assertFalse(journal.has_pending())


class StateMachineTests(unittest.TestCase):
    def _task_and_native(self, config=None):
        clock = _Clock()
        task = _StubTask(clock, config=config)
        window = SimpleNamespace(hwnd=7)
        task.executor.method = SimpleNamespace(hwnd_window=window)
        return task, _StubNative(window)

    def test_desk_prompt_without_selection_scrolls_and_never_presses_f(self):
        task, native = self._task_and_native()
        view = View(PAGE_DESK_PROMPT, detail='dual', point=(1150, 530), selected_target=False)
        result, _ = _run_thought_exp(task, native, [view])
        self.assertIn('书桌双选项未能切换', result)
        self.assertEqual(len([c for c in native.calls if c[0] == 'scroll']), thought_exp.DESK_SCROLL_MAX)
        self.assertNotIn(('activity', ('f',)), native.calls)
        self.assertFalse([c for c in native.calls if c[0] == 'click'])

    def test_prep_two_team_aborts_without_clicking_start(self):
        task, native = self._task_and_native()
        view = View(PAGE_PREP, stage=2, point=(1735, 990), two_team=True)
        result, _ = _run_thought_exp(task, native, [view])
        self.assertIn('双队伍/黑箱', result)
        self.assertIn('安全停止', result)
        self.assertEqual(native.calls, [])

    def test_settlement_waits_for_stable_y_then_continues(self):
        task, native = self._task_and_native(config={thought_exp.CFG_MAX_LAYERS: 2})
        views = [
            View(PAGE_SETTLE_WIN, stage=3, buttons={'继续挑战': (1300, 990)}, point=(1300, 990),
                 selected_target=True),
            View(PAGE_SETTLE_WIN, stage=3, buttons={'继续挑战': (1300, 1000)}, point=(1300, 1000),
                 selected_target=True),
            View(PAGE_SETTLE_WIN, stage=3, buttons={'继续挑战': (1300, 1000)}, point=(1300, 1000),
                 selected_target=True),
            View(PAGE_SETTLE_WIN, stage=3, buttons={'暂时离开': (1000, 1000)}, point=(1000, 1000),
                 selected_target=False),
            View(PAGE_SETTLE_WIN, stage=3, buttons={'暂时离开': (1000, 1000)}, point=(1000, 1000),
                 selected_target=False),
        ]
        queue = _ViewQueue(views)
        result, _ = _run_thought_exp(task, native, queue)
        self.assertIn('本轮通关 1 层', result)
        clicks = [c for c in native.calls if c[0] == 'click']
        self.assertEqual(clicks, [('click', 'thought_exp_continue', (1300, 1000), False)])
        self.assertEqual(queue.calls, 5)

    def test_settlement_stops_cleanly_when_max_layers_reached(self):
        task, native = self._task_and_native(config={thought_exp.CFG_MAX_LAYERS: 1})
        views = [
            View(PAGE_SETTLE_WIN, stage=3, buttons={'继续挑战': (1300, 990)}, point=(1300, 990),
                 selected_target=True),
            View(PAGE_SETTLE_WIN, stage=3, buttons={'继续挑战': (1300, 990)}, point=(1300, 990),
                 selected_target=True),
        ]
        result, _ = _run_thought_exp(task, native, views)
        self.assertIn('本轮通关 1 层', result)
        self.assertEqual(native.calls, [])

    @unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
    def test_thought_experiment_task_defaults(self):
        from src.daily_flow.failure import Kind
        from src.daily_flow.modules import combat
        from src.tasks.ThoughtExperimentTask import ThoughtExperimentTask
        task = ThoughtExperimentTask(executor=SimpleNamespace(scene=None), app=None)
        self.assertIs(task.default_config[thought_exp.CFG_CLAIM_REWARDS], False)
        self.assertEqual(task.default_config[thought_exp.CFG_MAX_LAYERS], 10)
        self.assertNotIn(combat.SINGLE, task.default_config)
        self.assertNotIn(combat.FINISH, task.default_config)
        done = task.describe('长期课题完成：本轮通关 2 层（最后关卡：4）', {}, None)
        self.assertEqual(done.kind, Kind.FINISHED)
        self.assertEqual(done.action, '无需操作')
        two = task.describe('检测到双队伍/黑箱关卡（长期课题·5），当前版本暂未实机适配，已安全停止', {}, None)
        self.assertEqual(two.kind, Kind.STOPPED)


class ClaimDeepRewardTests(unittest.TestCase):
    def _journal(self, root):
        return ActionJournal(root / 'daily-pending.json', root / 'estate-pending.txt')

    def test_claim_writes_lock_before_click_confirms_and_returns(self):
        with TemporaryDirectory() as tmp:
            journal = self._journal(Path(tmp))
            scope_path = journal.for_module(thought_exp.REWARD_SCOPE).path
            clock = _Clock()
            task = _ClaimTask(clock)
            native = _StubNative(SimpleNamespace(hwnd=7), watch_path=scope_path)
            views = [
                View(PAGE_DEEP_REWARD, point=(470, 300)),
                View(PAGE_DEEP_REWARD),
                View(PAGE_DEEP_REWARD),
                View(PAGE_DEEP_REWARD),
            ]
            frames = [_claim_frame(0), _claim_frame(1), _claim_frame(0), _claim_frame(0), _claim_frame(0)]
            result, queue, read = _run_claim(task, native, journal, views, frames)
            self.assertEqual(result, '已领取 1 档深层奖励')
            self.assertEqual(native.calls, [
                ('click', 'thought_exp_claim', (470, 300), True),
                ('click', 'thought_exp_reward_got', (960, 200), True),
                ('click', 'thought_exp_reward_back', DEEP_REWARD_BACK, False),
            ])
            self.assertFalse(scope_path.exists())
            self.assertFalse(journal.for_module(thought_exp.REWARD_SCOPE).has_pending())

    def test_claim_refuses_when_record_already_pending(self):
        with TemporaryDirectory() as tmp:
            journal = self._journal(Path(tmp))
            scope = journal.for_module(thought_exp.REWARD_SCOPE)
            plan = ActionPlan(thought_exp.REWARD_SCOPE, 'claim', '深层奖励', '领取',
                              '已获得弹窗或可领按钮消失', mutating=True)
            scope.begin(plan)
            clock = _Clock()
            task = _ClaimTask(clock)
            native = _StubNative(SimpleNamespace(hwnd=7), watch_path=scope.path)
            result, queue, read = _run_claim(task, native, journal, [], [_claim_frame(0)])
            self.assertEqual(result, '深层奖励存在待核验记录，已跳过领取')
            self.assertEqual(native.calls, [])
            self.assertEqual(queue.calls, 0)
            self.assertEqual(read.i, 0)
            self.assertTrue(scope.path.exists())
            self.assertTrue(journal.for_module(thought_exp.REWARD_SCOPE).has_pending())

    def test_claim_timeout_keeps_uncertain_lock(self):
        with TemporaryDirectory() as tmp:
            journal = self._journal(Path(tmp))
            scope_path = journal.for_module(thought_exp.REWARD_SCOPE).path
            clock = _Clock()
            task = _ClaimTask(clock)
            native = _StubNative(SimpleNamespace(hwnd=7), watch_path=scope_path)
            views = [View(PAGE_DEEP_REWARD, point=(470, 300)), View(PAGE_DEEP_REWARD)]
            frames = [_claim_frame(0)] * 100
            result, queue, read = _run_claim(task, native, journal, views, frames)
            self.assertIn('结果不明', result)
            self.assertIn('保留待核验记录', result)
            self.assertEqual([c[1] for c in native.calls], ['thought_exp_claim'])
            self.assertTrue(scope_path.exists())
            saved = json.loads(scope_path.read_text(encoding='utf-8'))
            self.assertEqual(saved['uncertain'], '未核实深层奖励到账或弹窗')
            self.assertTrue(journal.for_module(thought_exp.REWARD_SCOPE).has_pending())


if __name__ == '__main__':
    unittest.main()
