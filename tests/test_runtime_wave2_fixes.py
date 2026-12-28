"""Wave 2 runtime/input/child-session 修复单测（B2 + B3）。"""
import queue
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import child_session_agent as agent_mod
from src import child_session_transport as transport
from src import child_start
from src.daily_flow import axis_keys
from src.daily_flow.window_lease import WindowLeaseManager


class WgcAndLauncherQueueTests(unittest.TestCase):
    def test_wgc_worker_coalesces_pending_frames_and_close_preempts(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        class Capture:
            def do_get_frame_wait(self, timeout):
                calls.append(len(calls) + 1)
                if len(calls) == 1:
                    started.set()
                    release.wait(2.0)
                return f'frame-{len(calls)}'

            def close(self):
                pass

        class Agent:
            window = SimpleNamespace(hwnd=1)

            def log(self, _):
                pass

        worker = agent_mod._WgcCaptureWorker(Agent(), capture_factory=lambda _w: Capture())
        results = []
        with patch.object(agent_mod, '_init_sta_apartment', return_value=lambda: None):
            t1 = threading.Thread(target=lambda: results.append(('t1', worker.capture_frame())))
            t1.start()
            self.assertTrue(started.wait(2.0))
            # 两个并发请求在第 1 帧进行时进入待抓槽，应合并为 1 次额外抓帧。
            t2 = threading.Thread(target=lambda: results.append(('t2', worker.capture_frame())))
            t3 = threading.Thread(target=lambda: results.append(('t3', worker.capture_frame())))
            t2.start()
            t3.start()
            time.sleep(0.05)
            release.set()
            for t in (t1, t2, t3):
                t.join(timeout=2.0)
                self.assertFalse(t.is_alive())
            worker.close()
        self.assertEqual(len(calls), 2)
        by_name = dict(results)
        self.assertEqual(by_name['t1'], 'frame-1')
        self.assertEqual(by_name['t2'], 'frame-2')
        self.assertEqual(by_name['t3'], 'frame-2')

    def test_wgc_worker_close_skips_queued_frame(self):
        q = agent_mod._LauncherQueue()
        r1 = queue.Queue(maxsize=1)
        r2 = queue.Queue(maxsize=1)
        r_close = queue.Queue(maxsize=1)
        q.put((False, r1, threading.Event()))
        # 单槽满时拒绝堆积。
        q.put((True, r2, threading.Event()))
        self.assertEqual(r2.get_nowait()['reason'], 'launcher control busy')
        # close 优先抢占并释放排队请求。
        q.put(('close', r_close))
        self.assertEqual(r1.get_nowait()['reason'], 'launcher worker closing')
        op, rq, _ = q.get()
        self.assertEqual(op, 'close')
        self.assertIs(rq, r_close)


class TransportSingleConnectTests(unittest.TestCase):
    def test_start_request_uses_single_connect_and_no_retry(self):
        connects = []
        exchanges = []

        class FakeClient:
            def __init__(self):
                self._lock = threading.Lock()  # 故意使用非可重入 Lock，证明不再嵌套加锁。
                self._sock = object()
                self._reader = object()
                self._agent = (12, 5000)

            def _connect(self):
                connects.append(1)

            def agent_info(self):
                return {'pid': 12, 'session': 2, 'port': 5000}

            def close(self):
                self._sock = None
                self._reader = None

        client = FakeClient()
        record = child_start.GameStart()
        req = child_start.StartRequest(record, client)

        def fake_exchange(_c, cmd, kwargs):
            exchanges.append((cmd, kwargs))
            return {'ok': True}

        with patch.object(transport, '_exchange', side_effect=fake_exchange):
            reply = req.send('launcher_start')
        self.assertEqual(reply, {'ok': True})
        self.assertEqual(len(connects), 1)
        self.assertEqual(exchanges, [('launcher_start', {})])


class RuntimeClickProbeDedupTests(unittest.TestCase):
    def test_click_client_locked_issues_only_two_probes(self):
        from src import child_session_runtime as rt
        calls = []
        probe_reply = {
            'agent_pid': 12, 'session': 2, 'window_binding': True, 'elevated': True, 'exists': True,
            'hwnd': 99, 'title': 'SilverPalace', 'width': 1920, 'height': 1080,
            'visible': True, 'iconic': False, 'foreground': True,
            'match_count': 1, 'match_hwnds': [99], 'target_matches_spec': True,
            'game_class': rt.GAME_CLASS, 'game_pid': 1234, 'game_exe': rt.GAME_EXE,
            'cursor': [100, 100], 'cursor_client': [100, 100],
            'cursor_inside': True, 'cursor_on_game': True,
            'point_clear': True, 'cursor_at_point': True, 'down': [],
            'safety_stop': False,
        }
        driver = object.__new__(rt.ChildInput)
        driver._lock = threading.RLock()
        driver._held_keys = set()
        driver._held_buttons = set()
        driver._stalled = set()
        driver._replaced = None
        driver._unclear = None
        driver._closed = False
        driver.point = None
        driver.size = (1920, 1080)
        driver.identity = rt.WindowIdentity(99, 1234, 12, 2, rt.GAME_EXE, 'SilverPalace', rt.GAME_CLASS, True)

        def fake_call(cmd, **kwargs):
            calls.append(cmd)
            if cmd == 'ok_probe':
                return dict(probe_reply)
            return {'ok': True}

        driver._call = fake_call
        with patch.object(rt.time, 'sleep', return_value=None), patch.object(rt, '_f10_pressed', return_value=False):
            self.assertTrue(driver.click_client('story_next', (100, 100), lambda: None))
        self.assertEqual(calls, ['ok_probe', 'move', 'ok_probe', 'click'])


class AxisKeysAndLeaseTests(unittest.TestCase):
    def test_hands_feed_skips_unmapped_none_key(self):
        hands = axis_keys.Hands()
        item = SimpleNamespace(
            header=SimpleNamespace(type=1, device=0),
            data=SimpleNamespace(keyboard=SimpleNamespace(key=0x41, flags=0)),
        )
        hands.feed(item, 1.0)
        self.assertNotIn(None, hands.sent)

    def test_watch_stop_joins_thread(self):
        watch = axis_keys.Watch(lambda *_: None, lambda *_: None, read=lambda _k: False)
        self.assertTrue(watch.thread.is_alive())
        watch.stop(timeout=1.0)
        self.assertFalse(watch.thread.is_alive())

    def test_watch_caches_swapbutton_metric(self):
        if axis_keys.win32api is None:
            self.skipTest('requires win32api')
        with patch.object(axis_keys.win32api, 'GetSystemMetrics', return_value=0) as sm, \
                patch.object(axis_keys.win32api, 'GetAsyncKeyState', return_value=0):
            watch = axis_keys.Watch(lambda *_: None, lambda *_: None)
            try:
                time.sleep(0.04)
            finally:
                watch.stop(timeout=1.0)
        self.assertEqual(sm.call_count, 1)

    def test_window_lease_concurrent_release_is_safe(self):
        mgr = WindowLeaseManager()
        lease = mgr.acquire()
        barrier = threading.Barrier(4)
        errors = []

        def release_once():
            try:
                barrier.wait(timeout=2.0)
                lease.release()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=release_once) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2.0)
        self.assertEqual(errors, [])
        self.assertFalse(mgr.held)


if __name__ == '__main__':
    unittest.main()
