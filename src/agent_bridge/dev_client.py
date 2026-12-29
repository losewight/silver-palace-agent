"""Portable client for ok-script's native LocalMcpServer, screenshots, and graceful stop.

Contains zero top-level imports of win32*, psutil, ok, PySide6, PIL, cv2, or numpy so it
passes tests.test_platform_imports and keeps cold CLI startup fast.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
import hashlib
import io
import json
import os
from pathlib import Path
import re
import time
from typing import Any
import urllib.error
import urllib.request

from src.agent_bridge.config_manager import discover_local_mcp_servers, list_oksp_processes

_LOG_PREFIX_RE = re.compile(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+[A-Z]+\s+\S+\s+')
_SHORT_PREFIX_RE = re.compile(r'^\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+[A-Z]+\s+\S+\s+')
_DERIVED_SHOT_RE = re.compile(r'^[0-9a-f]{32}_[0-9a-f]{16}(?:_(?:w|r)[0-9x]+)?\.(?:webp|jpg|png)$')
_ACTIVE_SESSION: ContextVar[dict[str, Any] | None] = ContextVar('oksp_active_native_session', default=None)
_DEV_NOISE_SUBSTRINGS = (
    'FeatureSet:read_from_json ',
    'DeviceManager:update_pc_device ',
    'DefaultOCRInit',
    'ok:app path ',
)
_ACTIVE_STOP_STATES = frozenset({'queued', 'launching', 'launching_game', 'connecting', 'running'})


class NativeMcpHttpClient:
    """Minimal stdlib Streamable HTTP client for ok-script's LocalMcpServer."""

    def __init__(self, url: str, token: str, timeout: float = 20.0):
        self.url = url
        self.token = token
        self.timeout = timeout
        self.session_id: str | None = None
        self._req_id = 0

    def _post(self, payload: dict[str, Any], *, expect_response: bool = True) -> dict[str, Any] | None:
        body = json.dumps(payload).encode('utf-8')
        headers = {
            'Authorization': f'Bearer {self.token}',
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
        }
        if self.session_id:
            headers['mcp-session-id'] = self.session_id
        req = urllib.request.Request(self.url, data=body, headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get('mcp-session-id') or resp.headers.get('Mcp-Session-Id')
                if sid:
                    self.session_id = sid
                raw = resp.read().decode('utf-8', errors='replace').strip()
                if not expect_response or not raw:
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', errors='replace')[:500]
            raise RuntimeError(f'Native MCP HTTP {exc.code}: {detail}') from exc

    def initialize(self) -> None:
        self._req_id += 1
        self._post({
            'jsonrpc': '2.0',
            'id': self._req_id,
            'method': 'initialize',
            'params': {
                'protocolVersion': '2025-03-26',
                'capabilities': {},
                'clientInfo': {'name': 'ok-sp-cli', 'version': '2.0'},
            },
        })
        self._post({
            'jsonrpc': '2.0',
            'method': 'notifications/initialized',
            'params': {},
        }, expect_response=False)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        if not self.session_id:
            self.initialize()
        self._req_id += 1
        resp = self._post({
            'jsonrpc': '2.0',
            'id': self._req_id,
            'method': 'tools/call',
            'params': {'name': name, 'arguments': arguments or {}},
        })
        if not resp:
            return None
        if 'error' in resp:
            raise RuntimeError(f'Native MCP error: {resp["error"]}')
        result = resp.get('result', {})
        if isinstance(result, dict):
            if result.get('isError'):
                texts = [c.get('text', '') for c in result.get('content', []) if isinstance(c, dict)]
                raise RuntimeError('Native MCP tool error: ' + '\n'.join(texts))
            if 'structuredContent' in result and result['structuredContent'] is not None:
                sc = result['structuredContent']
                if isinstance(sc, dict) and list(sc.keys()) == ['result']:
                    return sc['result']
                return sc
            contents = result.get('content', [])
            if len(contents) == 1 and isinstance(contents[0], dict) and contents[0].get('type') == 'text':
                txt = contents[0].get('text', '')
                try:
                    return json.loads(txt)
                except ValueError:
                    return txt
        return result

    def close(self) -> None:
        sid = self.session_id
        self.session_id = None
        if not sid:
            return
        headers = {
            'Authorization': f'Bearer {self.token}',
            'mcp-session-id': sid,
        }
        req = urllib.request.Request(self.url, headers=headers, method='DELETE')
        try:
            with urllib.request.urlopen(req, timeout=2.0):
                pass
        except Exception:
            pass


@contextlib.contextmanager
def _native_session(root: Path):
    state: dict[str, Any] = {'root': Path(root).resolve(), 'client': None, 'srv': None}
    token = _ACTIVE_SESSION.set(state)
    try:
        yield state
    finally:
        _ACTIVE_SESSION.reset(token)
        client = state.get('client')
        if client is not None:
            client.close()


def _is_retryable_native_error(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, urllib.error.URLError)):
        return True
    msg = str(exc)
    return (
        'Native MCP HTTP 401' in msg
        or 'Native MCP HTTP 404' in msg
        or 'Session not found' in msg
        or ('session' in msg.casefold() and 'expired' in msg.casefold())
    )


def call_native_tool(
    root: Path,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    timeout: float = 20.0,
    allow_retry: bool = True,
) -> tuple[Any, dict[str, Any]]:
    """Discover a live ok-script LocalMcpServer and invoke one tool (reusing active session when present)."""
    root_resolved = Path(root).resolve()
    session = _ACTIVE_SESSION.get()
    reuse = session is not None and session.get('root') == root_resolved

    def _connect() -> tuple[NativeMcpHttpClient, dict[str, Any]]:
        servers = discover_local_mcp_servers([root_resolved])
        if not servers:
            raise RuntimeError(
                '未发现运行中的 ok-sp 原生 MCP Server。请先执行 dev start 或带 --keep-mcp-alive 启动计划。'
            )
        srv_info = servers[0]
        return NativeMcpHttpClient(srv_info['url'], srv_info['token'], timeout=timeout), srv_info

    if reuse:
        assert session is not None
        if session.get('client') is None:
            client, srv = _connect()
            session['client'] = client
            session['srv'] = srv
        else:
            client = session['client']
            srv = session['srv']
            client.timeout = timeout
        try:
            return client.call_tool(name, arguments), srv
        except Exception as exc:
            if allow_retry and _is_retryable_native_error(exc):
                try:
                    client.close()
                except Exception:
                    pass
                session['client'] = None
                session['srv'] = None
                client, srv = _connect()
                session['client'] = client
                session['srv'] = srv
                return client.call_tool(name, arguments), srv
            raise

    client, srv = _connect()
    try:
        return client.call_tool(name, arguments), srv
    except Exception as exc:
        if allow_retry and _is_retryable_native_error(exc):
            client.close()
            servers = discover_local_mcp_servers([root_resolved])
            if servers:
                srv = servers[0]
                client = NativeMcpHttpClient(srv['url'], srv['token'], timeout=timeout)
                return client.call_tool(name, arguments), srv
        raise
    finally:
        client.close()


def _prune_derived_screenshots(folder: Path, *, keep: int = 30, protect: Path | None = None) -> None:
    """Keep derived observation screenshots bounded; never touches raw 32-hex PNGs."""
    try:
        ranked: list[tuple[float, str, Path]] = []
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.is_file() or not _DERIVED_SHOT_RE.match(entry.name):
                    continue
                try:
                    mt = entry.stat().st_mtime
                except OSError:
                    continue
                ranked.append((mt, entry.name, Path(entry.path)))
    except OSError:
        return
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    protect_resolved = protect.resolve() if protect is not None else None
    kept = 0
    for _mt, _name, fp in ranked:
        if protect_resolved is not None and fp.resolve() == protect_resolved:
            kept += 1
            continue
        if kept < max(0, int(keep)):
            kept += 1
            continue
        try:
            fp.unlink(missing_ok=True)
        except OSError:
            pass


def postprocess_screenshot(
    raw_bytes: bytes,
    src_path: Path,
    *,
    region: list[int] | tuple[int, ...] | None = None,
    max_width: int = 1280,
    fmt: str = 'webp',
    quality: int = 80,
    if_changed_since: str = '',
    out_path: Path | str | None = None,
) -> dict[str, Any]:
    """Crop, resize, and re-encode a screenshot (defaults to 1280px WebP q=80)."""
    norm_fmt = (fmt or 'webp').strip().lower()
    if norm_fmt == 'jpg':
        norm_fmt = 'jpeg'
    if norm_fmt not in ('png', 'jpeg', 'webp'):
        raise ValueError(f'不支持的图片格式 {fmt!r}，可选：png / jpeg / webp')
    q = max(1, min(int(quality), 95))
    mw = int(max_width or 0)
    if mw < 0:
        raise ValueError('max_width 不能为负数')

    crop_box: tuple[int, int, int, int] | None = None
    if region is not None:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise ValueError('region 必须是 [x, y, w, h] 4 个整数')
        rx, ry, rw, rh = (int(v) for v in region)
        if rw <= 0 or rh <= 0:
            raise ValueError('region 的 w 与 h 必须大于 0')
        crop_box = (rx, ry, rw, rh)

    src_path = Path(src_path)
    # Zero-PIL fast path when requesting raw PNG untouched
    if crop_box is None and mw == 0 and norm_fmt == 'png':
        sha = hashlib.sha256(raw_bytes).hexdigest()[:16]
        if if_changed_since and if_changed_since.strip() == sha:
            return {'unchanged': True, 'sha256': sha}
        target = Path(out_path) if out_path else src_path
        if out_path:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw_bytes)
        return {'path': str(target), 'format': 'png', 'bytes': len(raw_bytes), 'sha256': sha}

    raw_sha = hashlib.sha256(raw_bytes).hexdigest()[:16]
    if crop_box is None and if_changed_since and if_changed_since.strip() == raw_sha:
        return {'unchanged': True, 'sha256': raw_sha}

    from PIL import Image

    im = Image.open(io.BytesIO(raw_bytes))
    if crop_box is not None:
        rx, ry, rw, rh = crop_box
        left = max(0, min(rx, im.width))
        top = max(0, min(ry, im.height))
        right = max(0, min(rx + rw, im.width))
        bottom = max(0, min(ry + rh, im.height))
        if right <= left or bottom <= top:
            raise ValueError(f'region {list(crop_box)} 超出截图尺寸 {im.width}x{im.height}')
        im = im.crop((left, top, right, bottom))
        sha = hashlib.sha256(im.tobytes()).hexdigest()[:16]
        if if_changed_since and if_changed_since.strip() == sha:
            return {'unchanged': True, 'sha256': sha, 'region': [left, top, right - left, bottom - top]}
    else:
        sha = raw_sha

    if mw > 0 and im.width > mw:
        nh = max(1, round(im.height * (mw / im.width)))
        im = im.resize((mw, nh), Image.Resampling.LANCZOS)
    if norm_fmt == 'jpeg' and im.mode not in ('RGB', 'L'):
        im = im.convert('RGB')

    buf = io.BytesIO()
    if norm_fmt == 'png':
        im.save(buf, format='PNG')
        ext = 'png'
    elif norm_fmt == 'jpeg':
        im.save(buf, format='JPEG', quality=q)
        ext = 'jpg'
    else:
        im.save(buf, format='WEBP', quality=q)
        ext = 'webp'

    data = buf.getvalue()
    if out_path:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
    else:
        tag_parts = [sha]
        if crop_box is not None:
            tag_parts.append(f'r{im.width}x{im.height}')
        elif mw > 0:
            tag_parts.append(f'w{im.width}')
        dest = src_path.with_name(f'{src_path.stem}_{"_".join(tag_parts)}.{ext}')
    dest.write_bytes(data)
    if not out_path:
        _prune_derived_screenshots(dest.parent, protect=dest)
    return {
        'path': str(dest),
        'width': im.width,
        'height': im.height,
        'format': norm_fmt,
        'bytes': len(data),
        'sha256': sha,
    }


def live_screenshot(
    root: Path,
    *,
    region: list[int] | tuple[int, ...] | None = None,
    max_width: int = 1280,
    fmt: str = 'webp',
    quality: int = 80,
    if_changed_since: str = '',
    out_path: Path | str | None = None,
) -> dict[str, Any]:
    """Capture a live screenshot from the running ok-sp runtime."""
    res, srv = call_native_tool(root, 'screenshot')
    srv_meta = {'url': srv['url'], 'pid': srv['pid']}
    if not isinstance(res, dict) or not res.get('path'):
        return {'server': srv_meta, 'screenshot': res}
    src_path = Path(res['path'])
    if not src_path.is_file():
        return {'server': srv_meta, 'screenshot': res}
    processed = postprocess_screenshot(
        src_path.read_bytes(),
        src_path,
        region=region,
        max_width=max_width,
        fmt=fmt,
        quality=quality,
        if_changed_since=if_changed_since,
        out_path=out_path,
    )
    return {'server': srv_meta, 'screenshot': {**res, **processed}}


def _is_dev_noise(line: str) -> bool:
    return any(tok in line for tok in _DEV_NOISE_SUBSTRINGS)


def _dedup_key(line: str) -> str:
    s = _LOG_PREFIX_RE.sub('', line, count=1)
    if s == line:
        s = _SHORT_PREFIX_RE.sub('', line, count=1)
    return s


def extract_run_log_tail(log_path: Path | str, *, max_chars: int = 2000) -> str:
    """Read a run_code run.log, filter startup noise, fold duplicates, and cap to max_chars."""
    path = Path(log_path)
    if not path.is_file():
        return ''
    try:
        raw = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''
    kept = [ln for ln in raw.splitlines() if ln.strip() and not _is_dev_noise(ln)]
    if not kept:
        return ''
    folded: list[str] = []
    cur_line = kept[0]
    cur_key = _dedup_key(cur_line)
    cur_count = 1
    for ln in kept[1:]:
        k = _dedup_key(ln)
        if k and k == cur_key:
            cur_count += 1
        else:
            folded.append(f'{cur_line} [x{cur_count}]' if cur_count > 1 else cur_line)
            cur_line = ln
            cur_key = k
            cur_count = 1
    folded.append(f'{cur_line} [x{cur_count}]' if cur_count > 1 else cur_line)

    cap = max(120, int(max_chars))
    selected: list[str] = []
    total = 0
    for ln in reversed(folded):
        add = len(ln) + (1 if selected else 0)
        if selected and total + add > cap:
            break
        selected.append(ln)
        total += add
    selected.reverse()
    out = '\n'.join(selected)
    if len(out) > cap:
        out = out[-cap:]
    return out


def _resolve_run_log_path(status: dict[str, Any] | Any) -> Path | None:
    if not isinstance(status, dict):
        return None
    for key in ('log_path', 'log'):
        val = status.get(key)
        if isinstance(val, str) and val and Path(val).is_file():
            return Path(val)
    artifacts = status.get('artifacts')
    if isinstance(artifacts, dict):
        val = artifacts.get('log') or artifacts.get('run_log')
        if isinstance(val, str) and val and Path(val).is_file():
            return Path(val)
    for dir_key in ('artifact_directory', 'artifacts_dir', 'artifact_dir', 'run_dir'):
        d = status.get(dir_key)
        if isinstance(d, str) and d:
            cand = Path(d) / 'run.log'
            if cand.is_file():
                return cand
    return None


def run_code(
    root: Path,
    source: str,
    *,
    wait_seconds: int = 30,
    capture_after: bool = False,
    capture_max_width: int = 1280,
    capture_format: str = 'webp',
    capture_quality: int = 80,
    max_log_chars: int = 2000,
) -> dict[str, Any]:
    """Execute a live Python probe snippet on ok-sp's executor, inline log_tail, and optionally capture a frame."""
    with _native_session(root):
        submitted, srv = call_native_tool(root, 'run_code', {'source': source}, allow_retry=False)
        run_id = submitted.get('run_id') if isinstance(submitted, dict) else None
        if not run_id:
            out: dict[str, Any] = {'server': {'url': srv['url'], 'pid': srv['pid']}, 'run': submitted}
            if capture_after:
                out['screenshot'] = live_screenshot(
                    root,
                    max_width=capture_max_width,
                    fmt=capture_format,
                    quality=capture_quality,
                ).get('screenshot')
            return out

        deadline = time.monotonic() + max(2, min(int(wait_seconds), 180))
        status = submitted
        completed = False
        while time.monotonic() < deadline:
            status, srv = call_native_tool(root, 'get_run_status', {'run_id': run_id})
            if isinstance(status, dict) and status.get('state') in ('succeeded', 'failed', 'cancelled'):
                completed = True
                break
            time.sleep(0.35)

        result: dict[str, Any] = {
            'server': {'url': srv['url'], 'pid': srv['pid']},
            'run': status,
        }
        if not completed:
            result['timed_out'] = True
            try:
                stopped_status, _ = call_native_tool(
                    root,
                    'stop_task',
                    {'run_id': run_id},
                    timeout=5.0,
                    allow_retry=False,
                )
                result['stop_requested'] = True
                if isinstance(stopped_status, dict):
                    result['run'] = stopped_status
                    status = stopped_status
            except Exception as exc:
                result['stop_error'] = f'{type(exc).__name__}: {exc}'

        log_path = _resolve_run_log_path(status)
        if log_path is not None:
            tail = extract_run_log_tail(log_path, max_chars=max_log_chars)
            if tail:
                result['log_tail'] = tail
        if capture_after:
            if not completed:
                result['screenshot_skipped'] = 'run_code_timed_out'
            else:
                try:
                    shot = live_screenshot(
                        root,
                        max_width=capture_max_width,
                        fmt=capture_format,
                        quality=capture_quality,
                    )
                    result['screenshot'] = shot.get('screenshot')
                except Exception as exc:
                    result['screenshot_error'] = f'{type(exc).__name__}: {exc}'
        return result


def reload_tasks(root: Path, task_ids: list[str] | None = None, *, wait_seconds: int = 15) -> dict[str, Any]:
    """Hot-reload modified task modules inside the running ok-sp runtime."""
    args = {'task_ids': task_ids} if task_ids is not None else {}
    with _native_session(root):
        submitted, srv = call_native_tool(root, 'reload_tasks', args)
        run_id = submitted.get('run_id') if isinstance(submitted, dict) else None
        if not run_id:
            return {'server': {'url': srv['url'], 'pid': srv['pid']}, 'reload': submitted}
        deadline = time.monotonic() + max(2, min(int(wait_seconds), 60))
        status = submitted
        while time.monotonic() < deadline:
            status, srv = call_native_tool(root, 'get_run_status', {'run_id': run_id})
            if isinstance(status, dict) and status.get('state') in ('succeeded', 'failed', 'cancelled'):
                break
            time.sleep(0.3)
        return {'server': {'url': srv['url'], 'pid': srv['pid']}, 'reload': status}


def list_runtime_tasks(root: Path) -> dict[str, Any]:
    """List registered tasks and source paths inside the running ok-sp native MCP runtime."""
    tasks, srv = call_native_tool(root, 'list_tasks')
    return {'server': {'url': srv['url'], 'pid': srv['pid']}, 'tasks': tasks}


def _find_run_file(root: Path, run_id: str = '') -> Path | None:
    runs_dir = Path(root) / 'reports' / 'agent' / 'runs'
    if run_id:
        p = runs_dir / f'{run_id}.json'
        return p if p.is_file() else None
    if not runs_dir.is_dir():
        return None
    best_path: Path | None = None
    best_mtime = -1
    try:
        with os.scandir(runs_dir) as it:
            for entry in it:
                name = entry.name
                if not name.endswith('.json') or name.endswith('.backup.json') or not entry.is_file():
                    continue
                mt = entry.stat().st_mtime_ns
                if mt > best_mtime:
                    best_mtime = mt
                    best_path = Path(entry.path)
    except OSError:
        return None
    return best_path


def stop_running(
    root: Path,
    *,
    reason: str = 'Agent requested graceful stop',
    run_id: str = '',
    force: bool = False,
) -> dict[str, Any]:
    """Gracefully stop running ok-sp via .cancel sentinel + native MCP exit_process."""
    root = Path(root)
    actions: list[dict[str, Any]] = []
    rf = _find_run_file(root, run_id.strip())
    if rf is not None:
        try:
            rec = json.loads(rf.read_text(encoding='utf-8'))
            if rec.get('state') in _ACTIVE_STOP_STATES or rec.get('mcp_kept_alive'):
                cf = rf.with_suffix('.cancel')
                cf.write_text(reason, encoding='utf-8')
                actions.append({'method': 'cancel_sentinel', 'run_id': rec.get('run_id'), 'file': str(cf)})
        except Exception as exc:
            actions.append({'method': 'cancel_sentinel', 'error': str(exc)})

    servers = discover_local_mcp_servers([root])
    for srv in servers:
        client = NativeMcpHttpClient(srv['url'], srv['token'], timeout=8.0)
        try:
            ack = client.call_tool('exit_process', {'reason': reason})
            actions.append({'method': 'native_mcp_exit', 'pid': srv['pid'], 'url': srv['url'], 'ack': ack})
        except Exception as exc:
            actions.append({'method': 'native_mcp_exit', 'pid': srv['pid'], 'error': str(exc)})
        finally:
            try:
                client.close()
            except Exception:
                pass

    if force:
        import psutil

        for proc_info in list_oksp_processes():
            pid = proc_info['pid']
            try:
                psutil.Process(pid).terminate()
                actions.append({'method': 'terminate', 'pid': pid, 'ok': True})
            except Exception as exc:
                actions.append({'method': 'terminate', 'pid': pid, 'error': str(exc)})

    if not actions:
        return {
            'stopped': False,
            'message': '未发现运行中的 Agent 计划或原生 MCP Server。若仍有手动启动的 ok-sp 窗口在跑，可传 --force 或按 F10 停止。',
            'oksp_processes': list_oksp_processes(),
        }
    any_ok = any(isinstance(a, dict) and 'error' not in a for a in actions)
    if not any_ok:
        return {
            'stopped': False,
            'message': '尝试停止失败（若目标为提权进程，请在管理员终端重试或按 F10 急停）',
            'actions': actions,
            'oksp_processes': list_oksp_processes(),
        }
    return {'stopped': True, 'actions': actions}
