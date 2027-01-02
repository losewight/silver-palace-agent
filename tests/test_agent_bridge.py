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
from src.config import MANUAL_TASKS
from src.agent_bridge.catalog import get_catalog, resolve_dungeon, resolve_rate, resolve_task_name
from src.agent_bridge.config_manager import (
    apply_task_config,
    get_task_config,
    inspect_pending,
    read_disk_version,
    read_git_head,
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
        self.assertEqual(resolve_task_name('重案回顾'), 'WeeklyReviewTask')
        self.assertEqual(resolve_task_name('weekly'), 'WeeklyReviewTask')
        self.assertEqual(resolve_task_name('刷本'), 'TrainingTask')
        self.assertEqual(resolve_task_name('红藤'), 'VineTask')
        self.assertEqual(resolve_task_name('咖啡'), 'CoffeeTask')
        self.assertEqual(resolve_task_name('旅馆'), 'HotelTask')
        self.assertEqual(resolve_task_name('假想实验'), 'ThoughtExperimentTask')
        self.assertEqual(resolve_task_name('thoughtexp'), 'ThoughtExperimentTask')
        with self.assertRaises(ValueError):
            resolve_task_name('不存在的任务')

    def test_dungeon_and_rate_resolution(self):
        self.assertEqual(resolve_dungeon('动机分析'), ('日常筹备', '动机分析'))
        self.assertEqual(resolve_dungeon('狼王的狩猎'), ('行装整顿', '狼王的狩猎'))
        with self.assertRaises(ValueError):
            resolve_dungeon('永恒与瞬息')  # 重案回顾不可自动开战
        self.assertEqual(resolve_rate('双倍'), '双倍（60精力）')
        self.assertEqual(resolve_rate(30), '单倍（30精力）')
        self.assertEqual(resolve_rate('auto'), '自动选择')
        self.assertEqual(resolve_rate('自动'), '自动选择')

    def test_catalog_contains_all_manual_tasks(self):
        cat = get_catalog()
        expected = {cls_name for _, cls_name in MANUAL_TASKS}
        self.assertEqual(set(cat['tasks'].keys()), expected)

    def test_catalog_summary_and_single_task_are_compact(self):
        import subprocess
        import sys
        from src.agent_bridge import catalog

        # Cold summary must work from static task_registry metadata with zero task/cv2/numpy imports.
        repo_root = Path(__file__).resolve().parents[1]
        code = (
            'import json, sys; from src.agent_bridge.catalog import get_catalog; '
            's = get_catalog(summary=True); '
            'print(json.dumps({"size": len(json.dumps(s, ensure_ascii=False)), '
            '"tasks": list(s["tasks"]), '
            '"has_groups": bool(s.get("training_groups")), '
            '"task_mod": any(k.startswith("src.tasks.") for k in sys.modules), '
            '"cv2": "cv2" in sys.modules, "numpy": "numpy" in sys.modules, '
            '"pyside": "PySide6" in sys.modules, '
            '"has_config_file": "config_file" in s["tasks"]["DailyUnifiedTask"], '
            '"has_shorthand": "shorthand_keys" in s["tasks"]["DailyUnifiedTask"], '
            '"has_queue_key": "training_queue_max_items" in s}))'
        )
        proc = subprocess.run([sys.executable, '-B', '-c', code], cwd=str(repo_root),
                              capture_output=True, text=True, check=True, timeout=30)
        cold = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertLess(cold['size'], 6000)
        self.assertIn('DailyUnifiedTask', cold['tasks'])
        self.assertTrue(cold['has_groups'])
        self.assertFalse(cold['task_mod'])
        self.assertFalse(cold['cv2'])
        self.assertFalse(cold['numpy'])
        self.assertFalse(cold['pyside'])
        self.assertTrue(cold['has_config_file'])
        self.assertTrue(cold['has_shorthand'])
        self.assertFalse(cold['has_queue_key'])

        single = get_catalog(task='日常')
        self.assertEqual(single['task'], 'DailyUnifiedTask')
        self.assertIn('声望奖励', single['schema']['fields'])
        self.assertIn('成就奖励', single['schema']['fields'])
        self.assertIn('每日送礼', single['schema']['fields'])
        self.assertLess(len(json.dumps(single, ensure_ascii=False)), 8000)

        # Once cached in-process, summary enriches field_count without extra imports.
        cached_summary = catalog.get_catalog(summary=True)
        self.assertIn('field_count', cached_summary['tasks']['DailyUnifiedTask'])

    def test_catalog_cli_flags_and_non_training_skips_training_queue(self):
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parents[1]
        p_sum = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-m', 'src.agent_bridge.runner', 'catalog', '--summary'],
            cwd=str(repo_root), capture_output=True, text=True, encoding='utf-8', check=True, timeout=30,
        )
        self.assertEqual(p_sum.stdout.count('\n'), 1)  # compact single-line JSON by default
        summary = json.loads(p_sum.stdout)
        self.assertIn('DailyUnifiedTask', summary['tasks'])
        self.assertIn('hint', summary)

        p_one = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-m', 'src.agent_bridge.runner', 'catalog', '--task', 'TrainingTask', '--verbose'],
            cwd=str(repo_root), capture_output=True, text=True, encoding='utf-8', check=True, timeout=30,
        )
        one = json.loads(p_one.stdout)
        self.assertEqual(one['task'], 'TrainingTask')
        self.assertEqual(one['training_queue_max_items'], 8)
        self.assertIn('field_descriptions', one['schema'])

        # Non-training single-task lookup must not pull in training_queue.
        code = (
            'import json, sys; from src.agent_bridge.catalog import get_catalog; '
            'r = get_catalog(task="BountyTask"); '
            'print(json.dumps({"groups": r["training_groups"], '
            '"tq": "src.daily_flow.modules.training_queue" in sys.modules}))'
        )
        p_bounty = subprocess.run([sys.executable, '-B', '-c', code], cwd=str(repo_root),
                                  capture_output=True, text=True, check=True, timeout=30)
        bounty = json.loads(p_bounty.stdout.strip().splitlines()[-1])
        self.assertIsNone(bounty['groups'])
        self.assertFalse(bounty['tq'])

    def test_daily_and_training_catalog_live_fields(self):
        tasks = get_catalog()['tasks']
        daily = tasks['DailyUnifiedTask']['fields']
        self.assertEqual(daily['地产协助'], {'type': 'bool', 'default': False})
        self.assertEqual(daily['声望奖励'], {'type': 'bool', 'default': True})
        self.assertEqual(daily['成就奖励'], {'type': 'bool', 'default': True})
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
        self.assertIn('自动选择', daily['领取倍率']['options'])
        self.assertEqual(training['领取倍率']['options'], ['单倍（30精力）', '双倍（60精力）'])
        hotel_fields = tasks['HotelTask']['fields']
        self.assertEqual(hotel_fields['自动续打下一难度'], {'type': 'bool', 'default': False})
        vine_fields = tasks['VineTask']['fields']
        self.assertEqual(vine_fields['快速连选多张牌'], {'type': 'bool', 'default': True})
        self.assertEqual(vine_fields['两倍速出牌'], {'type': 'bool', 'default': True})
        coffee_idle = tasks['CoffeeIdleTask']['fields']
        self.assertIn('部分领取次数', coffee_idle)
        self.assertNotIn('领取次数', coffee_idle)
        weekly = tasks['WeeklyReviewTask']['fields']
        self.assertIn('重案回顾精力消耗', weekly)
        self.assertIn('重案回顾阶段', weekly)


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

    def test_daily_all_dungeons_and_training_auto_rate_guard(self):
        # 1. DailyUnifiedTask all_dungeons shorthand populates hidden list, enables 全部消耗 + 自动选择,
        #    and does NOT auto-enable spending unless caller explicitly passes 允许消耗精力领奖=True.
        res_no_auth = apply_task_config(self.root, 'DailyUnifiedTask', {'all_dungeons': ['英雄的道路']}, dry_run=True)
        self.assertEqual(res_no_auth['config']['历练精力消耗'], '全部消耗')
        self.assertEqual(res_no_auth['config']['领取倍率'], '自动选择')
        self.assertTrue(res_no_auth['config']['自动历练'])
        self.assertFalse(res_no_auth['config']['允许消耗精力领奖'])
        self.assertEqual(json.loads(res_no_auth['config']['_历练全部消耗清单']), [{'target': '英雄的道路'}])

        res_auth = apply_task_config(
            self.root,
            'DailyUnifiedTask',
            {'all_dungeons': ['英雄的道路'], '允许消耗精力领奖': True},
            dry_run=True,
        )
        self.assertEqual(res_auth['warnings'], [])
        self.assertIsNone(res_auth['estimate']['reason'])

        # 2. DailyUnifiedTask dungeon + rate='自动选择' auto-expands into 全部消耗
        res_auto = apply_task_config(
            self.root,
            'DailyUnifiedTask',
            {'dungeon': '英雄的道路', 'rate': '自动选择', '允许消耗精力领奖': True},
            dry_run=True,
        )
        self.assertEqual(res_auto['config']['历练精力消耗'], '全部消耗')
        self.assertEqual(json.loads(res_auto['config']['_历练全部消耗清单']), [{'target': '英雄的道路'}])
        self.assertEqual(res_auto['warnings'], [])

        # 3. TrainingTask rejects '自动选择' with an actionable hint
        with self.assertRaises(ValueError) as ctx:
            apply_task_config(self.root, 'TrainingTask', {'dungeon': '英雄的道路', 'rate': '自动选择'}, dry_run=True)
        self.assertIn('all_dungeons', str(ctx.exception))

        # 4. Intentional 自动历练=False in plan does not emit redundant 历练未启用 warning
        built = build_plan_file(
            self.root,
            [
                {'task': 'DailyUnifiedTask', 'overrides': {'自动历练': False}},
                {'task': 'TrainingTask', 'overrides': {'dungeon': '英雄的道路', 'rate': '单倍', '允许消耗精力领奖': True}},
            ],
        )
        self.assertFalse(any('历练未启用' in w for w in built['warnings']))

    def test_gather_task_catalog_aliases_and_pending_scopes(self):
        from src.agent_bridge.catalog import CANONICAL_TASKS
        from src.agent_bridge.config_manager import _TASK_PENDING_SCOPES, filter_blocking_pending
        self.assertEqual(len(CANONICAL_TASKS), 14)
        self.assertIn('GatherTask', CANONICAL_TASKS)
        self.assertIn('HerdTask', CANONICAL_TASKS)
        self.assertIn('WorkshopRouteTask', CANONICAL_TASKS)
        for alias in ('gather', 'gathertask', '自动采集', '采集'):
            self.assertEqual(resolve_task_name(alias), 'GatherTask')
        for alias in ('herd', 'herdtask', '自动刷怪', '刷怪'):
            self.assertEqual(resolve_task_name(alias), 'HerdTask')
        for alias in ('workshoproute', 'workshoproutetask', 'route', '独立跑图', '跑图'):
            self.assertEqual(resolve_task_name(alias), 'WorkshopRouteTask')
        self.assertEqual(_TASK_PENDING_SCOPES['GatherTask'], ('daily',))
        self.assertEqual(_TASK_PENDING_SCOPES['HerdTask'], ('daily',))
        self.assertEqual(_TASK_PENDING_SCOPES['WorkshopRouteTask'], ('daily',))
        self.assertEqual(_TASK_PENDING_SCOPES['VineTask'], ('vine',))
        # Archivable vine_shop record does not block VineTask (archived on new game per #618/#625),
        # whereas corrupt/unarchivable record (blocks_all_inputs=True) still blocks.
        archivable = {'has_pending': True, 'count': 1, 'records': [
            {'kind': 'vine_shop', 'blocks_all_inputs': False, 'file_name': 'daily-pending-vine-shop.json'}]}
        self.assertFalse(filter_blocking_pending(archivable, ['VineTask'])['has_pending'])
        corrupt = {'has_pending': True, 'count': 1, 'records': [
            {'kind': 'vine_shop', 'blocks_all_inputs': True, 'file_name': 'daily-pending-vine-shop.json'}]}
        self.assertTrue(filter_blocking_pending(corrupt, ['VineTask'])['has_pending'])

    def test_dungeon_shorthands_disable_goal_unless_explicitly_set(self):
        # Default shorthand overrides GOAL=True -> False so explicit dungeon/all_dungeons actually runs.
        res_all = apply_task_config(self.root, 'DailyUnifiedTask', {'all_dungeons': ['英雄的道路']}, dry_run=True)
        self.assertFalse(res_all['config']['按培养目标选副本'])
        res_all_explicit = apply_task_config(
            self.root, 'DailyUnifiedTask', {'all_dungeons': ['英雄的道路'], '按培养目标选副本': True}, dry_run=True)
        self.assertTrue(res_all_explicit['config']['按培养目标选副本'])

        for task_name in ('DailyUnifiedTask', 'TrainingTask'):
            with self.subTest(task=task_name):
                res = apply_task_config(self.root, task_name, {'dungeon': '英雄的道路'}, dry_run=True)
                self.assertFalse(res['config']['按培养目标选副本'])
                res_exp = apply_task_config(
                    self.root, task_name, {'dungeon': '英雄的道路', '按培养目标选副本': True}, dry_run=True)
                self.assertTrue(res_exp['config']['按培养目标选副本'])

    def test_register_agent_plan_title_entry_updates_child_title(self):
        from src import child_title
        from src.agent_bridge.runner import _register_agent_plan_title_entry
        original = child_title.TITLE_ENTRY_TASKS
        child_title.TITLE_ENTRY_TASKS = tuple(m for m in original if m != 'src.agent_bridge.plan_task')
        self.addCleanup(setattr, child_title, 'TITLE_ENTRY_TASKS', original)
        dummy = object.__new__(AgentPlanTask)
        self.assertFalse(child_title._task_needs_title_entry(dummy))
        _register_agent_plan_title_entry()
        self.assertIn('src.agent_bridge.plan_task', child_title.TITLE_ENTRY_TASKS)
        self.assertTrue(child_title._task_needs_title_entry(dummy))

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

    def test_config_set_json_file_and_stdin(self):
        import contextlib
        import io
        from unittest.mock import patch
        from src.agent_bridge import runner

        payload_file = self.root / 'updates.json'
        payload_file.write_text(json.dumps({'声望奖励': False, '成就奖励': True}, ensure_ascii=False), encoding='utf-8')
        with patch.object(runner, 'WORKING_DIR', self.root):
            buf_file = io.StringIO()
            with contextlib.redirect_stdout(buf_file):
                rc = runner.main(['config-set', '--task', 'DailyUnifiedTask', '--json-file', str(payload_file), '--dry-run'])
            self.assertEqual(rc, 0)
            res = json.loads(buf_file.getvalue())
            self.assertNotIn('config', res)
            self.assertFalse(res['diff']['声望奖励']['after'])
            self.assertTrue(res['diff']['成就奖励']['after'])

            buf_stdin = io.StringIO()
            fake_stdin = SimpleNamespace(buffer=io.BytesIO(json.dumps({'声望奖励': True}, ensure_ascii=False).encode('utf-8')))
            with patch.object(runner.sys, 'stdin', fake_stdin), contextlib.redirect_stdout(buf_stdin):
                rc2 = runner.main(['config-set', '--task', 'DailyUnifiedTask', '--json', '-', '--dry-run'])
            self.assertEqual(rc2, 0)
            res2 = json.loads(buf_stdin.getvalue())
            # CLI config-set omits full merged 'config' by default for token efficiency.
            self.assertNotIn('config', res2)
            self.assertEqual(res2['diff']['声望奖励']['after'], True)
            self.assertEqual(buf_stdin.getvalue().count('\n'), 1)

            # Opt-in --include-config restores full merged config payload.
            buf_inc = io.StringIO()
            with contextlib.redirect_stdout(buf_inc):
                rc3 = runner.main(['config-set', '--task', 'DailyUnifiedTask', '--json-file', str(payload_file), '--dry-run', '--include-config'])
            self.assertEqual(rc3, 0)
            self.assertFalse(json.loads(buf_inc.getvalue())['config']['声望奖励'])

            # CLI --no-estimate skips estimate computation and avoids training_queue/cv2 import.
            buf_get = io.StringIO()
            with contextlib.redirect_stdout(buf_get):
                rc4 = runner.main(['config-get', '--task', 'TrainingTask', '--no-estimate'])
            self.assertEqual(rc4, 0)
            got = json.loads(buf_get.getvalue())
            self.assertNotIn('estimate', got)

            buf_pretty = io.StringIO()
            with contextlib.redirect_stdout(buf_pretty):
                rc5 = runner.main(['--pretty', 'config-get', '--task', 'TrainingTask', '--no-estimate'])
            self.assertEqual(rc5, 0)
            self.assertGreater(buf_pretty.getvalue().count('\n'), 1)

    def test_config_get_no_estimate_skips_cv2_and_numpy(self):
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parents[1]
        code = (
            'import json, sys; from pathlib import Path; '
            'from src.agent_bridge.config_manager import get_task_config; '
            'r = get_task_config(Path("."), None, include_estimate=False); '
            'print(json.dumps({"has_est": any("estimate" in v for v in r.values()), '
            '"cv2": "cv2" in sys.modules, "numpy": "numpy" in sys.modules, '
            '"tq": "src.daily_flow.modules.training_queue" in sys.modules}))'
        )
        proc = subprocess.run([sys.executable, '-B', '-c', code], cwd=str(repo_root),
                              capture_output=True, text=True, check=True, timeout=30)
        loaded = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(loaded, {'has_est': False, 'cv2': False, 'numpy': False, 'tq': False})

    def test_discover_local_mcp_servers_and_list_oksp_processes(self):
        from unittest.mock import patch
        from src.agent_bridge.config_manager import discover_local_mcp_servers, list_oksp_processes

        # Empty dir returns [] without importing ok/cv2.
        self.assertEqual(discover_local_mcp_servers([self.root]), [])

        conns = self.root / 'logs' / 'mcp' / 'connections'
        conns.mkdir(parents=True)
        conn_file = conns / 'live.json'
        conn_file.write_text(json.dumps({
            'url': 'http://127.0.0.1:18765/mcp',
            'pid': os.getpid(),
            'token': 'unit-test-token',
            'process_start_time': 12345.0,
        }), encoding='utf-8')
        bad_file = conns / 'bad.json'
        bad_file.write_text(json.dumps({
            'url': 'http://example.com:80/mcp',
            'pid': os.getpid(),
            'token': 'bad',
        }), encoding='utf-8')

        fake_conn = SimpleNamespace(status='LISTEN', laddr=SimpleNamespace(ip='127.0.0.1', port=18765))

        class FakeProc:
            def __init__(self, _pid):
                pass

            def create_time(self):
                return 12345.0

            def net_connections(self, kind='tcp'):
                return [fake_conn]

        with patch('psutil.Process', FakeProc), patch('psutil.CONN_LISTEN', 'LISTEN'):
            found = discover_local_mcp_servers([self.root])
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['url'], 'http://127.0.0.1:18765/mcp')
        self.assertEqual(found[0]['pid'], os.getpid())
        self.assertEqual(found[0]['connection_file'], str(conn_file))

        class FakeIterProc:
            def __init__(self, pid, name, cmdline):
                self.info = {'pid': pid, 'name': name}
                self._cmdline = cmdline

            def cmdline(self):
                return self._cmdline

        procs = [
            FakeIterProc(100, 'SilverPalaceClient-Win64-Shipping.exe', ['game.exe']),
            FakeIterProc(200, 'pythonw.exe', ['pythonw.exe', r'D:\ok-sp\src\agent_bridge\runner.py', 'run-plan']),
            FakeIterProc(300, 'python.exe', ['python.exe', r'D:\ok-sp\src\agent_bridge\runner.py', 'status']),
        ]
        with patch('psutil.process_iter', return_value=procs):
            oksp = list_oksp_processes()
        self.assertEqual([p['pid'] for p in oksp], [200])

    def test_build_plan_file_initial_state_and_update_run_meta(self):
        from src.agent_bridge.runner import update_run_meta

        built = build_plan_file(
            self.root,
            [{'task': '咖啡'}],
            initial_pid=4242,
            initial_state='launching',
            initial_summary='launching test',
        )
        run_file = Path(built['run_file'])
        rec = json.loads(run_file.read_text(encoding='utf-8'))
        self.assertEqual(rec['pid'], 4242)
        self.assertEqual(rec['state'], 'launching')
        self.assertEqual(rec['summary'], 'launching test')
        update_run_meta(run_file, {'state': 'connecting'})
        self.assertEqual(json.loads(run_file.read_text(encoding='utf-8'))['state'], 'connecting')

    def test_plan_task_post_step_checks_pending_once(self):
        from unittest.mock import patch
        from src.agent_bridge import config_manager as cm, plan_task as pt

        built = build_plan_file(self.root, [{'task': '日常'}])
        os.environ[PLAN_ENV] = built['plan_path']
        os.environ[RUN_FILE_ENV] = built['run_file']

        t1 = _FakeSubTask('一键日常', 'DailyUnifiedTask')
        task = self._make_plan_task([t1])
        calls = []
        real_inspect = cm.inspect_pending

        def spy_inspect(root):
            calls.append(root)
            return real_inspect(root)

        with patch.object(cm, 'inspect_pending', side_effect=spy_inspect), \
                patch.object(pt, 'inspect_pending', side_effect=spy_inspect):
            task.run()
        # Once before step 1 (via _blocking_pending) + once after step 1 (reused via filter_blocking_pending).
        self.assertEqual(len(calls), 2)

    def test_final_screenshot_saved_and_uid_blurred(self):
        import numpy as np

        frame = np.full((1080, 1920, 3), 120, dtype=np.uint8)
        frame[1050:1070, 40:200] = (0, 255, 0)  # bright UID marker inside blur_area
        frame[1050:1070, 40:120] = (255, 0, 0)  # high-contrast edge to verify blur changes pixels
        built = build_plan_file(self.root, [{'task': '日常'}])
        os.environ[PLAN_ENV] = built['plan_path']
        os.environ[RUN_FILE_ENV] = built['run_file']

        t1 = _FakeSubTask('一键日常', 'DailyUnifiedTask')
        plan_task = self._make_plan_task([t1])
        plan_task._executor.get_frame_snapshot = lambda: (frame, time.monotonic())
        plan_task.run()

        run_rec = json.loads(Path(built['run_file']).read_text(encoding='utf-8'))
        self.assertTrue(run_rec.get('created_at'))
        final_path = Path(run_rec['final_screenshot'])
        self.assertTrue(final_path.is_file())
        self.assertEqual(final_path.suffix, '.webp')
        import cv2
        saved = cv2.imdecode(np.frombuffer(final_path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(saved.shape, (720, 1280, 3))
        # Boundary pixel inside blurred & downscaled UID box must be blended rather than pure red/green
        self.assertNotEqual(tuple(int(v) for v in saved[706, 80]), (0, 255, 0))
        self.assertNotEqual(tuple(int(v) for v in saved[706, 79]), (255, 0, 0))

    def test_stale_readers(self):
        repo_root = Path(__file__).resolve().parents[1]
        self.assertTrue(read_disk_version(repo_root))
        self.assertTrue(read_git_head(repo_root))

    def test_import_agent_bridge_skips_cv2_and_numpy(self):
        import subprocess
        import sys
        repo_root = Path(__file__).resolve().parents[1]
        code = (
            'import json, sys, src.agent_bridge, src.agent_bridge.dev_client; '
            'print(json.dumps({"cv2": "cv2" in sys.modules, "numpy": "numpy" in sys.modules, "PIL": "PIL" in sys.modules}))'
        )
        proc = subprocess.run([sys.executable, '-B', '-c', code], cwd=str(repo_root),
                              capture_output=True, text=True, check=True, timeout=30)
        loaded = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(loaded, {'cv2': False, 'numpy': False, 'PIL': False})

    def test_process_scan_reads_cmdline_only_for_python_and_launcher(self):
        from unittest.mock import patch
        from src.agent_bridge.config_manager import _inspect_windows_and_processes

        called = []

        class FakeProc:
            def __init__(self, pid, name, cmdline):
                self.info = {'pid': pid, 'name': name}
                self._cmdline = cmdline

            def cmdline(self):
                called.append(self.info['name'])
                return self._cmdline

        procs = [
            FakeProc(100, 'svchost.exe', ['svchost.exe']),
            FakeProc(200, 'explorer.exe', ['explorer.exe']),
            FakeProc(300, 'SilverPalaceClient-Win64-Shipping.exe', ['game.exe']),
            FakeProc(400, 'python.exe', ['python.exe', r'd:\ok-sp\main.py']),
        ]
        with patch('psutil.process_iter', return_value=procs) as mock_iter:
            result = _inspect_windows_and_processes()
        mock_iter.assert_called_once_with(['pid', 'name'])
        self.assertEqual(called, ['python.exe'])
        self.assertTrue(result['game_running'])
        self.assertEqual(len(result['oksp_processes']), 1)

    def test_inspect_pending_calls_blocker_paths_once_and_skips_listing_when_empty(self):
        from unittest.mock import patch
        from src.daily_flow.journal import ActionJournal

        with patch.object(ActionJournal, 'blocker_paths', return_value=[]) as mock_blockers, \
                patch('src.daily_flow.journal.list_pending_records') as mock_list:
            info = inspect_pending(self.root)
        self.assertFalse(info['has_pending'])
        mock_blockers.assert_called_once()
        mock_list.assert_not_called()

    def test_normalize_updates_uses_single_task_cache_with_defensive_copy(self):
        from unittest.mock import patch
        from src.agent_bridge import catalog, config_manager

        catalog.clear_schema_cache()
        calls = []
        real_introspect = catalog._introspect_task_schema

        def spy(name, *, include_descriptions=False):
            calls.append((name, include_descriptions))
            return real_introspect(name, include_descriptions=include_descriptions)

        with patch.object(catalog, '_introspect_task_schema', side_effect=spy):
            first = catalog.get_catalog(task='TrainingTask')
            first['schema']['fields']['领取倍率']['options'].append('MUTATED')
            config_manager.apply_task_config(self.root, 'TrainingTask', {'领取倍率': '双倍'}, dry_run=True)
            second = catalog.get_catalog(task='TrainingTask')
        self.assertEqual(calls, [('TrainingTask', False)])
        self.assertNotIn('MUTATED', second['schema']['fields']['领取倍率']['options'])

    def test_prune_agent_runs_bounds_history_and_pngs_and_keeps_diagnostics(self):
        from src.agent_bridge.plan_task import prune_agent_runs

        runs_dir = self.root / 'reports' / 'agent' / 'runs'
        runs_dir.mkdir(parents=True)
        cfg_sentinel = self.root / 'configs' / 'daily-pending.json'
        cfg_sentinel.write_text('{"keep":true}', encoding='utf-8')
        base_ts = 1_700_000_000.0
        for i in range(6):
            rid = f'run_{i:02d}'
            state = 'failed' if i == 0 else 'running' if i == 1 else 'succeeded'
            meta = runs_dir / f'{rid}.json'
            log = runs_dir / f'{rid}.console.log'
            png = runs_dir / f'{rid}.final.png'
            meta.write_text(json.dumps({'run_id': rid, 'state': state}), encoding='utf-8')
            log.write_text('log', encoding='utf-8')
            png.write_bytes(b'png')
            for fp in (meta, log, png):
                os.utime(fp, (base_ts + i * 10, base_ts + i * 10))
        removed = prune_agent_runs(runs_dir, keep_runs=2, keep_final_pngs=2, keep_diagnostic=1, protect='run_04')
        self.assertTrue(removed)
        self.assertTrue(cfg_sentinel.exists())
        self.assertTrue((runs_dir / 'run_00.json').exists())   # failed diagnostic preserved
        self.assertTrue((runs_dir / 'run_01.json').exists())   # active running preserved (no PID)
        self.assertTrue((runs_dir / 'run_04.json').exists())   # protected current run
        self.assertTrue((runs_dir / 'run_05.json').exists())   # newest run
        self.assertFalse((runs_dir / 'run_02.json').exists())  # old succeeded pruned
        self.assertEqual(len(list(runs_dir.glob('*.final.png'))), 2)

    def test_prune_agent_runs_recycles_dead_pid_active_only_and_preserves_configs(self):
        from unittest.mock import patch
        from src.agent_bridge.plan_task import prune_agent_runs

        runs_dir = self.root / 'reports' / 'agent' / 'runs'
        runs_dir.mkdir(parents=True)
        cfg_sentinel = self.root / 'configs' / 'daily-pending.json'
        cfg_sentinel.write_text('{"keep":true}', encoding='utf-8')
        base_ts = 1_700_000_000.0
        specs = [
            ('dead_conn', 'connecting', 999991),
            ('alive_run', 'running', 999992),
            ('nopid_run', 'running', None),
            ('newest_ok', 'succeeded', None),
        ]
        for idx, (rid, state, pid) in enumerate(specs):
            payload = {'run_id': rid, 'state': state}
            if pid is not None:
                payload['pid'] = pid
            fp = runs_dir / f'{rid}.json'
            fp.write_text(json.dumps(payload), encoding='utf-8')
            os.utime(fp, (base_ts + idx * 10, base_ts + idx * 10))

        with patch('src.agent_bridge.config_manager._is_pid_alive', side_effect=lambda p: p == 999992):
            prune_agent_runs(runs_dir, keep_runs=1, keep_final_pngs=1, keep_diagnostic=0)

        self.assertTrue(cfg_sentinel.exists())
        self.assertFalse((runs_dir / 'dead_conn.json').exists())
        self.assertTrue((runs_dir / 'alive_run.json').exists())
        self.assertTrue((runs_dir / 'nopid_run.json').exists())
        self.assertTrue((runs_dir / 'newest_ok.json').exists())

    def test_tail_log_lines_reverse_seek_utf16_and_dupe_folding(self):
        from src.agent_bridge.runner import tail_log_lines

        log_path = self.root / 'big.log'
        lines = [
            '2026-12-28 10:00:00,000 INFO TaskExecutor HotelTask:info_set 状态 房间1',
            *[f'2026-12-28 10:00:01,{i:03d} INFO TaskExecutor FeatureSet:read_from_json spam {i}' for i in range(5)],
            *[f'2026-12-28 10:00:02,{i:03d} INFO TaskExecutor HotelTask:info_set 状态 寻找门' for i in range(4)],
            '2026-12-28 10:00:03,000 INFO TaskExecutor HotelTask:info_set 状态 过门完成',
        ]
        # Pad with filler above the 64 KiB chunk boundary to verify multi-chunk reverse seek + seam folding.
        filler = [f'2026-12-28 09:00:00,000 DEBUG Worker filler line {i:04d} ' + ('x' * 120) for i in range(600)]
        log_path.write_text('\n'.join(filler + lines) + '\n', encoding='utf-8')
        got = tail_log_lines(log_path, limit=3, exclude_noise=True, collapse_dupes=True)
        self.assertEqual(len(got), 3)
        self.assertIn('房间1', got[0])
        self.assertIn('寻找门 [x4]', got[1])
        self.assertIn('过门完成', got[2])
        self.assertFalse(any('FeatureSet:read_from_json' in ln for ln in got))

        u16_path = self.root / 'utf16.log'
        u16_lines = [
            '2026-12-28 10:00:01,000 INFO T 中文一',
            '2026-12-28 10:00:02,000 INFO T 中文二',
            '2026-12-28 10:00:03,000 INFO T 中文二',
        ]
        u16_path.write_bytes(('\n'.join(u16_lines) + '\n').encode('utf-16'))
        got_u16 = tail_log_lines(u16_path, limit=2, collapse_dupes=True)
        self.assertEqual(len(got_u16), 2)
        self.assertIn('中文一', got_u16[0])
        self.assertIn('中文二 [x2]', got_u16[1])

    def test_wait_for_run_event_callback(self):
        from unittest.mock import patch
        from src.agent_bridge import runner
        from src.agent_bridge.runner import wait_for_run

        runs_dir = self.root / 'reports' / 'agent' / 'runs'
        runs_dir.mkdir(parents=True, exist_ok=True)
        rid = '20261228_100000_wait01'
        run_file = runs_dir / f'{rid}.json'
        run_file.write_text(json.dumps({
            'run_id': rid,
            'state': 'running',
            'pid': os.getpid(),
            'summary': '',
            'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'running'}],
        }, ensure_ascii=False), encoding='utf-8')
        logs_dir = self.root / 'logs'
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / 'ok-script.log').write_text(
            '2026-12-28 10:00:01,000 INFO FeatureSet:read_from_json spam\n'
            '2026-12-28 10:00:02,000 INFO DailyUnifiedTask:info_set 结论 等待中\n'
            '2026-12-28 10:00:03,000 INFO DailyUnifiedTask:info_set 结论 等待中\n'
            '2026-12-28 10:00:04,000 INFO DailyUnifiedTask:info_set 结论 完成\n',
            encoding='utf-8',
        )

        # Unrelated log-file churn inside runs_dir must not trigger redundant json.loads calls.
        noise_file = runs_dir / f'{rid}.console.log'
        real_loads = json.loads
        loads_count = 0

        def spy_loads(text, *args, **kwargs):
            nonlocal loads_count
            loads_count += 1
            return real_loads(text, *args, **kwargs)

        def _finish_soon():
            for i in range(4):
                time.sleep(0.03)
                noise_file.write_text(f'log line {i}\n', encoding='utf-8')
            time.sleep(0.08)
            tmp = run_file.with_suffix('.tmp')
            tmp.write_text(json.dumps({
                'run_id': rid,
                'state': 'succeeded',
                'pid': os.getpid(),
                'summary': '计划完成：1/1',
                'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'succeeded', 'duration_sec': 1.2}],
            }, ensure_ascii=False), encoding='utf-8')
            tmp.replace(run_file)

        t = threading.Thread(target=_finish_soon, daemon=True)
        t.start()
        t0 = time.monotonic()
        with patch.object(runner.json, 'loads', side_effect=spy_loads):
            rc, summary = wait_for_run(self.root, rid, timeout=5.0)
        elapsed = time.monotonic() - t0
        t.join(timeout=2)
        self.assertEqual(rc, 0)
        self.assertEqual(summary['state'], 'succeeded')
        self.assertFalse(summary['timed_out'])
        self.assertLess(elapsed, 2.0)
        self.assertNotIn('ok_script_log_tail', summary)
        # Initial read + changed terminal read + _compact_run_summary read = 3 (no churn re-parses).
        self.assertLessEqual(loads_count, 3)

        # Failed run retains filtered/folded log tail and caps top-level error.
        rid_fail = '20261228_100001_wait02'
        fail_file = runs_dir / f'{rid_fail}.json'
        fail_file.write_text(json.dumps({
            'run_id': rid_fail,
            'state': 'failed',
            'pid': os.getpid(),
            'error': 'E' * 900,
            'summary': '失败',
            'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'failed'}],
        }, ensure_ascii=False), encoding='utf-8')
        rc_f, sum_f = wait_for_run(self.root, rid_fail, timeout=2.0)
        self.assertEqual(rc_f, 1)
        self.assertEqual(len(sum_f['error']), 400)
        self.assertFalse(any('FeatureSet:read_from_json' in ln for ln in sum_f['ok_script_log_tail']))
        self.assertTrue(any('等待中 [x2]' in ln for ln in sum_f['ok_script_log_tail']))
        self.assertTrue(any('结论 完成' in ln for ln in sum_f['ok_script_log_tail']))

    def test_wait_for_run_openprocess_error_codes_and_unclean_exit(self):
        from unittest.mock import patch
        import win32api
        from src.agent_bridge.runner import wait_for_run

        runs_dir = self.root / 'reports' / 'agent' / 'runs'
        runs_dir.mkdir(parents=True, exist_ok=True)

        class _FakeWinError(OSError):
            def __init__(self, code: int):
                super().__init__(code, f'winerror {code}')
                self.winerror = code

        # ERROR_ACCESS_DENIED (5): must NOT declare process exited; keep waiting for directory event.
        rid_denied = '20261228_100002_wait03'
        denied_file = runs_dir / f'{rid_denied}.json'
        denied_file.write_text(json.dumps({
            'run_id': rid_denied,
            'state': 'running',
            'pid': 424242,
            'summary': '运行中',
            'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'running'}],
        }, ensure_ascii=False), encoding='utf-8')

        def _finish_denied():
            time.sleep(0.08)
            tmp = denied_file.with_suffix('.tmp')
            tmp.write_text(json.dumps({
                'run_id': rid_denied,
                'state': 'succeeded',
                'pid': 424242,
                'summary': '完成',
                'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'succeeded'}],
            }, ensure_ascii=False), encoding='utf-8')
            tmp.replace(denied_file)

        t = threading.Thread(target=_finish_denied, daemon=True)
        t.start()
        with patch.object(win32api, 'OpenProcess', side_effect=_FakeWinError(5)) as mock_open:
            rc_d, sum_d = wait_for_run(self.root, rid_denied, timeout=3.0)
        t.join(timeout=2)
        self.assertEqual(rc_d, 0)
        self.assertEqual(sum_d['state'], 'succeeded')
        # Same PID should not trigger repeated OpenProcess calls on directory wakes.
        self.assertEqual(mock_open.call_count, 1)

        # ERROR_INVALID_PARAMETER (87) with non-terminal JSON: explicit unclean-exit error.
        rid_dead = '20261228_100003_wait04'
        dead_file = runs_dir / f'{rid_dead}.json'
        dead_file.write_text(json.dumps({
            'run_id': rid_dead,
            'state': 'running',
            'pid': 525252,
            'summary': '运行中',
            'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'running'}],
        }, ensure_ascii=False), encoding='utf-8')
        with patch.object(win32api, 'OpenProcess', side_effect=_FakeWinError(87)):
            rc_x, sum_x = wait_for_run(self.root, rid_dead, timeout=2.0)
        self.assertEqual(rc_x, 1)
        self.assertTrue(sum_x.get('process_exited_without_terminal'))
        self.assertIn('已退出但未写入终态', sum_x.get('error', ''))

    def test_restore_minimized_game_windows(self):
        from unittest.mock import patch
        import win32con
        import win32gui
        from src.agent_bridge.config_manager import restore_minimized_game_windows

        fake_info = {
            'game_windows': [
                {'hwnd': 111, 'pid': 10, 'minimized': False, 'client_width': 1536, 'client_height': 864},
                {'hwnd': 222, 'pid': 20, 'minimized': True, 'client_width': 0, 'client_height': 0},
            ]
        }
        with patch('src.agent_bridge.config_manager._inspect_windows_and_processes', return_value=fake_info), \
             patch.object(win32gui, 'ShowWindow') as mock_show, \
             patch.object(win32gui, 'GetClientRect', return_value=(0, 0, 1536, 864)):
            restored = restore_minimized_game_windows(wait_seconds=0.5)
        mock_show.assert_called_once_with(222, win32con.SW_RESTORE)
        self.assertEqual(len(restored), 1)
        self.assertTrue(restored[0]['restored'])
        self.assertEqual(restored[0]['client_width'], 1536)


class CliFirstBridgeTests(unittest.TestCase):
    """Tests for CLI-first shorthands, brief status, logs filtering, dev_client, auto_launch, and atomic run/plan."""

    def test_catalog_training_drops_and_new_shorthands(self):
        from src.agent_bridge.catalog import TRAINING_DROPS, get_catalog

        overview = get_catalog(summary=True)
        self.assertIn('training_drops', overview)
        self.assertEqual(overview['training_drops']['英雄的道路'], TRAINING_DROPS['英雄的道路'])
        self.assertIn('经验书', overview['training_drops']['实战锻炼'])
        self.assertLess(len(json.dumps(overview, ensure_ascii=False)), 6000)

        daily = get_catalog(task='DailyUnifiedTask')
        self.assertIn('only_modules', daily['schema']['shorthand_keys'])
        self.assertIn('skip_modules', daily['schema']['shorthand_keys'])
        self.assertIn('training_drops', daily)

        training = get_catalog(task='TrainingTask')
        for key in ('rounds', 'budget', 'spend_energy', 'use_goal', 'potions', 'reserve', 'timeout'):
            self.assertIn(key, training['schema']['shorthand_keys'])

    def test_daily_only_and_skip_modules_and_training_short_keys(self):
        from src.agent_bridge.config_manager import normalize_updates, resolve_daily_module

        self.assertEqual(resolve_daily_module('roam'), '城中漫游/足迹')
        self.assertEqual(resolve_daily_module('assist'), '地产协助')
        with self.assertRaises(ValueError):
            resolve_daily_module('nonexistent_module')

        # only_modules turns everything else off
        only_cfg = normalize_updates('DailyUnifiedTask', {}, {'only_modules': ['roam'], 'timeout': 180})
        self.assertTrue(only_cfg['城中漫游/足迹'])
        self.assertFalse(only_cfg['城市地产'])
        self.assertFalse(only_cfg['地产协助'])
        self.assertFalse(only_cfg['邮件'])
        self.assertFalse(only_cfg['自动历练'])
        self.assertEqual(only_cfg['总超时（秒）'], 180)

        # only_modules + all_dungeons preserves 自动历练=True
        combo = normalize_updates(
            'DailyUnifiedTask',
            {},
            {'only_modules': 'roam', 'all_dungeons': ['英雄的道路'], 'spend_energy': True},
        )
        self.assertTrue(combo['城中漫游/足迹'])
        self.assertTrue(combo['自动历练'])
        self.assertTrue(combo['允许消耗精力领奖'])
        self.assertFalse(combo['城市地产'])

        # skip_modules only flips specified switches off
        skip_cfg = normalize_updates(
            'DailyUnifiedTask',
            {'城市地产': True, '地产协助': True, '邮件': True},
            {'skip_modules': 'estate,assist'},
        )
        self.assertFalse(skip_cfg['城市地产'])
        self.assertFalse(skip_cfg['地产协助'])
        self.assertTrue(skip_cfg['邮件'])

        # Mutual exclusion & conflict checks
        with self.assertRaises(ValueError):
            normalize_updates('DailyUnifiedTask', {}, {'only_modules': ['roam'], 'skip_modules': ['mail']})
        with self.assertRaises(ValueError):
            normalize_updates('DailyUnifiedTask', {}, {'only_modules': []})
        with self.assertRaises(ValueError):
            normalize_updates('DailyUnifiedTask', {}, {'spend_energy': True, '允许消耗精力领奖': False})

        # TrainingTask short keys & auto-budget
        t2 = normalize_updates(
            'TrainingTask',
            {},
            {
                'dungeon': '英雄的道路',
                'rate': '2x',
                'rounds': 4,
                'spend_energy': True,
                'use_goal': False,
                'potions': 0,
                'reserve': 0,
                'timeout': 900,
            },
        )
        self.assertEqual(t2['历练目标'], '手法积累')
        self.assertEqual(t2['手法积累'], '英雄的道路')
        self.assertEqual(t2['领取倍率'], '双倍（60精力）')
        self.assertEqual(t2['连续挑战上限（场）'], 4)
        self.assertEqual(t2['本轮精力预算（0仅单场）'], 240)
        self.assertTrue(t2['允许消耗精力领奖'])
        self.assertFalse(t2['按培养目标选副本'])
        self.assertEqual(t2['体力药上限（每次运行，0不用）'], 0)
        self.assertEqual(t2['预留精力（0不预留）'], 0)
        self.assertEqual(t2['总超时（秒）'], 900)

        t1 = normalize_updates('TrainingTask', {}, {'dungeon': '动机分析', 'rate': '1x', 'rounds': 3})
        self.assertEqual(t1['本轮精力预算（0仅单场）'], 90)

        t_override = normalize_updates('TrainingTask', {}, {'dungeon': '动机分析', 'rate': '2x', 'rounds': 4, 'budget': 180})
        self.assertEqual(t_override['本轮精力预算（0仅单场）'], 180)

    def test_inspect_status_brief_vs_full(self):
        from unittest.mock import patch
        from src.agent_bridge.config_manager import inspect_status

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runs_dir = root / 'reports' / 'agent' / 'runs'
            daily_dir = root / 'reports' / 'daily'
            err_dir = root / 'screenshots' / 'error'
            runs_dir.mkdir(parents=True)
            daily_dir.mkdir(parents=True)
            err_dir.mkdir(parents=True)
            for i in range(4):
                p = runs_dir / f'20261229_10000{i}_aaaaaa.json'
                p.write_text(json.dumps({'run_id': p.stem, 'state': 'succeeded', 'steps': []}), encoding='utf-8')
                os.utime(p, (1000 + i, 1000 + i))
            (daily_dir / '2026-12-29-11111111.json').write_text(json.dumps({'run_id': '11111111'}), encoding='utf-8')
            (err_dir / 'err.png').write_bytes(b'png')

            with patch('src.agent_bridge.config_manager._inspect_windows_and_processes', return_value={
                'game_running': False, 'game_processes': [], 'game_windows': [],
                'launcher_running': False, 'launcher_processes': [], 'oksp_processes': [],
            }), patch('src.agent_bridge.config_manager.discover_local_mcp_servers', return_value=[]):
                brief = inspect_status(root, brief=True)
                self.assertTrue(brief['brief'])
                self.assertEqual(len(brief['latest_agent_runs']), 1)
                self.assertEqual(brief['latest_agent_runs'][0]['run_id'], '20261229_100003_aaaaaa')
                self.assertNotIn('latest_daily_reports', brief)
                self.assertNotIn('latest_error_screenshots', brief)

                full = inspect_status(root, brief=False)
                self.assertNotIn('brief', full)
                self.assertEqual(len(full['latest_agent_runs']), 4)
                self.assertEqual(len(full['latest_daily_reports']), 1)
                self.assertEqual(len(full['latest_error_screenshots']), 1)

    def test_logs_since_run_id_grep_and_max_chars(self):
        from src.agent_bridge.runner import read_logs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs_dir = root / 'logs'
            runs_dir = root / 'reports' / 'agent' / 'runs'
            logs_dir.mkdir(parents=True)
            runs_dir.mkdir(parents=True)
            lines = [
                '2026-12-29 16:10:00,000 INFO TaskExecutor start old',
                *[f'2026-12-29 16:11:{i:02d},000 INFO TaskExecutor FeatureSet:read_from_json spam' for i in range(10)],
                '2026-12-29 16:20:05,000 INFO TaskExecutor target_event step one ' + ('a' * 120),
                '2026-12-29 16:21:10,000 INFO TaskExecutor target_event step two ' + ('b' * 120),
                '2026-12-29 16:22:15,000 INFO TaskExecutor final_event done',
            ]
            (logs_dir / 'ok-script.log').write_text('\n'.join(lines), encoding='utf-8')
            (runs_dir / 'r123.json').write_text(json.dumps({'started_at': '2026-12-29T16:20:00+08:00'}), encoding='utf-8')

            res = read_logs(root, run_id='r123', max_chars=250)
            self.assertEqual(res['since'], '2026-12-29 16:20:00')
            self.assertTrue(res['truncated'])
            self.assertLessEqual(len('\n'.join(res['lines'])), 250)
            self.assertTrue(any('final_event done' in ln for ln in res['lines']))
            self.assertFalse(any('start old' in ln for ln in res['lines']))
            self.assertFalse(any('FeatureSet:read_from_json' in ln for ln in res['lines']))

            res_grep = read_logs(root, since='16:20:00', pattern='target_event')
            self.assertEqual(len(res_grep['lines']), 2)

    def test_dev_client_screenshot_log_tail_run_code_and_stop(self):
        import io
        from unittest.mock import patch
        from PIL import Image
        from src.agent_bridge import dev_client

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. postprocess_screenshot defaults to 1280/webp, supports region/unchanged/png
            buf = io.BytesIO()
            Image.new('RGB', (1920, 1080), (20, 120, 220)).save(buf, format='PNG')
            raw = buf.getvalue()
            src_png = root / 'frame.png'
            src_png.write_bytes(raw)

            webp = dev_client.postprocess_screenshot(raw, src_png)
            self.assertEqual(webp['format'], 'webp')
            self.assertEqual(webp['width'], 1280)
            self.assertEqual(webp['height'], 720)
            self.assertTrue(Path(webp['path']).is_file())

            same = dev_client.postprocess_screenshot(raw, src_png, if_changed_since=webp['sha256'])
            self.assertTrue(same['unchanged'])

            crop = dev_client.postprocess_screenshot(raw, src_png, region=[100, 100, 200, 100], max_width=0, fmt='png')
            self.assertEqual((crop['width'], crop['height'], crop['format']), (200, 100, 'png'))

            png_fast = dev_client.postprocess_screenshot(raw, src_png, max_width=0, fmt='png')
            self.assertEqual(png_fast['format'], 'png')
            self.assertEqual(png_fast['path'], str(src_png))

            # 2. extract_run_log_tail filters boilerplate & caps chars
            run_log = root / 'run.log'
            run_log.write_text('\n'.join([
                '16:28:22.285 INFO DeviceManager:update_pc_device pc_device: {}',
                '16:28:22.290 INFO DefaultOCRInit starting',
                '16:28:22.300 INFO probe hit=1',
                '16:28:22.301 INFO probe hit=1',
                '16:28:22.400 INFO probe final=' + ('z' * 400),
            ]), encoding='utf-8')
            tail = dev_client.extract_run_log_tail(run_log, max_chars=250)
            self.assertNotIn('DeviceManager:update_pc_device', tail)
            self.assertNotIn('DefaultOCRInit', tail)
            self.assertLessEqual(len(tail), 250)
            self.assertIn('zzzz', tail)

            # 3. run_code inlines log_tail and optional capture_after
            def fake_call(rt, tool, args=None, **kw):
                if tool == 'run_code':
                    return {'run_id': 'rc1', 'state': 'running'}, {'url': 'http://127.0.0.1:8765/mcp', 'pid': 111}
                if tool == 'get_run_status':
                    return {'run_id': 'rc1', 'state': 'succeeded', 'result': "'ok'", 'log_path': str(run_log)}, {'url': 'http://127.0.0.1:8765/mcp', 'pid': 111}
                if tool == 'screenshot':
                    return {'path': str(src_png)}, {'url': 'http://127.0.0.1:8765/mcp', 'pid': 111}
                raise AssertionError(tool)

            with patch.object(dev_client, 'call_native_tool', side_effect=fake_call):
                out = dev_client.run_code(root, 'print(1); "ok"', capture_after=True, max_log_chars=250)
            self.assertEqual(out['run']['state'], 'succeeded')
            self.assertIn('log_tail', out)
            self.assertEqual(out['screenshot']['format'], 'webp')

            # 4. stop_running writes .cancel sentinel and calls exit_process
            runs_dir = root / 'reports' / 'agent' / 'runs'
            runs_dir.mkdir(parents=True)
            rf = runs_dir / 'active_1.json'
            rf.write_text(json.dumps({'run_id': 'active_1', 'state': 'running'}), encoding='utf-8')
            exit_calls = []

            class FakeHttp:
                def __init__(self, url, token, timeout=8.0):
                    pass

                def call_tool(self, name, args=None):
                    exit_calls.append((name, args))
                    return {'state': 'exiting'}

            with patch.object(dev_client, 'discover_local_mcp_servers', return_value=[{'url': 'http://127.0.0.1:8765/mcp', 'token': 'tok', 'pid': 222}]), \
                 patch.object(dev_client, 'NativeMcpHttpClient', FakeHttp):
                stopped = dev_client.stop_running(root, reason='test stop')
            self.assertTrue(stopped['stopped'])
            self.assertTrue(rf.with_suffix('.cancel').is_file())
            self.assertEqual(exit_calls[0][0], 'exit_process')

    def test_runner_flat_cli_max_energy_atomic_wait_and_auto_launch(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from src.agent_bridge import runner

        # 1. Flat CLI --dry-run and --max-energy guard
        buf = io.StringIO()
        with patch.object(runner, 'list_oksp_processes', return_value=[]), \
             redirect_stdout(buf):
            rc = runner.main([
                'run', 'training',
                '--dungeon', '英雄的道路',
                '--rate', '2x',
                '--rounds', '4',
                '--spend-energy',
                '--dry-run',
            ])
        self.assertEqual(rc, 0)
        dry = json.loads(buf.getvalue())
        self.assertTrue(dry['dry_run'])
        self.assertEqual(dry['total_max_energy'], 240)
        self.assertEqual(dry['steps'][0]['diff']['本轮精力预算（0仅单场）']['after'], 240)

        # --max-energy 120 blocks launch cleanly without calling launch_elevated_runner
        buf = io.StringIO()
        with patch.object(runner, 'list_oksp_processes', return_value=[]), \
             patch.object(runner, 'launch_elevated_runner') as mock_launch, \
             redirect_stdout(buf):
            rc = runner.main([
                'run', 'training',
                '--dungeon', '英雄的道路',
                '--rate', '2x',
                '--rounds', '4',
                '--spend-energy',
                '--max-energy', '120',
            ])
        self.assertEqual(rc, 2)
        self.assertFalse(mock_launch.called)
        blocked = json.loads(buf.getvalue())
        self.assertEqual(blocked['reason'], 'safety_cap_or_warning')

        # 2. run --wait calls launch_elevated_runner + wait_for_run atomically
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            buf = io.StringIO()
            with patch.object(runner, 'WORKING_DIR', root), \
                 patch.object(runner, 'list_oksp_processes', return_value=[]), \
                 patch.object(runner, 'launch_elevated_runner', return_value={'launched': True, 'task_name': 'OKSP_T'}) as mock_launch, \
                 patch.object(runner, 'wait_for_run', return_value=(0, {'run_id': 'rid_ok', 'state': 'succeeded'})) as mock_wait, \
                 redirect_stdout(buf):
                rc = runner.main(['run', 'daily', '--only', 'roam', '--timeout', '180'])
            self.assertEqual(rc, 0)
            self.assertTrue(mock_launch.called)
            self.assertTrue(mock_wait.called)
            res = json.loads(buf.getvalue())
            self.assertTrue(res['started'])
            self.assertTrue(res['waited'])
            self.assertEqual(res['state'], 'succeeded')

        # 3. _maybe_auto_launch_game invokes isolated launch-game subprocess when window missing
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'configs').mkdir()
            (root / 'configs' / 'official_launcher.txt').write_text('E:\\launcher.exe', encoding='utf-8')
            run_file = root / 'run.json'
            run_file.write_text(json.dumps({'run_id': 'al1', 'state': 'connecting'}), encoding='utf-8')
            cancel_file = root / 'run.cancel'

            win_states = [
                {'game_windows': []},
                {'game_windows': [{'hwnd': 1, 'pid': 2, 'client_width': 1920, 'client_height': 1080}]},
            ]
            with patch.object(runner, '_inspect_windows_and_processes', side_effect=win_states), \
                 patch('subprocess.Popen', return_value=SimpleNamespace(poll=lambda: 0, terminate=lambda: None, kill=lambda: None, wait=lambda timeout=None: 0)) as mock_sub:
                ok, err = runner._maybe_auto_launch_game(root, run_file, auto_launch=True, launch_timeout=120, cancel_file=cancel_file)
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertIn('launch-game', mock_sub.call_args[0][0])

            # 4. _maybe_auto_launch_game terminates promptly when cancel_file appears
            terminated = []

            class FakeSlowProc:
                def poll(self):
                    return None

                def terminate(self):
                    terminated.append('terminate')

                def wait(self, timeout=None):
                    return 0

                def kill(self):
                    terminated.append('kill')

            cancel_file.write_text('stop', encoding='utf-8')
            cancel_file.unlink()
            def _create_cancel_on_poll():
                cancel_file.write_text('stop', encoding='utf-8')
                return None

            slow = FakeSlowProc()
            slow.poll = _create_cancel_on_poll
            with patch.object(runner, '_inspect_windows_and_processes', return_value={'game_windows': []}), \
                 patch('subprocess.Popen', return_value=slow):
                ok_c, err_c = runner._maybe_auto_launch_game(root, run_file, auto_launch=True, launch_timeout=120, cancel_file=cancel_file)
            self.assertFalse(ok_c)
            self.assertEqual(err_c, 'cancelled')
            self.assertEqual(terminated, ['terminate'])

        # 5. _execute_plan_command must NOT overwrite a run_file state already updated by child
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def fake_launch_fast_fail(args, working_dir=None, gui=False):
                plan_idx = args.index('--plan') + 1
                plan_id = Path(args[plan_idx]).stem
                rf = root / 'reports' / 'agent' / 'runs' / f'{plan_id}.json'
                rec = json.loads(rf.read_text(encoding='utf-8'))
                rec['state'] = 'failed'
                rec['error'] = 'child failed fast'
                rf.write_text(json.dumps(rec, ensure_ascii=False), encoding='utf-8')
                return {'launched': True, 'task_name': 'OKSP_FAST'}

            with patch.object(runner, 'list_oksp_processes', return_value=[]), \
                 patch.object(runner, 'launch_elevated_runner', side_effect=fake_launch_fast_fail):
                rc_nw, res_nw = runner._execute_plan_command(
                    root,
                    [{'task': 'daily', 'overrides': {'only_modules': ['roam']}}],
                    wait=False,
                )
            self.assertEqual(rc_nw, 0)
            saved_rec = json.loads(Path(res_nw['run_file']).read_text(encoding='utf-8'))
            self.assertEqual(saved_rec['state'], 'failed')
            self.assertEqual(saved_rec['error'], 'child failed fast')

        # 6. CLI emits structured single-line JSON error instead of raw traceback
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_err = runner.main(['run', 'training', '--dungeon', '不存在副本', '--dry-run'])
        self.assertEqual(rc_err, 1)
        err_json = json.loads(buf.getvalue())
        self.assertFalse(err_json['ok'])
        self.assertEqual(err_json['error_type'], 'ValueError')
        self.assertIn('不存在副本', err_json['error'])

        # 7. dev_client._resolve_run_log_path recognizes McpTaskRunner's artifact_directory key
        from src.agent_bridge import dev_client
        with tempfile.TemporaryDirectory() as tmp:
            ad = Path(tmp)
            lp = ad / 'run.log'
            lp.write_text('hello\n', encoding='utf-8')
            self.assertEqual(dev_client._resolve_run_log_path({'artifact_directory': str(ad)}), lp)

    def test_review_fixes_drops_caps_warnings_timeouts_and_cli_validation(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from src.agent_bridge import catalog, runner
        from src.daily_flow import consumption_plan
        from src.daily_flow.modules import training_catalog

        # 1. TRAINING_DROPS matches exact 20 non-weekly dungeons (no category names).
        expected_dungeons = {
            d for g, ds in training_catalog.GROUPS.items() if g != '重案回顾' for d in ds
        }
        self.assertEqual(set(catalog.TRAINING_DROPS.keys()), expected_dungeons)
        self.assertNotIn('潜质探索', catalog.TRAINING_DROPS)
        self.assertNotIn('行装整顿', catalog.TRAINING_DROPS)
        overview = catalog.get_catalog(summary=True)
        self.assertLess(len(json.dumps(overview, ensure_ascii=False).encode('utf-8')), 6000)

        # 2. DailyUnifiedTask --all-dungeons without --spend-energy emits warning.
        buf = io.StringIO()
        with patch.object(runner, 'list_oksp_processes', return_value=[]), redirect_stdout(buf):
            rc = runner.main(['run', 'daily', '--all-dungeons', '英雄的道路', '--dry-run'])
        self.assertEqual(rc, 0)
        no_auth = json.loads(buf.getvalue())
        self.assertTrue(any('未授权消耗精力' in w for w in no_auth['warnings']))

        # 3. DailyUnifiedTask --all-dungeons + --spend-energy + --max-energy blocked in both dry-run and real run.
        buf = io.StringIO()
        with patch.object(runner, 'list_oksp_processes', return_value=[]), redirect_stdout(buf):
            rc = runner.main(['run', 'daily', '--all-dungeons', '英雄的道路', '--spend-energy', '--max-energy', '60', '--dry-run'])
        self.assertEqual(rc, 0)
        dry_unbounded = json.loads(buf.getvalue())
        self.assertFalse(dry_unbounded['would_start'])
        self.assertTrue(dry_unbounded['has_unbounded_energy'])
        self.assertEqual(dry_unbounded['reason'], 'unbounded_energy_with_cap')

        buf = io.StringIO()
        with patch.object(runner, 'list_oksp_processes', return_value=[]), \
             patch.object(runner, 'launch_elevated_runner') as mock_launch, \
             redirect_stdout(buf):
            rc = runner.main(['run', 'daily', '--all-dungeons', '英雄的道路', '--spend-energy', '--max-energy', '60'])
        self.assertEqual(rc, 2)
        self.assertFalse(mock_launch.called)
        real_unbounded = json.loads(buf.getvalue())
        self.assertEqual(real_unbounded['reason'], 'unbounded_energy_with_cap')

        # 4. DailyUnifiedTask 次数消耗 computes exact max_energy sum and respects --max-energy.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'configs').mkdir()
            (root / 'configs' / 'DailyUnifiedTask.json').write_text(
                json.dumps({
                    '自动历练': True,
                    '允许消耗精力领奖': True,
                    consumption_plan.TRAIN_MODE_KEY: consumption_plan.MODE_COUNT,
                    consumption_plan.TRAIN_COUNT_PLAN_KEY: consumption_plan.training_count_to_config([('英雄的道路', 120)]),
                }, ensure_ascii=False),
                encoding='utf-8',
            )
            steps_count = [{'task': 'DailyUnifiedTask', 'overrides': {}}]
            with patch.object(runner, 'list_oksp_processes', return_value=[]):
                rc_c, out_c = runner._execute_plan_command(root, steps_count, dry_run=True, max_energy=90)
                self.assertEqual(rc_c, 0)
                self.assertEqual(out_c['total_max_energy'], 120)
                self.assertFalse(out_c['would_start'])
                self.assertEqual(out_c['reason'], 'max_energy_exceeded')

                rc_ok, out_ok = runner._execute_plan_command(root, steps_count, dry_run=True, max_energy=120)
                self.assertEqual(rc_ok, 0)
                self.assertTrue(out_ok['would_start'])
            (root / 'configs' / 'DailyUnifiedTask.json').unlink()

            # 5. --dry-run --max-energy with warnings sets would_start=False (matches non-dry-run).
            steps_warn = [{'task': 'daily', 'overrides': {'all_dungeons': ['英雄的道路']}}]
            with patch.object(runner, 'list_oksp_processes', return_value=[]):
                _, dry_w = runner._execute_plan_command(root, steps_warn, dry_run=True, max_energy=240)
                self.assertFalse(dry_w['would_start'])
                self.assertEqual(dry_w['reason'], 'safety_cap_or_warning')

            # 6. build_plan_file and preview_plan_steps agree on daily --only roam warnings=[].
            steps_roam = [{'task': 'daily', 'overrides': {'only_modules': ['roam'], 'timeout': 180}}]
            _, _, pw, _ = runner.preview_plan_steps(root, steps_roam)
            built = runner.build_plan_file(root, steps_roam)
            self.assertEqual(pw, [])
            self.assertEqual(built['warnings'], [])

            # 7. Auto-scaled wait_timeout vs explicit --wait-timeout.
            seen_timeouts = []

            def fake_wait(_root, _rid, *, timeout=600.0):
                seen_timeouts.append(timeout)
                return 0, {'run_id': _rid, 'state': 'succeeded'}

            with patch.object(runner, 'WORKING_DIR', root), \
                 patch.object(runner, 'list_oksp_processes', return_value=[]), \
                 patch.object(runner, 'launch_elevated_runner', return_value={'launched': True, 'task_name': 'OKSP_T'}), \
                 patch.object(runner, 'wait_for_run', side_effect=fake_wait):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(runner.main(['run', 'daily', '--only', 'roam', '--timeout', '1200']), 0)
                with redirect_stdout(buf):
                    self.assertEqual(runner.main(['run', 'daily', '--only', 'roam', '--timeout', '1200', '--wait-timeout', '500']), 0)
            self.assertGreaterEqual(seen_timeouts[0], 1320.0)
            self.assertEqual(seen_timeouts[1], 500.0)

        # 8. CLI rejects non-dict --json and simultaneous --json + --json-file.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_bad = runner.main(['run', 'training', '--json', '[1,2,3]', '--dry-run'])
        self.assertEqual(rc_bad, 1)
        self.assertFalse(json.loads(buf.getvalue())['ok'])
        self.assertEqual(json.loads(buf.getvalue())['error_type'], 'ValueError')

        with tempfile.TemporaryDirectory() as tmp:
            jf = Path(tmp) / 'ov.json'
            jf.write_text('{}', encoding='utf-8')
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    runner.main(['run', 'training', '--json', '{}', '--json-file', str(jf), '--dry-run'])
            self.assertEqual(ctx.exception.code, 2)

    def test_review_fixes_launching_game_recovery_and_waiter_liveness(self):
        import win32api
        import win32event
        from unittest.mock import patch
        from src.agent_bridge import runner

        # 1. _maybe_auto_launch_game restores state='connecting' after window appears.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'configs').mkdir()
            (root / 'configs' / 'official_launcher.txt').write_text('E:\\launcher.exe', encoding='utf-8')
            run_file = root / 'run.json'
            run_file.write_text(json.dumps({'run_id': 'lg1', 'state': 'connecting'}), encoding='utf-8')
            cancel_file = root / 'run.cancel'
            win_states = [
                {'game_windows': []},
                {'game_windows': [{'hwnd': 1, 'pid': 2, 'client_width': 1920, 'client_height': 1080}]},
            ]
            with patch.object(runner, '_inspect_windows_and_processes', side_effect=win_states), \
                 patch('subprocess.Popen', return_value=SimpleNamespace(poll=lambda: 0, terminate=lambda: None, kill=lambda: None, wait=lambda timeout=None: 0)):
                ok, err = runner._maybe_auto_launch_game(root, run_file, auto_launch=True, launch_timeout=120, cancel_file=cancel_file)
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(json.loads(run_file.read_text(encoding='utf-8'))['state'], 'connecting')

        # 2. run_plan_in_process writes state='failed' even when exception fires while state=='launching_game'.
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                root = Path(tmp)
                built = runner.build_plan_file(root, [{'task': 'coffee'}])
                plan_path = Path(built['plan_path'])
                run_file = Path(built['run_file'])

                def leave_launching_game(_root, rf, **_kw):
                    runner.update_run_meta(rf, {'state': 'launching_game'})
                    return True, None

                with patch.object(runner, 'WORKING_DIR', root), \
                     patch.object(runner, 'blocking_pending_for_tasks', return_value={'has_pending': False, 'count': 0, 'records': []}), \
                     patch.object(runner, 'restore_minimized_game_windows', return_value=[]), \
                     patch.object(runner, '_maybe_auto_launch_game', side_effect=leave_launching_game), \
                     patch('main.create_app', side_effect=RuntimeError('boom_after_launch')):
                    rc = runner.run_plan_in_process(plan_path, gui=False, enable_mcp=False, auto_launch=True)
                self.assertEqual(rc, 1)
                saved = json.loads(run_file.read_text(encoding='utf-8'))
                self.assertEqual(saved['state'], 'failed')
                self.assertIn('boom_after_launch', saved['error'])
            finally:
                os.chdir(old_cwd)

        # 3. wait_for_run elevated PID liveness fallback on WAIT_TIMEOUT + startup_timeout fast-fail.
        class _FakeWinError(OSError):
            def __init__(self, code: int):
                super().__init__(code, f'winerror {code}')
                self.winerror = code

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runs_dir = root / 'reports' / 'agent' / 'runs'
            runs_dir.mkdir(parents=True)
            rf_dead = runs_dir / 'dead_elevated.json'
            rf_dead.write_text(json.dumps({
                'run_id': 'dead_elevated',
                'state': 'launching_game',
                'pid': 717171,
                'summary': 'auto launching',
                'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'pending'}],
            }), encoding='utf-8')
            with patch.object(win32api, 'OpenProcess', side_effect=_FakeWinError(5)), \
                 patch.object(win32event, 'WaitForMultipleObjects', return_value=win32event.WAIT_TIMEOUT), \
                 patch('src.agent_bridge.config_manager._is_pid_alive', return_value=False):
                rc_d, sum_d = runner.wait_for_run(root, 'dead_elevated', timeout=5.0)
            self.assertEqual(rc_d, 1)
            self.assertTrue(sum_d.get('process_exited_without_terminal'))

            rf_stuck = runs_dir / 'stuck_launch.json'
            rf_stuck.write_text(json.dumps({
                'run_id': 'stuck_launch',
                'state': 'launching',
                'pid': None,
                'summary': 'launching',
                'steps': [{'index': 1, 'task': 'DailyUnifiedTask', 'status': 'pending'}],
            }), encoding='utf-8')
            rc_s, sum_s = runner.wait_for_run(root, 'stuck_launch', timeout=5.0, startup_timeout=0.05)
            self.assertEqual(rc_s, 1)
            self.assertTrue(sum_s.get('startup_timed_out'))

    def test_review_fixes_dev_client_session_timeout_prune_and_stop(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from PIL import Image
        from src.agent_bridge import dev_client, runner

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. run_code reuses a single NativeMcpHttpClient session and closes it once.
            stats = {'inits': 0, 'closes': 0, 'calls': [], 'instances': 0}

            class FakeSessionClient:
                def __init__(self, url, token, timeout=20.0):
                    stats['instances'] += 1
                    self.url = url
                    self.token = token
                    self.timeout = timeout
                    self.session_id = None

                def initialize(self):
                    stats['inits'] += 1
                    self.session_id = 'sid-1'

                def call_tool(self, name, args=None):
                    if not self.session_id:
                        self.initialize()
                    stats['calls'].append(name)
                    if name == 'run_code':
                        return {'run_id': 'rc_reuse', 'state': 'running'}
                    if name == 'get_run_status':
                        polls = stats['calls'].count('get_run_status')
                        return {'run_id': 'rc_reuse', 'state': 'running' if polls == 1 else 'succeeded', 'result': 'ok'}
                    if name == 'screenshot':
                        return {'path': ''}
                    raise AssertionError(name)

                def close(self):
                    stats['closes'] += 1
                    self.session_id = None

            with patch.object(dev_client, 'discover_local_mcp_servers', return_value=[{'url': 'http://127.0.0.1:8765/mcp', 'token': 'tok', 'pid': 11}]), \
                 patch.object(dev_client, 'NativeMcpHttpClient', FakeSessionClient):
                out = dev_client.run_code(root, '1+1', capture_after=True, wait_seconds=5)
            self.assertEqual(out['run']['state'], 'succeeded')
            self.assertEqual(stats['instances'], 1)
            self.assertEqual(stats['inits'], 1)
            self.assertEqual(stats['closes'], 1)
            self.assertEqual(stats['calls'], ['run_code', 'get_run_status', 'get_run_status', 'screenshot'])

            # 2. run_code timeout sets timed_out, calls stop_task, and skips capture_after.
            timeout_calls = []

            def fake_timeout_tool(_rt, tool, args=None, **_kw):
                timeout_calls.append(tool)
                if tool == 'run_code':
                    return {'run_id': 'rc_to', 'state': 'running'}, {'url': 'http://127.0.0.1:8765/mcp', 'pid': 11}
                if tool == 'get_run_status':
                    return {'run_id': 'rc_to', 'state': 'running'}, {'url': 'http://127.0.0.1:8765/mcp', 'pid': 11}
                if tool == 'stop_task':
                    return {'run_id': 'rc_to', 'state': 'stopping'}, {'url': 'http://127.0.0.1:8765/mcp', 'pid': 11}
                raise AssertionError(tool)

            with patch.object(dev_client, 'call_native_tool', side_effect=fake_timeout_tool), \
                 patch.object(dev_client.time, 'sleep', return_value=None):
                res_to = dev_client.run_code(root, 'while True: pass', wait_seconds=2, capture_after=True)
            self.assertTrue(res_to['timed_out'])
            self.assertTrue(res_to['stop_requested'])
            self.assertEqual(res_to['screenshot_skipped'], 'run_code_timed_out')
            self.assertIn('stop_task', timeout_calls)
            self.assertNotIn('screenshot', timeout_calls)

            # 3. postprocess_screenshot prunes derived webp files beyond keep=30 and keeps raw 32-hex PNGs.
            obs = root / 'obs'
            obs.mkdir()
            raw_png = obs / ('a' * 32 + '.png')
            buf = io.BytesIO()
            Image.new('RGB', (100, 50), (10, 20, 30)).save(buf, format='PNG')
            raw = buf.getvalue()
            raw_png.write_bytes(raw)
            base_t = 1_700_000_000.0
            for i in range(32):
                fp = obs / (f'{i:032x}_' + 'b' * 16 + '_w1280.webp')
                fp.write_bytes(b'w')
                os.utime(fp, (base_t + i, base_t + i))
            res_shot = dev_client.postprocess_screenshot(raw, raw_png)
            self.assertTrue(raw_png.is_file())
            self.assertTrue(Path(res_shot['path']).is_file())
            derived_left = [p for p in obs.iterdir() if p.suffix == '.webp']
            self.assertEqual(len(derived_left), 30)

            # 4. stop_running returns stopped=False when all actions error, and CLI stop exits 1.
            class FailHttp:
                def __init__(self, url, token, timeout=8.0):
                    pass

                def call_tool(self, name, args=None):
                    raise RuntimeError('access denied')

                def close(self):
                    pass

            with patch.object(dev_client, 'discover_local_mcp_servers', return_value=[{'url': 'http://127.0.0.1:8765/mcp', 'token': 'tok', 'pid': 222}]), \
                 patch.object(dev_client, 'NativeMcpHttpClient', FailHttp):
                stopped = dev_client.stop_running(root, reason='test fail')
            self.assertFalse(stopped['stopped'])
            buf = io.StringIO()
            with patch.object(dev_client, 'stop_running', return_value=stopped), redirect_stdout(buf):
                rc_stop = runner.main(['stop'])
            self.assertEqual(rc_stop, 1)

    def test_review_fixes_logs_window_and_oksp_ps1_cross_cwd(self):
        import subprocess
        from src.agent_bridge import runner

        # 1. logs --run-id respects finished_at upper bound and preserves duplicates crossing --since.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs_dir = root / 'logs'
            runs_dir = root / 'reports' / 'agent' / 'runs'
            logs_dir.mkdir(parents=True)
            runs_dir.mkdir(parents=True)
            lines = [
                '2026-12-29 16:19:50,000 INFO TaskExecutor repeated_msg',
                '2026-12-29 16:19:55,000 INFO TaskExecutor repeated_msg',
                '2026-12-29 16:20:05,000 INFO TaskExecutor repeated_msg',
                '2026-12-29 16:20:08,000 INFO TaskExecutor repeated_msg',
                '2026-12-29 16:21:00,000 INFO TaskExecutor inside_done',
                '2026-12-29 16:25:00,000 INFO TaskExecutor after_finish_outside',
            ]
            (logs_dir / 'ok-script.log').write_text('\n'.join(lines), encoding='utf-8')
            (runs_dir / 'rw1.json').write_text(json.dumps({
                'started_at': '2026-12-29T16:20:00+08:00',
                'finished_at': '2026-12-29T16:22:00+08:00',
            }), encoding='utf-8')
            res = runner.read_logs(root, run_id='rw1')
            self.assertEqual(res['since'], '2026-12-29 16:20:00')
            self.assertEqual(res['until'], '2026-12-29 16:22:00')
            self.assertTrue(any('repeated_msg [x2]' in ln for ln in res['lines']))
            self.assertTrue(any('inside_done' in ln for ln in res['lines']))
            self.assertFalse(any('after_finish_outside' in ln for ln in res['lines']))

        # 2. oksp.ps1 invoked from another cwd succeeds with valid UTF-8 JSON.
        if os.name == 'nt':
            repo_root = Path(__file__).resolve().parents[1]
            ps1 = repo_root / 'oksp.ps1'
            proc = subprocess.run(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps1), 'status'],
                cwd=tempfile.gettempdir(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout.strip())
            self.assertIn('ok_sp_version', payload)
            self.assertTrue(payload.get('brief'))

    def test_cli_ergonomics_fixes_comma_args_free_default_pretty_and_quiet_stderr(self):
        import io
        import subprocess
        import sys
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from src.agent_bridge import runner

        repo_root = Path(__file__).resolve().parents[1]

        # 1. run defaults to free mode even if saved TrainingTask.json has 允许消耗精力领奖=True.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'configs').mkdir()
            (root / 'configs' / 'TrainingTask.json').write_text(
                json.dumps({'允许消耗精力领奖': True, '领取倍率': '双倍（60精力）'}, ensure_ascii=False),
                encoding='utf-8',
            )
            with patch.object(runner, 'WORKING_DIR', root), \
                 patch.object(runner, 'list_oksp_processes', return_value=[]):
                buf_free = io.StringIO()
                with redirect_stdout(buf_free):
                    rc_free = runner.main(['run', 'training', '--dungeon', '英雄的道路', '--rate', '2x', '--rounds', '4', '--dry-run'])
                self.assertEqual(rc_free, 0)
                free_out = json.loads(buf_free.getvalue())
                self.assertEqual(free_out['total_max_energy'], 0)
                self.assertFalse(free_out['steps'][0]['diff']['允许消耗精力领奖']['after'])
                self.assertTrue(any('未授权消耗精力' in w for w in free_out['warnings']))

                # Explicit --spend-energy or --set still enables spending.
                buf_paid = io.StringIO()
                with redirect_stdout(buf_paid):
                    rc_paid = runner.main(['run', 'training', '--dungeon', '英雄的道路', '--rate', '2x', '--rounds', '4', '--spend-energy', '--dry-run'])
                self.assertEqual(rc_paid, 0)
                paid_out = json.loads(buf_paid.getvalue())
                self.assertEqual(paid_out['total_max_energy'], 240)
                self.assertEqual(paid_out['warnings'], [])

                buf_set = io.StringIO()
                with redirect_stdout(buf_set):
                    rc_set = runner.main(['run', 'training', '--dungeon', '英雄的道路', '--rate', '2x', '--rounds', '4', '--set', '允许消耗精力领奖=true', '--dry-run'])
                self.assertEqual(rc_set, 0)
                self.assertEqual(json.loads(buf_set.getvalue())['total_max_energy'], 240)

                # plan preview flags inherited_spend_energy without breaking saved-config workflows.
                rc_p, plan_out = runner._execute_plan_command(
                    root,
                    [{'task': 'training', 'overrides': {'dungeon': '英雄的道路', 'rate': '2x', 'rounds': 2}}],
                    dry_run=True,
                )
                self.assertEqual(rc_p, 0)
                self.assertTrue(plan_out['steps'][0].get('inherited_spend_energy'))
                self.assertEqual(plan_out['total_max_energy'], 120)

                # --pretty works both before and after subcommands.
                buf_after = io.StringIO()
                with redirect_stdout(buf_after):
                    rc_after = runner.main(['config-get', '--task', 'TrainingTask', '--no-estimate', '--pretty'])
                self.assertEqual(rc_after, 0)
                self.assertGreater(buf_after.getvalue().count('\n'), 1)

                buf_before = io.StringIO()
                with redirect_stdout(buf_before):
                    rc_before = runner.main(['--pretty', 'config-get', '--task', 'TrainingTask', '--no-estimate'])
                self.assertEqual(rc_before, 0)
                self.assertEqual(buf_after.getvalue(), buf_before.getvalue())

        # 2. read_logs reports truncated_by='max_chars' when char-capped.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'logs').mkdir()
            (root / 'logs' / 'ok-script.log').write_text(
                '\n'.join(f'2026-12-30 08:00:{i:02d},000 INFO T line {i} ' + ('x' * 100) for i in range(10)),
                encoding='utf-8',
            )
            res = runner.read_logs(root, lines=10, max_chars=250)
            self.assertTrue(res['truncated'])
            self.assertEqual(res.get('truncated_by'), 'max_chars')

        # 3. Cold subprocess schema introspection emits zero ok INFO/DEBUG stderr noise, and --help is clean.
        p_cat = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-m', 'src.agent_bridge.runner', 'catalog', '--task', 'training', '--verbose', '--pretty'],
            cwd=str(repo_root), capture_output=True, text=True, encoding='utf-8', check=True, timeout=30,
        )
        self.assertEqual(p_cat.stderr.strip(), '')
        self.assertGreater(p_cat.stdout.count('\n'), 10)
        self.assertEqual(json.loads(p_cat.stdout)['task'], 'TrainingTask')

        p_help = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', '-m', 'src.agent_bridge.runner', '--help'],
            cwd=str(repo_root), capture_output=True, text=True, encoding='utf-8', check=True, timeout=30,
        )
        for cmd in ('status', 'catalog', 'config-get', 'config-set', 'archive-pending', 'wait-run'):
            self.assertIn(cmd, p_help.stdout)
        self.assertNotIn('serve-mcp', p_help.stdout)

        # 4. oksp.ps1 transparently rejoins PowerShell unquoted comma-separated array args and allows trailing --pretty.
        if os.name == 'nt':
            ps1 = repo_root / 'oksp.ps1'
            cmd_str = (
                f"& '{ps1}' run daily --only roam,mail --dry-run --pretty"
            )
            p_ps = subprocess.run(
                ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', cmd_str],
                cwd=str(repo_root),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=30,
            )
            self.assertEqual(p_ps.returncode, 0, msg=p_ps.stderr or p_ps.stdout)
            self.assertEqual(p_ps.stderr.strip(), '')
            out_ps = json.loads(p_ps.stdout)
            self.assertTrue(out_ps['dry_run'])
            self.assertTrue(out_ps['would_start'])
            self.assertGreater(p_ps.stdout.count('\n'), 5)


class NativeMcpHttpClientIntegrationTests(unittest.TestCase):
    """Test src.agent_bridge.dev_client.NativeMcpHttpClient against real ok-script create_mcp_app + uvicorn."""

    def test_real_streamable_http_handshake_and_tool_calls(self):
        from src.agent_bridge.dev_client import NativeMcpHttpClient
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

            client = NativeMcpHttpClient(f'http://127.0.0.1:{port}/mcp', token, timeout=10.0)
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

    def test_catalog_character_classes_logs_until_from_start_and_unbounded_note(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from src.agent_bridge import catalog, runner

        overview = catalog.get_catalog(summary=True)
        self.assertEqual(overview['character_classes']['侦探'], '英雄/重力')
        self.assertIn('天授君权', overview['training_drops']['滚石的炮火'])
        self.assertIn('火与烬', overview['training_drops']['狼王的狩猎'])
        self.assertIn('精英主义', overview['training_drops']['乱党的骚动'])
        self.assertLess(len(json.dumps(overview, ensure_ascii=False).encode('utf-8')), 6000)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'logs').mkdir()
            (root / 'configs').mkdir()
            lines = [
                '2026-12-31 17:44:50,000 INFO T before',
                '2026-12-31 17:45:00,000 INFO T win_1',
                '2026-12-31 17:45:05,000 INFO T win_2',
                '2026-12-31 17:45:10,000 INFO T win_3',
                '2026-12-31 17:50:00,000 INFO T after',
            ]
            (root / 'logs' / 'ok-script.log').write_text('\n'.join(lines), encoding='utf-8')
            with patch.object(runner, 'WORKING_DIR', root), \
                 patch.object(runner, 'list_oksp_processes', return_value=[]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = runner.main([
                        'logs', '--since', '17:45:00', '--until', '17:45:15',
                        '--lines', '2', '--from-start',
                    ])
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertEqual(out['since'], '17:45:00')
                self.assertEqual(out['until'], '17:45:15')
                self.assertTrue(out['truncated'])
                self.assertEqual(out['truncated_by'], 'lines')
                self.assertTrue(any('win_1' in ln for ln in out['lines']))
                self.assertTrue(any('win_2' in ln for ln in out['lines']))
                self.assertFalse(any('win_3' in ln for ln in out['lines']))
                self.assertFalse(any('after' in ln for ln in out['lines']))

                buf_dry = io.StringIO()
                with redirect_stdout(buf_dry):
                    rc_dry = runner.main([
                        'run', 'daily', '--all-dungeons', '滚石的炮火,英雄的道路',
                        '--spend-energy', '--dry-run',
                    ])
                self.assertEqual(rc_dry, 0)
                dry_out = json.loads(buf_dry.getvalue())
                self.assertTrue(dry_out['has_unbounded_energy'])
                self.assertIn('total_max_energy_note', dry_out)
                self.assertIn('无固定上界', dry_out['total_max_energy_note'])

    def test_audit_l13_no_mcp_default_launch_error_propagation_created_at_logs_and_summaries(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from src.agent_bridge import config_manager, runner

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'configs').mkdir()
            (root / 'logs').mkdir()
            runs_dir = root / 'reports' / 'agent' / 'runs'
            runs_dir.mkdir(parents=True)

            # 1. Batch run defaults to --no-mcp; --mcp and --keep-mcp-alive pass --mcp.
            launched_cmds = []

            def fake_launch(args, working_dir=None, gui=False):
                launched_cmds.append(list(args))
                return {'launched': True, 'task_name': 'OKSP_T'}

            with patch.object(runner, 'WORKING_DIR', root), \
                 patch.object(runner, 'list_oksp_processes', return_value=[]), \
                 patch.object(runner, 'launch_elevated_runner', side_effect=fake_launch), \
                 patch.object(runner, 'wait_for_run', return_value=(0, {'run_id': 'r1', 'state': 'succeeded'})):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.main(['run', 'daily', '--only', 'roam']), 0)
                    self.assertEqual(runner.main(['run', 'daily', '--only', 'roam', '--mcp']), 0)
                    self.assertEqual(runner.main(['run', 'daily', '--only', 'roam', '--keep-mcp-alive']), 0)
            self.assertIn('--no-mcp', launched_cmds[0])
            self.assertNotIn('--mcp', launched_cmds[0])
            self.assertIn('--mcp', launched_cmds[1])
            self.assertIn('--mcp', launched_cmds[2])

            # 2. _maybe_auto_launch_game fails when launch-game returns non-zero even if game_windows is present.
            (root / 'configs' / 'official_launcher.txt').write_text('E:\\launcher.exe', encoding='utf-8')
            rf = runs_dir / 'al_fail.json'
            rf.write_text(json.dumps({'run_id': 'al_fail', 'state': 'connecting'}), encoding='utf-8')
            cf = runs_dir / 'al_fail.cancel'
            win_states = [
                {'game_windows': []},
                {'game_windows': [{'hwnd': 1, 'pid': 2, 'client_width': 1920, 'client_height': 1080}]},
            ]
            with patch.object(runner, '_inspect_windows_and_processes', side_effect=win_states), \
                 patch('subprocess.Popen', return_value=SimpleNamespace(poll=lambda: 1, terminate=lambda: None, kill=lambda: None, wait=lambda timeout=None: 1)):
                ok, err = runner._maybe_auto_launch_game(root, rf, auto_launch=True, launch_timeout=120, cancel_file=cf)
            self.assertFalse(ok)
            self.assertIn('rc=1', err)

            # 3. read_logs --run-id prefers created_at over started_at so LauncherTask logs are included.
            (root / 'logs' / 'ok-script.log').write_text('\n'.join([
                '2027-01-02 17:02:10,000 INFO T before_run',
                '2027-01-02 17:02:24,000 INFO T LauncherTask_started',
                '2027-01-02 17:05:31,000 INFO T AgentPlanTask_started',
                '2027-01-02 17:11:54,000 INFO T finished_ok',
            ]), encoding='utf-8')
            (runs_dir / 'r_launch.json').write_text(json.dumps({
                'created_at': '2027-01-02T17:02:18+08:00',
                'started_at': '2027-01-02T17:05:31+08:00',
                'finished_at': '2027-01-02T17:11:54+08:00',
            }), encoding='utf-8')
            log_res = runner.read_logs(root, run_id='r_launch')
            self.assertEqual(log_res['since'], '2027-01-02 17:02:18')
            self.assertTrue(any('LauncherTask_started' in ln for ln in log_res['lines']))
            self.assertFalse(any('before_run' in ln for ln in log_res['lines']))

            # 4. --dry-run includes enabled_modules for DailyUnifiedTask, and _compact_run_summary includes training_summary.
            with patch.object(runner, 'WORKING_DIR', root), \
                 patch.object(runner, 'list_oksp_processes', return_value=[]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(runner.main(['run', 'daily', '--all-dungeons', '实战锻炼', '--spend-energy', '--dry-run']), 0)
                dry = json.loads(buf.getvalue())
                enabled_mods = dry['steps'][0].get('enabled_modules', [])
                self.assertIn('自动历练', enabled_mods)
                self.assertIn('城市地产', enabled_mods)

            sum_rf = runs_dir / 'r_sum.json'
            sum_rf.write_text(json.dumps({
                'run_id': 'r_sum',
                'state': 'succeeded',
                'steps': [{
                    'index': 1,
                    'task': 'DailyUnifiedTask',
                    'status': 'succeeded',
                    'info': {
                        '历练分配': '实战锻炼 4 次双倍',
                        '本轮核对场数': 4,
                        '历练余额': '剩余 0 精力',
                        '历练停止': '已用完可支付场次',
                    },
                }],
            }, ensure_ascii=False), encoding='utf-8')
            compact = runner._compact_run_summary(sum_rf, root)
            self.assertEqual(compact['steps'][0]['training_summary']['本轮核对场数'], 4)
            self.assertEqual(compact['steps'][0]['training_summary']['历练余额'], '剩余 0 精力')

            # 5. prune_agent_runs bounds .final.webp screenshots as well as .final.png.
            prune_dir = root / 'prune_runs'
            prune_dir.mkdir()
            base_ts = 1_700_000_000.0
            for i in range(4):
                rid = f'w_{i:02d}'
                meta = prune_dir / f'{rid}.json'
                shot = prune_dir / f'{rid}.final.webp'
                meta.write_text(json.dumps({'run_id': rid, 'state': 'succeeded'}), encoding='utf-8')
                shot.write_bytes(b'webp')
                for fp in (meta, shot):
                    os.utime(fp, (base_ts + i * 10, base_ts + i * 10))
            config_manager.prune_agent_runs(prune_dir, keep_runs=10, keep_final_pngs=2)
            self.assertEqual(len(list(prune_dir.glob('*.final.webp'))), 2)

            # 6. launch_game_in_process returns 1 when LauncherTask did not confirm entry, and 0 on success.
            from contextlib import redirect_stderr
            import sys
            import main as ok_main
            from src.tasks.LauncherTask import LauncherTask

            class _FakeApp:
                def __init__(self, succeeded, err=''):
                    lt = object.__new__(LauncherTask)
                    lt.launch_succeeded = succeeded
                    lt.launch_error = err
                    self.task_executor = SimpleNamespace(onetime_tasks=[lt])
                    self.quit_called = False

                def start(self):
                    return None

                def quit(self):
                    self.quit_called = True

            for succeeded, expected_rc in ((False, 1), (True, 0)):
                fake_app = _FakeApp(succeeded, '' if succeeded else '未确认大世界或主菜单')
                err_buf = io.StringIO()
                with patch.object(runner, 'WORKING_DIR', root), \
                     patch.object(ok_main, 'create_app', return_value=fake_app):
                    old_argv = list(sys.argv)
                    old_cwd = os.getcwd()
                    try:
                        with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
                            rc_lg = runner.launch_game_in_process(timeout=180)
                    finally:
                        sys.argv = old_argv
                        os.chdir(old_cwd)
                self.assertEqual(rc_lg, expected_rc)
                self.assertTrue(fake_app.quit_called)
                if not succeeded:
                    self.assertIn('LAUNCH_FAILED', err_buf.getvalue())


if __name__ == '__main__':
    unittest.main()
