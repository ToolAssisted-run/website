"""Discourse: admin API calls, private messages, the discussion
topics every run and game gets, and the forum-group
projections of the archive's roles (the archive decides;
the forum only displays)."""
import base64
import hashlib
import hmac
import html
import http.client
import io
import json
import logging
import os
import pathlib
import re
import secrets
import select
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from settings import (
    ARCHIVE,
    ARCHIVE_TREE_URL,
    BOT_USER,
    COMMITTEE_GROUP,
    DISCOURSE_ADMIN_USER,
    DISCOURSE_API_HOST,
    DISCOURSE_API_URL,
    DISCOURSE_KEY,
    DISCOURSE_URL,
    LOG,
    GAMES_CATEGORY_ID,
    MOVIES_CATEGORY_ID,
    ROLE_GROUP,
    SITE_URL,
    USER_AGENT,
)
from identity import (
    forum_name,
    invalidate_renames,
    mask_email,
)
from records import (
    _archive_write_json,
    held_roles,
)

_forum_tls = threading.local()
_FORUM_KEEPALIVE_IDLE = 15.0
_SSL_CTX = ssl.create_default_context()

# Lightweight Discourse circuit breaker: when Discourse is down or rebuilding,
# interactive routes (/api/discussion, /api/me avatars, /api/name/status) fail
# fast in <1ms instead of piling all 16 Waitress threads onto 20-40s timeouts.
_cb_lock = threading.Lock()
_cb = {'fails': 0, 'open_until': 0.0}
_CB_FAIL_THRESHOLD = 3
_CB_OPEN_SECONDS = 20.0


class DiscourseCircuitOpen(OSError):
    """Raised immediately when the Discourse circuit breaker is open."""


def discourse_circuit_status():
    """Health report for the Discourse circuit breaker."""
    now = time.monotonic()
    with _cb_lock:
        rem = max(0.0, _cb['open_until'] - now)
        return {'open': rem > 0, 'fails': _cb['fails'], 'retry_in': round(rem, 1)}


def _cb_record_success():
    with _cb_lock:
        _cb['fails'] = 0
        _cb['open_until'] = 0.0


def _cb_record_failure():
    now = time.monotonic()
    with _cb_lock:
        _cb['fails'] += 1
        if _cb['fails'] >= _CB_FAIL_THRESHOLD:
            _cb['open_until'] = now + _CB_OPEN_SECONDS


def _cb_is_open():
    now = time.monotonic()
    with _cb_lock:
        return now < _cb['open_until']


def _close_forum_conn():
    conn = getattr(_forum_tls, 'conn', None)
    if conn is not None:
        try:
            conn.close()
        except Exception:                                      # noqa: BLE001
            pass
    _forum_tls.conn = None
    _forum_tls.conn_key = None
    _forum_tls.conn_at = 0.0


def _sock_is_stale(conn):
    """Return True if an idle keep-alive socket has EOF/RST waiting to be read."""
    sock = getattr(conn, 'sock', None)
    if sock is None:
        return False
    try:
        r, _, _ = select.select([sock], [], [], 0)
        return bool(r)
    except Exception:                                          # noqa: BLE001
        return True


def _get_forum_conn(parsed, timeout, check_liveness=False):
    key = (parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80))
    now = time.monotonic()
    conn = getattr(_forum_tls, 'conn', None)
    if (conn is not None
            and getattr(_forum_tls, 'conn_key', None) == key
            and now - getattr(_forum_tls, 'conn_at', 0.0) < _FORUM_KEEPALIVE_IDLE
            and (not check_liveness or not _sock_is_stale(conn))):
        conn.timeout = timeout
        return conn
    _close_forum_conn()
    if parsed.scheme == 'https':
        conn = http.client.HTTPSConnection(parsed.hostname, key[2], timeout=timeout, context=_SSL_CTX)
    else:
        conn = http.client.HTTPConnection(parsed.hostname, key[2], timeout=timeout)
    _forum_tls.conn = conn
    _forum_tls.conn_key = key
    _forum_tls.conn_at = now
    return conn


def forum_http(path, method='GET', body=None, headers=None, timeout=20,
               use_circuit=False, keepalive=True):
    """Issue a Discourse API request over DISCOURSE_API_URL with thread-local
    HTTP/1.1 keep-alive pooling. Raises urllib.error.HTTPError on 4xx/5xx."""
    if use_circuit and _cb_is_open():
        raise DiscourseCircuitOpen('forum circuit open (temporarily unavailable)')
    parsed = urllib.parse.urlparse(DISCOURSE_API_URL)
    base_path = parsed.path.rstrip('/')
    full_path = base_path + (path if path.startswith('/') else '/' + path)
    hdrs = {'User-Agent': USER_AGENT, 'Connection': 'keep-alive' if keepalive else 'close'}
    if DISCOURSE_API_HOST:
        hdrs['Host'] = DISCOURSE_API_HOST
    if headers:
        hdrs.update(headers)
    if body is not None:
        hdrs.setdefault('Content-Length', str(len(body)))

    is_idempotent = method in ('GET', 'HEAD')
    attempts = 2 if is_idempotent else 1
    for attempt in range(attempts):
        conn = _get_forum_conn(parsed, timeout, check_liveness=not is_idempotent)
        try:
            conn.request(method, full_path, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            reason = resp.reason
            resp_hdrs = resp.headers
            _forum_tls.conn_at = time.monotonic()
            if (not keepalive or resp.will_close
                    or (resp_hdrs.get('Connection') or '').lower() == 'close'):
                _close_forum_conn()
            if status >= 500:
                _cb_record_failure()
                raise urllib.error.HTTPError(
                    f'{DISCOURSE_URL}{path}', status, reason, resp_hdrs, io.BytesIO(raw))
            _cb_record_success()
            if status >= 400:
                raise urllib.error.HTTPError(
                    f'{DISCOURSE_URL}{path}', status, reason, resp_hdrs, io.BytesIO(raw))
            return raw
        except urllib.error.HTTPError:
            raise
        except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                http.client.CannotSendRequest, BrokenPipeError, ConnectionResetError):
            _close_forum_conn()
            if attempt + 1 < attempts:
                continue
            _cb_record_failure()
            raise
        except Exception:
            _close_forum_conn()
            _cb_record_failure()
            raise


avatar_cache = {}   # user_lower -> (url_or_None, expires_mono)
_avatar_refreshing = set()
_avatar_inflight = {}  # user_lower -> threading.Event (cold-miss singleflight)
_avatar_lock = threading.Lock()


def _fetch_avatar_url(user, close_conn=False):
    url = None
    try:
        raw = forum_http(
            f'/u/{urllib.parse.quote(user, safe="")}.json',
            headers={'User-Agent': 'toolAssisted.run archivist (avatar)'},
            timeout=5, use_circuit=True, keepalive=not close_conn)
        tmpl = json.loads(raw)['user']['avatar_template']
        url = (DISCOURSE_URL + tmpl if tmpl.startswith('/') else tmpl).replace('{size}', '48')
    except Exception:
        pass
    finally:
        if close_conn:
            _close_forum_conn()
    key = user.lower()
    with _avatar_lock:
        if len(avatar_cache) > 4000:
            avatar_cache.clear()
        avatar_cache[key] = (url, time.monotonic() + (3600 if url is not None else 120))
        _avatar_refreshing.discard(key)
        ev = _avatar_inflight.pop(key, None)
        if ev is not None:
            ev.set()
    return url


def avatar_for(user):
    """Small avatar URL from the forum's public profile, cached an hour
    with stale-while-revalidate refresh and cold-miss singleflight so /api/me
    never stalls or thundering-herds on expiry."""
    now = time.monotonic()
    key = user.lower()
    wait_ev = None
    with _avatar_lock:
        hit = avatar_cache.get(key)
        if hit and hit[1] > now:
            return hit[0]
        if hit is not None:
            if key not in _avatar_refreshing:
                _avatar_refreshing.add(key)
                threading.Thread(target=_fetch_avatar_url, args=(user, True), daemon=True).start()
            return hit[0]
        if key in _avatar_inflight:
            wait_ev = _avatar_inflight[key]
        else:
            _avatar_inflight[key] = threading.Event()
    if wait_ev is not None:
        wait_ev.wait(timeout=6.0)
        with _avatar_lock:
            hit = avatar_cache.get(key)
            return hit[0] if hit else None
    return _fetch_avatar_url(user)


def create_run_topic(run_id, game_title, system, slug, goal_label, authors,
                     kind='submitted', imported_source=''):
    """Create a run's discussion topic on Discourse without touching the archive
    checkout. Returns {'topicId': int, 'url': str} or None."""
    if not DISCOURSE_KEY:
        return None
    who = ', '.join(authors)
    if kind == 'imported':
        title = f'{game_title} ({goal_label}) by {who} [{run_id}]'
        body = (f'**{game_title}** ({goal_label}) by {who}.\n\n'
                f'[Run page]({SITE_URL}/runs/{run_id}/) · '
                f'[files in the archive]({ARCHIVE_TREE_URL}/games/{system}/{slug}/runs/{run_id})'
                + (f' · [original publication]({imported_source})' if imported_source else '')
                + '\n\nImported from a trusted site, where it was verified and '
                  'reproduced before joining this archive.')
    else:
        title = f'{game_title} ({goal_label}) by {who} [{run_id}]'
        body = (f'A new run was archived in **{game_title}** ({goal_label}).\n\n'
                f'Authors: {who}\n\n'
                f'[Run page]({SITE_URL}/runs/{run_id}/) · '
                f'[files in the archive]({ARCHIVE_TREE_URL}/games/{system}/{slug}/runs/{run_id})\n\n'
                f'It awaits verification. The run page always shows where it stands, '
                f'and the archivist says so here when it is verified.')
    try:
        raw = forum_http(
            '/posts.json', method='POST',
            headers={'Api-Key': DISCOURSE_KEY, 'Api-Username': 'archivist',
                     'Content-Type': 'application/json'},
            body=json.dumps({'title': title[:255], 'raw': body,
                             'category': MOVIES_CATEGORY_ID,
                             'tags': [f'{system}-{slug}'[:60]]}).encode(),
            timeout=20)
        topic = json.loads(raw)
        if topic.get('topic_id'):
            return {'topicId': int(topic['topic_id']),
                    'url': f'{DISCOURSE_URL}/t/{topic["topic_id"]}'}
    except Exception:                                         # noqa: BLE001
        return None
    return None


def create_game_topic(system, slug, title):
    """Create a game's anchor topic on Discourse without touching the archive
    checkout. Returns {'topicId': int, 'url': str} or None."""
    if not DISCOURSE_KEY:
        return None
    body = (f'Discussion for **{title}**.\n\n'
            f'[Game page]({SITE_URL}/games/{system}/{slug}/) · every run archived '
            f'in it gets its own topic under this tag.')
    try:
        raw = forum_http(
            '/posts.json', method='POST',
            headers={'Api-Key': DISCOURSE_KEY, 'Api-Username': 'archivist',
                     'Content-Type': 'application/json'},
            body=json.dumps({'title': f'{title} [{system}/{slug}]'[:255],
                             'raw': body, 'category': GAMES_CATEGORY_ID,
                             'tags': [f'{system}-{slug}'[:60]]}).encode(),
            timeout=20)
        topic = json.loads(raw)
        if topic.get('topic_id'):
            return {'topicId': int(topic['topic_id']),
                    'url': f'{DISCOURSE_URL}/t/{topic["topic_id"]}'}
    except Exception:                                         # noqa: BLE001
        return None
    return None


def ensure_topic(run, game_title, system, slug, goal_label, authors, kind='submitted'):
    """Give a run its discussion topic and remember it on the run.

    Every run needs one, because the site shows the thread on the run page:
    a run without a topic simply has no discussion. Best effort: a forum
    hiccup must never cost the archival."""
    if not DISCOURSE_KEY or run.get('forum'):
        return None
    forum = create_run_topic(
        run['id'], game_title, system, slug, goal_label, authors,
        kind=kind, imported_source=(run.get('imported') or {}).get('source', ''))
    if forum:
        run['forum'] = forum
        return forum['url']
    return None

def ensure_game_topic(system, slug, title):
    """Give a game its anchor topic under its tag, remembered in game.json.

    The tag page is the game's forum home, and a tag only exists once a topic
    carries it: without an anchor a game had no forum page until its first
    run, and imported games whose tags Discourse truncated had none at all.
    Idempotent and best-effort; the caller commits game.json."""
    if not DISCOURSE_KEY:
        return None
    gfile = ARCHIVE / 'games' / system / slug / 'game.json'
    if not gfile.exists():
        return None
    game = json.loads(gfile.read_text())
    if game.get('forum'):
        return game['forum'].get('url')
    forum = create_game_topic(system, slug, game.get('title') or title)
    if forum:
        game['forum'] = forum
        _archive_write_json(gfile, game)
        return forum['url']
    return None

def discourse_api(path, method='GET', payload=None, timeout=20, use_circuit=False):
    """Send a Discourse API request and decode its response."""
    body = json.dumps(payload).encode() if payload is not None else None
    raw = forum_http(
        path, method=method, body=body,
        headers={'Api-Key': DISCOURSE_KEY, 'Api-Username': DISCOURSE_ADMIN_USER,
                 'Content-Type': 'application/json'},
        timeout=timeout, use_circuit=use_circuit)
    return json.loads(raw or b'{}')

_moved_tags_done = set()   # old tags moved, or found never made, in this process
_moved_tags_lock = threading.Lock()

def move_game_tags():
    """A game that moved to another address takes its forum home with it.

    A game's tag is its address (system-slug, the tag page is its forum
    home), so after a move (formerKeys in game.json, website issue 114) its
    topics sit under a tag nothing new will carry. The old tag is renamed to
    the new one; when the new one exists already, because a run came in
    after the move, the old one becomes its synonym, and Discourse moves its
    topics over. Only tags change: no post and no title is touched.
    Best-effort and idempotent; returns [(old tag, new tag, how)].

    The forum (Discourse 2026.8) takes a new name as tag.name and refuses
    tag.id with a 422, and takes synonyms as tags: [{name}]."""
    if not DISCOURSE_KEY:
        return []
    moved = []
    for gfile in sorted(ARCHIVE.glob('games/*/*/game.json')):
        try:
            former = json.loads(gfile.read_text()).get('formerKeys') or []
        except (OSError, ValueError):
            continue
        new_tag = f'{gfile.parent.parent.name}-{gfile.parent.name}'[:60]
        for old in former:
            old_tag = old.replace('/', '-', 1)[:60]
            with _moved_tags_lock:
                already = (old_tag == new_tag or old_tag in _moved_tags_done)
            if already:
                continue
            how = 'renamed'
            try:
                discourse_api(f'/tag/{urllib.parse.quote(old_tag)}.json', 'PUT',
                              {'tag': {'name': new_tag}})
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    how = None      # never made, or moved already
                elif exc.code in (400, 422):
                    how = 'merged'  # the new tag is taken: by this game, since it is its address
                    try:
                        discourse_api(f'/tag/{urllib.parse.quote(new_tag)}/synonyms.json', 'POST',
                                      {'tags': [{'name': old_tag}]})
                    except Exception as exc2:                     # noqa: BLE001
                        LOG.warning('forum tag %s into %s: %s', old_tag, new_tag, exc2)
                        continue
                else:
                    LOG.warning('forum tag %s to %s: %s', old_tag, new_tag, exc)
                    continue
            except Exception as exc:                              # noqa: BLE001
                LOG.warning('forum tag %s to %s: %s', old_tag, new_tag, exc)
                continue
            with _moved_tags_lock:
                _moved_tags_done.add(old_tag)
            if how:
                LOG.info('forum tag %s %s to %s', old_tag, how, new_tag)
                moved.append((old_tag, new_tag, how))
    return moved

_reserved_write_lock = threading.Lock()


def _put_reserved_usernames(value):
    """Write the forum's reserved-name list, pipe separated."""
    forum_http(
        '/admin/site_settings/reserved_usernames',
        method='PUT',
        body=urllib.parse.urlencode({'reserved_usernames': value}).encode(),
        headers={'Api-Key': DISCOURSE_KEY, 'Api-Username': DISCOURSE_ADMIN_USER,
                 'Content-Type': 'application/x-www-form-urlencoded'},
        timeout=20)


def unlock_forum_username(claimant, tv_user):
    """After an attested claim: free the held name and rename the claimant's
    forum account to it. Returns (renamed, note).

    Serialized with _reserved_write_lock so concurrent claim approvals never
    clobber each other's updates to Discourse's pipe-separated reserved list.
    """
    invalidate_renames()   # the author record naming the claimant is written
    if not DISCOURSE_KEY:
        return False, 'forum key missing; rename skipped'
    new_name = forum_name(tv_user)
    if claimant.lower() == new_name.lower():
        return True, 'already using the name'
    with _reserved_write_lock:
        reserved_before = None
        try:
            # drop the name from the reserved list so the rename can land
            settings = discourse_api('/admin/site_settings.json')
            reserved_before = next((s.get('value') or '' for s in settings['site_settings']
                                    if s['setting'] == 'reserved_usernames'), '')
            entries = [e for e in reserved_before.split('|')
                       if e and e.lower() != tv_user.lower()
                       and e.lower() != new_name.lower()]
            _put_reserved_usernames('|'.join(entries))
            discourse_api(f'/u/{urllib.parse.quote(claimant, safe="")}/preferences/username.json',
                          'PUT', {'new_username': new_name})
            try:
                if claimant.lower() not in {e.lower() for e in entries}:
                    _put_reserved_usernames('|'.join(entries + [claimant]))
                held = f', {claimant} held'
            except Exception as holding:                        # noqa: BLE001
                LOG.error('claim rename %s -> %s: freed name not held: %s',
                          claimant, new_name, holding)
                held = (f', but {claimant} is NOT held ({holding}): until an admin '
                        f'reserves it, registering it would act as {new_name}')
            with _reserved_lock:
                _reserved['at'] = 0.0
            return True, f'forum account renamed to {new_name}{held}'
        except Exception as e:                                  # noqa: BLE001
            note = f'rename failed ({e})'
            if reserved_before is not None:
                try:
                    _put_reserved_usernames(reserved_before)
                    note += f'; {new_name} is reserved again'
                except Exception as putting_back:               # noqa: BLE001
                    note += (f'; AND IT IS NO LONGER RESERVED ({putting_back}): until an '
                             f'admin puts it back, anybody can register {new_name}')
            LOG.error('claim rename %s -> %s: %s', claimant, new_name, note)
            return False, note + '; an admin can rename manually'

# ---- the reserved list: names nobody but their owner may register ----
# Every author name from the imported corpus is reserved in Discourse, which
# then refuses it at signup with the same words it uses for a name somebody
# already registered ("Not available. Try Nymx1?"). The list is what tells
# the two apart, so the signup form can say which one it is.
_reserved = {'at': 0.0, 'names': None}
_reserved_lock = threading.Lock()
_reserved_fetch_lock = threading.Lock()
RESERVED_TTL = 600           # ten minutes; the list changes when a claim lands

def reserved_usernames():
    """The forum's reserved names, lowercased, cached with singleflight."""
    now = time.monotonic()
    with _reserved_lock:
        if _reserved['names'] is not None and now - _reserved['at'] < RESERVED_TTL:
            return _reserved['names']
        stale = _reserved['names']
    if not DISCOURSE_KEY:
        return stale
    with _reserved_fetch_lock:
        now = time.monotonic()
        with _reserved_lock:
            if _reserved['names'] is not None and now - _reserved['at'] < RESERVED_TTL:
                return _reserved['names']
            stale = _reserved['names']
        try:
            settings = discourse_api('/admin/site_settings.json', timeout=8, use_circuit=True)
        except Exception:                                      # noqa: BLE001
            return stale                  # a stale list beats a wrong answer
        raw = next((s.get('value') or '' for s in settings.get('site_settings', [])
                    if s.get('setting') == 'reserved_usernames'), '')
        names = {e.strip().lower() for e in raw.split('|') if e.strip()}
        with _reserved_lock:
            _reserved.update({'at': time.monotonic(), 'names': names})
        return names

def forum_account_exists(username):
    """True, False, or None when the forum could not be asked.

    Refusing an appointment because Discourse happened to be unreachable would
    make governance depend on the forum's uptime, so only a definite 404 counts
    as "no such account".
    """
    try:
        discourse_api(f'/u/{urllib.parse.quote(username, safe="")}.json',
                      timeout=6, use_circuit=True)
        return True
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except Exception:                                          # noqa: BLE001
        return None

def publish_group(role, username, add=True):
    """Print one membership change into the forum, best effort.

    The group is a projection of roles.json and nothing else. Nothing is read
    back out of it to decide anything, which is the whole point: a fact with two
    homes has no owner, and this one lives in the archive. So a failure here is
    reported and never fatal. The event is already recorded, the site already
    shows it, and the next publish repairs the projection.
    """
    target = ROLE_GROUP.get(role)
    if not target:
        return f'the {role} role has no forum group; nothing to publish'
    group, full_name = target
    if not DISCOURSE_KEY:
        return 'forum not configured; group membership unchanged'
    try:
        groups = discourse_api('/groups.json').get('groups', [])
        grp = next((g for g in groups if g['name'] == group), None)
        if not grp and add:
            grp = discourse_api('/admin/groups.json', 'POST', {'group': {
                'name': group, 'visibility_level': 0,
                'members_visibility_level': 0, 'mentionable_level': 3,
                'full_name': full_name}}).get('basic_group')
        if not grp:
            return f'no {group} group on the forum'
        verb, method = ('added to', 'PUT') if add else ('removed from', 'DELETE')
        discourse_api(f'/groups/{grp["id"]}/members.json', method,
                      {'usernames': username})
        note = f'{verb} the forum group {group}'
    except Exception as e:                                     # noqa: BLE001
        return f'forum group not updated ({e})'
    if role == 'committee':
        note += '; ' + sync_forum_admin(username, add)
    return note

def sync_forum_admin(username, add):
    """A Committee seat is a forum administrator by virtue of the seat.
    Discourse will not grant admin over the API without the acting admin
    confirming by email, so a grant is a request that lands in the
    Founder's inbox; a revocation takes effect at once. Best effort."""
    try:
        uid = discourse_api(f'/u/{urllib.parse.quote(username, safe="")}.json')['user']['id']
        if add:
            r = discourse_api(f'/admin/users/{uid}/grant_admin', 'PUT', {})
            return ('forum admin requested (confirmation email sent to the founder)'
                    if r.get('email_confirmation_required') else 'made a forum admin')
        discourse_api(f'/admin/users/{uid}/revoke_admin', 'PUT', {})
        return 'forum admin revoked'
    except Exception as e:                                     # noqa: BLE001
        return f'forum admin not synced ({e})'

def sync_expert_group(username, add=True):
    """Kept for the expert paths, which only ever touch the one group."""
    return publish_group('expert', username, add)

def publish_roles(dry=False):
    """Make every forum group match the archive. One direction, always.

    Reading membership is only ever a diff against the record, never a source
    of it, so this can run after every role event without any risk of a forum
    edit leaking back in as a fact.
    """
    report = {}
    for role, (group, _full) in ROLE_GROUP.items():
        want = _role_members(role)
        try:
            members = discourse_api(f'/groups/{group}/members.json').get('members', [])
            have = [m['username'] for m in members]
        except Exception as e:                                 # noqa: BLE001
            report[role] = {'error': f'could not read the forum group {group} ({e})'}
            continue
        add, drop = _role_changes(want, have)
        entry = {'group': group, 'roster': want, 'forum': have,
                 'add': add, 'remove': drop}
        if not dry:
            entry['notes'] = ([publish_group(role, u, True) for u in add]
                              + [publish_group(role, u, False) for u in drop])
        report[role] = entry
    return report


def _role_members(role):
    """List the archive's current holders of one forum-published role."""
    return sorted({ev['user'] for (u, r, s), ev in held_roles().items() if r == role})


def _role_changes(want, have):
    """Diff group members without ever evicting the posting bot."""
    held_lower = {w.lower() for w in want}
    forum_lower = {h.lower() for h in have}
    add = [u for u in want if u.lower() not in forum_lower]
    drop = [u for u in have if u.lower() not in held_lower and u != BOT_USER]
    return add, drop

def committee_size():
    """How many people the Committee has, which is what a majority is measured
    against. A poll where two of nine voted 'annul' is not a majority of the
    Committee, however lopsided the turnout.

    Counted from the archive. It used to be read off the forum group, which put
    the denominator of every governance vote in a place nobody owns: Discourse's
    own moderators group holds the archivist bot, any staff account added to a
    group inflates the count, and a real majority then fails for a reason nobody
    can see. It also made a vote uncountable whenever the forum was down.
    """
    return len({u for (u, role, scope) in held_roles() if role == 'committee'})

_NEGATION_RE = re.compile(
    r"\b(?:no|not|never|against|oppose|opposed|reject|keep|don't|do\s+not|abstain)\b"
)

def _option_matches(html_text, words):
    """True when a poll option affirmatively matches one of `words` (never negated or substring)."""
    plain = html.unescape(re.sub(r'<[^>]+>', ' ', html_text or '')).lower()
    plain = re.sub(r'\s+', ' ', plain).strip(" \t\r\n.,:;!?\"'()-")
    if not plain or _NEGATION_RE.search(plain):
        return False
    return any(re.search(r'\b' + re.escape(w) + r'\b', plain) for w in words)

def count_votes(poll, words):
    """Votes for any option whose text affirmatively matches one of these words."""
    return sum(o.get('votes', 0) for o in poll.get('options', [])
               if _option_matches(o.get('html') or '', words))

def votes_cast(poll):
    """Every vote in the poll, whichever way: a simple majority (2.1.1) is
    counted against these, never against the seats. Discourse reports the
    voters; the options are the fallback for an older payload."""
    voters = poll.get('voters')
    if isinstance(voters, int) and voters > 0:
        return voters
    return sum(o.get('votes', 0) for o in poll.get('options', []))

def read_committee_poll(post_id):
    """The Committee decides in the forum, with Discourse's own poll. We only
    read it, and we refuse anything that is not a real committee decision:
    authored by a Committee member or the Founder, regular single-choice poll,
    restricted exclusively to the committee group, public so the votes can be
    checked, and closed so the count is final.

    Returns (poll_dict, error_message).
    """
    try:
        post = discourse_api(f'/posts/{int(post_id)}.json')
    except Exception as e:                                     # noqa: BLE001
        return None, f'could not read that forum post ({e})'
    author = (post.get('username') or '').strip()
    if not author:
        return None, 'could not verify who authored that forum post'
    author_l = author.lower()
    if not any(u == author_l and role in ('committee', 'founder')
               for (u, role, _scope) in held_roles()):
        return None, (f'{author} is not a sitting Committee member or the Founder; '
                      f'a governance poll must be posted by one')
    polls = post.get('polls') or []
    if not polls:
        return None, 'that post carries no poll'
    poll = polls[0]
    if poll.get('type') not in (None, 'regular'):
        return None, 'a governance vote must be a single-choice regular poll'
    groups = [g.strip().lower() for g in (poll.get('groups') or '').split(',') if g.strip()]
    if set(groups) != {COMMITTEE_GROUP}:
        return None, (f'that poll is open to {groups or "everybody"}; a governance vote '
                      f'must be restricted exclusively to {COMMITTEE_GROUP}')
    if not poll.get('public'):
        return None, ('that poll is anonymous; a governance vote is public or it is '
                      'not checkable')
    if poll.get('status') != 'closed':
        return None, 'that poll is still open; close it before the result is applied'
    return poll, None

def member_email_masked(username):
    """The address the forum holds, masked, read at the moment it is needed.

    The whole address is never returned by this service, never written to the
    archive and never rendered into the site: the archive is a public git
    repository, and a claim is not a reason to publish where somebody can be
    reached.
    """
    if not DISCOURSE_KEY:
        return ''
    try:
        got = discourse_api(f'/u/{urllib.parse.quote(username, safe="")}/emails.json')
        return mask_email(got.get('email') or '')
    except Exception:                                          # noqa: BLE001
        return ''

def send_pm(username, title, body):
    """Tell somebody what was decided. Discourse mails a private message to the
    address it holds, which is how a member hears from us without us keeping
    their address ourselves."""
    if not DISCOURSE_KEY:
        return 'forum not configured; nobody was told'
    try:
        discourse_api('/posts.json', 'POST', {
            'title': title[:255], 'raw': body, 'archetype': 'private_message',
            'target_recipients': username})
        return f'{username} was told by private message, which the forum emails on'
    except Exception as e:                                     # noqa: BLE001
        return f'could not tell {username} ({e})'

def note_in_topic(topic_id, raw):
    """A new post by the archivist in a run's topic, best-effort.

    How a topic hears that its run changed: the opening post said what was
    true when it was written and is never edited (forum posts are never
    touched through us), so a change is a reply. Returns the post number,
    or None."""
    if not DISCOURSE_KEY or not topic_id:
        return None
    try:
        res = forum_http(
            '/posts.json', method='POST',
            headers={'Api-Key': DISCOURSE_KEY, 'Api-Username': 'archivist',
                     'Content-Type': 'application/json'},
            body=json.dumps({'topic_id': int(topic_id), 'raw': raw}).encode(),
            timeout=20)
        return json.loads(res).get('post_number')
    except Exception as exc:                                  # noqa: BLE001
        LOG.warning('forum note in topic %s: %s', topic_id, exc)
        return None

def close_announce_topic(topic_id, note):
    """A deleted run's own announce topic is closed with a system post
    saying why, never deleted: any replies members left are theirs and
    stay readable. Best-effort — returns a status string."""
    if not DISCOURSE_KEY or not topic_id:
        return 'forum not configured, or no topic'
    try:
        discourse_api('/posts.json', 'POST', {'topic_id': int(topic_id), 'raw': note})
        discourse_api(f'/t/{int(topic_id)}/status', 'PUT',
                      {'status': 'closed', 'enabled': 'true'})
        return 'closed'
    except Exception as e:                                     # noqa: BLE001
        return f'could not close topic {topic_id} ({e})'

def prepare_imported_topics(archive, run_ids):
    """Create Discourse topics for imported runs OUTSIDE gitstore.lock.

    Returns {run_id: {'run_forum': {...}, 'game_key': 'sys/slug', 'game_forum': {...} or None}}.
    """
    if not DISCOURSE_KEY or not run_ids:
        return {}
    planned = {}
    game_topics = {}
    for rid in run_ids:
        for rj in archive.glob(f'games/*/*/runs/{rid}/run.json'):
            try:
                run = json.loads(rj.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if run.get('forum'):
                continue
            gkey = run.get('game') or ''
            if '/' not in gkey:
                continue
            system, slug = gkey.split('/', 1)
            gfile = archive / 'games' / system / slug / 'game.json'
            gdoc = {}
            if gfile.is_file():
                try:
                    gdoc = json.loads(gfile.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    gdoc = {}
            title = gdoc.get('title', slug)
            gforum = None
            if not gdoc.get('forum') and gkey not in game_topics:
                gforum = create_game_topic(system, slug, title)
                game_topics[gkey] = gforum
            else:
                gforum = game_topics.get(gkey)
            goal = (run.get('category') or {}).get('goal', '')
            authors = [a['user'] for a in run.get('authors', [])]
            rforum = create_run_topic(
                rid, title, system, slug, goal, authors,
                kind='imported',
                imported_source=(run.get('imported') or {}).get('source', ''))
            if rforum or gforum:
                planned[rid] = {'run_forum': rforum, 'game_key': gkey, 'game_forum': gforum}
    return planned


def apply_prepared_topics(archive, planned):
    """Write previously created Discourse topic metadata into run.json/game.json
    under gitstore.lock. Returns (made_count, touched_paths)."""
    made = 0
    touched = []
    done_games = set()
    for rid, info in (planned or {}).items():
        gkey = info.get('game_key') or ''
        gforum = info.get('game_forum')
        if gforum and gkey and gkey not in done_games:
            gfile = archive / 'games' / gkey / 'game.json'
            if gfile.is_file():
                try:
                    gdoc = json.loads(gfile.read_text(encoding='utf-8'))
                    if not gdoc.get('forum'):
                        gdoc['forum'] = gforum
                        _archive_write_json(gfile, gdoc)
                        touched.append(gfile)
                    done_games.add(gkey)
                except (OSError, ValueError):
                    pass
        rforum = info.get('run_forum')
        if rforum:
            for rj in archive.glob(f'games/*/*/runs/{rid}/run.json'):
                try:
                    run = json.loads(rj.read_text(encoding='utf-8'))
                    if not run.get('forum'):
                        run['forum'] = rforum
                        _archive_write_json(rj, run)
                        touched.append(rj)
                        made += 1
                except (OSError, ValueError):
                    pass
    return made, touched


def topics_for_imported(archive, run_ids):
    """Imported runs are real published works, so they get a discussion topic
    even while native test submissions deliberately do not."""
    planned = prepare_imported_topics(archive, run_ids)
    made, _ = apply_prepared_topics(archive, planned)
    return made


def backfill_missing_topics(max_per_pass=4):
    """Backfill forum topics for non-withdrawn native/imported runs or active
    games that were archived while Discourse was briefly unreachable.

    Creates topics outside gitstore.lock, then commits the metadata atomically
    in one commit under gitstore.lock. Best-effort and bounded per reconcile pass.
    """
    if not DISCOURSE_KEY or _cb_is_open():
        return 0
    import gitstore
    candidates = []
    for rj in sorted(ARCHIVE.glob('games/*/*/runs/*/run.json')):
        if len(candidates) >= max_per_pass:
            break
        try:
            run = json.loads(rj.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if run.get('forum') or run.get('withdrawn'):
            continue
        rid = run.get('id') or rj.parent.name
        gkey = run.get('game') or ''
        if '/' not in gkey:
            continue
        system, slug = gkey.split('/', 1)
        gfile = ARCHIVE / 'games' / system / slug / 'game.json'
        try:
            gdoc = json.loads(gfile.read_text(encoding='utf-8')) if gfile.is_file() else {}
        except (OSError, ValueError):
            gdoc = {}
        if gdoc.get('removed') or gdoc.get('rejected'):
            continue
        candidates.append((rid, gkey, gdoc.get('title', slug), bool(gdoc.get('forum')),
                           (run.get('category') or {}).get('goal', ''),
                           [a['user'] for a in run.get('authors', [])],
                           'imported' if run.get('imported') else 'submitted',
                           (run.get('imported') or {}).get('source', '')))
    if not candidates:
        return 0
    planned = {}
    created_games = {}
    for rid, gkey, title, has_gforum, goal, authors, kind, imp_src in candidates:
        system, slug = gkey.split('/', 1)
        gforum = None
        if not has_gforum and gkey not in created_games:
            gforum = create_game_topic(system, slug, title)
            created_games[gkey] = gforum
        else:
            gforum = created_games.get(gkey)
        rforum = create_run_topic(rid, title, system, slug, goal, authors,
                                  kind=kind, imported_source=imp_src)
        if rforum or gforum:
            planned[rid] = {'run_forum': rforum, 'game_key': gkey, 'game_forum': gforum}
    if not planned:
        return 0
    with gitstore.lock:
        gitstore.checkout_branch()
        made, touched = apply_prepared_topics(ARCHIVE, planned)
        if touched:
            rids = ', '.join(sorted(planned))
            gitstore.commit_push(
                f'Backfill forum topics: {rids}\n\nVia: archivist (reconcile)',
                paths=touched)
            LOG.info('backfilled %d forum topic(s): %s', made, rids)
        return made

_public_cats = {'at': 0.0, 'ids': None}
_public_cats_lock = threading.Lock()
_public_cats_fetch_lock = threading.Lock()
PUBLIC_CATS_TTL = 600


def public_category_ids():
    """Public (non-read-restricted) category IDs fetched anonymously from Discourse
    with singleflight coalescing."""
    now = time.monotonic()
    with _public_cats_lock:
        if _public_cats['ids'] is not None and now - _public_cats['at'] < PUBLIC_CATS_TTL:
            return _public_cats['ids']
        stale = _public_cats['ids']
    with _public_cats_fetch_lock:
        now = time.monotonic()
        with _public_cats_lock:
            if _public_cats['ids'] is not None and now - _public_cats['at'] < PUBLIC_CATS_TTL:
                return _public_cats['ids']
            stale = _public_cats['ids']
        try:
            data = _forum_get('/site.json', timeout=6, use_circuit=True)
        except Exception:                                      # noqa: BLE001
            return stale
        cats = data.get('categories') if isinstance(data, dict) else None
        if not isinstance(cats, list):
            return stale
        ids = {int(c['id']) for c in cats
               if isinstance(c, dict) and isinstance(c.get('id'), int)
               and not c.get('read_restricted')}
        with _public_cats_lock:
            _public_cats.update(at=time.monotonic(), ids=ids)
        return ids


def _forum_get(path, timeout=8, use_circuit=True):
    """Read a public forum API path anonymously without admin credentials."""
    raw = forum_http(
        path, method='GET',
        headers={'Accept': 'application/json',
                 'User-Agent': 'toolAssisted.run archivist'},
        timeout=timeout, use_circuit=use_circuit)
    return json.loads(raw)
