"""Wave 1 性能与稳定性修复单测：journal 短 TTL 缓存、combat 热路径、AttackHold 单守护线程与属性恢复。"""
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import (
    ActionJournal,
    NoPendingJournal,
    PendingOperationError,
    _bump_version,
)
from src.daily_flow.modules import combat


def _plan(module_id='training', action_id='a1'):
    return ActionPlan(module_id, action_id, 'page', 'btn', 'effect', mutating=True)


class JournalCachedCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.journal = ActionJournal(root / 'daily-pending.json', root / 'estate-pending.txt')

    def test_caches_within_ttl_and_expires_on_external_write(self):
        calls = 0
        orig = self.journal.pending_message

        def counting():
            nonlocal calls
            calls += 1
            return orig()

        with patch.object(self.journal, 'pending_message', side_effect=counting):
            self.journal.assert_clear_cached(ttl=0.2)
            self.journal.assert_clear_cached(ttl=0.2)
            self.journal.assert_clear_cached(ttl=0.2)
            self.assertEqual(calls, 1)
            # 实时 assert_clear 必须每次读盘，无视缓存。
            self.journal.assert_clear()
            self.assertEqual(calls, 2)
            # 外部写入待核文件后，TTL 到期必须重新读盘并抛错。
            self.journal.legacy_path.write_text('pending', encoding='utf8')
            time.sleep(0.22)
            with self.assertRaises(PendingOperationError):
                self.journal.assert_clear_cached(ttl=0.2)
            self.assertEqual(calls, 3)

    def test_invalidated_immediately_by_in_process_mutation(self):
        self.journal.assert_clear_cached(ttl=5.0)
        token = self.journal.begin(_plan())
        with self.assertRaises(PendingOperationError):
            self.journal.assert_clear_cached(ttl=5.0)
        self.journal.confirm(token, 'verified')
        self.journal.assert_clear_cached(ttl=5.0)
        # 任意其他实例写入也触发全局版本号失效。
        other = ActionJournal(self.journal._root, self.journal.legacy_path)
        token2 = other.begin(_plan('hotel', 'h1'))
        with self.assertRaises(PendingOperationError):
            self.journal.assert_clear_cached(ttl=5.0)
        other.withdraw_unsent(token2)
        self.journal.assert_clear_cached(ttl=5.0)

    def test_version_bump_and_errors_fail_closed(self):
        calls = 0
        orig = self.journal.pending_message

        def maybe_fail():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('disk denied')
            return orig()

        with patch.object(self.journal, 'pending_message', side_effect=maybe_fail):
            self.journal.assert_clear_cached(ttl=5.0)
            _bump_version()
            with self.assertRaises(OSError):
                self.journal.assert_clear_cached(ttl=5.0)
            # 异常不得写入缓存，下一次必须重查。
            self.journal.assert_clear_cached(ttl=5.0)
            self.assertEqual(calls, 3)

    def test_bypasses_cache_when_written_or_ttl_non_positive(self):
        self.journal.assert_clear_cached(ttl=5.0)
        with patch.object(self.journal, 'pending_message', return_value='') as pm:
            self.journal.assert_clear_cached(ttl=0)
            self.assertEqual(pm.call_count, 1)
            self.journal._writing = True
            try:
                self.journal.assert_clear_cached(ttl=5.0)
            finally:
                self.journal._writing = False
            self.assertEqual(pm.call_count, 2)
        self.assertIsNone(NoPendingJournal().assert_clear_cached())


class CombatPromptDedupTests(unittest.TestCase):
    def test_center_parry_matches_icon_only_once_at_scale_1(self):
        calls = []

        def hit(name, x, y, r, b, threshold=.90, scale=1.0):
            calls.append((name, threshold, scale))
            if name == 'combat_parry_icon' and scale == 1.0 and threshold <= .90:
                return (960, 705)
            return None

        hit.scaled = True
        self.assertTrue(combat.center_parry(hit, alone=True))
        self.assertEqual(calls, [('combat_parry_icon', .90, 1.0)])

    def test_center_dodge_uses_match_once_and_respects_alone(self):
        calls = []

        def hit(name, x, y, r, b, threshold=.90, scale=1.0):
            calls.append(('hit', name, threshold, scale))
            if name == 'combat_dodge_key' and scale == 1.0 and conf_holder[0] >= threshold:
                return (960, 705)
            if name == 'combat_dodge_text' and scale == 1.0:
                return (960, 735)
            return None

        conf_holder = [0.93]

        def match(name, x, y, r, b, threshold=.90, scale=1.0):
            calls.append(('match', name, threshold, scale))
            if name == 'combat_dodge_key' and scale == 1.0 and conf_holder[0] >= threshold:
                return (960, 705), conf_holder[0]
            return None

        hit.scaled = True
        hit.match = match
        self.assertTrue(combat.center_dodge(hit, alone=True))
        self.assertEqual(calls, [('match', 'combat_dodge_key', .80, 1.0)])

        calls.clear()
        conf_holder[0] = 0.85
        self.assertTrue(combat.center_dodge(hit, alone=True))
        self.assertEqual(calls, [
            ('match', 'combat_dodge_key', .80, 1.0),
            ('hit', 'combat_dodge_text', .60, 1.0),
        ])

        # alone=False 时必须同时看到字样，且不会走单图标直通。
        calls.clear()
        conf_holder[0] = 0.95
        self.assertTrue(combat.center_dodge(hit, alone=False))
        self.assertEqual(calls[0][0], 'hit')

    def test_frame_hit_match_checks_ambiguity_and_invalid_template(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        tpl = np.arange(20 * 20 * 3, dtype=np.uint8).reshape(20, 20, 3)
        flat = np.zeros((20, 20, 3), dtype=np.uint8)
        box = SimpleNamespace(x=950, y=695, width=20, height=20, confidence=0.92,
                              center=lambda: (960, 705))
        features = SimpleNamespace(
            check_size=lambda f: True,
            feature_exists=lambda n: True,
            feature_dict={'sp_auto_combat_dodge_key': SimpleNamespace(mat=tpl)},
            find_feature=lambda *a, **kw: [box],
        )
        hit = combat.frame_hit(frame, features)
        self.assertEqual(hit.match('combat_dodge_key', 922, 686, 998, 724, .80), ((960, 705), 0.92))

        features.find_feature = lambda *a, **kw: [box, box]
        with self.assertRaisesRegex(RuntimeError, '视觉目标存在多个匹配'):
            hit.match('combat_dodge_key', 922, 686, 998, 724, .80)

        features.feature_dict['sp_auto_combat_dodge_key'].mat = flat
        with self.assertRaisesRegex(RuntimeError, '无效视觉模板'):
            hit.match('combat_dodge_key', 922, 686, 998, 724, .80)


class CombatPatchAndMaskTests(unittest.TestCase):
    def test_patch_matches_edge_clamping_for_in_and_out_of_bounds(self):
        rng = np.random.default_rng(7)
        frame = rng.integers(0, 256, (1080, 1920, 3), dtype=np.uint8)

        def ref_patch(f, x, y, r):
            rows = np.clip(np.arange(y - r, y + r + 1), 0, 1079)
            cols = np.clip(np.arange(x - r, x + r + 1), 0, 1919)
            return f[np.ix_(rows, cols)][:, :, :3].astype(np.float32)

        for x, y, r in ((1694, 975, 68), (1805, 882, 40), (10, 5, 20), (1915, 1075, 30)):
            np.testing.assert_array_equal(combat._patch(frame, x, y, r), ref_patch(frame, x, y, r))

    def test_any_ultimate_and_skill_match_reference(self):
        import cv2
        rng = np.random.default_rng(123)
        far_y, far_x = np.ogrid[-68:69, -68:69]
        far = np.hypot(far_x, far_y)
        sector = ((np.arctan2(far_y, far_x) + np.pi) * 8 / np.pi).astype(int) % 16
        eighths = [(far[28:109, 28:109] < 27) & (sector[28:109, 28:109] // 2 == k) for k in range(8)]

        def ref_ult(frame, dx, dy):
            icon = combat._patch(frame, 1694 + dx, 975 + dy, 68)
            high, low = icon.max(2), icon.min(2)
            color = high - low

            def ring(image, a, b):
                part = (far >= a) & (far < b)
                return np.bincount(sector[part], image[part], 16) / np.bincount(sector[part], minlength=16)

            glow = float(np.percentile(ring(high, 43, 50) - ring(high, 61, 67), 20))
            vivid = float(np.percentile(ring(color, 43, 50), 20))
            white = np.count_nonzero(low[far < 30] > 180)
            return glow >= 15 and vivid >= 40 and white >= 260, glow < 10 and vivid < 60

        def ref_skill(frame, dx, dy):
            low = combat._patch(frame, 1805 + dx, 882 + dy, 40).min(2)
            f2, soft = far[28:109, 28:109], cv2.blur(low, (3, 3))
            edge = float(np.percentile(low[(f2 > 30) & (f2 < 36)], 75))
            light = float(np.sort(soft[f2 < 27])[-150:].mean())
            key = np.sort(combat._patch(frame, 1768 + dx, 898 + dy, 8).min(2), axis=None)
            letter, cap = float(key[-40:].mean()), float(key[len(key) // 2])
            stroke = sorted(float(np.sort(soft[part])[-19:].mean()) for part in eighths)[2]
            lit = light >= 180 or letter - cap >= 30 and stroke >= 1.15 * letter and stroke - edge >= 50
            return lit and edge < 170, not lit and light <= 175

        for dx, dy in ((0, 0), (60, -4), (-5, 5)):
            frame = rng.integers(0, 256, (1080, 1920, 3), dtype=np.uint8)
            self.assertEqual(combat.any_ultimate(frame, dx, dy), ref_ult(frame, dx, dy))
            self.assertEqual(combat.any_skill(frame, dx, dy), ref_skill(frame, dx, dy))
        # 亮光环 + 亮白主体场景
        bright = np.full((1080, 1920, 3), 50, dtype=np.uint8)
        cv2.circle(bright, (1694, 975), 50, (255, 180, 40), -1)
        cv2.circle(bright, (1694, 975), 25, (240, 240, 240), -1)
        cv2.circle(bright, (1805, 882), 20, (230, 230, 230), -1)
        self.assertEqual(combat.any_ultimate(bright, 0, 0), ref_ult(bright, 0, 0))
        self.assertEqual(combat.any_skill(bright, 0, 0), ref_skill(bright, 0, 0))


class AttackHoldWatchdogTests(unittest.TestCase):
    def test_single_watchdog_thread_reused_and_stopped_cleanly(self):
        events = []
        device = SimpleNamespace(
            press=lambda code: events.append(('down', code)),
            release=lambda code: events.append(('up', code)),
        )
        hold = combat.AttackHold()
        hold.seconds = 0.08
        with patch.object(combat, '_controller', return_value=lambda key: (device, 'left')):
            self.assertTrue(hold.start(object(), lambda: None))
            worker = hold._watchdog_thread
            self.assertIsNotNone(worker)
            self.assertTrue(worker.is_alive())
            for _ in range(5):
                time.sleep(0.03)
                self.assertFalse(hold.start(object(), lambda: None))
                self.assertIs(hold._watchdog_thread, worker)
            # 停止续期后自动松键。
            time.sleep(0.14)
            self.assertEqual(events, [('down', 'left'), ('up', 'left')])
            self.assertIsNone(hold.release_call)
            hold.stop()
            worker.join(timeout=1.0)
            self.assertFalse(worker.is_alive())

    def test_watchdog_releases_while_press_blocks(self):
        events = []
        released = threading.Event()

        def blocking_press(code):
            events.append('press')
            released.wait(1.0)
            events.append('returned')

        def release(code):
            events.append('release')
            released.set()

        device = SimpleNamespace(press=blocking_press, release=release)
        hold = combat.AttackHold()
        hold.seconds = 0.04
        with patch.object(combat, '_controller', return_value=lambda key: (device, 'left')):
            self.assertTrue(hold.start(object(), lambda: None))
            hold.stop()
        self.assertTrue(released.is_set())
        self.assertEqual(events, ['press', 'release', 'returned', 'release'])

    def test_watchdog_expiry_during_slow_guard_never_presses(self):
        device = Mock()
        hold = combat.AttackHold()
        hold.seconds = 0.03
        calls = [0]

        def slow_guard():
            calls[0] += 1
            if calls[0] == 2:
                time.sleep(0.08)

        with patch.object(combat, '_controller', return_value=lambda key: (device, 'left')):
            self.assertFalse(hold.start(object(), slow_guard))
            hold.stop()
        device.press.assert_not_called()
        device.release.assert_not_called()


class CombatClockAndDrawBoxesTests(unittest.TestCase):
    def test_clock_checked_once_and_single_marks_throttled(self):
        image = np.zeros((1080, 1920, 3), dtype=np.uint8)
        counts = {}
        markers = {'clock', 'objective', 'e_key', 'shift'}

        def hit(name, x, y, r, b, threshold=.90, scale=1.0):
            key = name.removeprefix('combat_')
            counts[key] = counts.get(key, 0) + 1
            if key in markers:
                return (1768, 897) if key == 'e_key' else ((x + r) // 2, (y + b) // 2)
            return None

        player = combat.Player()
        task = SimpleNamespace(config={})
        state = player.step(image, task, hit, 1.0)
        self.assertEqual(state['page'], 'combat')
        self.assertTrue(player._clock_checked)
        self.assertEqual(counts.get('clock'), 1)
        self.assertEqual(counts.get('single_active'), 1)
        self.assertEqual(counts.get('single_active_alt'), 1)

        counts.clear()
        player.step(image, task, hit, 1.1)
        self.assertEqual(counts.get('clock'), 1)
        self.assertNotIn('single_active', counts)
        self.assertNotIn('single_active_alt', counts)

        counts.clear()
        player.step(image, task, hit, 1.55)
        self.assertEqual(counts.get('single_active'), 1)
        self.assertEqual(counts.get('single_active_alt'), 1)

    def test_draw_boxes_enabled_restores_instance_attribute_and_leaves_clean_on_pending(self):
        class FakeFeatures:
            def __init__(self):
                self.check_size = lambda f: True
                self.feature_exists = lambda n: True

            def _draw_boxes_enabled(self):
                return True

        window = SimpleNamespace(hwnd=7)
        driver = SimpleNamespace(hwnd_window=window, target=7, size=(1920, 1080), check=Mock())
        features = FakeFeatures()
        original = lambda: 'custom'
        features._draw_boxes_enabled = original
        executor = SimpleNamespace(feature_set=features, method=SimpleNamespace(hwnd_window=window),
                                   check_enabled=Mock(), _last_frame_time=1.0)
        task = SimpleNamespace(
            executor=executor,
            config={combat.ATTACK: False, '总超时（秒）': 30},
            info_set=Mock(),
            sleep=Mock(),
            next_frame=lambda: SimpleNamespace(shape=(1080, 1920, 3)),
        )
        # 入口待核异常不得污染 _draw_boxes_enabled。
        with acquire_window_lease() as lease:
            with self.assertRaises(PendingOperationError):
                combat.run_combat(task, driver, lease,
                                  SimpleNamespace(assert_clear=Mock(side_effect=PendingOperationError('blocked'))))
        self.assertIs(features._draw_boxes_enabled, original)

        # 正常结束必须还原实例原属性，而非删除。
        with acquire_window_lease() as lease, patch.object(
            combat.Player, 'step', return_value={'page': 'error', 'label': 'done'}
        ), patch.object(combat, 'prompt_regions', return_value={}):
            combat.run_combat(task, driver, lease, SimpleNamespace(assert_clear=Mock()))
        self.assertIs(features._draw_boxes_enabled, original)
        self.assertIn('_draw_boxes_enabled', vars(features))

        # 没有实例属性时退出后仍保持没有实例属性。
        del features._draw_boxes_enabled
        with acquire_window_lease() as lease, patch.object(
            combat.Player, 'step', return_value={'page': 'error', 'label': 'done'}
        ), patch.object(combat, 'prompt_regions', return_value={}):
            combat.run_combat(task, driver, lease, SimpleNamespace(assert_clear=Mock()))
        self.assertNotIn('_draw_boxes_enabled', vars(features))


if __name__ == '__main__':
    unittest.main()
