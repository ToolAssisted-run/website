"""Publish the site the moment content lands.

The generator rebuilds the whole site in under a second, so the archivist
builds it right here, from its own checkout, straight after every commit:
into a fresh directory, verified complete, then swapped in with one atomic
symlink rename. The web server on this host serves `current`; a reader who
loads a page one moment after a write sees the write.

GitHub Pages keeps deploying in parallel (the CI pipeline is untouched) and
stays a hot standby: if this host dies, the site is one DNS change away.

Disabled automatically when there is no website checkout to build from
(WEBSITE_DIR), which is every test run and local session that does not
opt in.
"""
import itertools
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from settings import ARCHIVE, LOG, VISITS_FILE
from webutil import read_line_deadline, safe_subproc_env

WEBSITE_DIR = pathlib.Path(os.environ.get('WEBSITE_DIR',
                                          str(ARCHIVE.parent / 'website')))

# built sites live beside the checkout, never inside it (refresh git-cleans
# the tree): site/build-<n> directories under a `current` symlink
SITE_DIR = pathlib.Path(os.environ.get('SITE_DIR', str(ARCHIVE.parent / 'site')))

BUILD_TIMEOUT = float(os.environ.get('SITE_BUILD_TIMEOUT', '300'))
SITE_BUILD_LIMIT = int(os.environ.get('SITE_BUILD_LIMIT', '0'))

# The commit a build reads, checked out where nothing writes: a git worktree
# of the archive in the builder's own directory (the service may not create
# anything beside the archive, whose parent is root's). Writes never wait on
# a build. The generator looks for visits.json beside the archive it is
# given, so it is told where the archivist keeps it.
BUILD_TREE = pathlib.Path(os.environ.get('SITE_BUILD_TREE', str(SITE_DIR / '.archive')))

_wake = threading.Event()
_serial = {'n': 0}          # monotonic build names within one process life
_last = {'ok': None, 'when': 0.0, 'error': None, 'serial': 0, 'gen': 0}   # observable via /api/health
_last_lock = threading.Lock()
_published_cond = threading.Condition(_last_lock)
_fail_state = {'streak': 0, 'alerted': False}
_worker_state = {'thread': None, 'heartbeat': 0.0}


def get_last():
    """Thread-safe snapshot of the last site build status."""
    with _last_lock:
        out = dict(_last)
        out.pop('gen', None)
        return out


def thread_status():
    """Health report for the background site builder thread."""
    t = _worker_state['thread']
    if not enabled():
        return {'enabled': False, 'alive': True}
    return {
        'enabled': True,
        'alive': bool(t and t.is_alive()),
        'heartbeat_age': round(max(0.0, time.monotonic() - _worker_state['heartbeat']), 1)
        if _worker_state['heartbeat'] else None,
    }


def wait_for_serial(target_serial, timeout=25.0):
    """Block until the published build's archive serial reaches target_serial,
    a build fails, or timeout seconds elapse. Returns (published_serial, reached)."""
    deadline = time.monotonic() + max(0.1, min(float(timeout), 30.0))
    with _published_cond:
        start_gen = _last.get('gen', 0)
        while _last.get('serial', 0) < target_serial:
            # If a build attempt completed and failed after we started waiting,
            # wake immediately so clients fall back cleanly instead of hogging
            # Waitress worker threads for the full timeout.
            if _last.get('gen', 0) > start_gen and _last.get('ok') is False:
                return _last.get('serial', 0), False
            rem = deadline - time.monotonic()
            if rem <= 0:
                return _last.get('serial', 0), False
            _published_cond.wait(timeout=rem)
        return _last.get('serial', 0), True


def enabled():
    """Check whether site rebuilds are configured."""
    return (WEBSITE_DIR / 'generator' / 'build.py').exists()


def request_build():
    """Called after every successful push and every refresh that moved HEAD.
    Cheap and idempotent: the worker coalesces a burst into one build, and a
    commit landing mid-build simply schedules the next one."""
    if (SITE_DIR / '.pause').exists() or (SITE_BUILD_LIMIT and _serial['n'] >= SITE_BUILD_LIMIT):
        return
    _wake.set()


def _incomplete(out, tree, expected_runs=None):
    """The same gate the Pages deploy applies: a partial build must never
    replace a whole site. Returns the reason, or None when complete."""
    for f in ('index.html', 'assets/app.js', 'assets/style.css', '404.html'):
        if not (out / f).exists():
            return f'missing {f}'
    runs = (expected_runs if expected_runs is not None
            else len(list(tree.glob('games/*/*/runs/*/run.json'))))
    rdir = out / 'runs'
    built = sum(1 for p in rdir.iterdir() if p.is_dir()) if rdir.is_dir() else 0
    if runs == 0 or built != runs:
        return f'archive has {runs} runs but the build has {built} run pages'
    if sum(1 for _ in itertools.islice(out.rglob('index.html'), 20)) < 20:
        return 'suspiciously few pages'
    return None


def _swap(out):
    """Atomically point `current` at the new build by creating a symlink
    beside it and renaming that symlink over `current`. On POSIX, never fall
    back to unlinking/copying over `current` (which destroys the live site on
    ENOSPC and permanently breaks atomic swaps)."""
    tmp = SITE_DIR / f'.current-{out.name}'
    _remove_swap_link(tmp)
    try:
        os.symlink(out.name, tmp, target_is_directory=True)
        if os.name == 'nt' and (SITE_DIR / 'current').is_symlink():
            (SITE_DIR / 'current').unlink()
        os.replace(tmp, SITE_DIR / 'current')
    except OSError:
        _remove_swap_link(tmp, ignore_errors=True)
        if os.name == 'nt':
            _copy_current(out)
        else:
            raise


def _remove_swap_link(path, ignore_errors=False):
    """Remove a leftover swap path, whether symlink, file or directory."""
    if path.is_symlink() or path.exists():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=ignore_errors)
        else:
            path.unlink(missing_ok=ignore_errors)


def _copy_current(out):
    """Fall back to a directory copy when symlink replacement is unavailable."""
    cur = SITE_DIR / 'current'
    if cur.is_symlink():
        cur.unlink()
    elif cur.exists():
        shutil.rmtree(cur)
    shutil.copytree(out, cur)


def _prune():
    """Keep the serving build and one complete predecessor; delete incomplete
    directories, older builds, and stale swap symlinks."""
    try:
        cur = os.readlink(SITE_DIR / 'current')
    except OSError:
        cur = None
    builds = []
    for p in SITE_DIR.glob('build-*'):
        if not p.is_dir():
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        builds.append((mtime, p))
    builds.sort(key=lambda item: item[0], reverse=True)
    keep, kept = set(), 0
    for _mtime, p in builds:
        is_complete = (
            (p / 'assets' / 'buildstamp.json').is_file()
            and (p / 'sitemap.xml').is_file()
        )
        if p.name == cur:
            keep.add(p.name)
        elif is_complete and kept < 1:
            keep.add(p.name)
            kept += 1
    for _mtime, p in builds:
        if p.name not in keep:
            def _on_rm_err(_fn, path, exc_info):
                LOG.warning('could not remove old build entry %s: %s', path, exc_info[1])
            shutil.rmtree(p, onerror=_on_rm_err)
    # Sweep orphaned temporary swap links left behind by a SIGKILL mid-swap.
    now = time.time()
    for stray in SITE_DIR.glob('.current-build-*'):
        try:
            if now - stray.lstat().st_mtime > 3600:
                _remove_swap_link(stray, ignore_errors=True)
        except OSError:
            pass


def _create_worktree(gitstore, sha):
    """Create or recreate BUILD_TREE under gitstore.lock."""
    shutil.rmtree(BUILD_TREE, ignore_errors=True)
    with gitstore.lock:
        gitstore.reap_stale_git_locks(max_age=0.0, subdirs=('worktrees',))
        gitstore.sh('git', 'worktree', 'prune', timeout=60)
        gitstore.sh('git', 'worktree', 'add', '-q', '--detach', str(BUILD_TREE), sha, timeout=120)


def _snapshot():
    """The archive as of its last commit, in BUILD_TREE, for the generator.

    Returns (BUILD_TREE, sha). Uses an incremental checkout when BUILD_TREE is
    clean so untouched files keep their mtimes and unchanged blobs need no
    rewrites; falls back to hard reset + clean or full worktree repair."""
    import gitstore
    with gitstore.lock:
        sha = gitstore.sh('git', 'rev-parse', 'HEAD', timeout=30).stdout.strip()

    def tree_git(*args):
        return subprocess.run(['git', '-C', str(BUILD_TREE), *args], check=True,
                              capture_output=True, text=True, timeout=120)

    if not (BUILD_TREE / '.git').exists():
        _create_worktree(gitstore, sha)
    else:
        try:
            cur_sha = tree_git('rev-parse', 'HEAD').stdout.strip()
            dirty = tree_git('status', '--porcelain').stdout.strip()
            if cur_sha == sha and not dirty:
                return BUILD_TREE, sha
            if not dirty:
                tree_git('checkout', '-q', '--detach', sha)
            else:
                tree_git('checkout', '-q', '-f', '--detach', sha)
                tree_git('clean', '-qfdx')
        except (subprocess.SubprocessError, OSError) as exc:
            LOG.warning('repairing damaged build worktree (%s)', exc)
            _create_worktree(gitstore, sha)
    return BUILD_TREE, sha


class _WarmWorker:
    """Single persistent secret-free generator/worker.py subprocess.

    Keeps Python, compiled Jinja2 templates, Pillow, NumPy, and buildcache
    hot in RAM across rebuilds. Automatically respawns if the process exits,
    times out, or the website checkout HEAD changes."""

    def __init__(self):
        self._proc = None
        self._website_sha = None

    def _current_website_sha(self):
        try:
            return subprocess.run(
                ['git', '-C', str(WEBSITE_DIR), 'rev-parse', '--short', 'HEAD'],
                capture_output=True, text=True, check=True, timeout=10,
            ).stdout.strip()
        except Exception:
            return None

    def stop(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                if os.name == 'posix':
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        proc.kill()
                else:
                    proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def _ensure(self):
        worker_py = WEBSITE_DIR / 'generator' / 'worker.py'
        if not worker_py.is_file():
            return None, None
        wsha = self._current_website_sha()
        if (self._proc is not None and self._proc.poll() is None
                and self._website_sha == wsha):
            return self._proc, wsha
        self.stop()
        self._website_sha = wsha
        kwargs = {'start_new_session': True} if os.name == 'posix' else {}
        # worker.py captures sys.stderr into its JSON response, so stderr goes
        # to DEVNULL rather than an unread PIPE (which deadlocks at 64 KB).
        # Unbuffered binary stdout lets read_line_deadline() enforce a strict
        # wall-clock deadline even on partial lines.
        self._proc = subprocess.Popen(
            [sys.executable, '-X', 'utf8', str(worker_py)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            env=safe_subproc_env(),
            **kwargs,
        )
        return self._proc, wsha

    def build(self, req):
        if os.name != 'posix':
            return None
        proc, wsha = self._ensure()
        if proc is None:
            return None
        req = dict(req, site_commit=wsha)
        try:
            payload = (json.dumps(req, separators=(',', ':')) + '\n').encode('utf-8')
            proc.stdin.write(payload)
            proc.stdin.flush()
            try:
                line = read_line_deadline(proc.stdout, BUILD_TIMEOUT)
            except TimeoutError:
                self.stop()
                raise RuntimeError(f'warm site builder timed out after {BUILD_TIMEOUT:.0f}s')
            if not line:
                self.stop()
                LOG.warning('warm site builder exited unexpectedly; falling back to one-shot build')
                return None
            return json.loads(line)
        except RuntimeError:
            raise
        except Exception as exc:                                   # noqa: BLE001
            LOG.warning('warm site builder error (%s); falling back to one-shot build', exc)
            self.stop()
            return None


_WARM = _WarmWorker()


def stop():
    """Shut down the persistent warm builder child cleanly on service exit."""
    _WARM.stop()


def _published_serial(out):
    try:
        return int(json.loads((out / 'assets' / 'buildstamp.json').read_text(encoding='utf-8')).get('serial') or 0)
    except Exception:
        return 0


def _build_once():
    """Build and publish one site snapshot."""
    import gitstore
    _serial['n'] += 1
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    cache_dir = SITE_DIR / '.cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    prev_build = None
    cur_link = SITE_DIR / 'current'
    try:
        if cur_link.is_symlink() or cur_link.is_dir():
            resolved = cur_link.resolve()
            if resolved.is_dir():
                prev_build = resolved
    except OSError:
        prev_build = None

    out = pathlib.Path(tempfile.mkdtemp(prefix=f'build-{int(time.time())}-{_serial["n"]}-',
                                        dir=str(SITE_DIR)))
    os.chmod(out, 0o755)
    t0 = time.time()
    published = False
    try:
        try:
            tree, clean_sha = _snapshot()
            held = None
        except Exception as e:                                     # noqa: BLE001
            if (ARCHIVE / '.git').exists():
                # Never hold global gitstore.lock across a 300s site build on a
                # real git checkout: retry worktree creation once after lock
                # reaping, and fail the build rather than starving all writes.
                LOG.warning('site snapshot failed (%s); retrying worktree recreation', e)
                with gitstore.lock:
                    sha = gitstore.sh('git', 'rev-parse', 'HEAD', timeout=30).stdout.strip()
                _create_worktree(gitstore, sha)
                tree, clean_sha, held = BUILD_TREE, sha, None
            else:
                LOG.warning('site build from the live checkout (no git snapshot: %s)', e)
                tree, clean_sha, held = ARCHIVE, None, gitstore.lock
        expected_runs = None
        if held:
            held.acquire()
        try:
            blurhash_cache = str(cache_dir / 'blurhash.json')
            req = {
                'archive': str(tree),
                'out': str(out),
                'visits': str(VISITS_FILE),
                'cache_dir': str(cache_dir),
                'prev_build': str(prev_build) if prev_build else '',
                'clean_sha': clean_sha or '',
                'blurhash_cache': blurhash_cache,
            }
            wres = _WARM.build(req)
            if wres is not None:
                if not wres.get('ok'):
                    raise RuntimeError(f'generator failed: {wres.get("error") or wres.get("traceback", "")[-600:]}')
            else:
                env = safe_subproc_env({
                    'SITE_VISITS_FILE': str(VISITS_FILE),
                    'SITE_CACHE_DIR': str(cache_dir),
                    'SITE_PREV_BUILD': str(prev_build) if prev_build else '',
                    'SITE_CLEAN_TREE_SHA': clean_sha or '',
                    'BLURHASH_CACHE_PATH': blurhash_cache,
                })
                r = subprocess.run([sys.executable, '-X', 'utf8', str(WEBSITE_DIR / 'generator' / 'build.py'),
                                    str(tree), str(out)],
                                   capture_output=True, text=True, timeout=BUILD_TIMEOUT,
                                   env=env)
                if r.returncode != 0:
                    raise RuntimeError(f'generator exited {r.returncode}: '
                                       f'{(r.stderr or r.stdout)[-800:]}')
            if held:
                expected_runs = len(list(tree.glob('games/*/*/runs/*/run.json')))
        finally:
            if held:
                held.release()
        problem = _incomplete(out, tree, expected_runs=expected_runs)
        if problem:
            raise RuntimeError(f'build refused: {problem}')
        _swap(out)
        published = True
        pub_serial = _published_serial(out)
        with _published_cond:
            if pub_serial > _last.get('serial', 0):
                _last['serial'] = pub_serial
            _published_cond.notify_all()
        _prune()
        LOG.info('site published: %s in %.2fs', out.name, time.time() - t0)
    finally:
        if not published:
            shutil.rmtree(out, ignore_errors=True)
            _prune()


def _alert_build(msg):
    try:
        from notify import notify_ops
        notify_ops(msg)
    except Exception as exc:                                   # noqa: BLE001
        LOG.warning('could not post build alert: %s', exc)


def _worker():
    """Process queued site rebuilds in the background."""
    _worker_state['heartbeat'] = time.monotonic()
    try:
        _prune()
    except Exception as exc:                                   # noqa: BLE001
        LOG.warning('startup build prune failed: %s', exc)
    while True:
        try:
            _worker_state['heartbeat'] = time.monotonic()
            _wake.wait(timeout=30.0)
            _worker_state['heartbeat'] = time.monotonic()
            if not _wake.is_set():
                continue
            _wake.clear()
            if (SITE_DIR / '.pause').exists() or (SITE_BUILD_LIMIT and _serial['n'] >= SITE_BUILD_LIMIT):
                continue
            was_never_ok = _last.get('ok') is None
            try:
                _build_once()
                with _published_cond:
                    _last['gen'] = _last.get('gen', 0) + 1
                    _last.update(ok=True, when=time.time(), error=None)
                    _published_cond.notify_all()
                if _fail_state['alerted']:
                    _alert_build('\u2705 Live site rebuilds have recovered and the site is current again.')
                _fail_state.update(streak=0, alerted=False)
            except Exception as e:                             # noqa: BLE001
                # the old build keeps serving; CI's Pages deploy is unaffected
                with _published_cond:
                    _last['gen'] = _last.get('gen', 0) + 1
                    _last.update(ok=False, when=time.time(), error=str(e)[:500])
                    _published_cond.notify_all()
                LOG.warning('site build failed, previous build keeps serving: %s', e)
                _fail_state['streak'] += 1
                # Alert immediately if the startup build fails (otherwise quiet
                # periods never hit streak 2), and at streak >= 2 afterwards.
                threshold = 1 if was_never_ok else 2
                if _fail_state['streak'] >= threshold and not _fail_state['alerted']:
                    _fail_state['alerted'] = True
                    _alert_build(f'\u26a0\ufe0f Live site builds have failed {_fail_state["streak"]} time(s) '
                                 f'in a row (previous build keeps serving): {str(e)[:200]}')
        except Exception:                                      # noqa: BLE001
            LOG.exception('site builder loop error')
            time.sleep(5.0)


def start():
    """Start the builder thread and schedule the first build. A no-op
    without a website checkout, so tests and local runs stay hermetic."""
    if not enabled():
        LOG.info('site builder off: no website checkout at %s', WEBSITE_DIR)
        return
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    # Seed published serial from the already-serving build so /api/build/wait
    # answers immediately right after a restart before the first build finishes.
    cur_serial = _published_serial(SITE_DIR / 'current')
    if cur_serial > 0:
        with _last_lock:
            if cur_serial > _last.get('serial', 0):
                _last['serial'] = cur_serial
    t = threading.Thread(target=_worker, daemon=True, name='site-builder')
    _worker_state['thread'] = t
    t.start()
    _wake.set()   # the site this process starts serving should be current
