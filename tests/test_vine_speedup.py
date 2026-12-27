"""红藤快速连选多张牌（合成测试）。

仅合成测试：复用 tests/test_vine_receipt.py 的 Table / H0 / H1 / 点击键位，
run_activity、vine.Player、vine_recog.selection_matches、WindowRetry 均为真实实现。
倍速切换已统一使用上游模板方案 vine_speed.TableSpeed（见 tests/test_vine_speed.py）。
"""
import unittest

from src.daily_flow.modules.vine_recog import card_center_x
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from tests.test_vine_receipt import (
    DISCARD_KEY, H0, H1, PLAY_KEY, Table, select,
)

DISCARD3 = ('discard', (0, 1, 2), '弃牌', 0)
PLAY1 = ('play', (0,), '散证', 30)
PLAY5 = ('play', (0, 1, 2, 3, 4), '同族', 50)


def deselect(i):
    return ('activity_hand', (card_center_x(8, i), 780))


class RecordingTable(Table):
    """记录 after_click 的 clicked_slots / _batch_clicked，便于核对连选状态。"""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.after_click_log = []

    def make_player(self):
        player = super().make_player()
        real = player.after_click

        def after_click(state, *, clicked_slots=None):
            real(state, clicked_slots=clicked_slots)
            self.after_click_log.append(
                (state.get('selected'), clicked_slots, player._batch_clicked))
        player.after_click = after_click
        return player

    def op_labels(self):
        return [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == '当前操作']


class BatchSelectTests(unittest.TestCase):
    def test_three_card_discard_is_clicked_in_one_batch_and_submitted_once(self):
        t = RecordingTable([H0, H1], {H0: PLAY1, H1: DISCARD3})
        t.task.config['快速连选多张牌'] = True
        result = t.run()
        self.assertEqual(t.inputs, [select(0), PLAY_KEY, select(0), select(1), select(2), DISCARD_KEY])
        self.assertEqual(t.submits(), [PLAY_KEY, DISCARD_KEY])
        self.assertIn(((), (0, 1, 2), (0, 1, 2)), t.after_click_log)
        self.assertIn('连选第1、2、3张', t.op_labels())
        self.assertNotIn('选牌后', result)
        self.assertEqual(t.receipts, 1)

    def test_five_card_play_is_clicked_in_one_batch_and_submitted_once(self):
        t = RecordingTable([H0, H1], {H0: PLAY1, H1: PLAY5})
        t.task.config['快速连选多张牌'] = True
        result = t.run()
        self.assertEqual(t.inputs, [select(0), PLAY_KEY,
                                    select(0), select(1), select(2), select(3), select(4), PLAY_KEY])
        self.assertEqual(t.submits(), [PLAY_KEY, PLAY_KEY])
        self.assertIn(((), (0, 1, 2, 3, 4), (0, 1, 2, 3, 4)), t.after_click_log)
        self.assertIn('连选第1、2、3、4、5张', t.op_labels())
        self.assertNotIn('选牌后', result)

    def test_partial_dropped_click_selects_remaining_card_and_submits_once(self):
        t = DropClickTable([H0], {H0: DISCARD3}, drop_slot=2)
        t.task.config['快速连选多张牌'] = True
        result = t.run()
        self.assertEqual(t.inputs, [select(0), select(1), select(2), select(2), DISCARD_KEY])
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertIn(((), (0, 1, 2), (0, 1, 2)), t.after_click_log)
        self.assertNotIn('选牌后', result)

    def test_foreign_raised_card_is_rejected_and_never_submitted(self):
        t = ForeignRaiseTable([H0], {H0: DISCARD3})
        t.task.config['快速连选多张牌'] = True
        result = t.run()
        self.assertIn('选牌后牌面、位置或次数不一致，未提交', result)
        self.assertEqual(t.submits(), [])
        self.assertEqual(t.receipts, 0)

    def test_pre_existing_extra_card_is_cancelled_then_missing_cards_batched(self):
        def add_extra(t):
            if t.deals == 1 and t.hand_frame == 2:
                t.raised = (5,)
        t = RecordingTable([H0, H1], {H0: PLAY1, H1: DISCARD3}, fault=add_extra)
        t.task.config['快速连选多张牌'] = True
        result = t.run()
        self.assertEqual(t.inputs, [select(0), PLAY_KEY, deselect(5),
                                    select(0), select(1), select(2), DISCARD_KEY])
        self.assertEqual(t.submits(), [PLAY_KEY, DISCARD_KEY])
        self.assertIn(((), (0, 1, 2), (0, 1, 2)), t.after_click_log)
        self.assertNotIn('选牌后', result)

    def test_window_block_on_third_card_records_partial_batch_and_recovers(self):
        t = RecordingTable([H0, H1], {H0: PLAY1, H1: DISCARD3})
        t.task.config['快速连选多张牌'] = True
        state = {'lost': False}

        def lose_focus(h):
            if (not state['lost'] and h.deals == 1
                    and h.native.point == (card_center_x(8, 2), 965)):
                state['lost'] = True
                state['raised_at_loss'] = tuple(h.raised)
                state['inputs_at_loss'] = len(h.inputs)
                raise WindowTemporarilyBlocked('窗口失焦')
        t.before_click = lose_focus
        result = t.run()
        self.assertTrue(state['lost'])
        self.assertEqual(state['raised_at_loss'], (0, 1))
        self.assertEqual(state['inputs_at_loss'], 4)       # H0 的 2 次 + H1 已点的 2 张
        self.assertEqual(t.inputs, [select(0), PLAY_KEY, select(0), select(1), select(2), DISCARD_KEY])
        self.assertEqual(t.submits(), [PLAY_KEY, DISCARD_KEY])
        self.assertIn(((), (0, 1), (0, 1)), t.after_click_log)
        self.assertTrue(any(c.args[0] == '窗口遮挡复核' for c in t.task.info_set.call_args_list))
        self.assertNotIn('选牌后', result)

    def test_batch_option_false_or_omitted_keeps_one_by_one_selection(self):
        for mode in ('false', 'omitted'):
            with self.subTest(mode=mode):
                t = RecordingTable([H0], {H0: DISCARD3})
                if mode == 'false':
                    t.task.config['快速连选多张牌'] = False
                t.run()
                self.assertEqual(t.inputs, [select(0), select(1), select(2), DISCARD_KEY])
                self.assertEqual(t.submits(), [DISCARD_KEY])
                self.assertFalse(any(label.startswith('连选') for label in t.op_labels()))
                self.assertTrue(all(entry[1] is None and entry[2] is None
                                    for entry in t.after_click_log))


class DropClickTable(RecordingTable):
    """指定槽位的第一次点击已发出但未抬起牌（模拟丢点击）。"""

    def __init__(self, *args, drop_slot=2, **kw):
        super().__init__(*args, **kw)
        self.drop_slot = drop_slot
        self.dropped = False

    def click(self, key, point, guard):
        if (not self.dropped and key == 'activity_hand' and point[1] == 965
                and point[0] == card_center_x(8, self.drop_slot)):
            self.dropped = True
            self.native.point = point
            try:
                if self.before_click:
                    self.before_click(self)
                guard()
            finally:
                self.native.point = None
            self.inputs.append((key, point))
            return
        super().click(key, point, guard)


class ForeignRaiseTable(RecordingTable):
    """连选点击后额外抬起一张不在目标内的牌。"""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.foreign_added = False

    def click(self, key, point, guard):
        super().click(key, point, guard)
        if (not self.foreign_added and key == 'activity_hand' and point[1] == 965
                and point[0] == card_center_x(8, 2)):
            self.foreign_added = True
            self.raised = tuple(sorted(set(self.raised) | {5}))


if __name__ == '__main__':
    unittest.main()
