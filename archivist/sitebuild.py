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
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from settings import ARCHIVE, LOG, VISITS_FILE
from webutil import safe_subproc_env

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
_last = {'ok': None, 'when': 0.0, 'error': None}   # observable via /api/health
_last_lock = threading.Lock()
_fail_state = {'streak': 0, 'alerted': False}


def get_last():
    """Thread-safe snapshot of the last site build status."""
    with _last_lock:
        return dict(_last)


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
    if sum(1 for _ in out.rglob('index.html')) < 20:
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
    """Keep the serving build and one predecessor; delete the rest."""
    try:
        cur = os.readlink(SITE_DIR / 'current')
    except OSError:
        cur = None
    builds = sorted((p for p in SITE_DIR.glob('build-*') if p.is_dir()),
                    key=lambda p: p.stat().st_mtime, reverse=True)
    keep, kept = set(), 0
    for p in builds:
        if p.name == cur or kept < 1:
            keep.add(p.name)
            kept += p.name != cur
    for p in builds:
        if p.name not in keep:
            shutil.rmtree(p, ignore_errors=True)


def _create_worktree(gitstore, sha):
    """Create or recreate BUILD_TREE under gitstore.lock."""
    shutil.rmtree(BUILD_TREE, ignore_errors=True)
    with gitstore.lock:
        gitstore.sh('git', 'worktree', 'prune', timeout=60)
        gitstore.sh('git', 'worktree', 'add', '-q', '--detach', str(BUILD_TREE), sha, timeout=120)


def _snapshot():
    """The archive as of its last commit, in BUILD_TREE, for the generator.

    Synchronizes worktree creation with gitstore.lock and self-repairs a
    corrupted BUILD_TREE once instead of permanently trapping builds in the
    300s live-checkout fallback.
    """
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
            tree_git('checkout', '-q', '-f', '--detach', sha)
            tree_git('clean', '-qfdx')
        except (subprocess.SubprocessError, OSError) as exc:
            LOG.warning('repairing damaged build worktree (%s)', exc)
            _create_worktree(gitstore, sha)
    return BUILD_TREE


def _build_once():
    """Build and publish one site snapshot."""
    import gitstore
    _serial['n'] += 1
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    out = pathlib.Path(tempfile.mkdtemp(prefix=f'build-{int(time.time())}-{_serial["n"]}-',
                                        dir=str(SITE_DIR)))
    os.chmod(out, 0o755)
    t0 = time.time()
    published = False
    try:
        try:
            tree = _snapshot()
            held = None
        except Exception as e:                                     # noqa: BLE001
            LOG.warning('site build from the live checkout (no snapshot: %s)', e)
            tree, held = ARCHIVE, gitstore.lock
        expected_runs = None
        if held:
            held.acquire()
        try:
            r = subprocess.run([sys.executable, '-X', 'utf8', str(WEBSITE_DIR / 'generator' / 'build.py'),
                                str(tree), str(out)],
                               capture_output=True, text=True, timeout=BUILD_TIMEOUT,
                               env=safe_subproc_env({'SITE_VISITS_FILE': str(VISITS_FILE)}))
            if held:
                expected_runs = len(list(tree.glob('games/*/*/runs/*/run.json')))
        finally:
            if held:
                held.release()
        if r.returncode != 0:
            raise RuntimeError(f'generator exited {r.returncode}: '
                               f'{(r.stderr or r.stdout)[-800:]}')
        problem = _incomplete(out, tree, expected_runs=expected_runs)
        if problem:
            raise RuntimeError(f'build refused: {problem}')
        _swap(out)
        published = True
        _prune()
        LOG.info('site published: %s in %.2fs', out.name, time.time() - t0)
    finally:
        if not published:
            shutil.rmtree(out, ignore_errors=True)
            _prune()


def _alert_build(msg):
    try:
        from notify import notify_discord
        notify_discord(msg)
    except Exception as exc:                                   # noqa: BLE001
        LOG.warning('could not post build alert to Discord: %s', exc)


def _worker():
    """Process queued site rebuilds in the background."""
    # Refresh the archive off the main thread so startup never blocks port 8100.
    try:
        from gitstore import refresh_archive
        refresh_archive(0)
    except Exception as exc:                                   # noqa: BLE001
        LOG.warning('startup archive refresh failed: %s', exc)
    _prune()
    while True:
        _wake.wait()
        _wake.clear()
        if (SITE_DIR / '.pause').exists() or (SITE_BUILD_LIMIT and _serial['n'] >= SITE_BUILD_LIMIT):
            continue
        try:
            _build_once()
            with _last_lock:
                _last.update(ok=True, when=time.time(), error=None)
            if _fail_state['alerted']:
                _alert_build('\u2705 Live site rebuilds have recovered and the site is current again.')
            _fail_state.update(streak=0, alerted=False)
        except Exception as e:                                 # noqa: BLE001
            # the old build keeps serving; CI's Pages deploy is unaffected
            with _last_lock:
                _last.update(ok=False, when=time.time(), error=str(e)[:500])
            LOG.warning('site build failed, previous build keeps serving: %s', e)
            _fail_state['streak'] += 1
            if _fail_state['streak'] >= 2 and not _fail_state['alerted']:
                _fail_state['alerted'] = True
                _alert_build(f'\u26a0\ufe0f Live site builds have failed {_fail_state["streak"]} times '
                             f'in a row (previous build keeps serving): {str(e)[:200]}')


def start():
    """Start the builder thread and schedule the first build. A no-op
    without a website checkout, so tests and local runs stay hermetic."""
    if not enabled():
        LOG.info('site builder off: no website checkout at %s', WEBSITE_DIR)
        return
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_worker, daemon=True).start()
    _wake.set()   # the site this process starts serving should be current
