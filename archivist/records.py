"""The archive's records: members, roles (an append-only log),
groups, claims, and the edit/deletion logs. Facts only; the
derived state lives in the site generator."""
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

import selfimport
from settings import (
    now_iso,
    ARCHIVE,
    LOG,
    SITE_URL,
)
from gitstore import (
    checkout_branch,
    commit_push,
    lock,
    next_report_id_indexed,
    refresh_archive,
)
from identity import current_name, roles_suspended
from notify import (
    member_md,
    notify_discord,
    profile_slug,
)
from webutil import atomic_write_text


def _archive_write_json(path, doc, ensure_ascii=True):
    """Atomically write an archive JSON file, staging in .git when available."""
    git_dir = ARCHIVE / '.git'
    stage = git_dir if git_dir.is_dir() else None
    atomic_write_text(
        path,
        json.dumps(doc, indent=1, ensure_ascii=ensure_ascii, allow_nan=False) + '\n',
        stage_dir=stage,
    )

def _superseded(username):
    """True when an approved claim has already given this person another name.

    Their record is the claimed one, and the claim deleted the record this
    name wrote at first login. Logging in again under the forum name must not
    write it back: the archive would then hold the person twice, which its
    own validator rejects, and every run of the archive's CI fails until
    somebody deletes the duplicate by hand. Three were written this way
    before the login path learned to ask.
    """
    return current_name(username).lower() != username.lower()


def member_exists(username):
    """True when this person has a member record: they logged in here at
    least once, under this name or one they have since claimed."""
    name = current_name(username)
    return (ARCHIVE / 'authors' / f'{selfimport.slugify(name)}.json').exists()


def record_member_once(username):
    """Write the member record if this person has none yet.

    Registering on the forum is not arriving here, but logging in is: the
    members list is built from these records, and until one exists a new
    member cannot find themselves on a page that says it lists the people
    with an account. Records are still only ever about people who came here
    themselves; somebody merely credited in a run is still just text.
    """
    afile = ARCHIVE / 'authors' / f'{selfimport.slugify(username)}.json'
    refresh_archive()
    if afile.exists() or _superseded(username):
        return False
    with lock:
        checkout_branch()
        if afile.exists() or _superseded(username):
            return False
        ensure_member(username)
        commit_push(f'Member: {username} arrived\n\nVia: archivist (first login)')
        notify_discord(f'\U0001f195 {member_md(username)} joined toolAssisted.run',
                       wait_for=f'{SITE_URL}/authors/{profile_slug(username)}/')
    return True

def note_new_member(username):
    """Same, off the critical path. Nobody should wait on a git push to log
    in, and a failure here must never cost somebody their session: the next
    thing they do writes the record anyway."""
    def work():
        """Perform a background persistence operation."""
        try:
            record_member_once(username)
        except Exception as e:                                 # noqa: BLE001
            LOG.warning('could not record %s as a member: %s', username, e)
    threading.Thread(target=work, daemon=True).start()

def ensure_member(name):
    """A record in authors/ means exactly one thing: this person is a member
    here, with an account on the forum.

    People credited as authors who are not members are never written down:
    they stay text in the run's author list until they claim their name. That
    keeps the archive a record of who is here, not a directory of everyone the
    community has ever credited, and it means nobody has a profile page they
    never asked for.
    """
    adir = ARCHIVE / 'authors'
    adir.mkdir(exist_ok=True)
    afile = adir / f"{selfimport.slugify(name)}.json"
    if afile.exists():
        rec = json.loads(afile.read_text())
        if not rec.get('claimed'):
            rec['claimed'] = True
            _archive_write_json(afile, rec)
        return
    _archive_write_json(afile, {'username': name, 'claimed': True})

def sync_status(r):
    """status is a checked cache of the rosters — keep it exactly as CI derives it.

    Verification is the ranking gate (rule change 2026-08-19): a community
    verification makes a run provisional, which ranks; a covering expert's
    verification makes it confirmed, which is permanent; a covering expert's
    failed verification marks it unverified (unranked). Reproduction remains
    a recorded, paid act of assurance, and gates nothing.
    """
    if r.get('status', {}).get('reproduced') == 'imported':
        return
    live_r = [a for a in r.get('reproductions', []) if not a.get('invalidated')]
    live_v = [a for a in r.get('verifications', []) if not a.get('invalidated')]
    live_fail = [a for a in live_v if a.get('failed')]
    live_pass = [a for a in live_v if not a.get('failed')]
    if not r.get('videoOnly'):
        r['status']['reproduced'] = 'community' if live_r else 'none'
    r['status']['verified'] = ('unverified' if live_fail else
                               'confirmed' if any(a.get('expert') for a in live_pass) else
                               'provisional' if live_pass else 'none')

# Mtime-cached read-only JSON snapshots for hot governance/taxonomy files.
# Callers that mutate documents (save_groups, append_role_event, etc.) still
# read fresh copies via load_groups() / load_roles().
_ro_json_cache = {}   # path_str -> ((mtime_ns, size, ino), parsed_obj)


def _read_ro_json(path, default):
    key = str(path)
    try:
        st = os.stat(key)
    except OSError:
        _ro_json_cache.pop(key, None)
        return default
    stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _ro_json_cache.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return default
    _ro_json_cache[key] = (stamp, data)
    return data


def _roles_events_ro():
    return _read_ro_json(ARCHIVE / 'roles.json', {}).get('events', ())


def _groups_list_ro():
    return _read_ro_json(ARCHIVE / 'groups.json', {}).get('groups', ())


def _systems_map_ro():
    return _read_ro_json(ARCHIVE / 'systems.json', {})


def load_roles():
    """Read role events from the archive."""
    p = ARCHIVE / 'roles.json'
    if not p.exists():
        return []
    return json.loads(p.read_text()).get('events', [])

def append_role_event(event):
    """Roles are a log, not a list: granting and removing both append."""
    p = ARCHIVE / 'roles.json'
    doc = (json.loads(p.read_text()) if p.exists()
           else {'comment': 'Every grant and every removal of a role, in order.',
                 'events': []})
    doc['events'].append(event)
    _archive_write_json(p, doc)

def holds_any_role(user):
    """Does this member hold a role at all, in force or not?

    The record's answer, never the session's: this is what decides who the
    two-factor rule speaks to, so it cannot be asked through the checks the
    rule itself turns off.
    """
    return any(u == (user or '').lower() for (u, role, scope) in held_roles())

def held_roles(events=None):
    """Fold the log into what is held right now."""
    held = {}
    for ev in (events if events is not None else _roles_events_ro()):
        key = (ev['user'].lower(), ev['role'], ev.get('scope', ''))
        if ev['action'] == 'granted':
            held[key] = ev
        else:
            held.pop(key, None)
    return held

def load_experts():
    """The expert roster of the moment, in the shape the callers expect."""
    return [{'user': ev['user'], 'scope': ev.get('scope', '')}
            for (u, role, scope), ev in held_roles().items() if role == 'expert']

def scopes_over(game_key):
    """Every expert scope that reaches this game. They nest: 'site' covers
    everything, 'group:<key>' covers a game group (group), a system covers its
    games, 'sys/slug' covers one game."""
    reach = {'site', game_key.split('/')[0], game_key}
    for gr in _groups_list_ro():
        if game_key in gr.get('games', ()):
            reach.add('group:' + gr['key'])
    return reach

def is_site_expert(user):
    """Site-wide scope, and nothing narrower: an identity is not a game."""
    ul = (user or '').lower()
    if not any(e['user'].lower() == ul and e['scope'] == 'site'
               for e in load_experts()):
        return False
    return not roles_suspended(user)

def already_covers(user, scope):
    """Does this member already speak for that scope, by any route?

    Appointing somebody to a game they already cover through the system or the
    group adds no authority and only clutters the roster, so it is refused
    rather than recorded. This is also what lets the panel leave them out of
    the list instead of offering a name that would be rejected.
    """
    for s in {e['scope'] for e in load_experts() if e['user'].lower() == user.lower()}:
        if s == scope or scope_covers(s, scope):
            return s
    return None

def expert_covers(user, game_key):
    """Check whether an expert covers the given game."""
    ul = (user or '').lower()
    scopes = {e['scope'] for e in load_experts() if e['user'].lower() == ul}
    if not scopes:
        return False
    if 'site' not in scopes and not (scopes & scopes_over(game_key)):
        return False
    return not roles_suspended(user)

def load_groups():
    """Read the archive group definitions."""
    p = ARCHIVE / 'groups.json'
    if not p.exists():
        return {'comment': 'Game groups: one family of games, across every system it '
                           'appeared on.', 'groups': []}
    return json.loads(p.read_text())

def save_groups(doc):
    """Write group definitions to the archive."""
    doc['groups'].sort(key=lambda g: g['title'].lower())
    _archive_write_json(ARCHIVE / 'groups.json', doc)

def covers_group(user, gr):
    """May this expert speak for this group?

    Holding the group's own scope, or a scope over every game in it. An empty
    group reaches nobody, so only site scope or an active expert who created it
    covers one; a suspended or former expert loses authority immediately.
    """
    ul = (user or '').lower()
    scopes = {e['scope'] for e in load_experts() if e['user'].lower() == ul}
    if not scopes:
        return False
    if 'site' in scopes or ('group:' + gr['key']) in scopes:
        return not roles_suspended(user)
    games = gr.get('games', [])
    if not games:
        return ((gr.get('createdBy') or '').lower() == ul
                and not roles_suspended(user))
    if not all(scopes & scopes_over(g) for g in games):
        return False
    return not roles_suspended(user)

def log_deletion(kind, key, title, by, reason, moved_to=None):
    """The deleted thing is gone, so the log is the only readable remnant of
    the act: appended before the deletion commits, in the same commit."""
    p_ = ARCHIVE / 'deletions.json'
    doc = (json.loads(p_.read_text()) if p_.exists()
           else {'comment': 'What was deleted outright, by whom, and why. The thing '
                            'itself is gone; this is where the act stays readable.',
                 'events': []})
    entry = {'kind': kind, 'key': key, 'title': title, 'by': by,
             'date': time.strftime('%Y-%m-%d', time.gmtime()), 'at': now_iso(), 'reason': reason}
    if moved_to:
        entry['movedTo'] = moved_to
    doc['events'].append(entry)
    _archive_write_json(p_, doc)

def log_edits(entries):
    """Append a batch of field-level audit events to edits.json in one atomic write."""
    if not entries:
        return
    p_ = ARCHIVE / 'edits.json'
    doc = (json.loads(p_.read_text()) if p_.exists()
           else {'comment': 'Every expert modification of the record, field by '
                            'field. Git history carries the diffs; this carries '
                            'the account.', 'events': []})
    today = time.strftime('%Y-%m-%d', time.gmtime())
    at = now_iso()
    for kind, key, field, old_v, new_v, by, reason in entries:
        doc['events'].append({'kind': kind, 'key': key, 'field': field,
                              'from': str(old_v)[:300], 'to': str(new_v)[:300],
                              'by': by, 'date': today, 'at': at,
                              'reason': reason})
    _archive_write_json(p_, doc)


def log_edit(kind, key, field, old_v, new_v, by, reason):
    """Git history carries the diff; this log carries the account: what field
    of what, by whom, from what to what, and why."""
    log_edits([(kind, key, field, old_v, new_v, by, reason)])

def is_uncl_run(r):
    """Check whether a run is in the unclassified category."""
    return (r.get('category') or {}).get('goal') == 'unclassified'

def case_derived_status(case):
    """Deterministic case resolution — must match the archive CI's derivation."""
    n = len(case.get('verifiers', []))
    votes = {v['user'].lower(): v['reaffirm'] for v in case.get('reaffirmations', [])}
    yes = sum(1 for x in votes.values() if x)
    no = len(votes) - yes
    if yes * 2 > n:
        return 'closed'
    if len(votes) == n or no * 2 >= n:
        return 'upheld'
    return 'open'

def next_report_id():
    """Allocate the next report identifier (O(1) via archive index)."""
    return next_report_id_indexed()

SCOPE_GAME_RE = re.compile(r'[a-z0-9-]+/[a-z0-9-]+')
SCOPE_SYS_RE = re.compile(r'[a-z0-9-]+')
SCOPE_GROUP_RE = re.compile(r'group:[a-z0-9-]+')


def valid_scope(scope):
    """Strict syntax check for expert scopes, blocking traversal or absolute paths."""
    if not isinstance(scope, str) or not scope:
        return False
    if scope == 'site':
        return True
    if scope.startswith('group:'):
        return bool(SCOPE_GROUP_RE.fullmatch(scope))
    if '/' in scope:
        return bool(SCOPE_GAME_RE.fullmatch(scope))
    return bool(SCOPE_SYS_RE.fullmatch(scope))


def proof_used(post_id, proof=None):
    """True if this forum poll post has already been recorded in roles.json."""
    pid = str(post_id).strip()
    suffix = f'/p/{pid}'
    for ev in load_roles():
        existing = (ev.get('proof') or '').strip().rstrip('/')
        if not existing:
            continue
        if (proof and existing == proof.rstrip('/')) or existing.endswith(suffix):
            return True
    return False


def scope_exists(scope):
    """A scope has to point at something real, or it grants authority over nothing."""
    if not valid_scope(scope):
        return False
    if scope == 'site':
        return True
    if scope.startswith('group:'):
        return any(g['key'] == scope[6:] for g in _groups_list_ro())
    if '/' in scope:
        return (ARCHIVE / 'games' / scope / 'game.json').is_file()
    return scope in _systems_map_ro()

def scope_covers(wider, narrower):
    """Can an expert holding `wider` appoint into `narrower`?

    Appointment runs downward and never sideways: site appoints anything, a
    system or a group appoints the games inside it, a game expert appoints
    nobody. Equal scopes do not qualify, or an expert could clone themselves
    indefinitely without anybody wider agreeing.
    """
    if not valid_scope(wider) or not valid_scope(narrower):
        return False
    if wider == narrower:
        return False
    if wider == 'site':
        return True
    if wider.startswith('group:'):
        gr = next((g for g in _groups_list_ro() if g['key'] == wider[6:]), None)
        return bool(gr) and narrower in gr.get('games', ())
    if '/' not in wider:                      # a system covers its own games
        return narrower.startswith(wider + '/')
    return False

def is_founder(user):
    """Check whether a member holds the founder role."""
    ul = (user or '').lower()
    if not any(u == ul and role == 'founder'
               for (u, role, scope) in held_roles()):
        return False
    return not roles_suspended(user)

def is_committee(user):
    """Check whether a member sits on the committee."""
    ul = (user or '').lower()
    if not any(u == ul and role == 'committee'
               for (u, role, scope) in held_roles()):
        return False
    return not roles_suspended(user)

def load_claims():
    """Read identity claims from the archive."""
    p_ = ARCHIVE / 'claims.json'
    if not p_.exists():
        return {'comment': 'Requests to be handed a held name, and how each was '
                           'answered. No email address is ever written here: the '
                           'archive is public and a request is not a reason to '
                           'publish somebody\'s address.', 'requests': []}
    return json.loads(p_.read_text())

def save_claims(doc):
    """Write identity claims to the archive."""
    _archive_write_json(ARCHIVE / 'claims.json', doc)

def may_decide_claims(user):
    """The Steering Committee assesses identity. Nobody else, on any route.

    Expert scope is authority over games: what a category means, whether a run
    meets it, which games are real. Deciding that a person is who they say they
    are is a different kind of judgement, and it belongs to the body that is
    accountable for the community. This gates both the filed-claim route and
    the direct attestation.
    """
    return is_committee(user)

def expert_covers_system(user, system_key):
    """May this expert curate emulators/quick chips for this system?"""
    if not user:
        return False
    if is_site_expert(user):
        return True
    if system_key == 'default':
        return False
    scopes = {e['scope'] for e in load_experts() if e['user'].lower() == user.lower()}
    if system_key not in scopes:
        return False
    return not roles_suspended(user)

SITE_EMULATORS = pathlib.Path(__file__).resolve().parent.parent / 'assets' / 'emulators.json'

def load_emulators():
    """Read system emulator presets from the archive."""
    archive_emulators = ARCHIVE / 'emulators.json'
    if archive_emulators.exists():
        p = archive_emulators
    elif SITE_EMULATORS.exists():
        p = SITE_EMULATORS
    else:
        return {'systems': {}, 'catalog': []}
    return json.loads(p.read_text(encoding='utf-8'))

def save_emulators(doc):
    """Write system emulator presets to the archive (never mutating the website checkout)."""
    clean_doc = {}
    if 'systems' in doc and isinstance(doc['systems'], dict):
        clean_doc['systems'] = _ordered_emulator_systems(doc['systems'])
    if 'catalog' in doc:
        clean_doc['catalog'] = doc['catalog']
    elif 'presets' in doc:
        clean_doc['presets'] = doc['presets']
    for k, v in doc.items():
        if k not in clean_doc:
            clean_doc[k] = v

    _archive_write_json(ARCHIVE / 'emulators.json', clean_doc, ensure_ascii=False)


def _ordered_emulator_systems(systems):
    """Put the default emulator mapping first, then system keys alphabetically."""
    ordered = {}
    if 'default' in systems:
        ordered['default'] = systems['default']
    for key in sorted(systems.keys()):
        if key != 'default':
            ordered[key] = systems[key]
    return ordered

