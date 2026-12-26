"""Discord notifications: fire-and-forget, one line each, held
until the page they link answers so a posted link is never 404."""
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
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from settings import (
    SITE_URL,
    ARCHIVE,
    DISCORD_WEBHOOK,
    OPS_DISCORD_WEBHOOK,
    STATE_DIR,
    LOG,
    NOTIFY_LINK_WAIT,
    fold_accents,
)
from webutil import atomic_write_text


def _local_page_ready(url):
    """Fast local check against SITE_DIR/current before polling Cloudflare."""
    prefix = SITE_URL.rstrip('/') + '/'
    if not url or not url.startswith(prefix):
        return False
    try:
        import sitebuild
        if not sitebuild.enabled():
            return False
        rel = urllib.parse.urlsplit(url).path.lstrip('/')
        target = sitebuild.SITE_DIR / 'current' / rel
        if target.is_dir():
            target = target / 'index.html'
        return target.is_file()
    except Exception:                                          # noqa: BLE001
        return False


def wait_until_live(url, deadline, poll=15):
    """Block until the URL answers 200, or the deadline passes. Returns
    whether it ever did; the caller posts either way, because the event is
    real whatever the deploy pipeline is doing."""
    while time.time() < deadline:
        if _local_page_ready(url):
            return True
        try:
            req = urllib.request.Request(url, method='HEAD',
                                         headers={'User-Agent': 'toolAssisted.run archivist'})
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    return True
        except Exception:                                      # noqa: BLE001
            pass
        time.sleep(min(poll, max(1.0, deadline - time.time())))
    return False

def profile_slug(name):
    """URL segment of a member profile: mirror of the generator's
    model.profile_slug, so the links land on the pages it builds."""
    return re.sub(r'[^a-z0-9._-]+', '-', fold_accents(name.lower())).strip('-.') or 'author'


def member_md(name):
    """A member's name carrying the link to their profile.

    Only registered members get the link: a credited name that never claimed
    an account here has no profile page, and a link to a page that does not
    exist helps nobody. Mirrors the generator's is_member (record exists and
    is claimed), reading the record fresh so a name registered a moment ago
    links from its very next mention."""
    import selfimport
    try:
        rec = json.loads((ARCHIVE / 'authors'
                          / f'{selfimport.slugify(name)}.json').read_text())
    except (OSError, ValueError):
        return name
    if not rec.get('claimed'):
        return name
    return f'[{name}](<{SITE_URL}/authors/{profile_slug(rec.get("username") or name)}/>)'


def category_label(r):
    """What the ranking calls the run's category, as the site says it: the
    option's label, each dimension joined by a cross, and the subcategory
    after a middle dot. Falls back to the stored key, because a notice with
    a rough name beats a notice with none."""
    category = r.get('category') or {}
    if category.get('goal') == 'unclassified':
        return 'Unclassified'
    system, slug = r['game'].split('/')
    try:
        dimensions = json.loads(
            (ARCHIVE / 'games' / system / slug / 'categories.json').read_text())['dimensions']
    except (OSError, ValueError, KeyError):
        return category.get('goal', '')
    labels, option = [], None
    for dimension in dimensions:
        chosen = category.get(dimension['key'])
        found = next((o for o in dimension['options'] if o['key'] == chosen), None)
        if found:
            labels.append(found['label'])
            if dimension['key'] == 'goal':
                option = found
    label = ' \u00d7 '.join(labels) or category.get('goal', '')
    sub = next((s for s in (option or {}).get('subcategories', [])
                if s['key'] == category.get('sub')), None)
    return f'{label} \u00b7 {sub["label"]}' if sub else label


def movie_md(r, title=None):
    """The run as people say it: [SNES] Prince of Persia by a, b — the
    name carrying the link. Discord keeps nested brackets in a link label
    as text on its own; escaping them shows literal backslashes."""
    system, slug = r['game'].split('/')
    if title is None:
        gfile = ARCHIVE / 'games' / system / slug / 'game.json'
        try:
            title = json.loads(gfile.read_text()).get('title', slug)
        except OSError:
            title = slug
    who = ', '.join(member_md(a['user']) for a in r.get('authors', []))
    return (f'[[{system.upper()}] {title}](<{SITE_URL}/runs/{r["id"]}/>)'
            + (f' by {who}' if who else ''))


# A notification that waits for a deploy is persisted in the spool file so
# service restarts never lose pending notices, and a single paced worker
# thread delivers them cleanly without spawning unbounded threads or dropping
# messages on Discord 429 / transient 5xx responses.
SPOOL = pathlib.Path(os.environ.get('NOTIFY_SPOOL',
                                    str(STATE_DIR / 'notify-spool.json')))
_spool_lock = threading.Lock()
_worker_wake = threading.Event()
_worker_started = {'v': False}
_worker_start_lock = threading.Lock()
_SPOOL_MAX = 500
_SPOOL_MAX_AGE = 24 * 3600
_DISCORD_BURST_LIMIT = 4
_DISCORD_BURST_WINDOW = 2.0


def _is_local_webhook(url):
    try:
        host = (urllib.parse.urlsplit(url).hostname or '').lower()
        return host in ('127.0.0.1', 'localhost', '::1')
    except ValueError:
        return False


def _spool_read_locked():
    """Read undelivered notifications from the spool (caller holds _spool_lock)."""
    try:
        raw = json.loads(SPOOL.read_text(encoding='utf-8'))
        return raw if isinstance(raw, list) else []
    except (OSError, ValueError):
        return []


def _spool_read():
    with _spool_lock:
        return _spool_read_locked()


def _spool_write_locked(items):
    """Atomically persist the notification spool to disk (caller holds _spool_lock)."""
    try:
        atomic_write_text(SPOOL, json.dumps(items))
    except OSError as exc:
        LOG.warning('notify spool not writable: %s', exc)


def _spool_add(entry):
    """Queue a notification for background delivery, keeping the spool bounded."""
    with _spool_lock:
        items = _spool_read_locked()
        items.append(entry)
        if len(items) > _SPOOL_MAX:
            items = items[-_SPOOL_MAX:]
        _spool_write_locked(items)


def _spool_update(eid, **fields):
    """Update retry metadata on a queued notification."""
    with _spool_lock:
        items = _spool_read_locked()
        for item in items:
            if item.get('id') == eid:
                item.update(fields)
                break
        _spool_write_locked(items)


def _spool_drop(eid):
    """Remove a delivered or expired notification from the spool."""
    with _spool_lock:
        items = [x for x in _spool_read_locked() if x.get('id') != eid]
        _spool_write_locked(items)


def _webhook_for(entry):
    if entry.get('channel') == 'ops':
        return OPS_DISCORD_WEBHOOK or DISCORD_WEBHOOK
    return DISCORD_WEBHOOK


def _post_webhook(webhook, entry):
    """Send one Discord webhook payload.
    Returns ('ok', 0), ('retry', delay_seconds), or ('drop', 0)."""
    req = urllib.request.Request(
        webhook, method='POST',
        headers={'Content-Type': 'application/json',
                 'User-Agent': 'toolAssisted.run archivist'},
        data=json.dumps({'content': entry['text'][:1900],
                         # nothing we post should ever ping anybody
                         'allowed_mentions': {'parse': []},
                         # a picture where there is one: the run's
                         # thumbnail, served by the site itself
                         **({'embeds': [{'image': {'url': entry['image']}}]}
                            if entry.get('image') else {})}).encode())
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        return 'ok', 0.0
    except urllib.error.HTTPError as e:
        code = getattr(e, 'code', 0)
        if code == 429:
            retry_after = 5.0
            try:
                hdr = e.headers.get('Retry-After') if e.headers else None
                if hdr:
                    retry_after = max(1.0, min(60.0, float(hdr)))
            except (TypeError, ValueError):
                retry_after = 5.0
            LOG.warning('discord webhook rate-limited (429); retrying in %.1fs', retry_after)
            return 'retry', retry_after
        if code >= 500 or code in (408,):
            LOG.warning('discord webhook transient HTTP %s; will retry', code)
            return 'retry', 0.0
        LOG.warning('discord notification rejected (HTTP %s); dropping', code)
        return 'drop', 0.0
    except Exception as e:                                     # noqa: BLE001
        LOG.warning('discord notification failed (%s); will retry', e)
        return 'retry', 0.0


def _page_ready_nonblocking(url):
    """Single bounded check whether a linked page is reachable."""
    if _local_page_ready(url):
        return True
    try:
        import sitebuild
        if sitebuild.enabled():
            # Live origin serves directly from SITE_DIR/current; avoid blocking
            # the spool worker on remote Cloudflare HEAD calls while waiting.
            return False
    except Exception:                                          # noqa: BLE001
        pass
    try:
        req = urllib.request.Request(url, method='HEAD',
                                     headers={'User-Agent': 'toolAssisted.run archivist'})
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status == 200
    except Exception:                                          # noqa: BLE001
        return False


def _notify_worker():
    """Single paced worker thread draining the notification spool cleanly."""
    recent_posts = []
    while True:
        try:
            items = _spool_read()
            if not items:
                _worker_wake.wait(timeout=30.0)
                _worker_wake.clear()
                continue
            now = time.time()
            next_wake = now + 30.0
            acted = False
            for entry in items:
                eid = entry.get('id')
                webhook = _webhook_for(entry)
                if not webhook:
                    _spool_drop(eid)
                    continue
                created = float(entry.get('created_at') or now)
                if now - created > _SPOOL_MAX_AGE:
                    LOG.warning('dropping expired spooled notification %s (>24h old)', eid)
                    _spool_drop(eid)
                    continue
                next_try = float(entry.get('next_try') or 0.0)
                if next_try > now:
                    next_wake = min(next_wake, next_try)
                    continue
                wait_for = entry.get('wait_for')
                deadline = entry.get('deadline')
                if wait_for and deadline and now < float(deadline):
                    if not _page_ready_nonblocking(wait_for):
                        check_at = min(float(deadline), now + 5.0)
                        _spool_update(eid, next_try=check_at)
                        next_wake = min(next_wake, check_at)
                        continue
                elif wait_for and deadline and now >= float(deadline):
                    if not _local_page_ready(wait_for):
                        LOG.warning('posting to discord with %s still unreachable', wait_for)
                # Pace external Discord webhook bursts below Discord's 5 req/2s
                # limit while letting short bursts (<=4) and local test mocks go immediately.
                if not _is_local_webhook(webhook):
                    mnow = time.monotonic()
                    recent_posts[:] = [t for t in recent_posts if mnow - t < _DISCORD_BURST_WINDOW]
                    if len(recent_posts) >= _DISCORD_BURST_LIMIT:
                        sleep_s = _DISCORD_BURST_WINDOW - (mnow - recent_posts[0]) + 0.05
                        if sleep_s > 0:
                            time.sleep(sleep_s)
                        mnow = time.monotonic()
                        recent_posts[:] = [t for t in recent_posts if mnow - t < _DISCORD_BURST_WINDOW]
                outcome, suggested_delay = _post_webhook(webhook, entry)
                if not _is_local_webhook(webhook):
                    recent_posts.append(time.monotonic())
                acted = True
                if outcome in ('ok', 'drop'):
                    _spool_drop(eid)
                else:
                    tries = int(entry.get('tries') or 0) + 1
                    delay = suggested_delay or min(300.0, 5.0 * (2 ** min(tries - 1, 6)))
                    retry_at = time.time() + delay
                    _spool_update(eid, tries=tries, next_try=retry_at)
                    next_wake = min(next_wake, retry_at)
            if not acted:
                wait_s = max(0.5, min(30.0, next_wake - time.time()))
                _worker_wake.wait(timeout=wait_s)
                _worker_wake.clear()
        except Exception:                                      # noqa: BLE001
            LOG.exception('notification worker error')
            time.sleep(5.0)


def _ensure_worker():
    with _worker_start_lock:
        if not _worker_started['v']:
            _worker_started['v'] = True
            threading.Thread(target=_notify_worker, daemon=True, name='notify-worker').start()


def notify_discord(text, wait_for=None, image=None, channel='community'):
    """Spool a post-write Discord notice for paced background delivery; if
    linked, wait for the page to go live or for the deadline."""
    webhook = (OPS_DISCORD_WEBHOOK or DISCORD_WEBHOOK) if channel == 'ops' else DISCORD_WEBHOOK
    if not webhook:
        return
    now = time.time()
    entry = {
        'id': secrets.token_hex(8),
        'text': text,
        'wait_for': wait_for,
        'image': image,
        'channel': channel,
        'created_at': now,
        'tries': 0,
        'next_try': 0.0,
        'deadline': (now + NOTIFY_LINK_WAIT
                     if wait_for and NOTIFY_LINK_WAIT > 0 else None),
    }
    _spool_add(entry)
    _ensure_worker()
    _worker_wake.set()


def notify_ops(text):
    """Send an operational alert to OPS_DISCORD_WEBHOOK (or sanitized fallback
    to DISCORD_WEBHOOK when no dedicated ops channel is configured)."""
    if OPS_DISCORD_WEBHOOK:
        notify_discord(text, channel='ops')
    elif DISCORD_WEBHOOK:
        clean = str(text).replace(str(ARCHIVE), '<archive>')
        clean = re.sub(r'/opt/[^\s)`]+', '<host-path>', clean)
        notify_discord(clean, channel='ops')


def replay_spool():
    """Deliver whatever a previous process left waiting; called at startup.
    Stored deadlines are absolute, so a message whose page deployed during
    the restart posts immediately."""
    if not (DISCORD_WEBHOOK or OPS_DISCORD_WEBHOOK):
        return
    items = _spool_read()
    for entry in items:
        LOG.info('replaying spooled discord notification %s', entry.get('id'))
    if items:
        _ensure_worker()
        _worker_wake.set()
