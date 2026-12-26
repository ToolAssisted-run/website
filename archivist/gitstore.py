"""The archive checkout: run a git command, keep the tree clean before a
write, validate and commit after it, and keep it in step with GitHub from
the side. The lock serialises every mutation of the working tree.

A write never waits on GitHub. It commits to the local checkout, which is
durable on disk, and answers; the syncer (sync_once, run by a background
thread after every commit and on its own clock) fetches, puts whatever
arrived from elsewhere under the commits not yet pushed, and pushes them.
A like used to wait on a fetch, a whole-archive validation and a push,
4 to 6 seconds; it now waits on its own commit."""
import base64
import hashlib
import hmac
import json
import logging
import os
import pathlib
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from settings import (
    LOG,
    SITE_DISPATCH_DEBOUNCE_SECONDS,
    WEBSITE_DISPATCH_TOKEN,
    ARCHIVE,
    BRANCH,
    GIT_SSH,
    REFRESH_MAX_AGE,
)
from identity import (
    invalidate_renames,
)
from webutil import read_line_deadline, safe_subproc_env

lock = threading.RLock()   # re-entrant: a refresh may be taken inside a locked section
_sync_exec_lock = threading.Lock()   # serializes sync_once (never held while taking lock)


def reap_stale_git_locks(max_age=0.0):
    """Remove leftover git *.lock files under ARCHIVE/.git.

    Called unconditionally (max_age=0) at startup before Waitress accepts
    requests, and after a timed-out git child is killed, so an OOM/SIGKILL
    crash + 5s systemd restart can never permanently wedge all archive writes.
    """
    git_dir = ARCHIVE / '.git'
    if not git_dir.is_dir():
        return 0
    now = time.time()
    candidates = [
        git_dir / 'index.lock',
        git_dir / 'HEAD.lock',
        git_dir / 'packed-refs.lock',
        git_dir / 'config.lock',
        git_dir / 'shallow.lock',
        git_dir / 'objects' / 'info' / 'commit-graph.lock',
    ]
    for sub in ('refs', 'worktrees'):
        base = git_dir / sub
        if base.is_dir():
            try:
                candidates.extend(base.rglob('*.lock'))
            except OSError:
                pass
    removed = 0
    for lf in candidates:
        try:
            if not lf.is_file():
                continue
            if max_age > 0 and (now - lf.stat().st_mtime) < max_age:
                continue
            lf.unlink(missing_ok=True)
            removed += 1
            LOG.warning('removed stale git lock: %s', lf.relative_to(ARCHIVE))
        except OSError:
            pass
    return removed


def sh(*args, timeout=60, **kw):
    """Run a git command in the archive checkout with a strict timeout and
    process-group cleanup so timed-out children never leak locks or orphans."""
    env = {**os.environ, 'GIT_SSH_COMMAND': GIT_SSH}
    if os.name != 'posix':
        return subprocess.run(args, cwd=ARCHIVE, check=True, capture_output=True,
                              text=True, timeout=timeout, env=env, **kw)
    proc = subprocess.Popen(
        args, cwd=ARCHIVE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, start_new_session=True, **kw,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:                                      # noqa: BLE001
            pass
        # Reap any lock file the killed git process just left behind.
        reap_stale_git_locks(max_age=0.0)
        raise subprocess.TimeoutExpired(args, timeout)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, args, stdout, stderr)
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


# ---- in-memory archive index (O(1) lookups instead of 1,100-file globs) ----
# Rebuilt lazily via fast os.scandir (~20ms on the full archive), updated
# incrementally on path-scoped commits, and invalidated on external pulls,
# rollbacks, or structural moves/deletes.
_idx_lock = threading.RLock()
_idx = {
    'built': False,
    'run_dirs': {},        # run_id -> pathlib.Path
    'max_run_id': 100000,
    'movie_sha1s': {},     # sha1 -> run_id (non-withdrawn)
    'run_sha1': {},        # run_id -> sha1
    'run_meta': {},        # run_id -> (game, goal, frames, frozenset(authors_l))
    'meta_to_run': {},     # (game, goal, frames, frozenset(authors_l)) -> run_id (O(1) duplicate_of)
    'encode_urls': {},     # url -> run_id (non-withdrawn)
    'run_encodes': {},     # run_id -> list[str]
    'topic_to_run': {},    # topic_id -> run_id
    'run_topic': {},       # run_id -> topic_id
    'known_topics': set(), # all run + game topic ids
    'max_report_id': 0,
    'former_keys': {},     # old_game_key -> current_game_key
    'games_meta': {},      # game_key -> {'title': str, 'system': str, 'hidden': bool}
    'run_summary': {},     # run_id -> (game_key, goal)
    'imported_sources': set(),  # imported.source URLs (O(1) archived_sources)
    'run_imported_src': {},     # run_id -> imported.source URL
}
_reserved_run_ids = set()


def invalidate_index():
    """Force the next index lookup to rescan ARCHIVE cleanly."""
    with _idx_lock:
        _idx['built'] = False


def _index_drop_run_locked(run_id):
    old_sha = _idx['run_sha1'].pop(run_id, None)
    if old_sha and _idx['movie_sha1s'].get(old_sha) == run_id:
        _idx['movie_sha1s'].pop(old_sha, None)
    old_meta = _idx['run_meta'].pop(run_id, None)
    if old_meta and _idx['meta_to_run'].get(old_meta) == run_id:
        _idx['meta_to_run'].pop(old_meta, None)
    for u in _idx['run_encodes'].pop(run_id, ()):
        if _idx['encode_urls'].get(u) == run_id:
            _idx['encode_urls'].pop(u, None)
    old_tid = _idx['run_topic'].pop(run_id, None)
    if old_tid and _idx['topic_to_run'].get(old_tid) == run_id:
        _idx['topic_to_run'].pop(old_tid, None)
    _idx['run_summary'].pop(run_id, None)
    old_src = _idx['run_imported_src'].pop(run_id, None)
    if old_src:
        _idx['imported_sources'].discard(old_src)


def _index_put_run_locked(run_dir, doc):
    rid = doc.get('id') or run_dir.name
    _index_drop_run_locked(rid)
    _idx['run_dirs'][rid] = run_dir
    if rid.startswith('M') and rid[1:].isdigit():
        num = int(rid[1:])
        if num > _idx['max_run_id']:
            _idx['max_run_id'] = num
    tid = (doc.get('forum') or {}).get('topicId')
    if isinstance(tid, int) and tid > 0:
        _idx['topic_to_run'][tid] = rid
        _idx['run_topic'][rid] = tid
        _idx['known_topics'].add(tid)
    for rep in doc.get('reports') or ():
        repid = rep.get('id')
        if isinstance(repid, int) and repid > _idx['max_report_id']:
            _idx['max_report_id'] = repid
    gkey = doc.get('game') or ''
    goal_val = (doc.get('category') or {}).get('goal') or ''
    _idx['run_summary'][rid] = (gkey, goal_val)
    imp_src = (doc.get('imported') or {}).get('source')
    if imp_src:
        _idx['imported_sources'].add(imp_src)
        _idx['run_imported_src'][rid] = imp_src
    if not doc.get('withdrawn'):
        mv = doc.get('movie') or {}
        sha1 = mv.get('sha1')
        if sha1:
            _idx['movie_sha1s'][sha1] = rid
            _idx['run_sha1'][rid] = sha1
        frames = mv.get('frames')
        if frames:
            aset = frozenset(a['user'].lower() for a in doc.get('authors') or () if a.get('user'))
            mkey = (gkey, (doc.get('category') or {}).get('goal'), frames, aset)
            _idx['run_meta'][rid] = mkey
            _idx['meta_to_run'][mkey] = rid
        urls = [e.get('url') for e in doc.get('encodes') or () if isinstance(e, dict) and e.get('url')]
        if urls:
            _idx['run_encodes'][rid] = urls
            for u in urls:
                _idx['encode_urls'][u] = rid


def _rebuild_index_locked():
    """Rebuild the archive index while holding _idx_lock (singleflight)."""
    run_dirs = {}
    max_run_id = 100000
    movie_sha1s = {}
    run_sha1 = {}
    run_meta = {}
    meta_to_run = {}
    encode_urls = {}
    run_encodes = {}
    topic_to_run = {}
    run_topic = {}
    known_topics = set()
    max_report_id = 0
    former_keys = {}
    games_meta = {}
    run_summary = {}
    imported_sources = set()
    run_imported_src = {}
    games_root = ARCHIVE / 'games'
    if games_root.is_dir():
        for sent in os.scandir(games_root):
            if not sent.is_dir(follow_symlinks=False):
                continue
            for gent in os.scandir(sent.path):
                if not gent.is_dir(follow_symlinks=False):
                    continue
                gkey = f'{sent.name}/{gent.name}'
                gjson = os.path.join(gent.path, 'game.json')
                try:
                    with open(gjson, 'rb') as fh:
                        gdoc = json.loads(fh.read())
                    gtid = (gdoc.get('forum') or {}).get('topicId')
                    if isinstance(gtid, int) and gtid > 0:
                        known_topics.add(gtid)
                    for old_k in gdoc.get('formerKeys') or ():
                        former_keys[old_k] = gkey
                    games_meta[gkey] = {
                        'title': gdoc.get('title', gkey),
                        'system': sent.name,
                        'hidden': bool(gdoc.get('rejected') or gdoc.get('removed')),
                    }
                except (OSError, ValueError):
                    pass
                rroot = os.path.join(gent.path, 'runs')
                if not os.path.isdir(rroot):
                    continue
                for rent in os.scandir(rroot):
                    if not rent.is_dir(follow_symlinks=False):
                        continue
                    rname = rent.name
                    if rname.startswith('M') and rname[1:].isdigit():
                        num = int(rname[1:])
                        if num > max_run_id:
                            max_run_id = num
                    rj = os.path.join(rent.path, 'run.json')
                    try:
                        with open(rj, 'rb') as fh:
                            doc = json.loads(fh.read())
                    except (OSError, ValueError):
                        continue
                    rid = doc.get('id') or rname
                    rdir = pathlib.Path(rent.path)
                    run_dirs[rid] = rdir
                    tid = (doc.get('forum') or {}).get('topicId')
                    if isinstance(tid, int) and tid > 0:
                        topic_to_run[tid] = rid
                        run_topic[rid] = tid
                        known_topics.add(tid)
                    for rep in doc.get('reports') or ():
                        repid = rep.get('id')
                        if isinstance(repid, int) and repid > max_report_id:
                            max_report_id = repid
                    rgame = doc.get('game') or ''
                    rgoal = (doc.get('category') or {}).get('goal') or ''
                    run_summary[rid] = (rgame, rgoal)
                    imp_src = (doc.get('imported') or {}).get('source')
                    if imp_src:
                        imported_sources.add(imp_src)
                        run_imported_src[rid] = imp_src
                    if not doc.get('withdrawn'):
                        mv = doc.get('movie') or {}
                        sha1 = mv.get('sha1')
                        if sha1:
                            movie_sha1s[sha1] = rid
                            run_sha1[rid] = sha1
                        frames = mv.get('frames')
                        if frames:
                            aset = frozenset(a['user'].lower() for a in doc.get('authors') or () if a.get('user'))
                            mkey = (rgame, (doc.get('category') or {}).get('goal'), frames, aset)
                            run_meta[rid] = mkey
                            meta_to_run[mkey] = rid
                        urls = [e.get('url') for e in doc.get('encodes') or ()
                                if isinstance(e, dict) and e.get('url')]
                        if urls:
                            run_encodes[rid] = urls
                            for u in urls:
                                encode_urls[u] = rid
    _idx.update(
        built=True, run_dirs=run_dirs, max_run_id=max_run_id,
        movie_sha1s=movie_sha1s, run_sha1=run_sha1, run_meta=run_meta,
        meta_to_run=meta_to_run, encode_urls=encode_urls,
        run_encodes=run_encodes, topic_to_run=topic_to_run,
        run_topic=run_topic, known_topics=known_topics,
        max_report_id=max_report_id, former_keys=former_keys,
        games_meta=games_meta, run_summary=run_summary,
        imported_sources=imported_sources, run_imported_src=run_imported_src,
    )


def _rebuild_index():
    with _idx_lock:
        _rebuild_index_locked()


def _ensure_index():
    if _distrusted['v']:
        with lock:
            if _distrusted['v']:
                try:
                    checkout_branch()
                    _distrusted['v'] = False
                except Exception as e:                         # noqa: BLE001
                    LOG.warning('could not clean distrusted checkout before index: %s', e)
    if _idx['built']:
        return
    with _idx_lock:
        if not _idx['built']:
            _rebuild_index_locked()


def _update_game_index_locked(system, slug):
    gkey = f'{system}/{slug}'
    gdir = ARCHIVE / 'games' / system / slug
    gjson = gdir / 'game.json'
    if not gjson.is_file():
        _idx['built'] = False
        return False
    try:
        gdoc = json.loads(gjson.read_bytes())
        gtid = (gdoc.get('forum') or {}).get('topicId')
        if isinstance(gtid, int) and gtid > 0:
            _idx['known_topics'].add(gtid)
        for old_k in gdoc.get('formerKeys') or ():
            _idx['former_keys'][old_k] = gkey
        _idx['games_meta'][gkey] = {
            'title': gdoc.get('title', gkey),
            'system': system,
            'hidden': bool(gdoc.get('rejected') or gdoc.get('removed')),
        }
        return True
    except (OSError, ValueError):
        _idx['built'] = False
        return False


def _update_index_for_paths(rel_paths):
    """Incrementally update the archive index for touched archive-relative paths."""
    if any(p == 'authors' or p.startswith('authors/') for p in rel_paths):
        invalidate_renames()
    if not _idx['built']:
        return
    with _idx_lock:
        for rel in rel_paths:
            parts = pathlib.PurePosixPath(rel).parts
            # Single run file or run directory update
            if len(parts) >= 5 and parts[0] == 'games' and parts[3] == 'runs':
                rdir = ARCHIVE / parts[0] / parts[1] / parts[2] / parts[3] / parts[4]
                rj = rdir / 'run.json'
                if rj.is_file():
                    try:
                        _index_put_run_locked(rdir, json.loads(rj.read_bytes()))
                    except (OSError, ValueError):
                        _idx['built'] = False
                        return
                else:
                    _idx['built'] = False
                    return
            elif len(parts) == 3 and parts[0] == 'games':
                # Whole game directory commit (e.g. game creation, category edit, game move).
                if not _update_game_index_locked(parts[1], parts[2]):
                    return
                rroot = ARCHIVE / parts[0] / parts[1] / parts[2] / 'runs'
                if rroot.is_dir():
                    for rent in os.scandir(rroot):
                        if not rent.is_dir(follow_symlinks=False):
                            continue
                        rj = pathlib.Path(rent.path) / 'run.json'
                        if rj.is_file():
                            try:
                                _index_put_run_locked(pathlib.Path(rent.path), json.loads(rj.read_bytes()))
                            except (OSError, ValueError):
                                _idx['built'] = False
                                return
            elif len(parts) >= 4 and parts[0] == 'games' and parts[-1] == 'game.json':
                if not _update_game_index_locked(parts[1], parts[2]):
                    return


def index_snapshot_for_search():
    """Fast in-memory snapshot of games and runs for /api/search and GET /."""
    _ensure_index()
    with _idx_lock:
        return dict(_idx['games_meta']), dict(_idx['run_summary'])


def imported_sources_indexed():
    """O(1) snapshot of imported.source URLs already archived."""
    _ensure_index()
    with _idx_lock:
        return set(_idx['imported_sources'])


def next_id():
    """Reserve the next unused run identifier."""
    _ensure_index()
    with _idx_lock:
        top = max([_idx['max_run_id']] + list(_reserved_run_ids))
    return top + 1


def reserve_next_id():
    """Atomically allocate and hold a run id while releasing lock for I/O."""
    with lock:
        _ensure_index()
        with _idx_lock:
            n = max([_idx['max_run_id']] + list(_reserved_run_ids)) + 1
            _reserved_run_ids.add(n)
            return n


def release_reserved_id(n):
    with _idx_lock:
        _reserved_run_ids.discard(n)


def find_video_only_duplicate(encode_url):
    """Return existing non-withdrawn run id carrying encode_url, or None."""
    if not encode_url:
        return None
    _ensure_index()
    with _idx_lock:
        return _idx['encode_urls'].get(encode_url)


def find_run_by_topic(topic_id):
    """Return (run_dir, run_dict) for an archived run carrying topic_id, or (None, None)."""
    _ensure_index()
    with _idx_lock:
        rid = _idx['topic_to_run'].get(topic_id)
        rdir = _idx['run_dirs'].get(rid) if rid else None
    if rdir and (rdir / 'run.json').is_file():
        try:
            return rdir, json.loads((rdir / 'run.json').read_bytes())
        except (OSError, ValueError):
            pass
    return None, None


def is_known_topic(topic_id):
    """O(1) check whether topic_id belongs to any archived run or game."""
    _ensure_index()
    with _idx_lock:
        return topic_id in _idx['known_topics']


def next_report_id_indexed():
    """O(1) next globally unique report id."""
    _ensure_index()
    with _idx_lock:
        return _idx['max_report_id'] + 1


def former_key_owner(game_key):
    """Return the current game key claiming game_key in formerKeys, or None."""
    _ensure_index()
    with _idx_lock:
        return _idx['former_keys'].get(game_key)


def load_game(system, slug):
    """Load a game record from the archive checkout."""
    gdir = ARCHIVE / 'games' / system / slug
    if not (gdir / 'game.json').exists():
        return None, None
    return (json.loads((gdir / 'game.json').read_text()),
            json.loads((gdir / 'categories.json').read_text()))

def duplicate_of(sha1, game_key=None, goal=None, frames=None, authors=None):
    """Is this movie already archived? Exact bytes first, then the same work
    submitted again after a re-save: same game, category, frame count and
    author set. A withdrawn run holds nothing against a resubmission: taking
    a run back and later submitting it again is the author's right, so a
    tombstone never counts as a duplicate.
    Returns (existing run id, why) or (None, None)."""
    _ensure_index()
    with _idx_lock:
        if sha1:
            hit = _idx['movie_sha1s'].get(sha1)
            if hit:
                return hit, 'the same movie file'
        if game_key and frames and authors:
            aset = frozenset(a.lower() for a in authors)
            hit = _idx['meta_to_run'].get((game_key, goal, frames, aset))
            if hit:
                return hit, ('the same game, category, frame count and authors, so it '
                             'looks like the same run saved again')
    return None, None


def _same_run_metadata(run, game_key, goal, frames, authors):
    """Match an imported movie resaved with different bytes but identical work."""
    movie = run.get('movie') or {}
    return (game_key and run.get('game') == game_key
            and (run.get('category') or {}).get('goal') == goal
            and movie.get('frames') and movie.get('frames') == frames
            and authors and {a['user'].lower() for a in run.get('authors', [])} == authors)

def _abandon_unfinished_git_state():
    """Leave no half-finished rebase or merge behind. A conflicted rebase
    would otherwise wedge the checkout: every later request's `checkout -B`
    fails too, and intake stays broken until someone logs into the VPS."""
    git_dir = ARCHIVE / '.git'
    if git_dir.is_dir():
        has_rebase = (git_dir / 'rebase-merge').exists() or (git_dir / 'rebase-apply').exists()
        has_merge = (git_dir / 'MERGE_HEAD').exists()
        has_cherry = (git_dir / 'CHERRY_PICK_HEAD').exists()
        if not (has_rebase or has_merge or has_cherry):
            return
        to_abort = []
        if has_rebase:
            to_abort.append(('git', 'rebase', '--abort'))
        if has_merge:
            to_abort.append(('git', 'merge', '--abort'))
        if has_cherry:
            to_abort.append(('git', 'cherry-pick', '--abort'))
    else:
        to_abort = (('git', 'rebase', '--abort'), ('git', 'merge', '--abort'),
                    ('git', 'cherry-pick', '--abort'))
    for args in to_abort:
        try:
            sh(*args)
        except subprocess.CalledProcessError:
            pass   # nothing of that kind in progress, which is the normal case

_last_refresh = {'t': 0.0}

_serial_cache = {'n': None}

def current_serial():
    """How many commits main carries: a monotonically increasing stamp of
    the archive's state. Every successful write's response carries it, the
    built site's buildstamp carries the one it was built from, and the
    client compares the two to know when a change is actually live."""
    n = _serial_cache['n']
    if n is not None:
        return n
    with lock:
        if _serial_cache['n'] is None:
            try:
                _serial_cache['n'] = int(sh('git', 'rev-list', '--count',
                                            'HEAD').stdout)
            except (subprocess.CalledProcessError, ValueError):
                return 0
        return _serial_cache['n']

def checkout_branch():
    """Put the working tree back to the last commit, before a write.

    Local and immediate: nothing here waits on GitHub. Whatever a failed
    request left behind is discarded (an untracked half-written file, a
    corrupted tracked one, a rebase it broke off); commits not yet pushed are
    kept, and the syncer takes them out (sync_once). Never resets an existing
    local branch back to origin, which would discard unpushed commits.
    """
    _abandon_unfinished_git_state()
    on = None
    head_file = ARCHIVE / '.git' / 'HEAD'
    try:
        raw_head = head_file.read_text().strip()
        if raw_head.startswith('ref: refs/heads/'):
            on = raw_head[len('ref: refs/heads/'):]
    except OSError:
        try:
            on = sh('git', 'symbolic-ref', '--short', 'HEAD').stdout.strip()
        except subprocess.CalledProcessError:
            on = None
    if on != BRANCH:
        branch_exists = subprocess.run(
            ['git', 'show-ref', '--verify', '--quiet', f'refs/heads/{BRANCH}'],
            cwd=ARCHIVE, capture_output=True, timeout=30).returncode == 0
        if branch_exists:
            sh('git', 'checkout', '-q', '-f', BRANCH)
        else:
            target, _ = _remote_branch_head()
            sh('git', 'checkout', '-q', '-f', '-B', BRANCH, target)
        invalidate_index()
    if sh('git', 'status', '--porcelain').stdout.strip():
        sh('git', 'reset', '-q', '--hard', 'HEAD')
        sh('git', 'clean', '-qfd')
        invalidate_index()


def _is_ancestor(a, b):
    """Is commit a contained in b?"""
    try:
        return subprocess.run(['git', 'merge-base', '--is-ancestor', a, b], cwd=ARCHIVE,
                              capture_output=True, timeout=30).returncode == 0
    except subprocess.TimeoutExpired:
        return False


# What the syncer knows, for /api/health and for saying so when it is stuck.
sync_state = {'unpushed_since': None, 'last_push': None, 'last_fetch': None,
              'error': None, 'diverged': False, 'alerted': False,
              'fetch_failing_since': None, 'fetch_alerted': False}
_sync_wake = threading.Event()
_sync_write_wake = threading.Event()  # distinguishes new local commits from passive reads
_sync_mutex = threading.Lock()      # guards sync_state only; never held while waiting
_sync_worker_state = {'thread': None, 'heartbeat': 0.0, 'next_retry_at': 0.0, 'diverged_remote': None}
STUCK_ALERT_SECONDS = int(os.environ.get('ARCHIVE_STUCK_ALERT_SECONDS', '600'))
FETCH_ALERT_SECONDS = int(os.environ.get('ARCHIVE_FETCH_ALERT_SECONDS', '1800'))


def sync_snapshot():
    """Thread-safe snapshot of sync_state for /api/health."""
    with _sync_mutex:
        return {k: sync_state[k] for k in
                ('unpushed_since', 'last_push', 'last_fetch', 'error', 'diverged', 'alerted')}


def sync_thread_status():
    """Health report for the background archive-sync thread."""
    t = _sync_worker_state['thread']
    return {
        'alive': bool(t and t.is_alive()),
        'heartbeat_age': round(max(0.0, time.monotonic() - _sync_worker_state['heartbeat']), 1)
        if _sync_worker_state['heartbeat'] else None,
    }


def _say(text):
    """Tell ops channel, best-effort (imported late: notify imports this module's
    neighbours, and the syncer must never fail on a notice)."""
    try:
        from notify import notify_ops
        notify_ops(text)
    except Exception as e:                                     # noqa: BLE001
        LOG.warning('could not post sync alert: %s', e)


def _sync_failed(stage, err):
    """Note a failed fetch or push; after a while, say so once."""
    said = (getattr(err, 'stderr', None) or str(err) or '').strip()[:300]
    LOG.warning('archive sync: %s failed: %s', stage, said)
    now = time.time()
    stuck_msg = None
    with _sync_mutex:
        sync_state['error'] = f'{stage}: {said}'
        since = sync_state['unpushed_since']
        if since is not None and now - since > STUCK_ALERT_SECONDS and not sync_state['alerted']:
            sync_state['alerted'] = True
            stuck_msg = (
                f'\u26a0\ufe0f The archive has had commits waiting to reach GitHub for '
                f'{int((now - since) // 60)} minutes ({stage} fails: {said[:160]}). '
                f'Every write is kept on the server and keeps being accepted; they go out '
                f'as soon as GitHub takes them.')
        elif stage == 'fetch':
            if sync_state['fetch_failing_since'] is None:
                sync_state['fetch_failing_since'] = now
            elif (now - sync_state['fetch_failing_since'] > FETCH_ALERT_SECONDS
                  and not sync_state['fetch_alerted']):
                sync_state['fetch_alerted'] = True
                stuck_msg = (
                    f'\u26a0\ufe0f Archive fetch from GitHub has been failing for '
                    f'{int((now - sync_state["fetch_failing_since"]) // 60)} minutes '
                    f'({said[:160]}). External PRs/commits are not syncing to the VPS.')
    if stuck_msg:
        _say(stuck_msg)
    return False


def _integrate():
    """Put what arrived on origin under the commits not yet pushed. Runs under
    the lock (nothing is mid-write). True when the tree moved, False when
    nothing arrived, None when the two cannot be put together."""
    _abandon_unfinished_git_state()
    target, remote_head = _remote_branch_head()
    if remote_head is None:
        return False
    head = sh('git', 'rev-parse', 'HEAD').stdout.strip()
    if head == remote_head or _is_ancestor(remote_head, head):
        return False
    with _sync_mutex:
        if sync_state['diverged'] and _sync_worker_state['diverged_remote'] == remote_head:
            # Avoid spinning rebase under global lock every cycle until origin
            # moves or an operator resolves the conflict.
            return None
    if sh('git', 'status', '--porcelain').stdout.strip():
        # leftovers of a request that failed: nothing is mid-write while we
        # hold the lock, so they are nobody's
        sh('git', 'reset', '-q', '--hard', 'HEAD')
        sh('git', 'clean', '-qfd')
    if _is_ancestor(head, remote_head):
        sh('git', 'merge', '-q', '--ff-only', target)
    else:
        try:
            sh('git', 'rebase', '-q', target, timeout=180)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            _abandon_unfinished_git_state()
            said = (getattr(e, 'stderr', None) or getattr(e, 'stdout', None) or str(e)).strip()[:300]
            LOG.error('archive sync: our commits do not go on top of origin: %s', said)
            with _sync_mutex:
                first = not sync_state['diverged']
                sync_state['diverged'] = True
                sync_state['error'] = f'rebase: {said}'
                _sync_worker_state['diverged_remote'] = remote_head
            if first:
                _say('\u26a0\ufe0f The archive on the server and the archive on GitHub both '
                     'changed the same file, and the server\'s new commits do not go on '
                     'top of GitHub\'s by themselves. Writes keep being accepted and kept '
                     'on the server; a person has to put the two together '
                     '(git -C /opt/archivist/archive rebase origin/main, as its owner).')
            return None
    _serial_cache['n'] = None
    invalidate_renames()       # a pull may carry new claims
    invalidate_index()
    return True


def _fetch_and_integrate():
    """Fetch, then put what arrived under our unpushed commits. True when the
    tree moved, False when nothing arrived, None when it failed."""
    _last_refresh['t'] = time.monotonic()
    try:
        sh('git', 'fetch', '-q', 'origin', timeout=120)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        _sync_failed('fetch', e)
        return None
    with _sync_mutex:
        sync_state['last_fetch'] = time.time()
        sync_state['fetch_failing_since'] = None
        if sync_state['fetch_alerted']:
            sync_state['fetch_alerted'] = False
    with lock:
        moved = _integrate()
    if moved:
        # content that arrived from elsewhere deserves a fresh site as much
        # as content committed here
        import sitebuild
        sitebuild.request_build()
    return moved


def _push_ahead(ahead):
    """Push unpushed commits with backlog-aware timeouts and incremental chunking
    so a multi-day GitHub outage recovery never livelocks on one giant push."""
    # Chunk pushes above 50 commits so each transfer completes well within timeout.
    if ahead > 50:
        with lock:
            target, _ = _remote_branch_head()
            revs = sh('git', 'rev-list', '--reverse', f'{target}..HEAD', timeout=30).stdout.splitlines()
        step = 25
        for idx in range(step - 1, len(revs), step):
            sh('git', 'push', '-q', 'origin', f'{revs[idx]}:refs/heads/{BRANCH}', timeout=240)
        if not revs or (len(revs) % step != 0):
            sh('git', 'push', '-q', 'origin', f'{BRANCH}:{BRANCH}', timeout=240)
        return
    push_timeout = min(600, 120 + ahead * 5)
    sh('git', 'push', '-q', 'origin', f'{BRANCH}:{BRANCH}', timeout=push_timeout)


def sync_once(fetch=True):
    """Bring origin in (fetch=True) and take our commits out. True when the
    archive and GitHub agree afterwards.

    Serialized by _sync_exec_lock so concurrent callers (background syncer and
    refresh_archive(0)) never race git fetch/rebase against git push.
    """
    with _sync_exec_lock:
        if fetch and _fetch_and_integrate() is None:
            return False
        for attempt in range(2):
            with lock:
                target, _ = _remote_branch_head()
                try:
                    ahead = int(sh('git', 'rev-list', '--count', f'{target}..HEAD').stdout)
                except (subprocess.CalledProcessError, ValueError):
                    ahead = 0
            if not ahead:
                break
            try:
                _push_ahead(ahead)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                said = (getattr(e, 'stderr', None) or '') + (getattr(e, 'stdout', None) or '')
                moved_on = any(w in said for w in ('fetch first', 'non-fast-forward', 'rejected'))
                if attempt == 0 and moved_on:
                    # GitHub has something we lack: bring it in under ours, again
                    if _fetch_and_integrate() is None:
                        return False
                    continue
                return _sync_failed('push', e)
            with _sync_mutex:
                sync_state['last_push'] = time.time()
            dispatch_site_rebuild()         # the Pages standby follows behind
            break
        with lock:
            target, _ = _remote_branch_head()
            try:
                waiting = int(sh('git', 'rev-list', '--count', f'{target}..HEAD').stdout)
            except (subprocess.CalledProcessError, ValueError):
                waiting = 0
        if waiting:
            return False                    # a write landed meanwhile: the next pass
        with _sync_mutex:
            recovered = sync_state['alerted'] or sync_state['diverged']
            sync_state.update(unpushed_since=None, error=None, diverged=False,
                              alerted=False, fetch_failing_since=None, fetch_alerted=False)
            _sync_worker_state['diverged_remote'] = None
        if recovered:
            _say('\u2705 The archive is in step with GitHub again: every commit kept on the '
                 'server has gone out.')
        return True


_sync_fetch_wanted = threading.Event()   # set: the next pass fetches too
SYNC_SETTLE_SECONDS = float(os.environ.get('ARCHIVE_SYNC_SETTLE_SECONDS', '1.5'))


def start_syncer():
    """The background half of every write: push what is waiting once writes
    pause, and fetch on its own clock so content pushed from elsewhere
    arrives without anybody asking.

    A commit wakes it, and it waits until SYNC_SETTLE_SECONDS pass with no
    further commit (ten seconds at most) before pushing: somebody liking
    several runs in a row commits each like at once and is never slowed by a
    sync running beside it, and the likes go out together."""
    # Reap any stale .git/*.lock left behind by an OOM/SIGKILL crash
    # synchronously BEFORE Waitress begins serving requests, regardless of age.
    with lock:
        reap_stale_git_locks(max_age=0.0)

    def loop():
        _sync_worker_state['heartbeat'] = time.monotonic()
        # git's own caches for a large tree, plus gc.auto=0 so `git fetch`
        # never spawns detached background `git gc` racing gitstore.lock.
        for key, value in (('core.untrackedCache', 'true'),
                           ('fetch.writeCommitGraph', 'true'),
                           ('gc.auto', '0')):
            try:
                sh('git', 'config', key, value, timeout=30)
            except (subprocess.SubprocessError, OSError):
                pass
        # If local commits survived a restart without reaching GitHub yet,
        # initialize unpushed_since so stuck-sync alerts fire on schedule.
        try:
            with lock:
                target, _ = _remote_branch_head()
                ahead = int(sh('git', 'rev-list', '--count', f'{target}..HEAD').stdout)
            if ahead > 0:
                with _sync_mutex:
                    if sync_state['unpushed_since'] is None:
                        sync_state['unpushed_since'] = time.time()
        except Exception:                                      # noqa: BLE001
            pass
        # one validation now, while nobody waits on it: the validator's cache
        # starts the process empty, and a cold run checks the whole archive
        # (seconds), which would otherwise fall on the first member to write
        try:
            with lock:
                validate_worktree()
        except Exception as e:                                 # noqa: BLE001
            LOG.warning('could not warm the validator: %s', e)
        backoff = 0
        while True:
            try:
                _sync_worker_state['heartbeat'] = time.monotonic()
                wait_for = backoff or max(REFRESH_MAX_AGE, 1)
                woken = _sync_wake.wait(timeout=wait_for)
                _sync_wake.clear()
                _sync_worker_state['heartbeat'] = time.monotonic()
                write_woken = _sync_write_wake.is_set()
                _sync_write_wake.clear()
                if woken and write_woken:
                    settle_until = time.monotonic() + 10.0
                    while time.monotonic() < settle_until and _sync_write_wake.wait(SYNC_SETTLE_SECONDS):
                        _sync_write_wake.clear()
                        _sync_wake.clear()
                elif woken and backoff > 0 and time.monotonic() < _sync_worker_state['next_retry_at']:
                    # Passive read wakeups must not defeat exponential backoff
                    # while GitHub is unreachable.
                    continue
                fetch = (not write_woken) or backoff > 0 or _sync_fetch_wanted.is_set()
                _sync_fetch_wanted.clear()
                try:
                    ok = sync_once(fetch=fetch)
                except Exception:                              # noqa: BLE001
                    LOG.exception('archive sync failed')
                    ok = False
                backoff = 0 if ok else min(300, max(5, backoff * 2))
                _sync_worker_state['next_retry_at'] = (
                    time.monotonic() + backoff if backoff > 0 else 0.0)
            except Exception:                                  # noqa: BLE001
                LOG.exception('archive sync loop error')
                time.sleep(5.0)

    t = threading.Thread(target=loop, daemon=True, name='archive-sync')
    _sync_worker_state['thread'] = t
    t.start()
    _sync_fetch_wanted.set()
    _sync_wake.set()        # whatever a previous process left waiting goes out now


def _remote_branch_head():
    """Choose the configured remote branch or its main fallback."""
    try:
        remote_target = f'origin/{BRANCH}'
        remote_head = sh('git', 'rev-parse', remote_target).stdout.strip()
    except subprocess.CalledProcessError:
        remote_target = 'origin/main'
        try:
            remote_head = sh('git', 'rev-parse', remote_target).stdout.strip()
        except subprocess.CalledProcessError:
            remote_head = None
    return remote_target, remote_head

_distrusted = {'v': False}


def distrust_checkout():
    """Have the next request start from a clean tree, whoever makes it."""
    with lock:
        _distrusted['v'] = True
        invalidate_index()


def refresh_archive(max_age=None):
    """Make sure the checkout is current before anything is decided from it.

    Permissions are read out of the working tree, so content pushed from
    elsewhere (an appointment, a role event pushed by hand) has to arrive
    without waiting for a write. The syncer fetches on its own clock; a read
    that finds the last fetch older than max_age wakes it and goes on, and
    max_age=0 (publishing, the operator's rebuild, the role reconcile) syncs
    before answering.
    """
    if max_age is None:
        max_age = REFRESH_MAX_AGE
    with lock:
        if _distrusted['v']:
            try:
                checkout_branch()
                _distrusted['v'] = False
            except Exception as e:                             # noqa: BLE001
                LOG.warning('could not clean the checkout: %s', e)
    if max_age <= 0:
        try:
            sync_once()
        except Exception as e:                                 # noqa: BLE001
            # a fetch that fails leaves the previous tree in place, which is
            # stale but usable; refusing every request would be worse
            LOG.warning('archive refresh failed: %s', e)
    elif time.monotonic() - _last_refresh['t'] >= max_age:
        # Respect active failure backoff so read traffic never hammers an
        # unreachable GitHub every REFRESH_MAX_AGE seconds.
        if time.monotonic() >= _sync_worker_state['next_retry_at']:
            _sync_fetch_wanted.set()
            _sync_wake.set()


_dispatch_lock = threading.Lock()
_dispatch_state = {'last_at': 0.0, 'timer': None}


def _send_site_rebuild_dispatch():
    try:
        req = urllib.request.Request(
            'https://api.github.com/repos/ToolAssisted-run/website/'
            'actions/workflows/deploy.yml/dispatches',
            method='POST',
            headers={'Authorization': f'Bearer {WEBSITE_DISPATCH_TOKEN}',
                     'Accept': 'application/vnd.github+json'},
            data=json.dumps({'ref': 'main',
                             'inputs': {'reason': 'archive-content'}}).encode())
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:                                     # noqa: BLE001
        LOG.warning('site rebuild dispatch failed (CI will catch up): %s', e)


def dispatch_site_rebuild():
    """Ask the website repo to rebuild the GitHub Pages hot standby, debounced
    so active bursts stay well below GitHub Pages' 10 deployments/hour limit.

    Live origin already publishes locally in ~2 seconds; Pages is the standby.
    """
    if not WEBSITE_DISPATCH_TOKEN:
        return
    now = time.monotonic()
    with _dispatch_lock:
        elapsed = now - _dispatch_state['last_at']
        if _dispatch_state['last_at'] == 0.0 or elapsed >= SITE_DISPATCH_DEBOUNCE_SECONDS:
            _dispatch_state['last_at'] = now
            t = _dispatch_state['timer']
            if t is not None:
                t.cancel()
                _dispatch_state['timer'] = None
            threading.Thread(target=_send_site_rebuild_dispatch, daemon=True).start()
            return
        if _dispatch_state['timer'] is None:
            delay = max(1.0, SITE_DISPATCH_DEBOUNCE_SECONDS - elapsed)

            def _deferred():
                with _dispatch_lock:
                    _dispatch_state['timer'] = None
                    _dispatch_state['last_at'] = time.monotonic()
                _send_site_rebuild_dispatch()

            timer = threading.Timer(delay, _deferred)
            timer.daemon = True
            _dispatch_state['timer'] = timer
            timer.start()


class ArchiveInvalid(Exception):
    """A write that would leave the archive breaking its own rules."""


class ArchiveUnreachable(Exception):
    """GitHub would not answer, so the write never began.

    Every write starts by fetching origin, and when that fails there is no
    safe way to continue: the checkout may be behind, and committing on top
    of a stale tree is how two members overwrite each other. Raised instead
    of the bare CalledProcessError, which reached Flask as an HTML 500 that
    the client could not parse, so the page reported the service unreachable
    when it was the credential that had gone.
    """


VALIDATE_TIMEOUT = 120

def _touched_keys():
    """Paths this request wrote (including rename sources & non-ASCII names),
    plus the run directory that owns each."""
    keys = set()
    raw = sh('git', '-c', 'core.quotePath=false', 'status', '--porcelain', '-z').stdout
    entries = raw.split('\0')
    i = 0
    while i < len(entries):
        rec = entries[i]
        i += 1
        if len(rec) < 4:
            continue
        code = rec[:2]
        paths = [rec[3:].replace('\\', '/')]
        if ('R' in code or 'C' in code) and i < len(entries):
            paths.append(entries[i].replace('\\', '/'))
            i += 1
        for path in paths:
            if not path:
                continue
            keys.add(path)
            parts = path.split('/')
            for idx, part in enumerate(parts[:-1]):
                if part == 'runs':
                    keys.add('/'.join(parts[:idx + 2]))
                    break
    return keys


# A Python that has already imported what the validator needs and forks a
# child for each run: a fresh interpreter importing jsonschema cost 0.14 s of
# every write, about as much as the checks themselves. The child runs the
# archive's own validate.py as its __main__, exactly as a fresh process would.
_VALIDATOR_HOST = r"""
import contextlib, json, os, runpy, sys, traceback
try:
    import jsonschema  # noqa: F401  (what every child would import again)
except ImportError:
    pass
for line in sys.stdin:
    req = json.loads(line)
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            with open(req['out'], 'w', encoding='utf-8') as out, \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                os.chdir(req['cwd'])
                os.environ.update(req['env'])
                sys.argv = [req['script']]
                try:
                    runpy.run_path(req['script'], run_name='__main__')
                    code = 0
                except SystemExit as e:
                    if e.code is None or isinstance(e.code, int):
                        code = e.code or 0
                    else:
                        print(e.code)
                        code = 1
                except BaseException:
                    traceback.print_exc()
                    code = 1
                out.flush()
        finally:
            os._exit(code)
    _, status = os.waitpid(pid, 0)
    sys.stdout.write(json.dumps({'code': os.waitstatus_to_exitcode(status)}) + '\n')
    sys.stdout.flush()
"""
_vhost = {'proc': None}


def _close_vhost(proc):
    """Close pipe FDs and reap a terminated validator host to avoid zombies."""
    if proc is None:
        return
    for stream in (proc.stdin, proc.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except Exception:                                          # noqa: BLE001
        pass


def _run_validator(script, extra_env):
    """Run the archive's validate.py; answers a CompletedProcess. Through the
    validator host where there is fork, else (or if the host fails) as a
    fresh process; either way a run that hangs is cut off at
    VALIDATE_TIMEOUT. Never passes archivist secrets into the child env."""
    if os.name != 'nt':
        try:
            return _run_in_host(script, extra_env)
        except subprocess.TimeoutExpired:
            raise
        except Exception as e:                                 # noqa: BLE001
            LOG.warning('validator host unavailable (%s); running it fresh', e)
    return subprocess.run([sys.executable, str(script)], cwd=ARCHIVE,
                          capture_output=True, text=True,
                          encoding='utf-8', errors='replace',
                          timeout=VALIDATE_TIMEOUT,
                          env=safe_subproc_env(extra_env))


def close_vhost():
    """Shut down the persistent validator host cleanly on service exit."""
    proc = _vhost.get('proc')
    _vhost['proc'] = None
    if proc is not None:
        try:
            if os.name == 'posix' and proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        _close_vhost(proc)


def _run_in_host(script, extra_env):
    import tempfile
    proc = _vhost['proc']
    if proc is not None and proc.poll() is not None:
        _close_vhost(proc)
        proc = None
        _vhost['proc'] = None
    if proc is None:
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-c', _VALIDATOR_HOST],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, bufsize=0,
                                env=safe_subproc_env(),
                                start_new_session=True)
        _vhost['proc'] = proc
    fd, out_path = tempfile.mkstemp(prefix='validate-', suffix='.txt')
    os.close(fd)
    try:
        payload = (json.dumps({'script': str(script), 'cwd': str(ARCHIVE),
                               'env': extra_env, 'out': out_path}) + '\n').encode('utf-8')
        proc.stdin.write(payload)
        proc.stdin.flush()
        try:
            line = read_line_deadline(proc.stdout, VALIDATE_TIMEOUT)
        except TimeoutError:
            close_vhost()
            raise subprocess.TimeoutExpired('validate.py', VALIDATE_TIMEOUT)
        if not line:
            close_vhost()
            raise OSError('the validator host ended')
        code = json.loads(line)['code']
        with open(out_path, encoding='utf-8', errors='replace') as f:
            said = f.read()
        return subprocess.CompletedProcess(['validate.py'], code, said, '')
    except subprocess.TimeoutExpired:
        raise
    except Exception:
        # Tear down on BrokenPipeError / JSONDecodeError / any protocol desync
        # so the next validation starts fresh instead of reading a stale line.
        close_vhost()
        raise
    finally:
        try:
            os.unlink(out_path)
        except OSError:
            pass


def validate_worktree(all_staged=False):
    """Reject pre-commit archive errors on touched paths; fail closed on
    timeouts or unexpected validator crashes. Self-heals corrupt cache files
    by retrying once without validate-cache.json. Return the complaint, or None."""
    script = ARCHIVE / 'validate.py'
    if not script.exists():
        return None            # a fixture archive carries no validator
    cache_path = ARCHIVE / '.git' / 'validate-cache.json'
    env_extra = {'VALIDATE_CACHE': str(cache_path)}
    if all_staged:
        env_extra['VALIDATE_ALL_STAGED'] = '1'
    for attempt in range(2):
        try:
            r = _run_validator(script, env_extra)
        except subprocess.TimeoutExpired:
            LOG.error('archive validator timed out after %ss; refusing write', VALIDATE_TIMEOUT)
            return f'archive validator timed out after {VALIDATE_TIMEOUT}s'
        except (OSError, subprocess.SubprocessError) as e:
            LOG.warning('archive validator could not run (%s): refusing write', e)
            return f'archive validator could not run: {e}'
        if r.returncode == 0:
            return None
        said = ((r.stdout or '') + (r.stderr or '')).strip()
        if 'INVALID' in said:
            break
        if ('No module named' in said or 'jsonschema is not installed' in said
                or 'no schemas' in said.lower()):
            LOG.warning('archive validator unavailable: %s', said[:300])
            return None
        # Unexpected validator crash: if validate-cache.json exists, it may be
        # truncated/corrupt; delete it and retry once before failing closed.
        if attempt == 0 and cache_path.is_file():
            LOG.warning('archive validator crashed; removing %s and retrying once: %s',
                        cache_path.name, said[:200])
            try:
                cache_path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        LOG.error('archive validator crashed unexpectedly: %s', said[:400])
        return f'archive validator failed unexpectedly: {said[:300]}'
    problems = [l.strip() for l in said.splitlines() if l.strip().startswith('\u2717')]
    keys = _touched_keys()
    mine = [l for l in problems if any(k in l.replace('\\', '/') for k in keys)]
    theirs = [l for l in problems if l not in mine]
    if theirs:
        LOG.warning('the archive carries %d problem(s) this write did not '
                    'cause; the daily sweep reports them: %s',
                    len(theirs), ' | '.join(theirs)[:600])
    return '\n'.join(mine) if mine else None


def _rel_archive_paths(paths):
    out = []
    arch_res = ARCHIVE.resolve()
    for p in paths:
        if not p:
            continue
        if isinstance(p, pathlib.Path):
            try:
                rel = p.resolve().relative_to(arch_res).as_posix()
            except ValueError:
                rel = p.as_posix()
        else:
            rel = str(p).replace('\\', '/').lstrip('/')
        if rel:
            out.append(rel)
    return out


def commit_push(message, paths=None):
    """Validate and commit the archive worktree; the syncer pushes it.

    The answer a member gets means the write is committed and validated on
    the server, which is durable: it goes out to GitHub in the background,
    and a GitHub outage delays that without refusing anything."""
    rel_paths = _rel_archive_paths(paths) if paths else None
    if rel_paths:
        sh('git', 'add', '-A', '--', *rel_paths)
    else:
        sh('git', 'add', '-A')
    bad = validate_worktree(all_staged=True)
    if bad:
        LOG.error('refusing a write the archive would reject:\n%s', bad[:4000])
        # put the checkout back to the last commit, exactly as a failed
        # request's leftovers are discarded, so the next write starts clean
        checkout_branch()
        raise ArchiveInvalid(bad)
    try:
        sh('git', 'commit', '-q', '-m', message)
    except Exception:
        checkout_branch()
        raise
    if _serial_cache['n'] is not None:
        _serial_cache['n'] += 1
        new_serial = _serial_cache['n']
    else:
        new_serial = current_serial()
    try:
        from flask import g, has_request_context
        if has_request_context():
            g.write_serial = new_serial
    except Exception:                                          # noqa: BLE001
        pass
    if rel_paths:
        _update_index_for_paths(rel_paths)
    else:
        invalidate_index()
        invalidate_renames()
    with _sync_mutex:
        if sync_state['unpushed_since'] is None:
            sync_state['unpushed_since'] = time.time()
    import sitebuild
    sitebuild.request_build()       # this host publishes from the local checkout
    _sync_write_wake.set()
    _sync_wake.set()


_last_miss_rebuild = {'t': 0.0}


def find_run(run_id):
    """Locate a run record by its identifier (O(1) via archive index)."""
    _ensure_index()
    with _idx_lock:
        p = _idx['run_dirs'].get(run_id)
    if p is not None:
        if (p / 'run.json').is_file():
            return p
        # Stale path after an external mutation: rebuild once and re-check.
        _rebuild_index()
        with _idx_lock:
            p2 = _idx['run_dirs'].get(run_id)
        return p2 if (p2 is not None and (p2 / 'run.json').is_file()) else None
    # Rate-limited fallback rebuild in case an external commit arrived before
    # the index invalidated.
    now = time.monotonic()
    if now - _last_miss_rebuild['t'] > 5.0:
        _last_miss_rebuild['t'] = now
        _rebuild_index()
        with _idx_lock:
            p2 = _idx['run_dirs'].get(run_id)
        if p2 is not None and (p2 / 'run.json').is_file():
            return p2
    return None
