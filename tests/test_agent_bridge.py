"""Unit & integration tests for src.agent_bridge and the ok-sp MCP client."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from ok.task.exceptions import TaskDisabledException
from src.agent_bridge.catalog import get_catalog, resolve_dungeon, resolve_rate, resolve_task_name
from src.agent_bridge.config_manager import (
    apply_task_config,
    get_task_config,
    inspect_pending,
    restore_configs,
    snapshot_configs,
)
from src.agent_bridge.headless_stub import HeadlessPreview
from src.agent_bridge.plan_task import (
    AgentPlanTask,
    PLAN_ENV,
    RUN_FILE_ENV,
    _classify_non_exception_status,
)
from src.agent_bridge.runner import build_plan_file
from src.daily_flow.window_retry import INTERRUPTIONS


class AgentBridgeCatalogTests(unittest.TestCase):
    def test_aliases_resolve_canonically(self):
        self.assertEqual(resolve_task_name('一键日常'), 'DailyUnifiedTask')
        self.assertEqual(resolve_task_name('daily'), 'DailyUnifiedTask')
        self.assertEqual(resolve_task_name('刷本'), 'TrainingTask')
        self.assertEqual(resolve_task_name('红藤'), 'VineTask')
        self.assertEqual(resolve_task_name('咖啡'), 'CoffeeTask')
        self.assertEqual(resolve_task_name('旅馆'), 'HotelTask')
        with self.assertRaises(ValueError):
            resolve_task_name('不存在的任务')

    def test_dungeon_and_rate_resolution(self):
        self.assertEqual(resolve_dungeon('动机分析'), ('日常筹备', '动机分析'))
        self.assertEqual(resolve_dungeon('狼王的狩猎'), ('行装整顿', '狼王的狩猎'))
        with self.assertRaises(ValueError):
            resolve_dungeon('永恒与瞬息')  # 重案回顾不可自动开战
        self.assertEqual(resolve_rate('双倍'), '双倍（60精力）')
        self.assertEqual(resolve_rate(30), '单倍（30精力）')

    def test_catalog_contains_all_manual_tasks(self):
        cat = get_catalog()
        self.assertEqual(
            set(cat['tasks'].keys()),
            {
                'DailyUnifiedTask',
                'TrainingTask',
                'CombatTask',
                'CoffeeTask',
                'CoffeeIdleTask',
                'VineTask',
                'HotelTask',
                'BountyTask',
                'StreetHuntTask',
            },
        )

    def test_daily_and_training_catalog_live_fields(self):
        tasks = get_catalog()['tasks']
        daily = tasks['DailyUnifiedTask']['fields']
        self.assertEqual(daily['地产协助'], {'type': 'bool', 'default': False})
        self.assertEqual(daily['体力药上限（每次运行，0不用）'],
                         {'type': 'int', 'min': 0, 'max': 10, 'default': 0})
        self.assertNotIn('地产协助领奖', daily)
        self.assertNotIn('协助领完一键续派', daily)
        for key in ('红圈 F 追击', '咖啡工坊', '红藤秘弈', '希尔伯特旅馆', '自动刷狼人', '自动悬赏', '速清空闲行程'):
            with self.subTest(daily_key=key):
                self.assertEqual(daily[key], {'type': 'bool', 'default': False})
        training = tasks['TrainingTask']['fields']
        self.assertEqual(training['按培养目标选副本'], {'type': 'bool', 'default': True})
        self.assertEqual(training['仅显示当前危情等级所需材料'], {'type': 'bool', 'default': False})
        self.assertEqual(training['红圈 F 追击'], {'type': 'bool', 'default': False})
        self.assertEqual(training['体力药上限（每次运行，0不用）'],
                         {'type': 'int', 'min': 0, 'max': 10, 'default': 0})
        hotel_fields = tasks['HotelTask']['fields']
        self.assertEqual(hotel_fields['自动续打下一难度'], {'type': 'bool', 'default': False})
        vine_fields = tasks['VineTask']['fields']
        self.assertEqual(vine_fields['快速连选多张牌'], {'type': 'bool', 'default': True})
        self.assertEqual(vine_fields['自动开启二倍速'], {'type': 'bool', 'default': True})


class DailyStatusClassificationTests(unittest.TestCase):
    def test_daily_unified_report_status_mapping(self):
        cases = (('completed', 'succeeded'), ('partial', 'partial'), ('no_work', 'skipped'),
                 ('not_returned', 'failed'), ('failed', 'failed'), ('uncertain', 'failed'))
        for overall, expected in cases:
            with self.subTest(overall=overall):
                parsed = [{'path': 'report.json', 'report': {'overall_status': overall}}]
                self.assertEqual(_classify_non_exception_status('DailyUnifiedTask', {}, parsed), expected)
        self.assertEqual(_classify_non_exception_status('DailyUnifiedTask', {}, []), 'partial')
        self.assertEqual(_classify_non_exception_status(
            'DailyUnifiedTask', {'任务结果': '一键日常 · 完成 · 动作 1 / 已核验 1 · 返回主界面 是'}, []), 'succeeded')


class AgentBridgeConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'configs').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_training_shorthand_and_queue_estimate(self):
        res = apply_task_config(
            self.root,
            '历练',
            {
                'queue': [
                    {'dungeon': '动机分析', 'rounds': 2},
                    {'dungeon': '资金筹集', 'rounds': 1},
                ],
                'rate': '双倍',
                '允许消耗精力领奖': True,
                '本轮精力预算（0仅单场）': 180,
            },
            dry_run=True,
        )
        self.assertTrue(res['dry_run'])
        self.assertFalse((self.root / 'configs' / 'TrainingTask.json').exists())
        self.assertEqual(res['estimate']['mode'], 'queue')
        self.assertEqual(res['estimate']['max_energy'], 180)
        self.assertEqual(res['estimate']['max_runs'], 3)
        self.assertEqual(res['warnings'], [])
        self.assertEqual(
            res['config']['历练队列'],
            ['日常筹备 · 动机分析 · 2 场', '日常筹备 · 资金筹集 · 1 场'],
        )

        # Write for real and snapshot/restore
        apply_task_config(self.root, 'TrainingTask', {'dungeon': '动机分析', 'rate': '单倍'})
        snap = snapshot_configs(self.root, ['TrainingTask'])
        apply_task_config(self.root, 'TrainingTask', {'dungeon': '资金筹集', 'rate': '双倍'})
        self.assertEqual(get_task_config(self.root, 'TrainingTask')['config']['日常筹备'], '资金筹集')
        restore_configs(self.root, snap)
        self.assertEqual(get_task_config(self.root, 'TrainingTask')['config']['日常筹备'], '动机分析')

    def test_pending_detection_read_only(self):
        self.assertFalse(inspect_pending(self.root)['has_pending'])
        p = self.root / 'configs' / 'daily-pending.json'
        p.write_text(json.dumps({'token': 'x', 'uncertain': 'test'}), encoding='utf-8')
        info = inspect_pending(self.root)
        self.assertTrue(info['has_pending'])
        self.assertEqual(info['count'], 1)
        self.assertTrue(p.exists())

    def test_build_plan_warns_on_duplicate_training(self):
        built = build_plan_file(
            self.root,
            [
                {'task': '日常', 'overrides': {'dungeon': '动机分析', '允许消耗精力领奖': True, '本轮精力预算（0仅单场）': 60}},
                {'task': '历练', 'overrides': {'dungeon': '资金筹集', '允许消耗精力领奖': True, '本轮精力预算（0仅单场）': 60}},
            ],
        )
        self.assertTrue(any('同时开启' in w for w in built['warnings']))

    def test_headless_preview_stub(self):
        stub = HeadlessPreview()
        stub.ready.emit(None, {'ok': True})
        stub.blocked.emit('msg', 'title')
        self.assertEqual(len(stub.events), 1)
        self.assertEqual(len(stub.blocked_events), 1)


class _FakeSubTask:
    def __init__(self, name, cls_name, *, fail=None, on_run=None):
        self.name = name
        self.__class__ = type(cls_name, (_FakeSubTask,), {})
        self.config = {}
        self.info = {}
        self.running = False
        self._enabled = False
        self.start_time = 0
        self._fail = fail
        self._on_run = on_run
        self.called = 0
        self.enabled_during_run = None

    def run(self):
        self.called += 1
        self.enabled_during_run = self._enabled
        if self._on_run is not None:
            self._on_run(self)
        if self._fail is not None:
            self.info['结果'] = f'{self.name} 失败'
            raise self._fail
        self.info['结论'] = f'{self.name} 完成'


class AgentPlanTaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'configs').mkdir()
        self._old_cwd = Path.cwd()
        os.chdir(self.root)
        INTERRUPTIONS.clear()

    def tearDown(self):
        INTERRUPTIONS.clear()
        os.chdir(self._old_cwd)
        os.environ.pop(PLAN_ENV, None)
        os.environ.pop(RUN_FILE_ENV, None)
        self.tmp.cleanup()

    def _make_plan_task(self, tasks):
        task = object.__new__(AgentPlanTask)
        task.name = 'Agent 编排计划'
        task._enabled = True
        task.info = {}
        task.info_set = lambda k, v: task.info.__setitem__(k, v)
        task.log_info = lambda msg, **kw: None
        task.log_error = lambda msg, **kw: None
        interaction = SimpleNamespace(on_run=lambda: None)
        task._executor = SimpleNamespace(
            onetime_tasks=tasks,
            current_task=task,
            exit_event=threading.Event(),
            interaction=interaction,
            reset_scene=lambda: None,
            _frame=None,
            _last_frame=None,
        )
        return task

    def test_child_task_enabled_flag_is_true_during_run_and_restored(self):
        """Regression for P0 Bug 1: TaskExecutor.check_enabled() checks current_task._enabled."""
        apply_task_config(self.root, 'CoffeeTask', {'领取次数': 0})
        built = build_plan_file(
            self.root,
            [
                {'task': '日常', 'overrides': {'自动历练': False}},
                {'task': '咖啡', 'overrides': {'领取次数': 1}},
            ],
            restore_configs_after=True,
        )
        os.environ[PLAN_ENV] = built['plan_path']
        os.environ[RUN_FILE_ENV] = built['run_file']

        def check_enabled_like_ok(sub):
            if not sub._enabled:
                raise TaskDisabledException()

        t1 = _FakeSubTask('一键日常', 'DailyUnifiedTask', on_run=check_enabled_like_ok)
        t2 = _FakeSubTask('咖啡工坊', 'CoffeeTask', on_run=check_enabled_like_ok)
        plan_task = self._make_plan_task([t1, t2])
        plan_task.run()

        self.assertTrue(t1.enabled_during_run)
        self.assertTrue(t2.enabled_during_run)
        self.assertFalse(t1._enabled)
        self.assertFalse(t2._enabled)
        self.assertEqual(get_task_config(self.root, 'CoffeeTask')['config']['领取次数'], 0)
        run_rec = json.loads(Path(built['run_file']).read_text(encoding='utf-8'))
        self.assertEqual(run_rec['state'], 'succeeded')
        self.assertTrue(Path(built['run_file']).with_suffix('.backup.json').is_file())

    def test_interruptions_hard_stop_halts_even_with_continue_on_error(self):
        """Regression for P1 Bug 4: hard_stop must never continue to next step."""
        built = build_plan_file(
            self.root,
            [{'task': '日常'}, {'task': '咖啡'}],
            continue_on_error=True,
        )
        os.environ[PLAN_ENV] = built['plan_path']
        os.environ[RUN_FILE_ENV] = built['run_file']

        def trigger_hard_stop(_sub):
            INTERRUPTIONS.hard_stop = '检测到手动按键'

        t1 = _FakeSubTask('一键日常', 'DailyUnifiedTask', on_run=trigger_hard_stop)
        t2 = _FakeSubTask('咖啡工坊', 'CoffeeTask')
        plan_task = self._make_plan_task([t1, t2])
        plan_task.run()

        self.assertEqual(t1.called, 1)
        self.assertEqual(t2.called, 0)
        run_rec = json.loads(Path(built['run_file']).read_text(encoding='utf-8'))
        self.assertEqual(run_rec['steps'][0].get('hard_stop'), '检测到手动按键')

    def test_partial_daily_report_classified_as_partial(self):
        """Regression for P2 Bug 9: DailyUnifiedTask partial report must not be reported as succeeded."""
        built = build_plan_file(self.root, [{'task': '日常'}])
        os.environ[PLAN_ENV] = built['plan_path']
        os.environ[RUN_FILE_ENV] = built['run_file']

        def emit_partial_daily(_sub):
            daily_dir = self.root / 'reports' / 'daily'
            daily_dir.mkdir(parents=True, exist_ok=True)
            (daily_dir / '2026-12-25-test.json').write_text(
                json.dumps({'overall_status': 'partial', 'pending': False}),
                encoding='utf-8',
            )

        t1 = _FakeSubTask('一键日常', 'DailyUnifiedTask', on_run=emit_partial_daily)
        plan_task = self._make_plan_task([t1])
        plan_task.run()

        run_rec = json.loads(Path(built['run_file']).read_text(encoding='utf-8'))
        self.assertEqual(run_rec['steps'][0]['status'], 'partial')
        self.assertEqual(run_rec['state'], 'partial')

    def test_hotel_stop_classified_as_failed_or_partial(self):
        for room, expected in ((None, 'failed'), ('2/8', 'partial')):
            with self.subTest(room=room):
                built = build_plan_file(self.root, [{'task': '旅馆'}])
                os.environ[PLAN_ENV] = built['plan_path']
                os.environ[RUN_FILE_ENV] = built['run_file']

                def emit_stop(sub, _room=room):
                    if _room:
                        sub.info['旅馆房间'] = _room
                    sub.info['旅馆停止'] = '近门连续丢失'

                t1 = _FakeSubTask('希尔伯特旅馆（实验）', 'HotelTask', on_run=emit_stop)
                plan_task = self._make_plan_task([t1])
                plan_task.run()

                run_rec = json.loads(Path(built['run_file']).read_text(encoding='utf-8'))
                self.assertEqual(run_rec['steps'][0]['status'], expected)
                self.assertEqual(run_rec['state'], expected)

    def test_pipeline_stops_when_pending_present(self):
        (self.root / 'configs' / 'daily-pending.json').write_text('{"token":"t"}', encoding='utf-8')
        built = build_plan_file(self.root, [{'task': '日常'}])
        os.environ[PLAN_ENV] = built['plan_path']
        os.environ[RUN_FILE_ENV] = built['run_file']

        t1 = _FakeSubTask('一键日常', 'DailyUnifiedTask')
        plan_task = self._make_plan_task([t1])
        plan_task.run()

        self.assertEqual(t1.called, 0)
        run_rec = json.loads(Path(built['run_file']).read_text(encoding='utf-8'))
        self.assertEqual(run_rec['state'], 'failed')
        self.assertEqual(run_rec['steps'][0]['status'], 'blocked_pending')

    def test_archive_pending_cli_output(self):
        import contextlib
        import io
        from unittest.mock import patch
        from src.agent_bridge import runner

        pending_file = self.root / 'configs' / 'estate-pending.txt'
        pending_file.write_text('2026-12-25 23:21:30 当前可领取', encoding='utf-8')

        with patch.object(runner, 'WORKING_DIR', self.root):
            buf_no = io.StringIO()
            with contextlib.redirect_stdout(buf_no):
                rc_no = runner.main(['archive-pending', '--file', 'estate-pending.txt'])
            self.assertEqual(rc_no, 2)
            self.assertTrue(pending_file.exists())

            buf_ok = io.StringIO()
            with contextlib.redirect_stdout(buf_ok):
                rc_ok = runner.main(['archive-pending', '--file', 'estate-pending.txt', '--confirmed'])
            self.assertEqual(rc_ok, 0)
            payload = json.loads(buf_ok.getvalue())
            self.assertTrue(payload['archived'])
            self.assertEqual(payload['file_name'], 'estate-pending.txt')
            self.assertTrue(payload['archived_name'])
            self.assertTrue(payload['result_name'])
            self.assertFalse(pending_file.exists())


class NativeMcpHttpClientIntegrationTests(unittest.TestCase):
    """Regression for P1 Bug 8: test _NativeMcpHttpClient against real ok-script create_mcp_app + uvicorn."""

    def test_real_streamable_http_handshake_and_tool_calls(self):
        server_path = Path(r'%USERPROFILE%\.gemini\config\mcp_servers\ok-sp-agent\server.py')
        if not server_path.is_file():
            self.skipTest('ok-sp-agent server.py not present')

        spec = importlib.util.spec_from_file_location('oksp_agent_server_test', str(server_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        from ok.core.mcp_server import create_mcp_app
        import uvicorn

        fake_runner = SimpleNamespace(
            list_tasks=lambda: [{'task_id': 'src.tasks.DailyUnifiedTask.DailyUnifiedTask', 'name': '一键日常'}],
            screenshot=lambda: {'path': 'C:/fake.png', 'width': 1920, 'height': 1080, 'cached': False},
            reload_tasks=lambda ids=None: {'run_id': 'r1', 'state': 'succeeded'},
            run_task=lambda fp: {'run_id': 'r2', 'state': 'running'},
            run_code=lambda src: {'run_id': 'r3', 'state': 'succeeded', 'result': '42'},
            get_run_status=lambda rid: {'run_id': rid, 'state': 'succeeded', 'result': '42'},
            stop_task=lambda rid: {'run_id': rid, 'state': 'cancelled'},
        )
        exits = []
        sock = socket.create_server(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        token = 'test-secret-token-123'
        app = create_mcp_app(fake_runner, token, port, request_exit=lambda r: exits.append(r) or {'state': 'exiting', 'pid': os.getpid(), 'reason': r})
        uv = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error', access_log=False, log_config=None))
        t = threading.Thread(target=lambda: uv.run(sockets=[sock]), daemon=True)
        t.start()
        try:
            deadline = time.monotonic() + 8
            while not uv.started and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(uv.started, 'uvicorn failed to start')

            client = mod._NativeMcpHttpClient(f'http://127.0.0.1:{port}/mcp', token, timeout=10.0)
            tasks = client.call_tool('list_tasks')
            self.assertIsInstance(tasks, list)
            self.assertEqual(tasks[0]['name'], '一键日常')

            shot = client.call_tool('screenshot')
            self.assertEqual(shot['width'], 1920)

            ack = client.call_tool('exit_process', {'reason': 'unit test'})
            self.assertEqual(ack['state'], 'exiting')
            self.assertEqual(exits, ['unit test'])
        finally:
            uv.should_exit = True
            t.join(timeout=5)
            sock.close()


if __name__ == '__main__':
    unittest.main()
