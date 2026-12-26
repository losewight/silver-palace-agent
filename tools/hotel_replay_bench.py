"""Offline regression benchmark for Hilbert Hotel pure-vision detectors.

Scans local hotel screenshots (never committed) and compares detector outputs
and latency against a saved baseline JSON so threshold tweaks cannot silently
regress earlier rooms.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from src.daily_flow.modules import hotel_door, hotel_special  # noqa: E402


def _load_bgr(path: str):
    buf = np.fromfile(path, dtype=np.uint8)
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def _norm(val):
    if isinstance(val, (list, tuple)):
        return [_norm(v) for v in val]
    if isinstance(val, np.integer):
        return int(val)
    if isinstance(val, np.floating):
        return round(float(val), 4)
    return val


def run_detectors(frame) -> dict:
    return {
        'far_hall_portal_x': _norm(hotel_door.far_hall_portal_x(frame)),
        'near_portal': _norm(hotel_door.find_near_portal(frame, threshold=False)),
        'near_portal_threshold': _norm(hotel_door.find_near_portal(frame, threshold=True)),
        'floor_portals': _norm(list(hotel_door._floor_portals(frame))),
        'panel_openings': _norm(list(hotel_door._panel_openings(frame))),
        'threshold_openings': _norm(list(hotel_door._threshold_openings(frame, floor_only=True))),
        'left_curtain': _norm(hotel_door.left_curtain(frame)),
        'open_side': _norm(hotel_door.open_side(frame)),
        'checkout_marker': _norm(hotel_special.checkout_marker(frame)),
        'phone_marker': _norm(hotel_special.phone_marker(frame)),
    }


def evaluate_dir(shot_dir: Path, pattern: str) -> dict:
    paths = sorted(glob.glob(str(shot_dir / pattern)))
    frames: dict[str, dict] = {}
    counts: dict[str, int] = {}
    elapsed_ms = 0.0
    skipped = 0
    for path in paths:
        im = _load_bgr(path)
        if im is None or im.shape[:2] != (1080, 1920):
            skipped += 1
            continue
        t0 = time.perf_counter()
        row = run_detectors(im)
        elapsed_ms += (time.perf_counter() - t0) * 1000.0
        key = os.path.basename(path)
        frames[key] = row
        for k, v in row.items():
            if v not in (None, [], ()):
                counts[k] = counts.get(k, 0) + 1
    n = len(frames)
    return {
        'frame_count': n,
        'skipped': skipped,
        'total_ms': round(elapsed_ms, 1),
        'mean_ms': round(elapsed_ms / n, 2) if n else 0.0,
        'hit_counts': dict(sorted(counts.items())),
        'frames': frames,
    }


def compare_reports(base: dict, curr: dict) -> list[str]:
    lines: list[str] = []
    all_keys = sorted(set(base.get('frames', {})) | set(curr.get('frames', {})))
    diffs = 0
    for fname in all_keys:
        b = base.get('frames', {}).get(fname)
        c = curr.get('frames', {}).get(fname)
        if b is None:
            lines.append(f'  + NEW FRAME: {fname}')
            continue
        if c is None:
            lines.append(f'  - MISSING FRAME: {fname}')
            continue
        for det in sorted(set(b) | set(c)):
            if b.get(det) != c.get(det):
                diffs += 1
                tag = 'GAIN' if b.get(det) in (None, []) else ('LOSS' if c.get(det) in (None, []) else 'CHG ')
                lines.append(f'  [{tag}] {fname} :: {det}: {b.get(det)} -> {c.get(det)}')
    dt = curr['mean_ms'] - base['mean_ms']
    header = (
        f'Frames: {curr["frame_count"]} (base {base["frame_count"]}) | '
        f'Mean latency: {curr["mean_ms"]:.2f}ms/frame ({dt:+.2f}ms) | '
        f'Detector diffs: {diffs}'
    )
    return [header, *lines]


def main() -> int:
    parser = argparse.ArgumentParser(description='Hilbert Hotel offline CV replay benchmark.')
    parser.add_argument('--dir', default=str(ROOT / 'screenshots'))
    parser.add_argument('--pattern', default='*_旅馆待接手_original.png')
    parser.add_argument('--save-baseline', default='')
    parser.add_argument('--compare', default='')
    args = parser.parse_args()

    report = evaluate_dir(Path(args.dir), args.pattern)
    print(f'Evaluated {report["frame_count"]} frames (skipped {report["skipped"]}) in {report["total_ms"]:.1f}ms ({report["mean_ms"]:.2f}ms/frame)')
    print('Hit counts:')
    for k, v in report['hit_counts'].items():
        print(f'  {k:24s}: {v}')

    if args.save_baseline:
        out = Path(args.save_baseline)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Saved baseline -> {out}')

    if args.compare:
        base_path = Path(args.compare)
        base = json.loads(base_path.read_text(encoding='utf-8'))
        print('\nBaseline diff:')
        for line in compare_reports(base, report):
            print(line)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
