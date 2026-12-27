"""大世界右上工具栏收起态（<）的主界面识别测试。"""
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import battle_mode
from src.daily_flow.key_vision import FOLD_TEMPLATE, _fold_parts, hud_fold
from src.daily_flow.modules import pc_ui
from src.daily_flow.modules.reward_types import HOME, UNKNOWN


def _synthetic_fold(bg_bgr, *, invert=False):
    frame = np.full((1080, 1920, 3), bg_bgr, np.uint8)
    path = Path(__file__).resolve().parents[1] / 'assets/templates' / FOLD_TEMPLATE
    tmpl = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    _, mask, _, _ = _fold_parts()
    alpha = cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (3, 3), 0.5)[..., None]
    fg = (255 - tmpl if invert else tmpl).astype(np.float32)
    h, w = tmpl.shape[:2]
    patch = frame[35:35+h, 1821:1821+w].astype(np.float32)
    frame[35:35+h, 1821:1821+w] = np.clip(patch * (1 - alpha) + fg * alpha, 0, 255).astype(np.uint8)
    return frame


class HudFoldTests(unittest.TestCase):
    def test_accepts_collapsed_chevron_across_backgrounds_and_resolutions(self):
        for bg in ((10, 12, 20), (235, 235, 238), (120, 115, 110), (190, 135, 80)):
            with self.subTest(bg=bg):
                frame = _synthetic_fold(bg)
                self.assertTrue(hud_fold(frame))
        small = cv2.resize(_synthetic_fold((190, 135, 80)), (1280, 720), interpolation=cv2.INTER_AREA)
        back = cv2.resize(small, (1920, 1080), interpolation=cv2.INTER_CUBIC)
        self.assertTrue(hud_fold(back))

    def test_rejects_blank_inverted_and_wrong_size_frames(self):
        self.assertFalse(hud_fold(np.zeros((1080, 1920, 3), np.uint8)))
        self.assertFalse(hud_fold(np.full((1080, 1920, 3), 255, np.uint8)))
        self.assertFalse(hud_fold(_synthetic_fold((120, 115, 110), invert=True)))
        self.assertFalse(hud_fold(np.zeros((720, 1280, 3), np.uint8)))

    def test_pc_ui_and_battle_mode_accept_fold_as_home(self):
        frame = _synthetic_fold((190, 135, 80))

        def fake_hit(_f, _feats, spec, *_a, **_kw):
            return {'sp_auto_hud_h': (335, 54), 'sp_auto_hud_tab': (1842, 1038)}.get(spec.name)

        with patch.object(pc_ui, 'unique_hit', side_effect=fake_hit), \
                patch.object(pc_ui, '_estate_home', return_value=False):
            snap = pc_ui.read_pc(frame, None, None, 'roam')
            self.assertEqual(snap.page, HOME)
            # 无收起箭头且无 Esc/Alt 时必须拒绝。
            blank = np.zeros((1080, 1920, 3), np.uint8)
            self.assertEqual(pc_ui.read_pc(blank, None, None, 'roam').page, UNKNOWN)

        def bm_hit(name, *_a, **_kw):
            return {'hud_h': (335, 54), 'hud_tab': (1842, 1038)}.get(name)

        self.assertIsNone(battle_mode.classify(bm_hit))
        self.assertEqual(battle_mode.classify(bm_hit, fold_key=lambda: hud_fold(frame)), ('world', None))
        self.assertIsNone(battle_mode.classify(bm_hit, fold_key=lambda: False))

    def test_training_reward_vision_accepts_fold_as_world(self):
        from src.daily_flow.modules.training_reward_vision import observe_reward_marker
        frame = _synthetic_fold((190, 135, 80))
        blank = np.zeros((1080, 1920, 3), np.uint8)
        hit = lambda name, *_a: (335, 54) if name == 'hud_h' else None
        self.assertEqual(observe_reward_marker(frame, hit).page, 'reward_world')
        self.assertEqual(observe_reward_marker(blank, hit).page, 'unknown')
        # 强光冲淡 H 键时，bright_key + 收起箭头也须认出大世界；无收起箭头时拒绝。
        self.assertEqual(observe_reward_marker(frame, lambda *_: None, bright_key=lambda: True).page, 'reward_world')
        self.assertEqual(observe_reward_marker(blank, lambda *_: None, bright_key=lambda: True).page, 'unknown')
        # 顶栏收起且无 H 键时仍必须拒绝。
        self.assertEqual(observe_reward_marker(frame, lambda *_: None).page, 'unknown')


if __name__ == '__main__':
    unittest.main()
