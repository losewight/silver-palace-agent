"""Fast parallel unittest runner for AI-automated iteration on ok-sp.

Runs each test module in an isolated subprocess worker pool so multi-module
regressions finish much faster on multi-core Windows machines without altering
any test semantics or sharing module-level mocks/state across files.

Usage:
    D:\\ok-sp\\python\\python.exe -X utf8 tools/run_tests_parallel.py
    D:\\ok-sp\\python\\python.exe -X utf8 tools/run_tests_parallel.py tests/test_vine*.py tests/test_agent_bridge.py
    D:\\ok-sp\\python\\python.exe -X utf8 tools/run_tests_parallel.py --jobs 6 --timeout 180
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
_RAN_RE = re.compile(r'Ran (\d+) tests? in ([\d.]+)s')
_SKIP_RE = re.compile(r'skipped=(\d+)')
_FAIL_RE = re.compile(r'failures=(\d+)')
_ERR_RE = re.compile(r'errors=(\d+)')


def _resolve_modules(patterns: list[str]) -> list[str]:
    if not patterns:
        files = sorted((ROOT / 'tests').glob('test_*.py'))
        return [f'tests.{p.stem}' for p in files]
    modules: list[str] = []
    seen: set[str] = set()
    for pat in patterns:
        matched = sorted(glob.glob(str(ROOT / pat)))
        if matched:
            for item in matched:
                p = Path(item)
                if p.suffix == '.py' and p.parent.name == 'tests':
                    mod = f'tests.{p.stem}'
                    if mod not in seen:
                        seen.add(mod)
                        modules.append(mod)
            continue
        mod = pat[:-3].replace('/', '.').replace('\\', '.') if pat.endswith('.py') else pat.replace('/', '.').replace('\\', '.')
        if not mod.startswith('tests.'):
            mod = f'tests.{mod}'
        if mod not in seen:
            seen.add(mod)
            modules.append(mod)
    return modules


def _extract_failure_excerpt(stderr_text: str, stdout_text: str, limit: int = 3500) -> str:
    combined = stderr_text or ''
    sep = '=' * 20
    idx = combined.find(sep)
    if idx != -1:
        return combined[idx:idx + limit]
    text = (combined + '\n' + (stdout_text or '')).strip()
    return text[-limit:]


def _run_one(module: str, timeout: int) -> dict:
    t0 = time.monotonic()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    try:
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', '-m', 'unittest', module],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
        )
        elapsed = time.monotonic() - t0
        tail = (proc.stderr or '') + '\n' + (proc.stdout or '')
        m = _RAN_RE.search(tail)
        ran = int(m.group(1)) if m else 0
        summary_line = ''
        for line in reversed(tail.splitlines()):
            if line.strip():
                summary_line = line.strip()
                break
        skips = int(sm.group(1)) if (sm := _SKIP_RE.search(summary_line)) else 0
        fails = int(fm.group(1)) if (fm := _FAIL_RE.search(summary_line)) else 0
        errs = int(em.group(1)) if (em := _ERR_RE.search(summary_line)) else 0
        return {
            'module': module,
            'rc': proc.returncode,
            'elapsed': elapsed,
            'ran': ran,
            'skipped': skips,
            'failures': fails,
            'errors': errs,
            'output': '' if proc.returncode == 0 else _extract_failure_excerpt(proc.stderr or '', proc.stdout or ''),
            'timed_out': False,
        }
    except subprocess.TimeoutExpired:
        return {
            'module': module,
            'rc': -1,
            'elapsed': time.monotonic() - t0,
            'ran': 0,
            'skipped': 0,
            'failures': 0,
            'errors': 1,
            'output': f'TIMEOUT after {timeout}s',
            'timed_out': True,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run ok-sp unittest modules in parallel subprocesses.')
    parser.add_argument('patterns', nargs='*', help='Optional module names or globs (e.g. tests/test_vine*.py)')
    parser.add_argument('-j', '--jobs', type=int, default=max(2, min(os.cpu_count() or 4, 6)))
    parser.add_argument('--timeout', type=int, default=180, help='Per-module timeout in seconds')
    parser.add_argument('--slowest', type=int, default=10, help='Show N slowest modules')
    args = parser.parse_args(argv)

    modules = _resolve_modules(args.patterns)
    if not modules:
        print('No test modules matched.', file=sys.stderr)
        return 2

    print(f'Running {len(modules)} modules with {args.jobs} workers (timeout={args.timeout}s)...', flush=True)
    t0 = time.monotonic()
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = {pool.submit(_run_one, mod, args.timeout): mod for mod in modules}
        for fut in as_completed(futures):
            res = fut.result()
            results.append(res)
            tag = 'PASS' if res['rc'] == 0 else ('TIME' if res['timed_out'] else 'FAIL')
            print(f'[{len(results):3d}/{len(modules)}] {tag} {res["elapsed"]:6.2f}s ({res["ran"]:3d} tests) {res["module"]}', flush=True)

    wall = time.monotonic() - t0
    total_ran = sum(r['ran'] for r in results)
    total_skip = sum(r['skipped'] for r in results)
    failed = [r for r in results if r['rc'] != 0]

    print(f'\nWall: {wall:.2f}s | Modules: {len(results)} | Tests: {total_ran} | Skipped: {total_skip} | Failed modules: {len(failed)}')
    if args.slowest > 0:
        print(f'\nSlowest {min(args.slowest, len(results))} modules:')
        for r in sorted(results, key=lambda x: x['elapsed'], reverse=True)[:args.slowest]:
            print(f'  {r["elapsed"]:6.2f}s  ({r["ran"]:3d} tests)  {r["module"]}')

    if failed:
        print('\n=== FAILURES ===')
        for r in sorted(failed, key=lambda x: x['module']):
            print(f'\n--- {r["module"]} (rc={r["rc"]}, {r["elapsed"]:.2f}s) ---')
            print(r['output'])
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
