"""toolAssisted.run archivist — the executable Flask service.

Response hooks, startup workers and shared request helpers live here;
feature-grouped HTTP endpoints register from routes/. The layers they
drive are their own modules (see each one's docstring):

  settings.py  environment and limits
  webutil.py   the JSON error shape
  identity.py  sessions, renames, request identity, email masking
  gitstore.py  the archive checkout (git), locking, refresh, commit+push
  notify.py    Discord notifications
  forumapi.py  Discourse (topics, PMs, role-group projections)
  records.py   members, roles, groups, claims, and the public logs

Every route answers JSON; the site (a static build) is the only frontend,
and it talks to this service through these endpoints alone.
"""
from collections import deque
import base64
import datetime
import errno
import hashlib
import hmac
import io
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

from flask import Flask, g, jsonify, make_response, redirect, render_template, request
from werkzeug.exceptions import HTTPException

import movieparse
import providers
import selfimport

from settings import (
    now_iso,
    ACT_NOTES_MAX,
    ARCHIVE,
    allowed_attach_exts,
    allowed_save_archive_exts,
    allowed_save_exts,
    allowed_movie_exts,
    ATTACH_MAX_COUNT,
    ATTACH_MAX_EACH,
    ATTACH_NAME_MAX,
    SAVE_MAX_TOTAL,
    save_attachment_refusal,
    attachment_weights_on_disk,
    ATTACH_MAX_TOTAL,
    BOT_USER,
    BRANCH,
    DISCOURSE_HOOK_SECRET,
    GITHUB_HOOK_SECRET,
    SITE_SYNC_CMD,
    DISCOURSE_KEY,
    DISCOURSE_URL,
    DUMPS_DIR,
    IMAGE_MAGIC,
    LOG,
    VISITS_FILE,
    NOTES_MAX,
    RECONCILE_SECONDS,
    ROLE_2FA_FROM,
    SELF_URL,
    SESSION_RENEW_AFTER,
    SESSION_TTL,
    SHOT_MAX_EACH,
    USERNAME_RE,
    movie_ext_of,
    movie_refusal,
    SHOT_MAX_TOTAL,
    SITE_ORIGIN,
    SITE_ORIGINS,
    SITE_URL,
    SSO_SECRET,
    SUBMIT_KEY,
    THUMB_FETCH_BASE,
    THUMB_MAX,
    slugify,
)
from webutil import (
    atomic_write_text,
    fail,
)
from identity import (
    current_name,
    forum_name,
    origin_ok,
    role_2fa_enforced,
    roles_suspended,
    run_authors_now,
    second_factor_asked,
    session_fields,
    session_second_factor,
    session_token,
    session_user,
    sso_sign,
)
from gitstore import (
    ArchiveInvalid,
    ArchiveUnreachable,
    checkout_branch,
    commit_push,
    current_serial,
    distrust_checkout,
    duplicate_of,
    find_run,
    find_run_by_topic,
    load_game,
    lock,
    next_id,
    refresh_archive,
)
from notify import (
    movie_md,
    member_md,
    notify_discord,
    category_label,
    replay_spool,
)
from records import (
    _archive_write_json,
    already_covers,
    append_role_event,
    case_derived_status,
    covers_group,
    ensure_member,
    expert_covers,
    expert_covers_system,
    held_roles,
    holds_any_role,
    is_committee,
    is_founder,
    is_site_expert,
    is_uncl_run,
    load_claims,
    load_emulators,
    load_experts,
    load_groups,
    log_deletion,
    log_edit,
    may_decide_claims,
    member_exists,
    next_report_id,
    note_new_member,
    save_claims,
    save_emulators,
    save_groups,
    scope_covers,
    scope_exists,
    sync_status,
)
from forumapi import (
    backfill_missing_topics,
    close_announce_topic,
    discourse_circuit_status,
    _forum_get,
    avatar_for,
    committee_size,
    count_votes,
    votes_cast,
    forum_account_exists,
    member_email_masked,
    move_game_tags,
    public_category_ids,
    publish_group,
    publish_roles,
    reserved_usernames,
    read_committee_poll,
    send_pm,
    sync_expert_group,
    unlock_forum_username,
)

MOVIE_EMPTY = 'movie file is empty'
logging.basicConfig(level=logging.INFO)

app = Flask(__name__)

# Above nginx's 120m, so the proxy refuses an oversized body on its
# Content-Length before any of it is transferred, and this is only the
# backstop for a request that reaches the service another way.
app.config['MAX_CONTENT_LENGTH'] = 128 * 1024 * 1024

sso_nonces = {}   # nonce -> expiry
_sso_lock = threading.Lock()
_SSO_NONCES_MAX = 5000


def _key_ok(val):
    """Constant-time check of the shared operator SUBMIT_KEY."""
    return bool(SUBMIT_KEY) and isinstance(val, str) and hmac.compare_digest(val, SUBMIT_KEY)

@app.errorhandler(ArchiveUnreachable)
def archive_unreachable(e):
    """Origin would not answer, so the write never began.

    Who: any endpoint that writes, through checkout_branch
    Reads: git's own complaint
    Answers: 503 {ok: false, error, detail} and an unchanged archive

    This is a JSON answer on purpose. The bare git error used to reach Flask
    as an unhandled exception, which returns an HTML page; the client parses
    every answer as JSON, so it reported the archivist unreachable while the
    service was healthy and only its credential had gone.
    """
    LOG.error('the archive could not be reached: %s', str(e)[:1000])
    return jsonify({'ok': False,
                    'error': 'the archive could not be reached just now, so '
                             'nothing was written. Try again in a moment.',
                    'detail': str(e)[:2000]}), 503

@app.errorhandler(ArchiveInvalid)
def archive_invalid(e):
    """A write the archive's own rules reject never became a commit.

    Who: any endpoint that writes, through commit_push
    Reads: the validator's complaint
    Answers: 422 {ok: false, error, detail} and an unchanged archive

    The member sees that nothing was written and why, rather than a 500
    that leaves them guessing whether it landed. Nothing was: the checkout
    is back at origin's state before this is raised.
    """
    LOG.error('write refused by the archive\'s own rules: %s', str(e)[:1000])
    said = str(e).strip()
    # the validator names a path on this server; a member reads a run id
    first = (said.splitlines() or [''])[0].replace(f'{ARCHIVE}/', '').strip()
    return jsonify({'ok': False,
                    'error': f'the archive will not hold this as written: '
                             f'{first}. Nothing was written.',
                    'detail': said[:2000]}), 422

# What stops a process writing a file that is there: not its to write
# (EACCES, EPERM), a filesystem gone read-only, or no room left.
_CANNOT_WRITE = {errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC, errno.EDQUOT}


def _archive_file_refused(e):
    """The archive file this server was not allowed to write, or None.

    As a path inside the archive, which is public, and never the path on this
    server. An OSError about anything else (a socket, a file outside the
    archive) is not this failure and gets no special wording.
    """
    if not isinstance(e, OSError) or e.errno not in _CANNOT_WRITE or not e.filename:
        return None
    try:
        return pathlib.Path(os.fsdecode(e.filename)).resolve().relative_to(
            ARCHIVE.resolve()).as_posix()
    except (ValueError, OSError):
        return None


@app.errorhandler(Exception)
def unforeseen_failure(e):
    """Whatever fails, the answer under /api/ is JSON the page can read.

    Who: every endpoint, for any exception no other handler claims
    Reads: the exception, and the request's path
    Answers: under /api/, {ok: false, error, ref} with the failure's status;
        elsewhere a line of plain text. `ref` is in the log beside the
        traceback, which the answer never carries.

    The page parses every answer as JSON and reports one it cannot parse as
    "network error; the archivist may be unreachable". So each failure that
    reached Flask unhandled sent people to look at a service that was up:
    first a revoked credential, then a file the deploy had left root's, which
    this unprivileged service could read and not write. Handling them one at
    a time only ever covered the last one met, so this is the rule instead,
    and it covers Flask's own refusals too (no such route, wrong method, body
    too large), which were HTML pages as well.

    What failed may have changed files it never committed, so the checkout is
    not trusted afterwards: the next request puts it back as origin has it.
    """
    api_call = request.path.startswith('/api/')
    if isinstance(e, HTTPException):
        if not api_call or e.response is not None:
            return e
        return jsonify({'ok': False, 'error': e.description or e.name}), e.code or 500
    ref = secrets.token_hex(4)
    LOG.error('unforeseen failure %s in %s %s', ref, request.method, request.path,
              exc_info=e)
    distrust_checkout()
    if not api_call:
        return make_response((f'Something failed here that should not have. '
                              f'Reference {ref}.\n', 500,
                              {'Content-Type': 'text/plain; charset=utf-8'}))
    refused = _archive_file_refused(e)
    if refused:
        why = (e.strerror or 'refused').lower()
        return jsonify({'ok': False, 'ref': ref,
                        'error': f'this server is not able to write {refused} '
                                 f'({why}), so nothing was written. Trying again '
                                 f'will not help: the site\'s operator has to put '
                                 f'it right, and this is the reference to give '
                                 f'them: {ref}.'}), 500
    return jsonify({'ok': False, 'ref': ref,
                    'error': f'the archivist failed in a way it did not foresee, '
                             f'so nothing is confirmed as written. Reload the page '
                             f'to see what stands. If it keeps happening, tell the '
                             f'staff what you were doing and give them this '
                             f'reference: {ref}.'}), 500


@app.after_request
def cors(resp):
    """Let the site's origin call this service with credentials: CORS
    headers on /api/*, /login and /logout.

    Who: every response (after_request hook), no auth of its own
    Reads: the request path
    Answers: the same response, with Access-Control-* and Vary headers added
    """
    if request.path.startswith('/api/') or request.path in ('/login', '/logout'):
        # the caller's own origin when we know it, since a credentialed
        # request cannot be answered with a list or a wildcard
        asked = request.headers.get('Origin')
        resp.headers['Access-Control-Allow-Origin'] = (
            asked if asked in SITE_ORIGINS else SITE_ORIGIN)
        resp.headers['Access-Control-Allow-Credentials'] = 'true'
        resp.headers['Vary'] = 'Origin, Cookie'
        if 'Cache-Control' not in resp.headers:
            resp.headers['Cache-Control'] = 'no-store, private'
    return resp

@app.after_request
def say_roles_are_off(resp):
    """A refusal to a member whose roles are out of force says so.

    Every role check answers no for them, so each endpoint refuses in its own
    words ("not an expert covering this game"), which is true and explains
    nothing. The reason is added here once, for all of them.

    Who: every response (after_request hook)
    Reads: the response, and the session's two-factor state when it is a 403
    """
    try:
        if (resp.status_code == 403 and resp.is_json and request.path.startswith('/api/')
                and holds_any_role(session_user()) and roles_suspended()):
            body = resp.get_json(silent=True)
            if isinstance(body, dict) and body.get('error') and not body.get('roles2fa'):
                state = session_second_factor()
                body['roles2fa'] = state
                body['error'] += (
                    ' Your roles are out of force: they need two-factor authentication on '
                    'your forum account, and '
                    + ('the forum could not be asked whether it is on. Try again shortly.'
                       if state == 'unknown' else
                       'it is off. Turn it on in your forum preferences, under Security.'))
                resp.set_data(json.dumps(body))
    except Exception:                                          # noqa: BLE001
        LOG.exception('could not add the two-factor reason to a refusal')
    return resp

@app.after_request
def stamp_serial(resp):
    """A successful write answers with the archive revision it left behind.

    The built site's assets/buildstamp.json carries the revision it was
    built from; the client holds its confirmation message until the served
    stamp reaches the response's serial, so "done" only ever means "and you
    can see it". Dry runs change nothing and carry nothing."""
    if (request.method == 'POST' and request.path.startswith('/api/')
            and resp.status_code == 200
            and resp.mimetype == 'application/json'):
        ws = getattr(g, 'write_serial', None)
        if ws is not None:
            try:
                body = json.loads(resp.get_data())
            except Exception:                                 # noqa: BLE001
                body = None
            if isinstance(body, dict) and body.get('ok') and not body.get('dry_run') \
                    and 'serial' not in body:
                body['serial'] = ws
                resp.set_data(json.dumps(body))
    # the hardening headers (OWASP ZAP pass, 2026-08-22): the API answers
    # JSON and is never framed; the fallback form page is the one HTML
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    resp.headers.setdefault('Content-Security-Policy',
                            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
                            if request.path.startswith('/api/') else
                            "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'")
    return resp

@app.get('/login')
def login():
    """Redirect to the forum (DiscourseConnect provider) to authenticate.

    Binds the SSO nonce to an HttpOnly cookie so an attacker cannot complete
    login CSRF by feeding their own signed callback URL to another browser.
    """
    if not SSO_SECRET:
        return fail('SSO is not configured', 501)
    nonce = secrets.token_urlsafe(16)
    now = time.time()
    with _sso_lock:
        for n in [n for n, exp in sso_nonces.items() if exp < now]:
            del sso_nonces[n]
        if len(sso_nonces) >= _SSO_NONCES_MAX:
            oldest = min(sso_nonces.items(), key=lambda kv: kv[1])[0]
            sso_nonces.pop(oldest, None)
        sso_nonces[nonce] = now + 600
    payload = urllib.parse.urlencode({'nonce': nonce,
                                      'return_sso_url': f'{SELF_URL}/login/callback'})
    b64 = base64.b64encode(payload.encode())
    resp = make_response(redirect(
        f'{DISCOURSE_URL}/session/sso_provider?'
        + urllib.parse.urlencode({'sso': b64.decode(), 'sig': sso_sign(b64)})))
    resp.set_cookie('tar_sso_nonce', nonce, max_age=600,
                    secure=SELF_URL.startswith('https://'),
                    httponly=True, samesite='Lax')
    return resp

@app.get('/login/callback')
def login_callback():
    """The forum's SSO return leg: check the signature, the nonce, and the
    browser's login-CSRF nonce cookie, note the member, and set the session
    cookie."""
    sso = request.args.get('sso', '')
    sig = request.args.get('sig', '')
    if not sso or not hmac.compare_digest(sig, sso_sign(sso.encode())):
        return fail('bad SSO signature', 403)
    try:
        fields = urllib.parse.parse_qs(base64.b64decode(sso).decode())
    except (ValueError, UnicodeDecodeError):
        return fail('unreadable SSO payload', 400)
    nonce = (fields.get('nonce') or [''])[0]
    nonce_cookie = request.cookies.get('tar_sso_nonce', '')
    if not nonce or not nonce_cookie or not hmac.compare_digest(nonce_cookie, nonce):
        return fail('missing or mismatched SSO login cookie', 403)
    with _sso_lock:
        exp = sso_nonces.pop(nonce, None)
    if exp is None or exp < time.time():
        return fail('unknown or expired SSO nonce', 403)
    username = (fields.get('username') or [''])[0]
    external_id = (fields.get('external_id') or [''])[0]
    if not username:
        return fail('SSO response has no username', 502)
    note_new_member(username)
    # Whether the account has a second factor is asked now, of everybody (a
    # member may be given a role tomorrow), and rides in the session. A role
    # holder's roles are in force only with it, from ROLE_2FA_FROM on.
    second_factor = second_factor_asked(username, external_id, fresh=True)
    LOG.info('login: %s, second factor %s', username,
             {True: 'on', False: 'off'}.get(second_factor, 'could not be asked'))
    resp = make_response(redirect(SITE_ORIGIN + '/'))
    resp.set_cookie('tar_session', session_token(username, external_id, second_factor),
                    max_age=SESSION_TTL, secure=True, httponly=True, samesite='Lax')
    resp.set_cookie('tar_sso_nonce', '', max_age=0,
                    secure=SELF_URL.startswith('https://'),
                    httponly=True, samesite='Lax')
    return resp

@app.route('/logout', methods=['GET', 'POST'])
def logout():
    """End the session HERE and on the forum — otherwise 'Log in' silently
    re-authenticates against the still-live Discourse session.

    Refuses cross-site subresource/CSRF triggers while allowing normal link
    clicks or form POSTs from our own site and direct browser navigation.
    """
    if not origin_ok():
        return fail('cross-origin logout refused', 403)
    back = SITE_ORIGIN + '/'
    if SSO_SECRET:
        payload = urllib.parse.urlencode({'return_sso_url': back, 'logout': 'true'})
        b64 = base64.b64encode(payload.encode())
        target = (f'{DISCOURSE_URL}/session/sso_provider?'
                  + urllib.parse.urlencode({'sso': b64.decode(), 'sig': sso_sign(b64)}))
    else:
        target = back
    resp = make_response(redirect(target))
    resp.set_cookie('tar_session', '', max_age=0, secure=True, httponly=True,
                    samesite='Lax')
    return resp

@app.get('/api/me')
def me():
    """Who the session cookie says is logged in.

    Who: anybody
    Reads: the tar_session cookie; for a member who holds a role, what the
        forum says of two-factor authentication on their account
    Answers: {ok, user, loggedIn, avatar}, and for a role holder also
        roles2fa: {state ('on', 'off' or 'unknown'), from (the day the rule
        takes force, absent when it never does), enforced, suspended}.
        When a valid same-origin session cookie is older than
        SESSION_RENEW_AFTER, slides its expiry forward by SESSION_TTL.
    """
    fields = session_fields()
    username = current_name(fields[0]) if fields else None
    answer = {'ok': True, 'user': username, 'loggedIn': bool(username),
              'avatar': avatar_for(username) if username else None}
    # only a role holder is told, and only they are asked about: the rule
    # says nothing to a member with no role
    roles_state = None
    if username and re.fullmatch(r'\d{4}-\d{2}-\d{2}', ROLE_2FA_FROM) and holds_any_role(username):
        roles_state = session_second_factor()
        answer['roles2fa'] = {'state': roles_state, 'from': ROLE_2FA_FROM,
                              'enforced': role_2fa_enforced(),
                              'suspended': roles_suspended(username)}
    resp = make_response(jsonify(answer))
    if (fields and origin_ok()
            and int(fields[2]) - int(time.time()) < SESSION_TTL - SESSION_RENEW_AFTER):
        sf = {'1': True, '0': False}.get(fields[3], None)
        if roles_state == 'on':
            sf = True
        elif roles_state == 'off':
            sf = False
        resp.set_cookie(
            'tar_session',
            session_token(username, fields[1], sf),
            max_age=SESSION_TTL,
            secure=True,
            httponly=True,
            samesite='Lax',
        )
    return resp

def auth_precheck(form):
    """Cheap auth gate to run BEFORE any git work: a valid session or the
    shared key. Full identity resolution happens later in request_identity."""
    if session_user():
        if not origin_ok():
            return fail('cross-origin request refused', 403)
        return None
    if _key_ok(form.get('key')):
        return None
    return fail('log in via the forum, or provide the submitter key', 403)

def request_identity(form, field='user'):
    """Who is acting: a logged-in session's username wins; otherwise the shared
    key plus an explicit username (operator/v0 path). Returns (user, error)."""
    session_name = session_user()
    if session_name:
        if not origin_ok():
            return None, fail('cross-origin request refused', 403)
        if not USERNAME_RE.fullmatch(session_name):
            return None, fail('session username is not archive-safe', 400)
        return session_name, None
    if not _key_ok(form.get('key')):
        return None, fail('log in via the forum, or provide the submitter key', 403)
    user = (form.get(field) or '').strip()
    if not USERNAME_RE.fullmatch(user):
        return None, fail(f'{field} must be a valid username')
    return user, None

# ---- write pacing (log-flooding defence) ----
# Every write is a git commit, a rebuild, and often a log entry, so a
# scripted flood of likes or edits would swell the history and the site
# log without limit. Writes are paced per member, in memory: honest use
# never notices, a script hits the wall. The operator key (the archivist
# bot's own imports and the test harness) is never paced, and nginx holds
# a per-IP backstop in front of all of this.
WRITE_PACE = {          # kind -> (calls allowed, per seconds)
    'like': (12, 600),         # a dozen votes in ten minutes
    'edit': (40, 3600),        # revisions of one's own work (a save is a dry run + a write)
    'act': (30, 3600),         # reproductions, verifications
    'submit': (12, 3600),      # new runs
    'report': (6, 3600),       # reports and cases
    'create': (20, 3600),      # games, categories, groups
}
_pace = {}
_pace_lock = threading.Lock()

def pace_gate(form, user, kind):
    """fail(429) when this member is writing faster than people do."""
    if _key_ok(form.get('key')):
        return None                       # the operator path is never paced
    cap, window = WRITE_PACE[kind]
    now = time.monotonic()
    with _pace_lock:
        if len(_pace) > 4000:
            # Prune expired pacing buckets so memory stays bounded over years.
            for pk in list(_pace):
                _, pwin = WRITE_PACE.get(pk[1], (1, 3600))
                kept = [t for t in _pace[pk] if now - t < pwin]
                if kept:
                    _pace[pk] = kept
                else:
                    _pace.pop(pk, None)
        stamps = _pace.setdefault((user.lower(), kind), [])
        stamps[:] = [t for t in stamps if now - t < window]
        if len(stamps) >= cap:
            return fail(f'easy there: at most {cap} of these each '
                        f'{window // 60} minutes. The archive is permanent; '
                        f'it can wait a moment.', 429)
        stamps.append(now)
    return None


def act_common(form):
    """Shared validation for /api/reproduce and /api/verify.
    Returns (error_response, run_dir, run, user) — error_response is None on success."""
    user, error = request_identity(form)
    if error:
        return error, None, None, None
    paced = pace_gate(form, user, 'act')
    if paced:
        return paced, None, None, None
    run_id = (form.get('run') or '').strip()
    if not re.fullmatch(r'M[0-9]+', run_id):
        return fail('run must be a run id like M100001'), None, None, None
    run_dir = find_run(run_id)
    if not run_dir:
        return fail(f'unknown run {run_id}', 404), None, None, None
    run = json.loads((run_dir / 'run.json').read_text())
    if run.get('withdrawn'):
        return fail(f'{run_id} has been withdrawn; no further acts apply'), None, None, None
    if run.get('status', {}).get('reproduced') == 'imported':
        return fail('Imported runs are irrevocably verified; no further acts apply'), None, None, None
    if current_name(user).lower() in run_authors_now(run):
        return fail('authors cannot act on their own run'), None, None, None
    notes = (form.get('notes') or '').strip()
    if len(notes) > ACT_NOTES_MAX:
        return fail(f'notes exceed {ACT_NOTES_MAX} characters'), None, None, None
    return None, run_dir, run, user

_reconcile_state = {'thread': None, 'heartbeat': 0.0}
_shutting_down = threading.Event()


@app.get('/api/health')
def health():
    """Observable health status of the live origin, worker threads, and site builder."""
    import sitebuild
    import gitstore
    st = gitstore.sync_snapshot()
    for k in ('unpushed_since', 'last_push', 'last_fetch'):
        if st.get(k):
            st[k] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(st[k]))
    if st.get('error'):
        st['error'] = str(st['error']).replace(str(ARCHIVE), '<archive>')[:200]
    bld = sitebuild.get_last()
    if bld.get('error'):
        bld['error'] = str(bld['error']).replace(str(ARCHIVE), '<archive>')[:200]
    sync_t = gitstore.sync_thread_status()
    build_t = sitebuild.thread_status()
    rec_t = _reconcile_state['thread']
    rec_info = {
        'enabled': RECONCILE_SECONDS > 0,
        'alive': bool(rec_t and rec_t.is_alive()) if RECONCILE_SECONDS > 0 else True,
    }
    cb_info = discourse_circuit_status()
    degraded = []
    threads_ok = True
    if not sync_t['alive']:
        degraded.append('thread-dead:archive-sync')
        threads_ok = False
    if build_t.get('enabled') and not build_t['alive']:
        degraded.append('thread-dead:site-builder')
        threads_ok = False
    if rec_info['enabled'] and not rec_info['alive']:
        degraded.append('thread-dead:reconcile')
        threads_ok = False
    if bld.get('ok') is False:
        degraded.append('build-failed')
    if st.get('diverged'):
        degraded.append('sync-diverged')
    elif st.get('error'):
        degraded.append('sync-error')
    if cb_info.get('open'):
        degraded.append('discourse-circuit-open')
    healthy = threads_ok and not _shutting_down.is_set()
    payload = {
        'ok': healthy,
        'degraded': degraded,
        'build': bld,
        'serial': current_serial(),
        # writes commit here and go out to GitHub in the background
        'sync': st,
        'threads': {'sync': sync_t, 'sitebuild': build_t, 'reconcile': rec_info},
        'discourse_circuit': cb_info,
    }
    return jsonify(payload), (200 if healthy else 503)

_build_wait_sem = threading.Semaphore(6)


@app.get('/api/build/wait')
def build_wait():
    """Long-poll until the live site build publishes at least `serial`.

    Capped by a semaphore so concurrent waiters can never starve Waitress
    worker threads; when saturated, answers immediately with busy=true so the
    client falls back to buildstamp.json polling.
    """
    try:
        target = int(request.args.get('serial') or 0)
    except ValueError:
        return fail('serial must be an integer')
    try:
        timeout = min(20.0, max(0.5, float(request.args.get('timeout') or 15.0)))
    except ValueError:
        timeout = 15.0
    import sitebuild
    if target <= 0:
        cur = sitebuild.get_last().get('serial') or 0
        return jsonify({'ok': True, 'live': True, 'serial': cur})
    if not sitebuild.enabled() or (sitebuild.SITE_DIR / '.pause').exists():
        cur = sitebuild.get_last().get('serial') or 0
        return jsonify({'ok': True, 'live': False, 'serial': int(cur or 0), 'disabled': True})
    cur = sitebuild.get_last().get('serial') or 0
    if cur >= target:
        return jsonify({'ok': True, 'live': True, 'serial': cur})
    if not _build_wait_sem.acquire(blocking=False):
        return jsonify({'ok': True, 'live': False, 'busy': True, 'serial': cur})
    try:
        cur, live = sitebuild.wait_for_serial(target, timeout=timeout)
        bld = sitebuild.get_last()
        return jsonify({
            'ok': True,
            'live': bool(live),
            'serial': int(cur or 0),
            **({'build_error': True} if (not live and bld.get('ok') is False) else {}),
        })
    finally:
        _build_wait_sem.release()


@app.post('/api/build/rebuild')
def trigger_rebuild():
    """Operator endpoint to refresh archive and trigger an immediate site rebuild."""
    key = request.headers.get('X-Submit-Key') or request.form.get('key') or (request.get_json(silent=True) or {}).get('key')
    if not _key_ok(str(key or '')):
        return fail('forbidden', 403)
    import sitebuild
    try:
        refresh_archive(0)
    except Exception as exc:                                   # noqa: BLE001
        LOG.warning('rebuild archive refresh failed: %s', exc)
    sitebuild.request_build()
    return jsonify({'ok': True, 'syncing': True})

@app.get('/')
def form():
    """The archivist's own minimal HTML page: submit, reproduce and verify
    forms for the shared-key operator path (the site is the real frontend).

    Who: anybody may load it; the forms it posts need the submitter key
    Reads: nothing
    Answers: an HTML page
    """
    import gitstore
    games_meta, _ = gitstore.index_snapshot_for_search()
    games = sorted(games_meta.keys())
    return render_template('submit.html', games=games)

def _attachment_content(name, data, suffix, movie_exts, attach_exts):
    """Check one upload's extension, size and content before archiving.

    Returns (kind, error, text_weight, save_weight): kind is 'movie', 'text' or
    'save'; text_weight and save_weight count toward the run's text and save
    totals respectively (a .zip may contribute to either or both)."""
    if suffix.lstrip('.') in movie_exts:
        oversize = movie_refusal(data)
        if oversize:
            return None, fail(f'movie attachment {name!r}: {oversize}'), 0, 0
        return 'movie', None, 0, 0
    if suffix in attach_exts:
        if len(data) > ATTACH_MAX_EACH:
            return None, fail(f'attachment {name!r} exceeds 128 KB'), 0, 0
        try:
            data.decode('utf-8')
        except UnicodeDecodeError:
            return None, fail(f'attachment {name!r} is not valid UTF-8 text'), 0, 0
        return 'text', None, len(data), 0
    if suffix in allowed_save_exts() or suffix in allowed_save_archive_exts():
        problem, text_weight, save_weight = save_attachment_refusal(name, data, suffix)
        if problem:
            return None, fail(problem), 0, 0
        return 'save', None, text_weight, save_weight
    return None, fail(f'attachment {name!r}: only text/config files, save files '
                      f'or movie formats are allowed'), 0, 0

def read_attachments(existing=None, run_dir=None):
    """Validate the request's uploaded 'attachments': text configs (UTF-8,
    size-capped), save files, .zip archives of text and/or save files, or
    additional movie files. `existing` counts a run's current attachments
    against the caps (their files are under `run_dir`). Returns
    ([(name, bytes)], error)."""
    existing = existing or []
    attachments = []
    total = 0
    saves = 0
    if run_dir:
        for a in existing:
            tw, sw = attachment_weights_on_disk(run_dir / a['file'])
            total += tw
            saves += sw
    # what this service can read, narrowed to what the archive will hold:
    # taking a file the archive refuses archives it and then breaks the
    # archive, so the door is the place to say no
    movie_exts, attach_exts = allowed_movie_exts(), allowed_attach_exts()
    movie_atts = sum(1 for a in existing
                     if pathlib.Path(a['file']).suffix.lower().lstrip('.') in movie_exts)
    for upload in request.files.getlist('attachments'):
        if not upload.filename:
            continue
        name = re.sub(r'[^A-Za-z0-9._-]', '_', pathlib.Path(upload.filename).name)
        if len(name) > ATTACH_NAME_MAX:
            return None, fail(f'the attachment name {name[:40]}\u2026 is {len(name)} characters '
                              f'long and a name may be {ATTACH_NAME_MAX} at most; give the file '
                              f'a shorter name and attach it again')
        if len(attachments) + len(existing) >= ATTACH_MAX_COUNT:
            return None, fail('too many attachments (max 8)')
        suffix = pathlib.Path(name).suffix.lower()
        data = upload.read()
        kind, error, text_weight, save_weight = _attachment_content(
            name, data, suffix, movie_exts, attach_exts)
        if error:
            return None, error
        if kind == 'movie':
            movie_atts += 1
            if movie_atts > 4:
                return None, fail('too many movie attachments (max 4)')
        total += text_weight
        if total > ATTACH_MAX_TOTAL:
            return None, fail('text attachments exceed 512 KB total')
        saves += save_weight
        if saves > SAVE_MAX_TOTAL:
            return None, fail(f'save files exceed {SAVE_MAX_TOTAL >> 20} MiB in total for one run')
        attachments.append((name, data))
    return attachments, None


# ---- visit counter: a public tally, not an archive fact ----
# Counted when the run page's script pings in, so plain crawlers do not
# inflate it. No auth: a visit is anonymous by nature and nothing but a
# number is stored. Persisted via a debounced background flusher (+ shutdown
# flush) and backed up to visits.json.bak so crashes never wipe view history.
_visits_lock = threading.Lock()
_visits_dirty = threading.Event()
_VISITS_FLUSH_SECONDS = float(os.environ.get('VISITS_FLUSH_SECONDS', '5'))
_VISITS_BAK = VISITS_FILE.with_name(VISITS_FILE.name + '.bak')


def _load_visits_dict(path):
    raw = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(raw, dict):
        raise ValueError('visits root must be a JSON object')
    out = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            out[k] = int(v)
    return out


def _init_visits():
    if VISITS_FILE.is_file():
        try:
            return _load_visits_dict(VISITS_FILE)
        except (OSError, ValueError) as exc:
            LOG.error('visits file corrupt or unreadable (%s); checking backup', exc)
            try:
                if VISITS_FILE.stat().st_size > 0 and os.access(VISITS_FILE.parent, os.W_OK):
                    quarantine = VISITS_FILE.with_name(f'{VISITS_FILE.name}.corrupt-{int(time.time())}')
                    shutil.copy2(VISITS_FILE, quarantine)
                    LOG.warning('quarantined corrupt visits file to %s', quarantine.name)
            except OSError:
                pass
    if _VISITS_BAK.is_file():
        try:
            recovered = _load_visits_dict(_VISITS_BAK)
            LOG.warning('recovered %d run visit counts from %s', len(recovered), _VISITS_BAK.name)
            return recovered
        except (OSError, ValueError) as exc:
            LOG.warning('visits backup unreadable (%s)', exc)
    return {}


_visits = _init_visits()
_visit_seen = {}   # (ip, run) -> monotonic time of the counted visit


def _flush_visits_now():
    with _visits_lock:
        if not _visits_dirty.is_set():
            return
        payload = json.dumps(_visits)
        _visits_dirty.clear()
    try:
        atomic_write_text(VISITS_FILE, payload)
        if os.access(_VISITS_BAK.parent, os.W_OK):
            try:
                atomic_write_text(_VISITS_BAK, payload)
            except OSError:
                pass
    except OSError as exc:
        LOG.warning('visits file not writable: %s', exc)
        _visits_dirty.set()


def _visits_flush_loop():
    while not _shutting_down.is_set():
        _visits_dirty.wait(timeout=max(1.0, _VISITS_FLUSH_SECONDS))
        if _visits_dirty.is_set():
            if _VISITS_FLUSH_SECONDS > 0 and not _shutting_down.is_set():
                time.sleep(min(_VISITS_FLUSH_SECONDS, 5.0))
            _flush_visits_now()


_visits_flusher_started = {'v': False}
_visits_flusher_lock = threading.Lock()


def _ensure_visits_flusher():
    with _visits_flusher_lock:
        if not _visits_flusher_started['v']:
            _visits_flusher_started['v'] = True
            threading.Thread(target=_visits_flush_loop, daemon=True, name='visits-flusher').start()


def _expire_visit_addresses(now):
    """Bound the in-memory per-address visit deduplication window strictly."""
    if len(_visit_seen) > 100_000:
        cutoff = now - 3600
        for k in [k for k, t in _visit_seen.items() if t < cutoff]:
            del _visit_seen[k]
        # Under a distributed flood within one hour, drop the oldest half so
        # memory never grows without bound.
        if len(_visit_seen) > 100_000:
            drop_n = len(_visit_seen) - 50_000
            for k, _ in sorted(_visit_seen.items(), key=lambda kv: kv[1])[:drop_n]:
                del _visit_seen[k]

@app.post('/api/visit')
def visit():
    """Count one visit to a run page.

    Who: anybody; no auth, nothing but a number is stored
    Reads: form field run
    Answers: {ok, run, visits}
    """
    run_id = (request.form.get('run') or '').strip()
    if not re.fullmatch(r'M[0-9]+', run_id):
        return fail('run must be an id like M100001')
    # Check deduplication before hitting disk with find_run() so repeated pings
    # cost zero filesystem globs.
    ip = request.headers.get('X-Real-IP') or request.remote_addr or '?'
    now = time.monotonic()
    with _visits_lock:
        seen_at = _visit_seen.get((ip, run_id))
        if seen_at is not None and now - seen_at < 3600:
            return jsonify({'ok': True, 'run': run_id, 'visits': _visits.get(run_id, 0)})
    if not find_run(run_id):
        return fail(f'unknown run {run_id}', 404)
    first_file = not VISITS_FILE.exists()
    with _visits_lock:
        seen_at = _visit_seen.get((ip, run_id))
        if seen_at is not None and now - seen_at < 3600:
            return jsonify({'ok': True, 'run': run_id, 'visits': _visits.get(run_id, 0)})
        _visit_seen[(ip, run_id)] = now
        _expire_visit_addresses(now)
        _visits[run_id] = _visits.get(run_id, 0) + 1
        count = _visits[run_id]
        _visits_dirty.set()
    if first_file or _VISITS_FLUSH_SECONDS <= 0:
        _flush_visits_now()
    else:
        _ensure_visits_flusher()
    return jsonify({'ok': True, 'run': run_id, 'visits': count})

def notify_edit(who, what, fields, voided=(), reason='', link=None):
    """Say on Discord that the record changed: who, what, which fields, and
    what it cost. Every edit is already in edits.json and in git; this is
    the same fact where people are, and it is one line like every other
    notice. A reason is quoted when there is one (an author revising their
    own work owes none)."""
    line = (f'\u270e **{member_md(who)}** edited {what}: '
            + ', '.join(fields))
    if voided:
        line += ' (' + ' and '.join(voided) + ' invalidated)'
    if reason:
        line += f' \u00b7 {" ".join(reason.split())[:160]}'
    notify_discord(line, wait_for=link)


def in_category(run):
    """", <the category>" for a Discord line, or nothing when the archive
    cannot name it. Every act notice ends this way: what somebody did, to
    which run, in which category."""
    label = category_label(run)
    return f', {label}' if label else ''




def _metric_definition(row):
    """Validate a single explicit scoring metric or the reserved time row."""
    if not isinstance(row, dict):
        return None, 'each metric is an object'
    if row.get('key') == 'time':
        return {'key': 'time', 'label': str(row.get('label') or 'Time')[:40],
                'type': 'time', 'better': 'lower'}, None
    label = str(row.get('label') or '').strip()[:40]
    if not label:
        return None, 'a metric needs a label'
    key = slugify(str(row.get('key') or label))
    if not key or key == 'unclassified':
        return None, f'bad metric key for {label!r}'
    metric_type = row.get('type')
    better = row.get('better')
    if metric_type not in ('time', 'number'):
        return None, f'{label}: type must be time or number'
    if better not in ('lower', 'higher'):
        return None, f'{label}: better must be lower or higher'
    metric = {'key': key, 'label': label, 'type': metric_type, 'better': better}
    unit = str(row.get('unit') or '').strip()[:12]
    if unit:
        metric['unit'] = unit
    return metric, None

def parse_metric_defs(raw):
    """The metric rows a creation form sends, validated: (defs, error).

    JSON array, at most 4 entries of {key?, label, type, better, unit?};
    keys derive from labels; 'time' is the reserved derived metric and may
    appear as a bare {"key": "time"} row placed anywhere in the hierarchy.
    An empty/absent string means the classic category (no metrics field,
    implicit real time); an explicit empty JSON array "[]" means no metric
    (artistic category, verifiable and ranked purely by stars)."""
    raw = (raw or '').strip()
    if not raw:
        return None, None
    try:
        rows = json.loads(raw)
    except ValueError:
        return None, 'metrics must be a JSON array'
    if not isinstance(rows, list) or len(rows) > 4:
        return None, 'metrics: at most four, as a JSON array'
    defs, seen = [], set()
    for row in rows:
        metric, error = _metric_definition(row)
        if error:
            return None, error
        if metric['key'] in seen:
            return None, f'duplicate metric key {metric["key"]!r}'
        seen.add(metric['key'])
        defs.append(metric)
    return defs, None


def _category_gate(form, need_expert=True):
    """Shared by the category endpoints: who is asking, over which game, and
    the game's categories document. Creation is everybody's; everything else
    needs a covering expert. Returns (actor, game_key, categories_file, categories, error)."""
    actor, error = request_identity(form, 'expert' if need_expert else 'user')
    if error:
        return None, None, None, None, error
    game_key = (form.get('game') or '').strip()
    if not re.fullmatch(r'[a-z0-9-]+/[a-z0-9-]+', game_key):
        return None, None, None, None, fail('game must be system/slug')
    categories_file = ARCHIVE / 'games' / game_key / 'categories.json'
    if not categories_file.exists():
        return None, None, None, None, fail(f'unknown game {game_key}', 404)
    if need_expert and not expert_covers(actor, game_key):
        return None, None, None, None, fail(
            f'{actor!r} is not an expert covering {game_key}', 403)
    return actor, game_key, categories_file, json.loads(categories_file.read_text()), None



_search_cache = {'at': 0.0, 'members': [], 'games': [], 'runs': []}
_search_lock = threading.Lock()
_search_build_lock = threading.Lock()

def _search_members():
    """Read member usernames for the search picker, skipping unreadable records."""
    members = []
    authors_dir = ARCHIVE / 'authors'
    if authors_dir.is_dir():
        for author_file in authors_dir.glob('*.json'):
            try:
                members.append(json.loads(author_file.read_text(encoding='utf-8'))['username'])
            except (OSError, ValueError, KeyError):
                continue
    return members

def _search_groups():
    """Read group membership for game search without requiring groups to exist."""
    groups_file = ARCHIVE / 'groups.json'
    if groups_file.exists():
        try:
            return json.loads(groups_file.read_text(encoding='utf-8')).get('groups', [])
        except (OSError, ValueError, AttributeError):
            pass
    return []

def _search_index():
    """Members, games and runs, as the pickers search them (issue #56):
    derived from gitstore's in-memory archive index with singleflight caching
    so typing never triggers full-archive filesystem glob storms."""
    now = time.monotonic()
    with _search_lock:
        if now - _search_cache['at'] <= 20 and _search_cache['at'] > 0:
            return dict(_search_cache)
    with _search_build_lock:
        now = time.monotonic()
        with _search_lock:
            if now - _search_cache['at'] <= 20 and _search_cache['at'] > 0:
                return dict(_search_cache)
        refresh_archive()
        import gitstore
        games_meta, run_summary = gitstore.index_snapshot_for_search()
        members = _search_members()
        groups = _search_groups()
        group_of = {k: gr['key'] for gr in groups for k in gr.get('games', [])}
        games = [
            {'key': key, 'title': meta['title'], 'system': meta['system'],
             'group': group_of.get(key, '')}
            for key, meta in games_meta.items() if not meta.get('hidden')
        ]
        titles = {g['key']: g['title'] for g in games}
        run_rows = [
            {'key': rid,
             'title': f"{titles.get(gkey, gkey)} \u00b7 {goal_txt}",
             'system': (gkey or '/').split('/')[0], 'group': ''}
            for rid, (gkey, goal_txt) in run_summary.items()
        ]
        snapshot = {
            'at': time.monotonic(),
            'members': sorted(members, key=str.lower),
            'games': sorted(games, key=lambda g: g['title'].lower()),
            'runs': sorted(run_rows, key=lambda x: x['key']),
        }
        with _search_lock:
            _search_cache.update(snapshot)
        return snapshot

# ---- is a name free, taken, or held for somebody? ----
_name_seen = {}          # name -> (answered at, state), a minute's memory












def _deletion_gate(form, need='expert'):
    """Common to every delete: who is asking, and why, said properly."""
    actor, error = request_identity(form, 'expert')
    if error:
        return None, None, error
    reason = (form.get('reason') or '').strip()
    if not (2 <= len(reason) <= 500):
        return None, None, fail('say why, publicly: a deletion is permanent and the '
                                'log entry is all that remains of it')
    return actor, reason, None

# the plain game properties (#44): release date, unofficial flag, community
# links. One parser for the editor and for creation; an empty value means
# "not stated" and the field is absent from the record
CW_ALLOWED = {'mature-violence', 'sexual', 'photosensitivity', 'strong-language'}

def option_in(categories, option_key):
    """The category option dict for a key, or None."""
    return next((o for d in categories['dimensions'] for o in d['options']
                 if o['key'] == option_key), None)

def place_subcategory(categories, category, raw_sub):
    """Settle `category['sub']` for the option in `category['goal']`: required
    and checked when the option defines subcategories, refused when it does
    not. Returns an error string or None."""
    option = option_in(categories, category.get('goal'))
    subs = (option or {}).get('subcategories') or []
    sub = (raw_sub or '').strip()
    if subs:
        if sub not in {s['key'] for s in subs}:
            return (f'{option["label"]} has subcategories ({", ".join(s["label"] for s in subs)}); '
                    f'pick one')
        category['sub'] = sub
    elif sub:
        return f'{(option or {}).get("label", category.get("goal"))} has no subcategories'
    else:
        category.pop('sub', None)
    return None

# The general voiding rule: a change to the run's GOAL OR SCORING (its goal,
# time or any metric) invalidates the verifications, which attested those
# facts from the encode; a change to its REPRODUCTION INFORMATION (the movie file, the
# tool it plays in, the files it was made against) invalidates the
# reproductions, which synced the old setup.
# Nothing else voids anything.
SCORING_FIELDS = {'duration', 'goal'}              # plus every metric:<key>
REPRO_FIELDS = {'movie', 'emulator', 'files'}

def _void_roster(entries, stamp, reason):
    """Mark only currently live acts obsolete for the stated edit reason."""
    voided = False
    for entry in entries:
        if not entry.get('invalidated'):
            entry['invalidated'] = dict(stamp, reason=reason)
            voided = True
    return voided

def void_acts_for(run, changed, by):
    """What an edit does to the acts already on the run, by the general
    rule: a goal/scoring change (goal, time or any metric) invalidates the live
    verifications, which attested those values, and the run leaves the
    ranking until somebody verifies it again; a reproduction-information
    change (the movie file, the tool, the files it was made against)
    invalidates the live reproductions, which synced the old setup.
    Nothing else voids anything.
    Returns the kinds voided."""
    voided = []
    stamp = {'by': by, 'date': time.strftime('%Y-%m-%d', time.gmtime()), 'at': now_iso(), 'cause': 'edit'}
    if any(c in SCORING_FIELDS or c.startswith('metric:') for c in changed):
        reason = ('the goal changed after this verification' if 'goal' in changed
                  else 'the scoring changed after this verification')
        if _void_roster(run.get('verifications', []), stamp, reason):
            voided.append('verifications')
    if any(c in REPRO_FIELDS for c in changed):
        what = 'the movie file' if 'movie' in changed else 'the reproduction information'
        if _void_roster(run.get('reproductions', []), stamp,
                        f'{what} changed after this reproduction'):
            voided.append('reproductions')
    if voided:
        sync_status(run)
    return voided

def live_acts(run):
    """Count currently valid verifications and reproductions on a run."""
    return {'verifications': sum(1 for v in run.get('verifications', []) if not v.get('invalidated')),
            'reproductions': sum(1 for v in run.get('reproductions', []) if not v.get('invalidated'))}

def parse_stated_time(raw):
    """A time typed by a person, [h:]mm:ss[.mmm], as seconds; (value, error)."""
    stated = (raw or '').strip()
    time_match = re.fullmatch(r'(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?', stated)
    if not time_match:
        return None, 'state it as [h:]mm:ss or [h:]mm:ss.mmm'
    hours, minutes, seconds, fraction = time_match.groups()
    value = (int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)
             + (int(fraction.ljust(3, '0')) / 1000 if fraction else 0.0))
    if value <= 0:
        return None, 'a run that takes no time at all is not a run'
    return value, None

def parse_file_rows(form):
    """The files a movie was made against, from the repeated form fields
    file_name / file_sha1 (one row each, paired by position). A row with
    nothing in it is skipped; a name is required; a sha1, when given, is
    exactly 40 hex digits. Returns (files, error)."""
    names = form.getlist('file_name')
    shas = form.getlist('file_sha1')
    files = []
    for i in range(max(len(names), len(shas))):
        name = (names[i] if i < len(names) else '').strip()[:200]
        sha = (shas[i] if i < len(shas) else '').strip().lower()
        if not name and not sha:
            continue
        if not name:
            return None, f'file {i + 1}: a name is required (the sha1 alone identifies nothing)'
        if sha and not re.fullmatch(r'[0-9a-f]{40}', sha):
            return None, f'file {i + 1} ({name}): a sha1 is exactly 40 hexadecimal characters'
        entry = {'name': name}
        if sha:
            entry['sha1'] = sha
        files.append(entry)
    if len(files) > 50:
        return None, 'at most 50 files'
    return files, None

GAME_PROPERTY_FIELDS = ('released', 'unofficial', 'discord', 'website', 'rta', 'rules')

def _game_release_date(text):
    """Validate an optional year, month or full release date."""
    if not re.fullmatch(r'\d{4}(-\d{2}(-\d{2})?)?', text):
        return None, 'release date is YYYY, YYYY-MM or YYYY-MM-DD'
    parts = [int(x) for x in text.split('-')]
    if not (1950 <= parts[0] <= 2100):
        return None, 'release year out of range'
    if len(parts) > 1 and not (1 <= parts[1] <= 12):
        return None, 'release month out of range'
    if len(parts) > 2:
        try:
            datetime.date(*parts)
        except ValueError:
            return None, 'that release date does not exist'
    return text, None

def _game_link(field, text):
    """Validate an HTTP(S) community or RTA leaderboard address."""
    if len(text) > 300 or not re.fullmatch(r'https?://[^\s<>"\']+', text):
        return None, f'the {"RTA leaderboards" if field == "rta" else "community website"} link is an http(s) URL'
    return text, None

def parse_game_property(field, raw):
    """(value, error) for one game property from form text; None clears."""
    text = (raw or '').strip()
    if not text:
        return None, None
    if field == 'released':
        return _game_release_date(text)
    if field == 'unofficial':
        if text.lower() in ('1', 'true', 'yes', 'on'):
            return True, None
        if text.lower() in ('0', 'false', 'no', 'off'):
            return None, None
        return None, 'unofficial is yes or no'
    if field == 'discord':
        if not re.fullmatch(r'https://(discord\.gg|discord\.com/invite)/[A-Za-z0-9-]+', text):
            return None, 'a Discord invite looks like https://discord.gg/xxxx'
        return text, None
    if field in ('website', 'rta'):
        return _game_link(field, text)
    if field == 'rules':
        # game-wide rules (issue #64): markdown, shown above every
        # category's own rule in the View rules dialog
        if len(text) > 2000:
            return None, 'game rules fit in 2000 characters of markdown'
        return text, None
    return None, f'unknown property {field}'

EXPERT_EDITABLE = {'run': ('duration', 'goal', 'encode', 'goalDescription',
                           'notes', 'movie'),
                   'game': ('title', 'thumbnail', 'address') + GAME_PROPERTY_FIELDS,
                   'category': ('label', 'rule', 'metrics', 'selector', 'subSelector', 'key'),
                   'group': ('title',)}







# ---- systems: the machines a run can be on ----
# A system is the one piece of library structure with no page of its own to
# be corrected on: every game key starts with it, every ranking rate comes
# from it, and a run cannot move between systems. So creating one is a
# Committee or whole-site matter, and deleting one is the Committee's alone.
SYSTEM_KEY = re.compile(r'[a-z0-9]+(-[a-z0-9]+)*')
SYSTEM_KEY_MAX = 24
SYSTEM_FPS_MIN, SYSTEM_FPS_MAX = 1.0, 1000.0
SYSTEM_FPS_DEFAULT = 60.0     # what a submitter's system starts at, until an
                              # expert sets the rate the machine really runs at


def system_key_for(name):
    """The key a system name becomes: lowercase, spaces to hyphens, the rest
    dropped. "Bandai Terebikko" is terebikko's neighbour bandai-terebikko, and
    a submitter never has to think about it."""
    key = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
    return key[:SYSTEM_KEY_MAX].rstrip('-')


def load_systems():
    """Read the current system metadata from the archive checkout."""
    return json.loads((ARCHIVE / 'systems.json').read_text())













REPORT_KINDS = {'missing-content-warnings', 'spam-malicious', 'miscredited',
                'licensing', 'other'}



def attach_movie(run, run_dir, upload):
    """Put a movie file on a run that has none, and stop it being video-only.

    A run is video-only because no movie file came with it, which is a
    statement about the submission and not a permanent property of the work:
    a file that failed to reach us (a form that would not send it, an author
    who had not exported it yet) can still arrive. Reproduction stops being
    not-applicable the moment one does.

    Returns (description, error): the error is a Flask response.
    """
    ext = movie_ext_of(upload.filename)
    if not ext:
        return None, fail('movie file needs a valid extension (letters, digits, hyphens or underscores)')
    movie_bytes = upload.read()
    if not movie_bytes:
        return None, fail(MOVIE_EMPTY)
    oversize = movie_refusal(movie_bytes)
    if oversize:
        return None, fail(oversize)
    parsed = movieparse.parse(upload.filename, movie_bytes)
    if parsed.get('tooLarge'):           # a file inside unpacks past the cap
        return None, fail(parsed['error'])
    if not parsed['ok']:                 # any extension is archived as it is
        parsed = {'frames': 0, 'rerecords': None, 'start': 'power-on', 'fps': None}
    (run_dir / f"{run['id']}.{ext}").write_bytes(movie_bytes)
    run['movie'] = {'file': f"{run['id']}.{ext}", 'format': ext,
                    'sha1': hashlib.sha1(movie_bytes).hexdigest(),
                    'frames': parsed['frames'], 'rerecords': parsed['rerecords'],
                    'start': parsed['start'],
                    **({'fps': parsed['fps']} if parsed.get('fps') else {})}
    run.pop('videoOnly', None)
    if run.get('status', {}).get('reproduced') == 'not-applicable':
        run['status']['reproduced'] = 'none'
    return (f"{run['id']}.{ext} (sha1 {run['movie']['sha1'][:12]}, "
            f"{parsed['frames'] or 'unknown'} frames)"), None



def split_notes_header(text):
    """(header, body): the leading block of `>` lines an import carries as
    its disclaimer, and the author's notes after it. Only the leading block
    is the archive's; a quote anywhere else is the author's own."""
    lines = text.splitlines()
    n = 0
    while n < len(lines) and lines[n].startswith('>'):
        n += 1
    header = '\n'.join(lines[:n]) + '\n' if n else ''
    body = '\n'.join(lines[n:]).strip()
    return header, (body + '\n' if body else '')



def _helper_gate():
    """The submit helpers (inspect, preview, encode check) parse files and
    fetch third-party pages: real work. The form that uses them only shows
    to a logged-in member, so anonymous calls are a script, not a person."""
    if session_user():
        if not origin_ok():
            return fail('cross-origin request refused', 403)
        return None
    if _key_ok(request.form.get('key')) or _key_ok(request.headers.get('X-Submit-Key')):
        return None
    return fail('log in via the forum to use this', 403)


ANNUL_WORDS = ('annul', 'remove', 'revoke', 'yes')

_sync_lock = threading.Lock()
_sync_last = [0.0]

def _sync_privilege():
    """How, if at all, this process can run the deploy script.

    Installing code into /opt/archivist and restarting the service is root's
    work. As root we have it outright. Unprivileged, an explicit sudo rule
    for exactly this command buys it back; without one there is no point
    starting a child that dies on the first write it attempts.

    A script we own ourselves is a different thing: that is the test harness
    and a developer's own checkout, where the deploy is ours to run.

    'root', 'sudo', 'direct' or None.
    """
    euid = getattr(os, 'geteuid', lambda: -1)()
    if euid == 0:
        return 'root'
    try:
        if os.stat(SITE_SYNC_CMD).st_uid == euid:
            return 'direct'
    except OSError:
        pass
    try:
        ok = subprocess.run(['sudo', '-n', '-l', SITE_SYNC_CMD],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None
    return 'sudo' if ok else None


def spawn_site_sync(ref=None):
    """Run the code deploy detached from this process.

    The script ends in `systemctl restart archivist`, and a child living in
    our own cgroup would be killed along with us, so the work goes into a
    transient unit of its own. `ref` is the exact commit the tests passed on,
    so main racing ahead to a red commit cannot ride along.

    CI deploys over SSH as root (deploy.yml, job sync-vps) and needs none of
    this; what comes through here is the fallback and the operator override.
    Returns how it was started, which is the answer the hook reports: never
    a cheerful word for a child that cannot write a byte of what it deploys.
    """
    how = _sync_privilege()
    if how is None:
        return 'unprivileged'
    with _sync_lock:
        now = time.monotonic()
        if now - _sync_last[0] < 20:
            return 'already syncing'
        _sync_last[0] = now
    argv = [SITE_SYNC_CMD] + ([ref] if ref else [])
    if os.name == 'nt' and SITE_SYNC_CMD.lower().endswith(('.cmd', '.bat')):
        argv = ['cmd.exe', '/c'] + argv
    # the script ends in `systemctl restart archivist`; a child in our own
    # cgroup dies with us mid-deploy, so where systemd is ours to ask, ask it
    unit = [] if how == 'direct' else ['systemd-run', '--collect', '--quiet',
                                       '--unit=tar-site-sync-' + secrets.token_hex(4)]
    if how == 'sudo':
        unit = ['sudo', '-n'] + unit
    try:
        proc = subprocess.Popen(unit + argv, start_new_session=True)
        threading.Thread(target=proc.wait, daemon=True, name='reap-site-sync').start()
        return {'root': 'systemd-run', 'sudo': 'sudo systemd-run',
                'direct': 'detached'}[how]
    except (OSError, subprocess.SubprocessError) as exc:      # noqa: BLE001
        LOG.warning('site sync could not start: %s', exc)
        return 'failed'

DEPLOY_WORKFLOW = 'Build and deploy'   # the workflow whose green light deploys

def _workflow_deploy(payload, deploy):
    """Deploy only successful push-triggered main workflow runs."""
    run = payload.get('workflow_run') or {}
    if payload.get('action') != 'completed':
        return jsonify({'ok': True, 'ignored': 'run not finished'})
    if run.get('name') != DEPLOY_WORKFLOW:
        return jsonify({'ok': True, 'ignored': f'not the {DEPLOY_WORKFLOW} workflow'})
    if run.get('head_branch') != 'main':
        return jsonify({'ok': True, 'ignored': f'not main ({run.get("head_branch")})'})
    if run.get('conclusion') != 'success':
        LOG.info('github hook: %s on main concluded %s; nothing deployed',
                 DEPLOY_WORKFLOW, run.get('conclusion'))
        return jsonify({'ok': True, 'ignored': f'run {run.get("conclusion")}'})
    if run.get('event') != 'push':
        # schedule and archive-content dispatches skip the suite entirely
        return jsonify({'ok': True, 'ignored': f'run triggered by {run.get("event")}'})
    return deploy(run.get('head_sha'), 'suite passed')

@app.post('/api/hooks/github')
def github_hook():
    """Deploy only the tested main commit from a successful push workflow.

    GitHub authenticates the raw JSON and event header via X-Hub-Signature-256;
    a signed deploy-now dispatch body is the operator's independent override.
    Skipped, red, scheduled, archive-content and other-branch runs do not deploy.
    Answers {ok, syncing, how} (202) or {ok, ignored: why}.
    """
    if not GITHUB_HOOK_SECRET:
        return fail('github hooks are not configured on this server', 503)
    raw = request.get_data()
    expected_sig = 'sha256=' + hmac.new(GITHUB_HOOK_SECRET.encode(), raw,
                                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(request.headers.get('X-Hub-Signature-256', ''),
                               expected_sig):
        return fail('bad hook signature', 403)
    event = request.headers.get('X-GitHub-Event', '')
    if event == 'ping':
        return jsonify({'ok': True, 'pong': True})
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError:
        return fail('unreadable payload')

    def deploy(sha, why):
        """Start a site sync for a validated GitHub push SHA."""
        if not re.fullmatch(r'[0-9a-f]{40}', sha or ''):
            return jsonify({'ok': True, 'ignored': 'no commit to deploy'})
        how = spawn_site_sync(sha)
        LOG.info('github hook: deploying %s (%s), site sync %s', sha[:12], why, how)
        if how == 'unprivileged':
            # CI deploys over SSH as root in the same run; this path is the
            # spare wheel, so say plainly that it did not turn.
            return jsonify({'ok': True, 'ignored': 'this service cannot deploy code',
                            'why': why, 'how': how}), 202
        return jsonify({'ok': True, 'syncing': sha[:12], 'why': why, 'how': how}), 202

    if event == 'push':
        # the tests have not spoken yet; CI's green light is what deploys
        if payload.get('ref') == 'refs/heads/main':
            LOG.info('github hook: main at %s, waiting for the suite',
                     (payload.get('after') or '')[:12])
            return jsonify({'ok': True, 'ignored': 'waiting for the test suite'})
        return jsonify({'ok': True, 'ignored': f'not main ({payload.get("ref")})'})

    if event == 'workflow_run':
        return _workflow_deploy(payload, deploy)

    if event == 'repository_dispatch' and payload.get('action') == 'deploy-now':
        # the way out when Actions cannot report at all: a named commit, or
        # whatever main holds right now
        sha = ((payload.get('client_payload') or {}).get('sha') or '').lower()
        if re.fullmatch(r'[0-9a-f]{40}', sha):
            return deploy(sha, 'operator override')
        how = spawn_site_sync()
        LOG.info('github hook: operator override on main, site sync %s', how)
        if how == 'unprivileged':
            # Here the hook is the only mechanism the operator has, so a
            # cheerful 202 would be a lie about the one path they reached for.
            return fail('this service runs unprivileged and cannot deploy code; '
                        'run /usr/local/bin/tar-site-sync on the host', 503)
        return jsonify({'ok': True, 'syncing': 'main',
                        'why': 'operator override', 'how': how}), 202

    return jsonify({'ok': True, 'ignored': f'not an event we act on ({event})'})

def _run_for_topic(topic_id):
    """The run whose forum topic this is, as (run dir, run), or (None, None).
    O(1) via the archive index instead of scanning every run.json."""
    return find_run_by_topic(topic_id)


def _post_moment(post):
    """(date, at) of a forum post from its own timestamp, now when it has none."""
    stamp = (post.get('created_at') or '').strip()
    try:
        when = datetime.datetime.strptime(stamp[:19], '%Y-%m-%dT%H:%M:%S')
    except ValueError:
        when = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return when.strftime('%Y-%m-%d'), when.strftime('%Y-%m-%dT%H:%M:%SZ')


def record_comment(post, event):
    """The pointer that says a member spoke in a run's forum topic.

    One per member per run, their first post there, written on the forum's
    post event and taken back when the forum deletes that post (a comment
    removed is a comment that never was, as an unlike is). Never the run's
    own authors, never the bot, and only people with a member record: a
    forum account that has never logged in here gets no profile it never
    asked for. Answers why nothing was written, or None when it was.
    """
    poster = post.get('username') or ''
    topic_id, number = post.get('topic_id'), post.get('post_number')
    if not isinstance(topic_id, int) or not isinstance(number, int) or number < 2:
        return 'not a reply in a topic'
    if post.get('post_type') not in (None, 1):
        return 'not a regular post'           # whispers, small actions, moderator notes
    if not USERNAME_RE.fullmatch(poster):
        return 'not a name the archive can hold'
    if not member_exists(poster):
        return 'not a member here'
    user = current_name(poster)
    # Check topic ownership via O(1) index BEFORE acquiring lock + git status
    # so general forum posts never touch git or block writes.
    if find_run_by_topic(topic_id)[0] is None:
        return 'not a run topic'
    with lock:
        run_dir, run = _run_for_topic(topic_id)
        if not run_dir:
            return 'not a run topic'
        if run.get('withdrawn'):
            return 'the run is withdrawn'
        if user.lower() in run_authors_now(run):
            return 'an author of the run'
        checkout_branch()
        run = json.loads((run_dir / 'run.json').read_text())
        mine = [c for c in run.get('comments', []) if c['user'].lower() == user.lower()]
        if event == 'post_destroyed':
            if not mine or mine[0].get('post') != number:
                return 'not the recorded post'
            run['comments'] = [c for c in run['comments'] if c['user'].lower() != user.lower()]
            if not run['comments']:
                del run['comments']
            verb = 'Uncomment'
        else:
            if mine:
                return 'already recorded'
            date, at = _post_moment(post)
            run.setdefault('comments', []).append({'user': user, 'date': date, 'at': at,
                                                   'post': number})
            verb = 'Comment'
        rj_path = run_dir / 'run.json'
        _archive_write_json(rj_path, {k: v for k, v in run.items() if not k.startswith('_')})
        commit_push(f'{verb} {run["id"]}: by {user}\n\n'
                    f'Forum post {number} in topic {topic_id}\nVia: archivist (forum hook)',
                    paths=[rj_path])
    return None


_hook_seen = deque(maxlen=2000)
_hook_seen_set = set()
_hook_seen_lock = threading.Lock()


def _hook_already_seen(key):
    """Deduplicate Discourse webhook retries in bounded memory."""
    if not key:
        return False
    with _hook_seen_lock:
        if key in _hook_seen_set:
            return True
        if len(_hook_seen) == _hook_seen.maxlen:
            _hook_seen_set.discard(_hook_seen[0])
        _hook_seen.append(key)
        _hook_seen_set.add(key)
        return False


@app.post('/api/hooks/discourse')
def discourse_hook():
    """Discourse tells us a post happened; we record who spoke on a run,
    and relay the post to Discord.

    Signature first: the body is only trusted if Discourse's HMAC matches our
    shared secret. Private messages, private categories, whispers and hidden
    posts are never relayed or recorded, whatever they are, and neither are
    the archivist bot's own posts, which announce things the other
    notifications already said. A post in a run's topic by a member who is
    not one of its authors becomes the run's `comments[]` pointer (their first
    one there); the forum deleting that post takes it back. Recording comes
    first and deliveries are deduplicated, so a retry never reaches Discord
    twice.

    Who: Discourse, proven by the HMAC in X-Discourse-Event-Signature
    Reads: the raw JSON body (post) and the X-Discourse-Event header
    Answers: {ok, comment: recorded | removed | why not} or {ok, ignored: why}
    """
    if not DISCOURSE_HOOK_SECRET:
        return fail('forum hooks are not configured on this server', 503)
    raw = request.get_data()
    sig = request.headers.get('X-Discourse-Event-Signature', '')
    expected_sig = 'sha256=' + hmac.new(DISCOURSE_HOOK_SECRET.encode(), raw,
                                hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return fail('bad hook signature', 403)
    event = request.headers.get('X-Discourse-Event')
    if event not in ('post_created', 'post_destroyed', 'post_recovered'):
        return jsonify({'ok': True, 'ignored': f'not a post event ({event})'})
    try:
        post = json.loads(raw).get('post') or {}
    except ValueError:
        return fail('unreadable payload')
    if post.get('topic_archetype') != 'regular':
        # a private message is private; it does not go to Discord, ever
        return jsonify({'ok': True, 'ignored': 'not a public topic'})
    if post.get('post_type') not in (None, 1) or post.get('hidden'):
        # whispers (post_type 4), moderator/small actions and hidden posts stay private
        return jsonify({'ok': True, 'ignored': 'not a regular public post'})
    poster = post.get('username') or 'somebody'
    if poster == BOT_USER:
        return jsonify({'ok': True, 'ignored': 'our own bot'})
    why_not = record_comment(post, event)
    comment = why_not or ('removed' if event == 'post_destroyed' else 'recorded')
    if event != 'post_created':
        return jsonify({'ok': True, 'comment': comment})
    # Verify category visibility before relaying to public Discord: staff and
    # Committee categories have topic_archetype='regular' too.
    cat_id = post.get('category_id')
    if cat_id is not None:
        public_cats = public_category_ids()
        try:
            cat_int = int(cat_id)
        except (TypeError, ValueError):
            return jsonify({'ok': True, 'ignored': 'not a public category', 'comment': comment})
        if public_cats is None or cat_int not in public_cats:
            return jsonify({'ok': True, 'ignored': 'not a public category', 'comment': comment})
    event_id = (request.headers.get('X-Discourse-Event-Id') or '').strip()
    dedup_key = (f'ev:{event_id}' if event_id
                 else (f'post:{post["id"]}' if post.get('id') is not None else ''))
    if _hook_already_seen(dedup_key):
        return jsonify({'ok': True, 'ignored': 'duplicate delivery', 'comment': comment})
    title = post.get('topic_title') or 'a topic'
    excerpt = re.sub(r'<[^>]+>', '', post.get('cooked') or '').strip()
    excerpt = (excerpt[:140] + '\u2026') if len(excerpt) > 140 else excerpt
    link = (f'{DISCOURSE_URL}/t/{post.get("topic_id")}/{post.get("post_number")}'
            if post.get('topic_id') else DISCOURSE_URL)
    notify_discord(f'\U0001f4ac **{member_md(poster)}** posted in [{title}](<{link}>): {excerpt}')
    return jsonify({'ok': True, 'comment': comment})



GRANT_WORDS = ('grant', 'appoint', 'yes', 'approve', 'in favour', 'in favor', 'for')








_dumps_pulled = {'t': 0.0}
_dumps_lock = threading.Lock()

def _refresh_dumps():
    """Pull the tasvideos-backup checkout so freshly published movies become
    importable; serialized with _dumps_lock, at most once per 10 minutes."""
    now = time.monotonic()
    if _dumps_pulled['t'] > 0 and now - _dumps_pulled['t'] < 600:
        return
    if not (DUMPS_DIR / '.git').exists():
        return
    with _dumps_lock:
        now = time.monotonic()
        if _dumps_pulled['t'] > 0 and now - _dumps_pulled['t'] < 600:
            return
        try:
            r = subprocess.run(['git', '-C', str(DUMPS_DIR), 'pull', '--ff-only', '-q'],
                               timeout=60, check=False, capture_output=True, text=True)
            if r.returncode != 0:
                LOG.warning('tasvideos-dumps refresh exited %s: %s',
                            r.returncode, (r.stderr or r.stdout or '').strip()[:200])
        except Exception as exc:                               # noqa: BLE001
            LOG.warning('tasvideos-dumps refresh failed: %s', exc)
        _dumps_pulled['t'] = time.monotonic()

def _import_identity():
    """Self-service import is session-only: the logged-in member must BE the
    claimed author. Returns (canonical_username, error)."""
    session_name = session_user()
    if not session_name:
        return None, fail('log in via the forum to import your movies', 403)
    if not origin_ok():
        return None, fail('cross-origin request refused', 403)
    if not USERNAME_RE.fullmatch(session_name):
        return None, fail('session username is not archive-safe', 400)
    authors_dir = ARCHIVE / 'authors'
    author_file = authors_dir / f'{selfimport.slugify(session_name)}.json'
    author_record = None
    if author_file.exists():
        try:
            cand = json.loads(author_file.read_text(encoding='utf-8'))
            if cand.get('claimed') and forum_name(cand.get('username', '')).lower() == session_name.lower():
                author_record = cand
        except (OSError, ValueError):
            pass
    if author_record is None and authors_dir.is_dir():
        for p_ in authors_dir.glob('*.json'):
            try:
                cand = json.loads(p_.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if cand.get('claimed') and forum_name(cand.get('username', '')).lower() == session_name.lower():
                author_record = cand
                break
    if author_record is None:
        return None, fail('imports are available once you have claimed the identity', 403)
    return author_record['username'], None





DISCUSSION_CACHE = {}      # topic id -> (fetched_at, payload)

ENCODE_CACHE = {}       # url -> (when, payload); the submit page asks on every keystroke

INSPECT_CACHE = {}      # token -> (when, owner_key, filename, ext, movie_bytes, parsed)




def reconcile_loop():
    """Keep the forum groups matching the record, move moved-game tags, and
    backfill forum topics missed during brief Discourse outages."""
    _reconcile_state['heartbeat'] = time.monotonic()
    while True:
        time.sleep(RECONCILE_SECONDS)
        _reconcile_state['heartbeat'] = time.monotonic()
        if not DISCOURSE_KEY:
            continue
        try:
            refresh_archive(0)
            for role, entry in publish_roles().items():
                moved = entry.get('add', []) + entry.get('remove', [])
                if moved or entry.get('error'):
                    LOG.warning('reconcile %s: %s', role, entry)
            # a game that moved since the last pass takes its forum tag along
            move_game_tags()
            # backfill any runs submitted while Discourse was briefly down
            backfill_missing_topics(max_per_pass=4)
        except Exception as exc:                                 # noqa: BLE001
            LOG.warning('reconcile failed: %s', exc)


# Register feature routes after the request helpers and service hooks exist.
from routes import runs as runs_routes
runs_routes.register(app,
    CW_ALLOWED=CW_ALLOWED,
    EXPERT_EDITABLE=EXPERT_EDITABLE,
    GAME_PROPERTY_FIELDS=GAME_PROPERTY_FIELDS,
    INSPECT_CACHE=INSPECT_CACHE,
    MOVIE_EMPTY=MOVIE_EMPTY,
    REPRO_FIELDS=REPRO_FIELDS,
    SCORING_FIELDS=SCORING_FIELDS,
    act_common=act_common,
    attach_movie=attach_movie,
    auth_precheck=auth_precheck,
    in_category=in_category,
    live_acts=live_acts,
    notify_edit=notify_edit,
    option_in=option_in,
    pace_gate=pace_gate,
    parse_file_rows=parse_file_rows,
    parse_game_property=parse_game_property,
    parse_metric_defs=parse_metric_defs,
    parse_stated_time=parse_stated_time,
    place_subcategory=place_subcategory,
    read_attachments=read_attachments,
    request_identity=request_identity,
    split_notes_header=split_notes_header,
    void_acts_for=void_acts_for,
)
from routes import library as library_routes
library_routes.register(app,
    GAME_PROPERTY_FIELDS=GAME_PROPERTY_FIELDS,
    SYSTEM_FPS_DEFAULT=SYSTEM_FPS_DEFAULT,
    SYSTEM_FPS_MAX=SYSTEM_FPS_MAX,
    SYSTEM_FPS_MIN=SYSTEM_FPS_MIN,
    SYSTEM_KEY=SYSTEM_KEY,
    SYSTEM_KEY_MAX=SYSTEM_KEY_MAX,
    _category_gate=_category_gate,
    _deletion_gate=_deletion_gate,
    auth_precheck=auth_precheck,
    load_systems=load_systems,
    notify_edit=notify_edit,
    option_in=option_in,
    pace_gate=pace_gate,
    parse_game_property=parse_game_property,
    parse_metric_defs=parse_metric_defs,
    request_identity=request_identity,
    system_key_for=system_key_for,
)
from routes import community as community_routes
community_routes.register(app,
    ANNUL_WORDS=ANNUL_WORDS,
    GRANT_WORDS=GRANT_WORDS,
    REPORT_KINDS=REPORT_KINDS,
    _deletion_gate=_deletion_gate,
    _import_identity=_import_identity,
    _refresh_dumps=_refresh_dumps,
    act_common=act_common,
    auth_precheck=auth_precheck,
    pace_gate=pace_gate,
    request_identity=request_identity,
)
from routes import reading as reading_routes
reading_routes.register(app,
    DISCUSSION_CACHE=DISCUSSION_CACHE,
    ENCODE_CACHE=ENCODE_CACHE,
    INSPECT_CACHE=INSPECT_CACHE,
    _helper_gate=_helper_gate,
    _name_seen=_name_seen,
    _search_index=_search_index,
)

def _drain_and_exit(signum, frame):
    """Graceful shutdown: wait briefly for any in-flight git sync, finish any
    active archive write, flush operational state (visits.json), and stop
    persistent helper subprocesses before exiting.

    Acquires _sync_exec_lock BEFORE lock (matching sync_once's lock order so
    SIGTERM during git fetch/push cannot AB-BA deadlock), and avoids calling
    Python's logging module from the signal handler frame."""
    _shutting_down.set()
    sync_acquired = False
    try:
        import gitstore
        sync_acquired = gitstore._sync_exec_lock.acquire(timeout=15)
    except Exception:                                          # noqa: BLE001
        pass
    acquired = lock.acquire(timeout=60)
    if not acquired:
        try:
            os.write(2, b'archivist: shutdown timed out waiting 60s for archive lock; exiting anyway\n')
        except OSError:
            pass
    try:
        _flush_visits_now()
    except Exception:                                          # noqa: BLE001
        pass
    try:
        import sitebuild
        sitebuild.stop()
    except Exception:                                          # noqa: BLE001
        pass
    try:
        import gitstore
        gitstore.close_vhost()
    except Exception:                                          # noqa: BLE001
        pass
    if sync_acquired:
        try:
            import gitstore
            gitstore._sync_exec_lock.release()
        except Exception:                                      # noqa: BLE001
            pass
    time.sleep(0.5)
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        pass
    os._exit(0)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, _drain_and_exit)
    if RECONCILE_SECONDS > 0:
        _rt = threading.Thread(target=reconcile_loop, daemon=True, name='reconcile')
        _reconcile_state['thread'] = _rt
        _rt.start()
    # and once now, so a game moved while the service was down is not left
    # waiting for the first reconcile pass
    threading.Thread(target=move_game_tags, daemon=True).start()
    replay_spool()   # notifications a restart interrupted mid-wait
    # writes commit locally and answer; this pushes them, and fetches what
    # arrives from elsewhere (gitstore.sync_once)
    import gitstore
    gitstore.start_syncer()
    import sitebuild
    sitebuild.start()   # publish the site from here, fresh on every commit
    # nginx terminates TLS and proxies to us over the loopback, so the
    # service needs neither a certificate nor a public interface. Serve with
    # Waitress (single-process, bounded threads) when available; fall back to
    # Flask's built-in server only for direct TLS or bare dev environments.
    host = os.environ.get('HOST', '127.0.0.1')
    port = int(os.environ.get('PORT', '8100'))
    cert = os.environ.get('TLS_CERT')
    key = os.environ.get('TLS_KEY')
    ctx = (cert, key) if cert and key else None
    try:
        import waitress
    except ImportError:
        waitress = None
    if waitress is not None and ctx is None:
        threads = max(4, min(64, int(os.environ.get('WSGI_THREADS', '16'))))
        LOG.info('serving archivist via waitress on %s:%d (threads=%d)', host, port, threads)
        waitress.serve(
            app,
            host=host,
            port=port,
            threads=threads,
            connection_limit=200,
            channel_timeout=60,
            max_request_body_size=134217728,
            asyncore_use_poll=True,
            ident='toolAssisted.run',
        )
    else:
        app.run(host=host, port=port, ssl_context=ctx, threaded=True)
