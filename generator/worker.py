#!/usr/bin/env python3
"""Persistent warm site-builder worker for archivist/sitebuild.py.

Keeps Python, Jinja2 (compiled templates), Pillow, NumPy, markdown-it-py,
fast_blurhash, and buildcache (blob-OID JSON/notes/arrivals/wall/page-manifest
caches) hot in RAM across rebuilds. Reads one JSON build request per line on
stdin and writes one JSON result line on stdout, while executing the exact
same generator/build.py entry point as standalone CLI/CI builds.

Runs with safe_subproc_env() (no archivist secrets in its environment).
"""
import gc
import io
import json
import os
import pathlib
import runpy
import sys
import time
import traceback

GEN_DIR = pathlib.Path(__file__).resolve().parent
BUILD_PY = GEN_DIR / 'build.py'
ARCHIVIST_DIR = GEN_DIR.parent / 'archivist'

if str(GEN_DIR) not in sys.path:
    sys.path.insert(0, str(GEN_DIR))
if str(ARCHIVIST_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHIVIST_DIR))

# Pre-import heavy read-only / cross-build modules once on worker startup.
import jinja2  # noqa: E402,F401
import buildcache  # noqa: E402
import fast_blurhash  # noqa: E402,F401
import markup  # noqa: E402,F401
import notes_upgrade  # noqa: E402,F401
import providers  # noqa: E402,F401
import wikitext  # noqa: E402,F401
try:
    from PIL import Image, ImageOps  # noqa: E402,F401
except ImportError:
    pass
try:
    import numpy  # noqa: E402,F401
except ImportError:
    pass

_EVICT_EXACT = ('config', 'model', 'render', 'views')


def _evict_per_build_modules():
    for name in list(sys.modules):
        if name in _EVICT_EXACT or name.startswith('views.'):
            sys.modules.pop(name, None)


def _set_env(key, val):
    if val:
        os.environ[key] = str(val)
    else:
        os.environ.pop(key, None)


def _run_one(req):
    archive = req['archive']
    out = req['out']
    _set_env('SITE_VISITS_FILE', req.get('visits'))
    _set_env('SITE_CACHE_DIR', req.get('cache_dir'))
    _set_env('SITE_PREV_BUILD', req.get('prev_build'))
    _set_env('SITE_CLEAN_TREE_SHA', req.get('clean_sha'))
    _set_env('BLURHASH_CACHE_PATH', req.get('blurhash_cache'))
    _set_env('SITE_COMMIT_OVERRIDE', req.get('site_commit'))
    _set_env('ARCHIVE_REF', req.get('archive_ref'))

    sys.argv = [str(BUILD_PY), archive, out]
    _evict_per_build_modules()
    gc.collect()

    buf = io.StringIO()
    old_stdout, old_stderr = sys.stdout, sys.stderr
    t0 = time.perf_counter()
    try:
        sys.stdout = buf
        sys.stderr = buf
        runpy.run_path(str(BUILD_PY), run_name='__main__')
    finally:
        sys.stdout = old_stdout
        sys.stderr = old_stderr
    dt = time.perf_counter() - t0
    return {
        'ok': True,
        'elapsed': round(dt, 4),
        'stats': buildcache.stats(),
        'log': buf.getvalue().strip()[-4000:],
    }


def main():
    proto_out = sys.stdout
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if req.get('cmd') == 'quit':
                break
            res = _run_one(req)
        except (Exception, SystemExit) as exc:                     # noqa: BLE001
            res = {
                'ok': False,
                'error': f'{type(exc).__name__}: {exc}',
                'traceback': traceback.format_exc()[-1500:],
            }
        proto_out.write(json.dumps(res, separators=(',', ':')) + '\n')
        proto_out.flush()


if __name__ == '__main__':
    main()
