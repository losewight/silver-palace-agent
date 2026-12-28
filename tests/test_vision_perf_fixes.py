"""第 1 波视觉与抓帧性能修复单测：resolution、template_scale、template_match。"""
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None

try:
    from ok.feature.FeatureSet import FeatureSet
except Exception:
    FeatureSet = None

import src.resolution as res
from src import template_scale
from src.daily_flow import template_match

ASSETS = Path(__file__).resolve().parents[1] / 'assets'


@unittest.skipIf(cv2 is None, '需要 OpenCV 和 NumPy')
class ResolutionPerfFixTests(unittest.TestCase):
    def setUp(self):
        res._LAST_SOURCE[0] = res.BASE

    def tearDown(self):
        res._LAST_SOURCE[0] = res.BASE

    def test_bitblt_bytes_backed_view_becomes_contiguous_exact(self):
        rng = np.random.default_rng(7)
        for w, h in ((1920, 1080), (3840, 2160), (1280, 720)):
            with self.subTest(size=(w, h)):
                raw = rng.integers(0, 255, (h, w, 4), dtype=np.uint8).tobytes()
                arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 4))
                view = arr[:, :, :3]
                self.assertFalse(view.flags.c_contiguous)
                out = res.normalize_frame(view)
                self.assertEqual(out.shape, (1080, 1920, 3))
                self.assertTrue(out.flags.c_contiguous)
                if (w, h) == res.BASE:
                    np.testing.assert_array_equal(out, view)
                else:
                    interp = cv2.INTER_AREA if w > 1920 else cv2.INTER_CUBIC
                    ref = cv2.resize(view, res.BASE, interpolation=interp)
                    if w > 1920:
                        ref = cv2.GaussianBlur(ref, (0, 0), res.SOFTEN * min(1., w / 1920 - 1))
                    np.testing.assert_array_equal(out, ref)

    def test_bitblt_cropped_view_is_handled(self):
        rng = np.random.default_rng(9)
        bgra = rng.integers(0, 255, (1440, 2560, 4), dtype=np.uint8)
        crop = bgra[180:1260, 320:2240, :3]
        self.assertFalse(crop.flags.c_contiguous)
        out = res.normalize_frame(crop)
        self.assertTrue(out.flags.c_contiguous)
        np.testing.assert_array_equal(out, crop)

    def test_double_normalize_keeps_source_size(self):
        f4k = np.random.default_rng(1).integers(0, 255, (2160, 3840, 3), dtype=np.uint8)
        norm = res.normalize_frame(f4k)
        self.assertEqual(res.source_size(), (3840, 2160))
        self.assertTrue(res.scaled_from_other_size())
        again = res.normalize_frame(norm)
        self.assertIs(again, norm)
        self.assertEqual(res.source_size(), (3840, 2160))
        self.assertTrue(res.scaled_from_other_size())
        # 同一归一帧的切片视图二次传入也不应覆写来源尺寸。
        res.normalize_frame(norm[:, :, :3])
        self.assertEqual(res.source_size(), (3840, 2160))

    def test_cross_thread_isolation_and_external_reset(self):
        f4k = np.zeros((2160, 3840, 3), dtype=np.uint8)
        f1080 = np.zeros((1080, 1920, 3), dtype=np.uint8)
        barrier = threading.Barrier(2)
        seen = {}

        def worker():
            res.normalize_frame(f1080)
            seen['worker_after_1080'] = res.source_size()
            barrier.wait()

        res.normalize_frame(f4k)
        t = threading.Thread(target=worker)
        t.start()
        barrier.wait()
        t.join()
        self.assertEqual(seen['worker_after_1080'], (1920, 1080))
        self.assertEqual(res.source_size(), (3840, 2160))
        res._LAST_SOURCE[0] = res.BASE
        self.assertEqual(res.source_size(), (1920, 1080))


@unittest.skipIf(cv2 is None or FeatureSet is None, '需要 OK 运行库和 OpenCV')
class TemplateScalePerfFixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        template_scale.install()
        cls.fs = FeatureSet(False, str(ASSETS / 'features.json'), 0, 0, template_folder=str(ASSETS / 'templates'))

    @classmethod
    def tearDownClass(cls):
        template_scale.uninstall()
        res._LAST_SOURCE[0] = res.BASE

    def setUp(self):
        with template_scale._lock:
            template_scale._learned.clear()
            template_scale._cache.clear()
        with template_match._prepared_lock:
            template_match._prepared.clear()
        res.normalize_frame(np.zeros((2160, 3840, 3), np.uint8))

    def tearDown(self):
        res._LAST_SOURCE[0] = res.BASE

    def _frame(self, name, *copies):
        path = next((ASSETS / 'templates').glob(name + '_1920x1080_*.png'))
        tpl = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
        frame = np.random.default_rng(3).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
        for scale, x, y in copies:
            emb = cv2.resize(tpl, (round(tpl.shape[1] * scale), round(tpl.shape[0] * scale)),
                             interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
            frame[y:y + emb.shape[0], x:x + emb.shape[1]] = emb
        self.fs.check_size(frame)
        return frame

    def test_pyramid_with_others_rejects_duplicates_across_scales(self):
        for name, threshold, second_pos in (
            ('sp_auto_coffee_start', 0.90, (700, 380)),
            ('sp_auto_training_confirm_text', 0.84, (900, 520)),
        ):
            for one, two in ((0.97, 1.03), (1.0, 1.025), (0.985, 1.03), (0.985, 1.025)):
                with self.subTest(name=name, scales=(one, two)):
                    with template_scale._lock:
                        template_scale._learned.clear()
                    region = (350 / 1920, 250 / 1080, 1450 / 1920, 620 / 1080)
                    spec = template_match.Feature(name, region)
                    alone = self._frame(name, (one, 400, 300))
                    self.assertIsNotNone(template_match.unique_hit(alone, self.fs, spec, threshold=threshold))
                    both = self._frame(name, (one, 400, 300), (two, *second_pos))
                    with self.assertRaisesRegex(RuntimeError, '多个匹配'):
                        template_match.unique_hit(both, self.fs, spec, threshold=threshold)

    def test_subthreshold_hit_at_one_scale_does_not_hide_target_at_other_scale(self):
        from ok.feature.Box import Box

        name = 'sp_auto_training_confirm_text'
        spec = template_match.Feature(name, (350 / 1920, 250 / 1080, 1450 / 1920, 620 / 1080))
        both = self._frame(name, (0.985, 400, 300), (1.025, 900, 520))
        # 验证 1.0 在第二个目标位置返回低于 threshold 但高于 threshold-HOPELESS 的候选后，
        # 1.02/1.025 不会被 seen_spots 吞掉而漏检重复目标。
        template_scale.uninstall()
        orig_raw = FeatureSet.find_one_feature
        sub_calls = []

        def fake_raw(fs, mat, category_name, *args, **kw):
            tpl = kw.get('template')
            ref_w = fs.feature_dict[category_name].mat.shape[1]
            tw = ref_w if tpl is None else tpl.shape[1]
            if kw.get('box') is None:
                return [Box(400, 300, 413, 34, 0.99, category_name)]
            sub_calls.append(tw)
            if tw == ref_w and kw.get('threshold', 1.0) < 0.84:
                return [Box(900, 520, 413, 34, 0.70, category_name)]
            if tw == round(ref_w * 1.02) and kw.get('threshold', 1.0) < 0.84:
                return [Box(900, 520, 413, 34, 0.76, category_name)]
            if tw == round(ref_w * 1.025) and kw.get('threshold', 0.0) >= 0.84:
                return [Box(900, 520, tw, 35, 0.93, category_name)]
            return []

        FeatureSet.find_one_feature = fake_raw
        try:
            template_scale.install()
            with patch.object(template_scale, 'active', return_value=True):
                with self.assertRaisesRegex(RuntimeError, '多个匹配'):
                    template_match.unique_hit(both, self.fs, spec, threshold=0.84)
        finally:
            template_scale.uninstall()
            FeatureSet.find_one_feature = orig_raw
            template_scale.install()
        ref_w = self.fs.feature_dict[name].mat.shape[1]
        self.assertIn(round(ref_w * 1.02), sub_calls)
        self.assertIn(round(ref_w * 1.025), sub_calls)

    def test_prepared_template_cache_reuses_and_invalidates_on_reload(self):
        raw = np.full((30, 30, 3), 50, dtype=np.uint8)
        a, cut_a = template_match._prepare_template('demo', raw, 0.95, 10)
        b, cut_b = template_match._prepare_template('demo', raw, 0.95, 10)
        self.assertIs(a, b)
        self.assertEqual(cut_a, cut_b)
        raw_reloaded = np.full((30, 30, 3), 80, dtype=np.uint8)
        c, _ = template_match._prepare_template('demo', raw_reloaded, 0.95, 10)
        self.assertIsNot(c, a)

    def test_scaled_template_and_learned_are_bounded_lru(self):
        tpl = np.zeros((20, 20, 3), dtype=np.uint8)
        for i in range(template_scale.MAX_CACHE + 25):
            template_scale.scaled_template(tpl, 0.99, name=f't{i}')
        self.assertEqual(len(template_scale._cache), template_scale.MAX_CACHE)
        for i in range(template_scale.MAX_LEARNED + 25):
            template_scale._set_learned((f'k{i}', None, False, (3840, 2160)), 1.0, float(i))
        self.assertEqual(len(template_scale._learned), template_scale.MAX_LEARNED)

    def test_suppress_draw_respects_debug_and_overlay(self):
        from ok import og
        from types import SimpleNamespace

        fake_og = SimpleNamespace(config={'screenshots_folder': 'screenshots'},
                                  app=SimpleNamespace(ok_config={'use_overlay': False}))
        with patch.object(og, 'config', fake_og.config), patch.object(og, 'app', fake_og.app):
            self.fs.debug = False
            self.assertTrue(self.fs._draw_boxes_enabled())
            with template_scale.suppress_draw():
                self.assertFalse(self.fs._draw_boxes_enabled())
                self.fs.debug = True
                self.assertTrue(self.fs._draw_boxes_enabled())
                self.fs.debug = False
                fake_og.app.ok_config['use_overlay'] = True
                self.assertTrue(self.fs._draw_boxes_enabled())
                fake_og.app.ok_config['use_overlay'] = False
            self.assertTrue(self.fs._draw_boxes_enabled())

    def test_unique_hit_emits_no_draw_boxes_in_prod_config(self):
        from ok import og
        from ok.core.events import communicate
        from types import SimpleNamespace

        name = 'sp_auto_coffee_start'
        frame = self._frame(name, (1.0, 400, 300))
        spec = template_match.Feature(name, (350 / 1920, 250 / 1080, 900 / 1920, 450 / 1080))
        fake_app = SimpleNamespace(ok_config={'use_overlay': False})
        with patch.object(og, 'config', {'screenshots_folder': 'screenshots'}), \
                patch.object(og, 'app', fake_app), \
                patch.object(communicate, 'emit_draw_box') as emit:
            self.fs.debug = False
            self.assertIsNotNone(template_match.unique_hit(frame, self.fs, spec, threshold=0.90))
            self.assertEqual(emit.call_count, 0)


if __name__ == '__main__':
    unittest.main()
