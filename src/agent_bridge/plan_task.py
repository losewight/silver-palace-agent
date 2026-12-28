"""Multi-task pipeline BaseTask driven by natural-language plans from Antigravity."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import time
import traceback
from typing import Any

from ok import BaseTask
from ok.core.events import communicate
from ok.task.exceptions import FinishedException, TaskDisabledException
from ok.task.TaskExecutor import error_screenshot_name, prevent_sleeping

from src.agent_bridge.catalog import resolve_task_name
from src.agent_bridge.config_manager import (
    apply_task_config,
    blocking_pending_for_tasks,
    get_task_config,
    inspect_pending,
    restore_configs,
    snapshot_configs,
)
from src.agent_bridge.runner import PLAN_ENV, RUN_FILE_ENV
from src.daily_flow.journal import PendingOperationError
from src.daily_flow.window_retry import INTERRUPTIONS


def _blocking_pending(root: Path, task_name: str | None = None) -> dict[str, Any]:
    return blocking_pending_for_tasks(root, [task_name] if task_name else ['DailyUnifiedTask'])



def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _json_safe(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    return repr(obj)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.stem}_', suffix='.tmp', dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


_ACTIVE_RUN_STATES = frozenset({'running', 'queued', 'connecting', 'launching'})
_DIAGNOSTIC_RUN_STATES = frozenset({'failed', 'blocked_pending', 'partial'})
_RUN_SUFFIXES = ('.events.jsonl', '.console.log', '.backup.json', '.final.png', '.cancel', '.json')


def _run_stem(name: str) -> str | None:
    for suffix in _RUN_SUFFIXES:
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return None


def prune_agent_runs(
    runs_dir: Path,
    *,
    keep_runs: int = 30,
    keep_final_pngs: int = 10,
    keep_diagnostic: int = 20,
    protect: str | None = None,
) -> list[Path]:
    """Bounded retention for agent run artifacts inside runs_dir (never touches configs/)."""
    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return []
    groups: dict[str, list[Path]] = {}
    pngs: list[tuple[float, str, Path]] = []
    for entry in runs_dir.iterdir():
        if not entry.is_file() or entry.name.endswith('.tmp'):
            continue
        stem = _run_stem(entry.name)
        if not stem:
            continue
        groups.setdefault(stem, []).append(entry)
        if entry.name.endswith('.final.png'):
            try:
                pngs.append((entry.stat().st_mtime, stem, entry))
            except OSError:
                continue

    removed: list[Path] = []
    # 1. Cap .final.png files first (they dominate disk usage at ~3 MB each)
    pngs.sort(key=lambda item: (item[0], item[1]), reverse=True)
    kept_pngs = 0
    for _mtime, stem, path in pngs:
        if stem == protect or kept_pngs < max(0, keep_final_pngs):
            kept_pngs += 1
            continue
        try:
            path.unlink(missing_ok=True)
            removed.append(path)
        except OSError:
            pass

    # 2. Cap run records while preserving active runs and recent diagnostic runs
    ranked: list[tuple[float, str, list[Path]]] = []
    for stem, files in groups.items():
        mtimes = []
        for fp in files:
            try:
                mtimes.append(fp.stat().st_mtime)
            except OSError:
                continue
        ranked.append((max(mtimes, default=0.0), stem, files))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)

    kept_normal = 0
    kept_diag = 0
    for _mtime, stem, files in ranked:
        if stem == protect:
            kept_normal += 1
            continue
        if kept_normal < max(0, keep_runs):
            kept_normal += 1
            continue
        state = ''
        meta_path = runs_dir / f'{stem}.json'
        if meta_path.is_file():
            try:
                state = str(json.loads(meta_path.read_text(encoding='utf-8')).get('state') or '')
            except (OSError, ValueError):
                state = 'failed'  # keep unreadable metadata conservatively
        if state in _ACTIVE_RUN_STATES:
            continue
        if state in _DIAGNOSTIC_RUN_STATES and kept_diag < max(0, keep_diagnostic):
            kept_diag += 1
            continue
        for fp in files:
            try:
                fp.unlink(missing_ok=True)
                removed.append(fp)
            except OSError:
                pass
    return removed


def _append_event(events_path: Path, event: dict[str, Any]) -> None:
    events_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({'ts': _now_iso(), **event}, ensure_ascii=False)
    with events_path.open('a', encoding='utf-8') as fh:
        fh.write(line + '\n')


def _list_files(folder: Path, pattern: str) -> set[Path]:
    if not folder.is_dir():
        return set()
    return {p.resolve() for p in folder.glob(pattern) if p.is_file()}


def _save_final_screenshot(executor: Any, target_path: Path) -> str | None:
    """Best-effort privacy-blurred terminal frame capture (zero focus steal, zero input)."""
    try:
        frame = None
        get_snap = getattr(executor, 'get_frame_snapshot', None)
        if callable(get_snap):
            snap = get_snap()
            if snap is not None:
                frame = snap[0]
        if frame is None:
            frame = getattr(executor, '_frame', None)
        if frame is None:
            frame = getattr(executor, '_last_frame', None)
        if frame is None or getattr(frame, 'size', 0) == 0:
            return None

        import cv2
        from src.config import blur_area

        arr = frame.copy()
        h, w = arr.shape[:2]
        if h <= 0 or w <= 0:
            return None
        try:
            box = blur_area(w, h)
            x0 = max(0, min(w, int(box.x)))
            y0 = max(0, min(h, int(box.y)))
            x1 = max(x0, min(w, int(box.x + box.width)))
            y1 = max(y0, min(h, int(box.y + box.height)))
            if x1 > x0 and y1 > y0:
                roi = arr[y0:y1, x0:x1]
                arr[y0:y1, x0:x1] = cv2.GaussianBlur(roi, (51, 51), 0)
        except Exception:
            pass

        ok, buf = cv2.imencode('.png', arr)
        if not ok:
            return None
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = target_path.with_suffix('.tmp.png')
        tmp.write_bytes(buf.tobytes())
        tmp.replace(target_path)
        return str(target_path)
    except Exception:
        return None


def _is_safety_stop(exc: BaseException | None) -> bool:
    if INTERRUPTIONS.hard_stop is not None:
        return True
    if exc is None:
        return False
    if isinstance(exc, (FinishedException, PendingOperationError)):
        return True
    msg = str(exc)
    safety_keywords = (
        '待核验',
        '手动接管',
        'F10',
        '窗口失焦',
        '窗口身份',
        '不再匹配',
        '未保持前台',
        '结果不明',
        '已提交待核验',
    )
    return any(kw in msg for kw in safety_keywords)


def _classify_non_exception_status(
    canonical: str,
    info_snapshot: dict[str, Any],
    parsed_daily: list[dict[str, Any]],
) -> str:
    """Distinguish true success from partial/skipped outcomes that returned without raising."""
    if canonical == 'DailyUnifiedTask':
        if parsed_daily:
            overall = (parsed_daily[-1].get('report') or {}).get('overall_status')
            if overall == 'completed':
                return 'succeeded'
            if overall == 'partial':
                return 'partial'
            if overall == 'no_work':
                return 'skipped'
            return 'failed'
        cues = (str(info_snapshot.get('结论') or ''), str(info_snapshot.get('任务结果') or ''))
        if any('完成' in cue and not any(bad in cue for bad in ('部分完成', '未完成', '有模块失败',
                                                                '结果待核验', '未授权', '总超时'))
               for cue in cues):
            return 'succeeded'
        return 'partial'
    if canonical == 'TrainingTask':
        if info_snapshot.get('本轮核对场数') == '未开始':
            return 'skipped'
        stop_reason = str(info_snapshot.get('历练停止原因') or '')
        headline = str(info_snapshot.get('结果') or '')
        if stop_reason or '未继续' in headline or '跳过' in headline:
            return 'partial'
    if canonical == 'HotelTask':
        if info_snapshot.get('旅馆停止'):
            return 'partial' if info_snapshot.get('旅馆房间') else 'failed'
    return 'succeeded'


class AgentPlanTask(BaseTask):
    """Execute an ordered list of standard ok-sp tasks inside one elevated runtime."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = 'Agent 编排计划'
        self.description = '由 Antigravity Agent 生成的多阶段自动化执行计划。'

    def _find_registered_task(self, canonical: str) -> BaseTask:
        for task in self.executor.onetime_tasks:
            if type(task).__name__ == canonical:
                return task
        raise RuntimeError(f'未找到已注册任务 {canonical}（请检查 onetime_tasks 配置）')

    def _sync_live_config(self, target_task: BaseTask, new_cfg: dict[str, Any]) -> None:
        cfg_obj = getattr(target_task, 'config', None)
        if cfg_obj is None:
            return
        for key, value in new_cfg.items():
            cfg_obj[key] = value
        save = getattr(cfg_obj, 'save_file', None) or getattr(cfg_obj, 'save', None)
        if callable(save):
            try:
                save()
            except Exception:
                pass

    def run(self) -> None:
        plan_path_str = os.environ.get(PLAN_ENV, '').strip()
        if not plan_path_str:
            raise RuntimeError(f'未设置环境变量 {PLAN_ENV}，缺少执行计划文件')
        plan_path = Path(plan_path_str).resolve()
        plan = json.loads(plan_path.read_text(encoding='utf-8'))
        root = Path.cwd().resolve()

        run_id = str(plan['run_id'])
        steps = list(plan.get('steps', ()))
        if not steps:
            raise RuntimeError('执行计划 steps 为空')
        continue_on_error = bool(plan.get('continue_on_error', False))
        restore_after = bool(plan.get('restore_configs_after', False))

        run_file = Path(
            os.environ.get(RUN_FILE_ENV)
            or (root / 'reports' / 'agent' / 'runs' / f'{run_id}.json')
        ).resolve()
        events_file = run_file.with_suffix('.events.jsonl')
        cancel_file = run_file.with_suffix('.cancel')

        # Snapshot original configs before touching anything, and persist backup on disk
        step_tasks = [resolve_task_name(step['task']) for step in steps]
        backup = snapshot_configs(root, list(dict.fromkeys(step_tasks))) if restore_after else {}
        if backup:
            backup_file = run_file.with_suffix('.backup.json')
            _write_json_atomic(backup_file, {'run_id': run_id, 'configs': backup})

        record: dict[str, Any] = {
            'run_id': run_id,
            'plan_path': str(plan_path),
            'pid': os.getpid(),
            'state': 'running',
            'started_at': _now_iso(),
            'finished_at': None,
            'current_step': 0,
            'continue_on_error': continue_on_error,
            'restore_configs_after': restore_after,
            'steps': [
                {
                    'index': i,
                    'task': resolve_task_name(step['task']),
                    'note': step.get('note', ''),
                    'overrides': step.get('overrides') or {},
                    'status': 'pending',
                }
                for i, step in enumerate(steps, 1)
            ],
            'summary': '',
        }
        _write_json_atomic(run_file, record)
        _append_event(events_file, {'event': 'plan_started', 'run_id': run_id, 'pid': os.getpid(), 'steps': step_tasks})

        succeeded = 0
        partial = 0
        failed = 0
        cancelled = False

        # Clear any stale blocked state from earlier in-process runs
        INTERRUPTIONS.clear()

        try:
            for idx, (step_spec, step_rec) in enumerate(zip(steps, record['steps']), 1):
                if self.executor.exit_event.is_set() or cancel_file.exists() or not getattr(self, '_enabled', True):
                    cancelled = True
                    step_rec['status'] = 'cancelled'
                    break

                canonical = step_rec['task']
                record['current_step'] = idx

                # Hard safety check before every step: never bypass pending records!
                pending_before = _blocking_pending(root, canonical)
                if pending_before['has_pending']:
                    msg = (
                        f'存在未处理的待核验记录（{pending_before["count"]} 笔），'
                        f'已安全停止在第 {idx} 步（{canonical}）前，请先在游戏内核对并归档。'
                    )
                    step_rec['status'] = 'blocked_pending'
                    step_rec['error'] = msg
                    step_rec['pending'] = pending_before
                    failed += 1
                    _write_json_atomic(run_file, record)
                    _append_event(events_file, {'event': 'step_blocked_pending', 'step': idx, 'task': canonical, 'pending': pending_before})
                    break

                target_task = self._find_registered_task(canonical)
                overrides = step_spec.get('overrides') or {}
                if overrides:
                    applied = apply_task_config(root, canonical, overrides, dry_run=False)
                    self._sync_live_config(target_task, applied['config'])
                    step_rec['applied_diff'] = applied['diff']
                    step_rec['estimate'] = applied['estimate']
                else:
                    # Sync latest on-disk config even when overrides is empty
                    latest_disk = get_task_config(root, canonical)
                    if latest_disk['config']:
                        self._sync_live_config(target_task, latest_disk['config'])
                    step_rec['estimate'] = latest_disk['estimate']

                step_rec['status'] = 'running'
                step_rec['started_at'] = _now_iso()
                _write_json_atomic(run_file, record)
                _append_event(events_file, {'event': 'step_started', 'step': idx, 'task': canonical, 'overrides': overrides})
                self.log_info(f'Agent 计划 [{idx}/{len(steps)}] 开始执行 {canonical} ({target_task.name})')

                daily_dir = root / 'reports' / 'daily'
                err_dir = root / 'screenshots' / 'error'
                diag_dir = root / 'screenshots'
                daily_before = _list_files(daily_dir, '*.json')
                err_before = _list_files(err_dir, '*.png')
                diag_before = _list_files(diag_dir, '*.png')

                t0 = time.monotonic()
                prev_current = self.executor.current_task
                prev_enabled = getattr(target_task, '_enabled', False)
                step_exc: BaseException | None = None
                disabled_externally = False
                try:
                    if hasattr(target_task, 'info') and isinstance(target_task.info, dict):
                        target_task.info.clear()
                    # Critical: TaskExecutor.check_enabled() requires current_task._enabled == True!
                    target_task._enabled = True
                    target_task.start_time = time.time()
                    target_task.running = True
                    self.executor.current_task = target_task
                    if self.executor.interaction is not None:
                        self.executor.interaction.on_run()
                    self.executor.reset_scene()
                    prevent_sleeping(True)
                    try:
                        target_task.run()
                    finally:
                        prevent_sleeping(False)
                except FinishedException as exc:
                    step_exc = exc
                    cancelled = True
                except TaskDisabledException as exc:
                    step_exc = exc
                    if not getattr(target_task, '_enabled', True) or cancel_file.exists():
                        disabled_externally = True
                        cancelled = True
                except Exception as exc:
                    step_exc = exc
                    self.log_error(f'Agent 计划第 {idx} 步 {canonical} 异常停止：{exc}')
                    frame = getattr(self.executor, '_frame', None)
                    if frame is None:
                        frame = getattr(self.executor, '_last_frame', None)
                    if frame is not None:
                        try:
                            communicate.screenshot.emit(frame, error_screenshot_name(target_task, exc), True, None)
                            time.sleep(0.4)
                        except Exception:
                            pass
                finally:
                    if not getattr(target_task, '_enabled', True):
                        disabled_externally = True
                    target_task.running = False
                    target_task._enabled = prev_enabled
                    self.executor.current_task = prev_current

                elapsed = round(time.monotonic() - t0, 2)
                info_snapshot = _json_safe(getattr(target_task, 'info', {}) or {})
                if info_snapshot.get('旅馆停止'):
                    time.sleep(0.45)
                daily_new = sorted(_list_files(daily_dir, '*.json') - daily_before)
                err_new = sorted(_list_files(err_dir, '*.png') - err_before)
                diag_new = sorted(_list_files(diag_dir, '*.png') - diag_before)
                headline = (
                    info_snapshot.get('结论')
                    or info_snapshot.get('结果')
                    or info_snapshot.get('任务结果')
                    or ''
                )
                parsed_daily = []
                for dp in daily_new:
                    try:
                        parsed_daily.append({'path': str(dp), 'report': json.loads(dp.read_text(encoding='utf-8'))})
                    except Exception:
                        parsed_daily.append({'path': str(dp)})

                hard_stop_msg = INTERRUPTIONS.hard_stop
                step_rec['finished_at'] = _now_iso()
                step_rec['duration_sec'] = elapsed
                step_rec['headline'] = headline
                step_rec['info'] = info_snapshot
                step_rec['daily_reports'] = parsed_daily
                step_rec['error_screenshots'] = [str(p) for p in err_new]
                if diag_new:
                    step_rec['diagnostic_screenshots'] = [str(p) for p in diag_new]
                step_rec['pending_after'] = inspect_pending(root)
                blocking_after = _blocking_pending(root, canonical)
                if hard_stop_msg:
                    step_rec['hard_stop'] = hard_stop_msg

                if step_exc is None:
                    classified = _classify_non_exception_status(canonical, info_snapshot, parsed_daily)
                    step_rec['status'] = classified
                    if classified == 'succeeded':
                        succeeded += 1
                    elif classified in ('partial', 'skipped'):
                        partial += 1
                    else:
                        failed += 1
                    _append_event(events_file, {
                        'event': f'step_{classified}',
                        'step': idx,
                        'task': canonical,
                        'duration_sec': elapsed,
                        'headline': headline,
                    })
                    _write_json_atomic(run_file, record)
                    if hard_stop_msg or blocking_after['has_pending'] or disabled_externally:
                        break
                    if classified == 'failed' and not continue_on_error:
                        break
                elif isinstance(step_exc, FinishedException) or disabled_externally:
                    step_rec['status'] = 'cancelled'
                    step_rec['error'] = str(step_exc) or '任务被取消/停止'
                    _append_event(events_file, {'event': 'step_cancelled', 'step': idx, 'task': canonical})
                    _write_json_atomic(run_file, record)
                    break
                else:
                    step_rec['status'] = 'failed'
                    step_rec['error_type'] = type(step_exc).__name__
                    step_rec['error'] = str(step_exc)
                    step_rec['traceback'] = ''.join(traceback.format_exception(type(step_exc), step_exc, step_exc.__traceback__))[-2500:]
                    failed += 1
                    _append_event(events_file, {
                        'event': 'step_failed',
                        'step': idx,
                        'task': canonical,
                        'duration_sec': elapsed,
                        'error_type': type(step_exc).__name__,
                        'error': str(step_exc),
                        'headline': headline,
                        'error_screenshots': step_rec['error_screenshots'],
                    })
                    _write_json_atomic(run_file, record)
                    if not continue_on_error or _is_safety_stop(step_exc) or blocking_after['has_pending']:
                        break

                # Safe to move to next step: clear any transient blocked flag from previous step
                INTERRUPTIONS.clear()
                if idx < len(steps) and not self.executor.exit_event.is_set() and not cancel_file.exists():
                    time.sleep(1.5)
        finally:
            if restore_after and backup:
                try:
                    restored = restore_configs(root, backup)
                    record['restored_configs'] = restored
                except Exception as exc:
                    record['restore_error'] = str(exc)

            final_png = _save_final_screenshot(self.executor, run_file.with_suffix('.final.png'))
            if final_png:
                record['final_screenshot'] = final_png

            record['finished_at'] = _now_iso()
            if cancelled:
                record['state'] = 'cancelled'
            elif failed == 0 and partial == 0 and succeeded == len(steps):
                record['state'] = 'succeeded'
            elif succeeded > 0 or partial > 0:
                record['state'] = 'partial'
            else:
                record['state'] = 'failed'
            record['summary'] = (
                f'计划完成：{succeeded}/{len(steps)} 完全成功，{partial} 部分/跳过，'
                f'{failed} 失败（状态：{record["state"]}）'
            )
            _write_json_atomic(run_file, record)
            _append_event(events_file, {
                'event': 'plan_finished',
                'state': record['state'],
                'summary': record['summary'],
                **({'final_screenshot': final_png} if final_png else {}),
            })
            try:
                prune_agent_runs(run_file.parent, protect=run_file.stem)
            except OSError:
                pass
            self.info_set('计划结果', record['summary'])
