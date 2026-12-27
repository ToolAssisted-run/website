"""Who is acting: session cookies, the rename map (a claim
supersedes the name a person registered under), and the email
masking used when the Committee assesses a claim."""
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

from flask import g, request

from settings import (
    ARCHIVE,
    DISCOURSE_ADMIN_USER,
    DISCOURSE_KEY,
    DISCOURSE_URL,
    ROLE_2FA_FROM,
    ROLE_2FA_RECHECK_SECONDS,
    SESSION_SECRET,
    SESSION_TTL,
    SITE_ORIGIN,
    SITE_ORIGINS,
    SSO_SECRET,
)

def sso_sign(payload_b64):
    """Sign a Discourse single-sign-on payload."""
    return hmac.new(SSO_SECRET.encode(), payload_b64, hashlib.sha256).hexdigest()

def session_token(username, external_id, second_factor=None):
    """Sign a member session token.

    The fourth field is what the forum said, at login, about two-factor
    authentication on the account: 1 on, 0 off, ? when it could not be asked.
    """
    exp = int(time.time()) + SESSION_TTL
    mark = {True: '1', False: '0'}.get(second_factor, '?')
    body = f'{username}|{external_id}|{exp}|{mark}'
    sig = hmac.new(SESSION_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f'{body}|{sig}'

def forum_name(identity):
    """The forum's form of a claimed identity: its username rules are
    narrower than a name another site allowed."""
    return re.sub(r'[^\w.\-]', '_', identity)[:20]

_renames = {'built': False, 'map': {}}
_renames_lock = threading.Lock()


def invalidate_renames():
    """Force the next current_name() lookup to rescan author records."""
    with _renames_lock:
        _renames['built'] = False


def current_name(username):
    """Follow name claims: a session cookie outlives an approved claim, so
    it still carries the name the person logged in with before the Committee
    handed them their claimed one. The author records already say who goes by
    what (claimedBy), so a stale cookie is translated rather than the person
    being forced to log out: the request acts as the name a fresh login would
    carry."""
    with _renames_lock:
        if not _renames['built']:
            m = {}
            authors_dir = ARCHIVE / 'authors'
            if authors_dir.is_dir():
                for p_ in authors_dir.glob('*.json'):
                    try:
                        rec = json.loads(p_.read_text(encoding='utf-8'))
                    except (OSError, ValueError):
                        continue
                    by, ident = rec.get('claimedBy'), rec.get('username')
                    if by and ident:
                        m[by.lower()] = forum_name(ident)
            _renames['map'] = m
            _renames['built'] = True
        rmap = _renames['map']
    seen = set()
    while username.lower() in rmap and username.lower() not in seen:
        seen.add(username.lower())
        username = rmap[username.lower()]
    return username

def run_authors_now(r):
    """The run's authors, each resolved through any later rename: a credit
    written under a name the person no longer uses still belongs to them."""
    return {current_name(a['user']).lower() for a in r.get('authors', [])}

def session_fields():
    """The signed fields of a valid session cookie, else None.

    [name at login, forum user id, expiry, second-factor mark]. A session
    minted before the mark existed has three fields and reads as '?'.
    """
    if not SESSION_SECRET:
        return None
    tok = request.cookies.get('tar_session', '')
    parts = tok.rsplit('|', 1)
    if len(parts) != 2:
        return None
    body, sig = parts
    want = hmac.new(SESSION_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, want):
        return None
    fields = body.split('|')
    if len(fields) not in (3, 4) or not fields[2].isdigit() or time.time() > int(fields[2]):
        return None
    if len(fields) == 3:
        fields.append('?')
    return fields

def session_user():
    """Username from a valid session cookie, else None."""
    fields = session_fields()
    return current_name(fields[0]) if fields else None

# ---- two-factor authentication, for those who hold a role ----
# A role is in force for a session only when the forum account behind it has
# a second factor (ROLE_2FA_FROM says since when). The forum is the one that
# knows: it is asked at login, and the answer rides in the session. A session
# that logged in WITH a second factor keeps its roles for its life, so the
# forum being down takes nobody's powers away mid-session. One that logged in
# without, or when the forum could not be asked, is asked about again when a
# role is needed, so turning it on (or the forum coming back) takes effect in
# a minute and without logging in again. Not being able to ask counts as no:
# the roles stay off until the forum answers.
_second_factor_seen = {}        # forum user id or name -> (answer, when asked)
_second_factor_lock = threading.Lock()
SECOND_FACTOR_ASK_AGAIN = {True: 12 * 3600, False: ROLE_2FA_RECHECK_SECONDS,
                           None: ROLE_2FA_RECHECK_SECONDS / 2}   # seconds

def second_factor_lookup(username, external_id):
    """Ask the forum whether an account has two-factor authentication on.

    True, False, or None when it could not be asked or did not say. The
    admin view of the account is read by its id, which a rename does not
    change, and the member view by name is the fallback; either says
    `second_factor_enabled`.
    """
    if not DISCOURSE_KEY:
        return None
    from forumapi import forum_http
    paths = []
    if str(external_id).isdigit():
        paths.append(f'/admin/users/{external_id}.json')
    if username:
        paths.append(f'/u/{urllib.parse.quote(username, safe="")}.json')
    for path in paths:
        try:
            raw = forum_http(
                path,
                headers={'Api-Key': DISCOURSE_KEY, 'Api-Username': DISCOURSE_ADMIN_USER},
                timeout=3.5,
                use_circuit=True,
            )
            doc = json.loads(raw or b'{}')
        except Exception:                                      # noqa: BLE001
            continue
        for holder in (doc, doc.get('user') if isinstance(doc, dict) else None):
            if isinstance(holder, dict) and isinstance(holder.get('second_factor_enabled'), bool):
                return holder['second_factor_enabled']
    return None

def second_factor_asked(username, external_id, fresh=False):
    """The forum's answer about an account, asked again only once it is stale."""
    key = str(external_id) if str(external_id).isdigit() else (username or '').lower()
    now = time.monotonic()
    with _second_factor_lock:
        seen = _second_factor_seen.get(key)
    if seen and not fresh and now - seen[1] < SECOND_FACTOR_ASK_AGAIN[seen[0]]:
        return seen[0]
    answer = second_factor_lookup(username, external_id)
    with _second_factor_lock:
        if len(_second_factor_seen) >= 4000 and key not in _second_factor_seen:
            cutoff = now - 3600
            stale = [k for k, v in _second_factor_seen.items() if v[1] < cutoff]
            for k in stale:
                _second_factor_seen.pop(k, None)
            if len(_second_factor_seen) >= 4000:
                oldest = min(_second_factor_seen.items(), key=lambda kv: kv[1][1])[0]
                _second_factor_seen.pop(oldest, None)
        _second_factor_seen[key] = (answer, now)
    return answer

def role_2fa_enforced(today=None, since=None):
    """Is the rule in force on this day? ('never', or no date, means never.)"""
    since = ROLE_2FA_FROM if since is None else since
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', since or ''):
        return False
    return (today or time.strftime('%Y-%m-%d', time.gmtime())) >= since

def session_second_factor():
    """'on', 'off' or 'unknown' for the session making this request; None without one."""
    if 'second_factor' in g:
        return g.second_factor
    fields = session_fields()
    if not fields:
        state = None
    elif fields[3] == '1':
        # Re-check periodically (12h cache in SECOND_FACTOR_ASK_AGAIN) so turning
        # 2FA off takes effect within hours rather than waiting the full 14-day TTL,
        # while a transient Discourse outage keeps 'on' for a session that proved 2FA.
        asked = second_factor_asked(current_name(fields[0]), fields[1])
        state = 'off' if asked is False else 'on'
    else:
        state = {True: 'on', False: 'off'}.get(
            second_factor_asked(current_name(fields[0]), fields[1]), 'unknown')
    g.second_factor = state
    return state

def roles_suspended(user=None):
    """Are the roles of the member making this request out of force?

    True when the rule is in force and the session's account is not known to
    have a second factor. With `user`, only when that is the member asked
    about: a role check about somebody else is not this session's business.
    A request with no session (the operator's key) is never suspended.
    """
    if not role_2fa_enforced():
        return False
    acting = session_user()
    if not acting or (user is not None and str(user).lower() != acting.lower()):
        return False
    return session_second_factor() != 'on'

def origin_ok():
    """CSRF guard for cookie-authenticated writes: accept browser writes only
    from our own origins. When Origin is absent, also enforce Sec-Fetch-Site
    and Referer if present; scripted clients send none of these headers."""
    origin = request.headers.get('Origin')
    if origin is not None:
        return origin in SITE_ORIGINS or origin == DISCOURSE_URL
    sfs = (request.headers.get('Sec-Fetch-Site') or '').strip().lower()
    if sfs and sfs not in ('same-origin', 'same-site', 'none'):
        return False
    ref = (request.headers.get('Referer') or '').strip()
    if ref:
        parsed = urllib.parse.urlparse(ref)
        ref_origin = (f'{parsed.scheme}://{parsed.netloc}'
                      if parsed.scheme and parsed.netloc else '')
        if ref_origin not in SITE_ORIGINS and ref_origin != DISCOURSE_URL:
            return False
    return True

def mask_email(addr):
    """jo***oe@e****.com

    Enough of an address to recognise one you were expecting, and not enough to
    write to somebody or to identify them from scratch. Confirming a claim asks
    "is this the address this author would have"; the whole address answers a
    question nobody put.
    """
    if not addr or '@' not in addr:
        return ''
    local, _, domain = addr.partition('@')
    dom, _, tld = domain.rpartition('.')

    def keep(s, head, tail):
        """Preserve safe character ranges while masking an email."""
        if len(s) <= head + tail:
            return (s[:1] or '*') + '*' * max(1, len(s) - 1)
        stars = '*' * max(1, min(8, len(s) - head - tail))
        return s[:head] + stars + (s[-tail:] if tail else '')

    if not tld:
        return keep(local, 2, 2) + '@***'
    return keep(local, 2, 2) + '@' + keep(dom, 1, 0) + '.' + tld

