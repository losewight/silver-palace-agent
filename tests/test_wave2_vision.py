"""第 2 波视觉与抓帧管线（A3 / A4）定向回归测试。"""
import sys
import time
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None

try:
    from ok.feature.FeatureSet import FeatureSet
    from ok.util import blur as ok_blur
except Exception:
    FeatureSet = None
    ok_blur = None

from src import ocr_button, wgc_compat
from src.daily_flow import ocr
from src.tasks import FramePumpTask as pump_module
from tools import verify_release

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(ok_blur is None, '需要 ok-script')
class FramePumpWave2Tests(unittest.TestCase):
    def _make(self, *, enabled=True, visible=True, interval=1.0, last_submitted=0.0):
        stopped = SimpleNamespace(is_set=lambda: True)
        blur = ok_blur.BlurOverlayProcessor(lambda w, h: [], lambda: enabled, None, lambda: None, stopped,
                                            interval=lambda: interval)
        blur.visible = visible
        blur.last_submitted = last_submitted
        with patch.object(pump_module.FramePumpTask, '__init__', lambda task: None):
            pump = pump_module.FramePumpTask()
        executor = SimpleNamespace(blur_overlay_processor=blur, trigger_tasks=[pump],
                                   nullable_frame=lambda: object(), _last_frame_time=time.time())
        pump.__dict__.update(_executor=executor, _enabled=True, trigger_interval=0, last_trigger_time=0)
        return pump, blur, executor

    def test_respects_blur_interval_and_avoids_double_capture(self):
        pump, blur, executor = self._make(last_submitted=time.monotonic())
        self.assertFalse(pump.should_trigger())
        self.assertGreaterEqual(pump.trigger_interval, 0.05)
        self.assertLessEqual(pump.trigger_interval, 1.0)
        # 同轮刚抓过新鲜帧时 run() 不再补抓第二帧。
        calls = []
        pump.next_frame = lambda: calls.append(1)
        self.assertFalse(pump.run())
        self.assertEqual(calls, [])
        # 没有当前帧或已过时时才补抓。
        executor.nullable_frame = lambda: None
        self.assertFalse(pump.run())
        self.assertEqual(calls, [1])
        # 到期后立即返回 True 并把 interval 重置为 0。
        blur.last_submitted = time.monotonic() - 2.0
        self.assertTrue(pump.should_trigger())
        self.assertEqual(pump.trigger_interval, 0)

    def test_idle_poll_relaxed(self):
        self.assertGreaterEqual(pump_module.POLL, 0.2)


@unittest.skipIf(cv2 is None, '需要 OpenCV')
class OcrWave2Tests(unittest.TestCase):
    def test_tilt_near_edge_clamps_and_avoids_wasted_resize(self):
        frame = np.full((120, 160, 3), 80, dtype=np.uint8)
        seen = {}

        def fake_ocr(*, frame, threshold, log, screenshot):
            seen['shape'] = frame.shape
            return [SimpleNamespace(name='悬赏', x=10, y=5, width=20, height=10)]

        with patch.object(cv2, 'resize', side_effect=AssertionError('tilt 分支不应先做无用 resize')):
            words = ocr.read(frame, SimpleNamespace(ocr=fake_ocr), (5, 5, 65, 35), tilt=14, scale=1)
        self.assertEqual(seen['shape'], (30, 60, 3))
        self.assertEqual(words, [('悬赏', (25, 15))])

    def test_uid_survives_onnxocr_none_det_boxes_typeerror(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        bad_engine = SimpleNamespace(ocr=Mock(side_effect=TypeError("'NoneType' object is not iterable")))
        task = SimpleNamespace(executor=SimpleNamespace(ocr_lib=lambda name: bad_engine),
                               ocr=Mock(side_effect=AssertionError('uid 不得调用 task.ocr')))
        self.assertIsNone(ocr.uid(frame, task))
        task.ocr.assert_not_called()


class OcrButtonWave2Tests(unittest.TestCase):
    def test_checks_current_task_paused_nullable_frame_and_empty_tasks(self):
        import ok
        from ok.ui.qt.shell import diagnostics
        from ok.ui.qt.util import Alert

        for label, executor, expect in (
            ('task_paused', SimpleNamespace(paused=False, current_task=SimpleNamespace(paused=True),
                                            nullable_frame=lambda: np.full((1080, 1920, 3), 40, np.uint8),
                                            get_all_tasks=lambda: []), 'Please Start First'),
            ('no_frame_nonblocking', SimpleNamespace(paused=False, current_task=None,
                                                     nullable_frame=lambda: None,
                                                     frame=property(lambda self: (_ for _ in ()).throw(AssertionError('blocked'))),
                                                     get_all_tasks=lambda: []), '没有收到画面'),
            ('empty_tasks', SimpleNamespace(paused=False, current_task=None,
                                            nullable_frame=lambda: np.full((1080, 1920, 3), 40, np.uint8),
                                            get_all_tasks=lambda: []), '没有可用的识别任务'),
        ):
            with self.subTest(label):
                alerts = []
                from src.config import blur_area
                og = SimpleNamespace(config={'blur_area': blur_area}, global_config=None,
                                     ok=SimpleNamespace(screenshot=SimpleNamespace(screenshot_folder='')),
                                     executor=executor)
                with patch.object(ok, 'og', og), patch.object(Alert, 'alert_error', alerts.append), \
                        patch.object(diagnostics, '_tr', lambda s: s):
                    ocr_button.read_screen()
                self.assertEqual(len(alerts), 1)
                self.assertIn(expect, alerts[0])


class WgcCompatWave2Tests(unittest.TestCase):
    def test_probe_result_is_cached_per_thread_and_probe_fn(self):
        util_mod = ModuleType('ok.util')
        backend = ModuleType('ok.util.win32_window')
        backend.WINDOWS_BUILD_NUMBER = 19045
        backend.WGC_NO_BORDER_MIN_BUILD = 20348
        backend.logger = Mock()
        original = Mock(return_value=False)
        backend.windows_graphics_available = original
        util_mod.win32_window = backend
        with patch.dict(sys.modules, {'ok.util': util_mod, 'ok.util.win32_window': backend}), \
                patch.object(wgc_compat, '_probe', return_value=True) as probe:
            wgc_compat.install()
            fn = backend.windows_graphics_available
            self.assertTrue(fn())
            self.assertTrue(fn())
            self.assertEqual(probe.call_count, 1)


@unittest.skipIf(FeatureSet is None, '需要 ok-script')
class AssetsWave2Tests(unittest.TestCase):
    def test_featureset_full_process_data_succeeds_and_manifest_valid(self):
        self.assertTrue((ROOT / 'assets/hotel_marks.png').is_file())
        self.assertFalse((ROOT / 'assets/templates/sp_auto_hotel_marks_1920x1080_0_0.png').exists())
        self.assertTrue(verify_release.exempt_image('assets/hotel_marks.png'))
        self.assertIsNone(verify_release.private_reason('ok-sp/data/apps/ok-sp/working/assets/hotel_marks.png'))
        approved = verify_release.approved_templates((ROOT / 'assets/templates.sha256').read_bytes())
        self.assertEqual(len(approved), 380)
        fs = FeatureSet(False, str(ROOT / 'assets/features.json'), 0, 0,
                        template_folder=str(ROOT / 'assets/templates'))
        fs.check_size(np.zeros((1080, 1920, 3), dtype=np.uint8))
        self.assertTrue(fs.process_data())
        self.assertEqual(len(fs.feature_dict), 380)


if __name__ == '__main__':
    unittest.main()
