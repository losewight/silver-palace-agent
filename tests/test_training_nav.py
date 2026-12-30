from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.modules.training_nav import prepare
from src.daily_flow.modules.training_run import ALLOW, RATE, SINGLE, Scene


class TrainingNavTest(unittest.TestCase):
    def run_path(self, pages, enabled=True):
        self.sent = []
        task = SimpleNamespace(config={ALLOW:enabled, RATE:SINGLE}, sleep=lambda _: None, info_set=Mock())
        scenes = iter(pages)
        current = next(scenes)
        def send(key, point, guard):
            nonlocal current
            guard()
            self.sent.append(key)
            current = next(scenes)
        driver = SimpleNamespace(send_reward_esc=lambda check:send('esc',None,check),
                                 send_reward_point=send)
        with patch('src.daily_flow.battle_mode.ensure_simple'):
            prepare(task,driver,SimpleNamespace(assert_valid=Mock()),SimpleNamespace(assert_clear=Mock()),
                    lambda:current,lambda:None)

    def test_stable_world_or_menu_to_training(self):
        menu = Scene('menu', (559,481))
        training = Scene('list', (872,458), 240)
        self.run_path([Scene('world'),menu,Scene('roam',(669,240)),training])
        self.assertEqual(self.sent,['esc','roam_entry','training_tab'])
        self.run_path([menu,training])
        self.assertEqual(self.sent,['roam_entry'])
        self.run_path([Scene('battle')],False)
        self.assertEqual(self.sent,[])

    def test_locked_menu_skips_before_click(self):
        from src.daily_flow.modules.training_entry import TrainingSkip
        with self.assertRaisesRegex(TrainingSkip, '「待办事项」未解锁'):
            self.run_path([Scene('world'), Scene('menu')])
        self.assertEqual(self.sent, ['esc'])

    def test_not_allowed_from_menu_sends_nothing(self):
        with self.assertRaises(RuntimeError):
            self.run_path([Scene('menu',(559,481))],False)
        self.assertEqual(self.sent,[])

    def test_starts_from_training_result_exits_to_world_then_navigates(self):
        sent = []
        task = SimpleNamespace(config={ALLOW: True, RATE: SINGLE}, sleep=lambda _: None, info_set=Mock())
        menu = Scene('menu', (559, 481))
        training = Scene('list', (872, 458), 240)
        scenes = iter([Scene('result', (705, 989)), Scene('world'), menu, Scene('roam', (669, 240)), training])
        current = next(scenes)

        def send(key, point, guard):
            nonlocal current
            guard()
            sent.append(key)
            current = next(scenes)

        driver = SimpleNamespace(
            click_client=send,
            send_reward_esc=lambda check: send('esc', None, check),
            send_reward_point=send,
        )
        with patch('src.daily_flow.battle_mode.ensure_simple'):
            prepare(task, driver, SimpleNamespace(assert_valid=Mock()), SimpleNamespace(assert_clear=Mock()),
                    lambda: current, lambda: None)
        self.assertEqual(sent, ['training_result', 'esc', 'roam_entry', 'training_tab'])
