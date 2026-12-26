"""Hilbert Hotel flight recorder & static-stuck tracker.

Pure-portable (no top-level win32/ok/PySide6 imports). Captures a bounded
in-memory ring buffer of structured decision events and UID-masked JPEG
keyframes, flushing to disk only when a run stops so post-mortem diagnosis
explains the 10-second sequence leading to a stop rather than one frozen PNG.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
from pathlib import Path
from time import monotonic

_UID_BOX_1080P = (30, 1045, 240, 1078)
_DEFAULT_TRACE_DIR = Path('reports') / 'hotel_traces'
_THUMB_SIZE = (32, 18)


def _is_bgr_1080p(frame) -> bool:
    shape = getattr(frame, 'shape', ())
    return (
        len(shape) == 3
        and shape[:2] == (1080, 1920)
        and shape[2] >= 3
        and hasattr(frame, '__array_interface__')
    )


def _mask_uid_copy(frame):
    """Return a resized 1280x720 BGR copy with the bottom-left UID region masked."""
    import cv2
    masked = frame[:, :, :3].copy()
    x1, y1, x2, y2 = _UID_BOX_1080P
    roi = masked[y1:y2, x1:x2]
    if roi.size:
        masked[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (31, 31), 0)
    return cv2.resize(masked, (1280, 720), interpolation=cv2.INTER_AREA)


def _thumb(frame):
    """Compute a small grayscale thumbnail excluding UID & bottom-left ping strip."""
    import cv2
    gray = cv2.cvtColor(frame[:1030, :, :3], cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, _THUMB_SIZE, interpolation=cv2.INTER_AREA)


class StuckTracker:
    """Detect genuinely frozen non-actionable UI frames without aborting loads or animations."""

    def __init__(self):
        self._key = None
        self._thumb = None
        self._since: float | None = None

    def reset(self) -> None:
        self._key = None
        self._thumb = None
        self._since = None

    def observe(self, frame, scene_key, *, now: float | None = None) -> float:
        """Update with current frame & scene key; return uninterrupted static seconds."""
        import cv2
        ts = monotonic() if now is None else now
        if scene_key is None or not _is_bgr_1080p(frame):
            self.reset()
            return 0.0
        cur = _thumb(frame)
        if self._key != scene_key or self._thumb is None:
            self._key = scene_key
            self._thumb = cur
            self._since = ts
            return 0.0
        diff = float(cv2.absdiff(cur, self._thumb).mean())
        if diff > 4.0:
            self._thumb = cur
            self._since = ts
            return 0.0
        return max(0.0, ts - (self._since or ts))


class HotelFlightRecorder:
    """Bounded ring buffer of decision events and masked keyframes."""

    def __init__(
        self,
        *,
        max_events: int = 80,
        max_frames: int = 10,
        trace_dir: Path | str = _DEFAULT_TRACE_DIR,
    ):
        self.events: deque[dict] = deque(maxlen=max_events)
        self.frames: deque[tuple[str, str, bytes]] = deque(maxlen=max_frames)
        self.trace_dir = Path(trace_dir)
        self._last_capture_ts = -1.0
        self._last_event_key = None
        self._last_capture_tag = None

    def record_event(
        self,
        kind: str,
        *,
        room=None,
        tier=None,
        stage: str = '',
        action=None,
        door_counts=None,
        seen=(),
        rejected=(),
        portal=None,
        nav: dict | None = None,
        detail: str = '',
    ) -> None:
        ts_wall = datetime.now().strftime('%H:%M:%S.%f')[:-3]
        key = (
            kind,
            room,
            tier,
            stage,
            tuple(action) if isinstance(action, (list, tuple)) else action,
            tuple(door_counts) if isinstance(door_counts, (list, tuple)) else door_counts,
            tuple(seen),
            tuple(rejected),
            tuple(portal) if isinstance(portal, (list, tuple)) else portal,
            detail,
        )
        if key == self._last_event_key and self.events:
            self.events[-1]['repeat'] = self.events[-1].get('repeat', 1) + 1
            self.events[-1]['last_ts'] = ts_wall
            return
        self._last_event_key = key
        entry: dict = {'ts': ts_wall, 'kind': kind, 'repeat': 1}
        if room is not None:
            entry['room'] = list(room)
        if tier:
            entry['tier'] = tier
        if stage:
            entry['stage'] = stage
        if action is not None:
            entry['action'] = list(action) if isinstance(action, tuple) else action
        if door_counts is not None:
            entry['door_counts'] = list(door_counts)
        if seen:
            entry['seen'] = list(seen)[:8]
        if rejected:
            entry['rejected'] = list(rejected)[:8]
        if portal is not None:
            entry['portal'] = list(portal)
        if nav:
            entry['nav'] = nav
        if detail:
            entry['detail'] = detail[:240]
        self.events.append(entry)

    def maybe_capture(
        self,
        frame,
        tag: str,
        *,
        force: bool = False,
        min_interval: float = 1.2,
    ) -> bool:
        """Encode a masked 720p JPEG snapshot if eligible; returns True when stored."""
        if not _is_bgr_1080p(frame):
            return False
        now = monotonic()
        if not force and tag == self._last_capture_tag and now - self._last_capture_ts < min_interval:
            return False
        try:
            import cv2
            small = _mask_uid_copy(frame)
            ok, buf = cv2.imencode('.jpg', small, [int(cv2.IMWRITE_JPEG_QUALITY), 72])
            if not ok:
                return False
            ts_wall = datetime.now().strftime('%H%M%S_%f')[:-3]
            safe_tag = ''.join(ch for ch in str(tag) if ch.isalnum() or '\u4e00' <= ch <= '\u9fff' or ch in '_-')[:18] or 'frame'
            self.frames.append((ts_wall, safe_tag, buf.tobytes()))
            self._last_capture_ts = now
            self._last_capture_tag = tag
            return True
        except Exception:
            return False

    def dump(
        self,
        stop_message: str,
        *,
        last_frame=None,
        room=None,
        tier=None,
        nav: dict | None = None,
        extra: dict | None = None,
    ) -> Path | None:
        """Flush buffered events and keyframes to disk; never raise into caller."""
        try:
            if last_frame is not None:
                self.maybe_capture(last_frame, 'stop', force=True)
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
            saved_frames: list[str] = []
            for idx, (ts_wall, tag, blob) in enumerate(self.frames):
                fpath = self.trace_dir / f'{stamp}_{idx:02d}_{ts_wall}_{tag}.jpg'
                fpath.write_bytes(blob)
                saved_frames.append(str(fpath))
            payload = {
                'created_at': datetime.now().isoformat(timespec='seconds'),
                'stop_message': stop_message,
                'room': list(room) if room else None,
                'tier': tier,
                'nav': nav or {},
                'extra': extra or {},
                'keyframes': saved_frames,
                'events': list(self.events),
            }
            trace_path = self.trace_dir / f'{stamp}_trace.json'
            trace_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            return trace_path
        except OSError:
            return None
