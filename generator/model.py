"""The Model: the archive loaded, and every derivation from it.

Facts in (runs, games, groups, roles, claims, edits), derived state out
(effective verification/reproduction states, rankings, contributor
points, author stats and news, alias resolution across renames). No
HTML is built here and nothing is written to disk.

Loading happens at import time: the model IS this module, fully
populated, and the views read it as plain names."""
import datetime
import html
import os
import json
import pathlib
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.parse
import providers
import buildcache
from config import (
    ARCHIVE,
    TODAY,
)

# An accented letter keeps its letter in an address: Zoë is zoe, not zo
# (website issue 114). NFKD splits ë into e and its accent, and the accent
# goes; the few letters that do not split are spelled out. No member's name
# had an accent when this came in, so no profile moved. The archivist's
# settings.fold_accents is the same function.
_PLAIN_LETTERS = str.maketrans({'ß': 'ss', 'æ': 'ae', 'œ': 'oe', 'ø': 'o', 'ł': 'l',
                                'đ': 'd', 'ð': 'd', 'þ': 'th', 'ı': 'i'})

def fold_accents(s):
    """Lower-case text with its accents taken off: 'pokémon' -> 'pokemon'."""
    s = unicodedata.normalize('NFKD', s).translate(_PLAIN_LETTERS)
    return ''.join(c for c in s if not unicodedata.combining(c))

def profile_slug(name):
    """Directory and URL segment for an author profile. Accents come off
    (fold_accents); anything else outside [a-z0-9._-] (spaces, markup, path
    separators) collapses to dashes so a username can never shape a path or
    break a link."""
    return re.sub(r'[^a-z0-9._-]+', '-', fold_accents(name.lower())).strip('-.') or 'author'

# tAr points: the one currency, every weight in one place (DESIGN.md §7).
# Everything below is recomputed at each build from facts in the archive and
# never stored; a point that cannot be traced to a recorded fact does not
# exist.
PT_AUTHORSHIP = 500         # per credited member author of an archived run

PT_REPRO_FIRST = 100        # the first reproduction of a run, rising while it waits

PT_REPRO_LATER = 20

PT_NEGLECT_PER_DAY = 2      # the first-reproduction payout grows by this a day

PT_REPRO_MAX = 300          # and tops out here

PT_VERIFY = 50              # the first verification of a run, rising while it waits

PT_VERIFY_LATER = 10

PT_VERIFY_AGE_PER_DAY = 1   # the first-verification payout grows by this a day

PT_VERIFY_MAX = 100         # and tops out here

PT_CREATE_GAME = 20         # a game, group or system created here

PT_CREATE_GROUP = 20

PT_CREATE_SYSTEM = 20

PT_CREATE_CATEGORY = 10

PT_CREATE_SUBCATEGORY = 5

PT_LIKE_GIVEN = 5           # to the member who stars a run

PT_LIKE_RECEIVED = 50       # to each author of the run, per star

PT_COMMENT_GIVEN = 10       # to the member whose first post in a run's topic this is

PT_COMMENT_RECEIVED = 5     # to each author of the run, per commenter

PT_RUN_VERIFIED = 5         # to each author, once, when the run is first verified

PT_RUN_REPRODUCED = 5       # to each author, once, when the run is first reproduced

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / 'archivist'))

systems = buildcache.read_json(ARCHIVE / 'systems.json', 'systems.json')

_archive_emu = ARCHIVE / 'emulators.json'
_repo_emu = pathlib.Path(__file__).resolve().parent.parent / 'assets' / 'emulators.json'
if _archive_emu.exists():
    emulators = buildcache.read_json(_archive_emu, 'emulators.json')
elif _repo_emu.exists():
    emulators = json.loads(_repo_emu.read_text(encoding='utf-8'))
else:
    emulators = {'presets': [], 'quick_chips': {}}

# Chimera's cores, official and third-party, as the site lists them: the Tools
# page shows the list, the Systems page reads which machines each core runs.
# The file is the one place a core is added.
chimera_cores = json.loads((pathlib.Path(__file__).resolve().parent / 'cores.json')
                           .read_text(encoding='utf-8'))['cores']

authors = {}

for f in (ARCHIVE / 'authors').glob('*.json'):
    a = buildcache.read_json(f, f'authors/{f.name}')
    authors[a['username'].lower()] = a

author_alias = {}
_forum_aliases = {}

def _forum_alias(name):
    s = re.sub(r'[^\w.\-]+', '_', str(name or '')).strip('_')[:20]
    return s.lower()

for a in authors.values():
    canon_l = a['username'].lower()
    by = (a.get('claimedBy') or '').lower()
    if by and by != canon_l and by not in authors:
        author_alias[by] = canon_l
    if a.get('claimed'):
        fn = _forum_alias(a['username'])
        if fn and fn != canon_l and fn not in authors and fn not in author_alias:
            _forum_aliases[fn] = canon_l

def canon(name):
    n = name.lower()
    seen = set()
    while n in author_alias and n not in seen:
        seen.add(n)
        n = author_alias[n]
    return _forum_aliases.get(n, n)

role_events = []

if (ARCHIVE / 'roles.json').exists():
    role_events = buildcache.read_json(ARCHIVE / 'roles.json', 'roles.json').get('events', [])

role_events.sort(key=lambda ev: (ev['date'], ev['user'].lower()))

def held_roles(events):
    held = {}
    for ev in events:
        key = (ev['user'].lower(), ev['role'], ev.get('scope', ''))
        if ev['action'] == 'granted':
            held[key] = ev
        else:
            held.pop(key, None)
    return held

ROLES_NOW = held_roles(role_events)

experts_reg = [{'user': ev['user'], 'scope': ev.get('scope', '')}
               for (u, role, scope), ev in ROLES_NOW.items() if role == 'expert']

# 'editor' names a retired role (2026-10-19): the label stays so the role
# log can still read the events that granted and ended it
ROLE_LABEL = {'committee': 'Steering Committee', 'moderator': 'Moderator',
              'expert': 'Expert', 'editor': 'Editor', 'founder': 'Founder'}

edit_events = []

if (ARCHIVE / 'edits.json').exists():
    edit_events = buildcache.read_json(ARCHIVE / 'edits.json', 'edits.json').get('events', [])

# Populated in the single games scan below, then used to normalize edit_events.
moved_game_keys = {}

def current_game_key(key):
    """The address a logged game key ('sys/slug', or 'sys/slug:option' for a
    category) names today."""
    gk, sep, rest = key.partition(':')
    return moved_game_keys.get(gk, gk) + sep + rest

edits_of = {}
category_edits_by_game = {}

committee_now = sorted({ev['user'].lower() for (u, role, scope), ev in ROLES_NOW.items()
                        if role == 'committee'})

founder_now = sorted({ev['user'].lower() for (u, role, sc), ev in ROLES_NOW.items()
                      if role == 'founder'})

def scope_words(scope):
    """A scope in words, for a badge title and the role log."""
    if scope == 'site':
        return 'the whole site'
    if scope.startswith('group:'):
        key = scope[6:]
        gr = next((g for g in groups if g['key'] == key), None)
        return f'the {gr["title"] if gr else key} group'
    if '/' in scope:
        g = games.get(scope)
        return g['title'] if g else scope
    return systems.get(scope, {}).get('name', scope)

# widest first: the Committee chip leads, then what somebody does with runs
BADGED_ROLES = ('committee', 'expert')

def roles_of(name):
    """Every role this member holds today, widest first."""
    low = name.lower()
    out = []
    for (u, role, scope), ev in ROLES_NOW.items():
        if u == low:
            out.append((role, scope))
    order = {'committee': 0, 'moderator': 1, 'expert': 2}
    return sorted(out, key=lambda rs: (order.get(rs[0], 9), rs[1]))

def role_events_of(name):
    low = name.lower()
    return [ev for ev in role_events if ev['user'].lower() == low]

groups = []          # game groups (group), in title order

rejected_groups = []  # refused by an expert: dissolved, kept only for the log

removed_groups = []   # a granted removal request: same, by a different route

if (ARCHIVE / 'groups.json').exists():
    all_groups = buildcache.read_json(ARCHIVE / 'groups.json', 'groups.json').get('groups', [])
    rejected_groups = [gr for gr in all_groups if gr.get('rejected')]
    removed_groups = [gr for gr in all_groups if gr.get('removed')]
    groups = [gr for gr in all_groups
              if not gr.get('rejected') and not gr.get('removed')]
    groups.sort(key=lambda gr: gr['title'].lower())
    groups_by_key = {gr['key']: gr for gr in all_groups}
else:
    groups_by_key = {}

groups_by_game = {}  # game key -> [group, ...]; a game may sit in more than one

for gr in groups:
    for gk in gr['games']:
        groups_by_game.setdefault(gk, []).append(gr)

def group_games(gr):
    """The group's games that actually exist here, biggest group first."""
    return sorted((games[k] for k in gr['games'] if k in games),
                  key=lambda g: (systems[g['system']]['name'], g['title']))

def group_runs(gr):
    return [r for g in group_games(gr) for r in g['runs']]

def has_page(gr):
    """Every group has a page, however empty. A group used to need more than
    one game to be worth one, but a group an expert just made IS the state
    worth seeing: where games get added, and where the log can point. Hiding
    it read as the creation having failed."""
    return True

_uncl = {}

def unclassified_group():
    """Every game belongs to a group. The ones nobody has placed in a group
    yet belong to this one, which is derived rather than stored: writing 124
    game keys into groups.json would need an edit every time a game arrives,
    and the archive records facts, not what can be computed from them."""
    if not _uncl:
        placed = {k for gr in groups if has_page(gr) for k in gr['games']}
        _uncl.update({'key': 'uncategorized', 'title': 'Uncategorized',
                      'synthetic': True,
                      'games': sorted(k for k in games if k not in placed)})
    return _uncl

def unclassified_shown():
    """The catch-all only exists next to real group. An archive nobody has
    grouped yet gets no group view at all, rather than one card holding every
    game and saying nothing."""
    return (any(has_page(gr) for gr in groups)
            and bool(unclassified_group()['games']))

def groups_of(game_key):
    """The groups a game's page should link to: the group it belongs to, or
    empty if no group has claimed it."""
    return [gr for gr in groups_by_game.get(game_key, []) if has_page(gr)]

def scopes_over(game_key):
    """Every expert scope that reaches this game, from widest to narrowest."""
    return ({'site', game_key.split('/')[0], game_key}
            | {'group:' + gr['key'] for gr in groups_by_game.get(game_key, [])})

def covering_experts(game_key):
    reach = scopes_over(game_key)
    return sorted({e['user'].lower() for e in experts_reg if e['scope'] in reach})

games = {}   # key: "sys/slug"

rejected_games = []

removed_games = []

runs = []

for gjson in ARCHIVE.glob('games/*/*/game.json'):
    gdir = gjson.parent
    key = f'{gdir.parent.name}/{gdir.name}'
    g = buildcache.read_json(gjson, f'games/{key}/game.json')
    for _old in g.get('formerKeys') or []:
        moved_game_keys[_old] = key
    g['key'] = key
    g['slugpath'] = key
    g['categories'] = buildcache.read_json(gdir / 'categories.json', f'games/{key}/categories.json')
    g['runs'] = []
    if g.get('removed'):
        removed_games.append(g)
    if g.get('rejected'):
        # An expert refused this as not a real, distinct game. Its runs are
        # untouched and its page stays, carrying the refusal; it simply stops
        # appearing in the listings and the rankings until somebody re-homes
        # what is inside it.
        rejected_games.append(g)
    games[key] = g
    runs_dir = gdir / 'runs'
    if runs_dir.is_dir():
        for rjson in sorted(runs_dir.glob('*/run.json')):
            rid = rjson.parent.name
            r = buildcache.read_json(rjson, f'games/{key}/runs/{rid}/run.json')
            if r.get('videoOnly') and 'movie' not in r:
                # in-memory shim so read paths hold; never written back
                r['movie'] = {'file': None, 'format': None, 'frames': 0}
            r['_dir'] = rjson.parent
            r['_game'] = g
            notes = rjson.parent / 'notes.md'
            r['_notes'] = (buildcache.read_text(notes, f'games/{key}/runs/{rid}/notes.md')
                           if notes.exists() else '')
            g['runs'].append(r)
            runs.append(r)

# A game that moved to another address names the ones it had in game.json
# (formerKeys). What the log recorded under an old address is that game's
# history, so its game and category events are read under the address it
# has today; edits.json itself keeps what was true then.
for _e in edit_events:
    if _e.get('kind') in ('game', 'category') and moved_game_keys:
        _e['key'] = current_game_key(_e.get('key', ''))
    edits_of.setdefault((_e['kind'], _e['key']), []).append(_e)
    if _e.get('kind') == 'category':
        _k = _e.get('key', '')
        if ':' in _k:
            category_edits_by_game.setdefault(_k.split(':', 1)[0], []).append(_e)

withdrawn_runs = [r for r in runs if r.get('withdrawn')]
withdrawn_by_game = {}
for r in withdrawn_runs:
    withdrawn_by_game.setdefault(r['_game']['key'], []).append(r)

runs = [r for r in runs if not r.get('withdrawn')]
runs_by_id = {r['id']: r for r in runs + withdrawn_runs}

for g in games.values():
    g['runs'] = [r for r in g['runs'] if not r.get('withdrawn')]

REPORT_LABELS = {
    'missing-content-warnings': 'Missing content warnings',
    'spam-malicious': 'Spam / malicious / deceitful',
    'miscredited': 'Not credited correctly',
    'licensing': 'Licensing / copyright problem',
    'other': 'Other',
}

REPORT_CHIPS = {
    'open': ('pendchip', 'Open'),
    'resolved': ('verchip', 'Resolved'),
    'dismissed': ('', 'Dismissed'),
}

REMOVAL_CHIPS = {
    'open': ('pendchip', 'Open'),
    'granted': ('verchip', 'Granted'),
    'declined': ('', 'Declined'),
}

def diff_games(before_s, after_s, reason=''):
    """Compute (removed, added) game items between two revisions of a group's games.

    Uses structured reason summary from archivist if present (which records
    exact additions, drops, and cross-group moves without string truncation);
    otherwise falls back to parsing comma-separated lists, filtering out any
    truncated fragments or non-game tokens.
    """
    added = []
    removed = []

    reason = str(reason or '')
    if 'Changed from the group form:' in reason:
        # Structured reasons generated by archivist
        for m in re.finditer(r'([a-z0-9_-]+/[a-z0-9_-]+)\s+moved in(?:\s+from\s+([a-z0-9_-]+))?', reason):
            k = m.group(1)
            if not any(x['key'] == k for x in added):
                added.append({'key': k, 'from_group': m.group(2)})
        for m in re.finditer(r'([a-z0-9_-]+/[a-z0-9_-]+)\s+moved out(?:\s+to\s+([a-z0-9_-]+))?', reason):
            k = m.group(1)
            if not any(x['key'] == k for x in removed):
                removed.append({'key': k, 'to_group': m.group(2)})
        for m in re.finditer(r'(?:^|[\s,])\+([a-z0-9_-]+/[a-z0-9_-]+)', reason):
            k = m.group(1)
            if not any(x['key'] == k for x in added):
                added.append({'key': k, 'from_group': None})
        for m in re.finditer(r'(?:^|[\s,])-([a-z0-9_-]+/[a-z0-9_-]+)', reason):
            k = m.group(1)
            if not any(x['key'] == k for x in removed):
                removed.append({'key': k, 'to_group': None})

    if not added and not removed:
        def parse_keys(s):
            keys = []
            for t in (s or '').split(','):
                t = t.strip()
                if '/' in t and re.match(r'^[a-z0-9_-]+/[a-z0-9_-]+$', t):
                    if games:
                        if t in games:
                            keys.append(t)
                    else:
                        keys.append(t)
            return keys

        before = parse_keys(before_s)
        after = parse_keys(after_s)
        before_set = set(before)
        after_set = set(after)
        for x in before:
            if x not in after_set and not any(r['key'] == x for r in removed):
                removed.append({'key': x, 'to_group': None})
        for x in after:
            if x not in before_set and not any(a['key'] == x for a in added):
                added.append({'key': x, 'from_group': None})

    return {'removed': removed, 'added': added}



credited = {}          # lower -> the name as the run spells it

for r in runs:
    people = [x['user'] for x in r['authors']]
    for roster in ('reproductions', 'verifications', 'likes'):
        people += [x['user'] for x in r.get(roster, [])]
    for name in people:
        credited.setdefault(name.lower(), name)

def is_member(name):
    a = authors.get(canon(name))
    return bool(a and a.get('claimed'))

def run_fps(r):
    fps = (r.get('movie') or {}).get('fps')
    if not fps or fps <= 0:
        fps = (systems.get(r['_game']['system']) or {}).get('fps')
    return fps if (isinstance(fps, (int, float)) and fps > 0) else 60.0

def run_seconds(r):
    """How long the run takes, whatever kind it is: the stated duration is
    the record (the author states it, importing from the movie if they like);
    frames over fps stand in for older runs that never stated one."""
    if r.get('duration'):
        return r['duration']
    if not r.get('videoOnly') and r['movie'].get('frames'):
        return r['movie']['frames'] / run_fps(r)
    return None

def parse_date(s):
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s or '')
    if not m:
        return None
    try:
        return datetime.date(*map(int, m.groups()))
    except ValueError:
        return None

# ---- per-category metrics ----
# A category option may define `metrics`: an ordered hierarchy of what it
# ranks by. Absent means the classic implicit metric: real time, lower is
# better. The reserved key 'time' is the run's own time (the stated
# duration; frames/fps for older runs that never stated one).
CLASSIC_METRICS = [{'key': 'time', 'label': 'Time', 'type': 'time',
                    'better': 'lower'}]

def run_metric_defs(r):
    """The metric hierarchy of the run's category. The first entry is the
    primary metric, shown wherever time shows classically. An empty list
    means the category has no metric (artistic: ranked purely by stars)."""
    if is_unclassified(r):
        return CLASSIC_METRICS
    for d in r['_game']['categories']['dimensions']:
        o = next((o for o in d['options']
                  if o['key'] == r['category'].get(d['key'])), None)
        if o and o.get('metrics') is not None:
            return o['metrics']
    return CLASSIC_METRICS

def metric_value(r, mdef):
    """One run's value for one metric: derived seconds for the reserved
    'time' key, the stated number otherwise. None means not stated; a stored
    0 also means "not yet stated" and is folded into None here."""
    if mdef['key'] == 'time':
        return run_seconds(r)
    return (r.get('metrics') or {}).get(mdef['key']) or None

def rank_key(r):
    """Leaderboard order within one category: walk the metric hierarchy in
    order, direction-aware; an unstated value sorts after every real value at
    its level whichever way the metric points (a blank is never a winning
    result) and falls through to the next metric. A category with no metrics
    ranks purely by stars descending. The final tie-break is the submission
    date, earlier wins, so ranks are always plain 1, 2, 3."""
    mdefs = run_metric_defs(r)
    if not mdefs:
        return ([(0, -nlikes(r))], r.get('submitted') or '9999-99-99', r['id'])
    parts = []
    for m in mdefs:
        v = metric_value(r, m)
        parts.append((1, 0) if v is None else
                     (0, v if m['better'] == 'lower' else -v))
    return (parts, r.get('submitted') or '9999-99-99', r['id'])

def combo_iter(dims):
    """Every leaderboard a game has, as lists of (dim, option, sub): the
    cartesian combinations of dimension options, an option with
    subcategories standing once per subcategory (sub is None otherwise)."""
    combos = [[]]
    for d in dims:
        leaves = [(o, s) for o in d['options'] for s in (o.get('subcategories') or [None])]
        combos = [c + [(d, o, s)] for c in combos for o, s in leaves]
    return combos

def _combo_runs(g, combo):
    return [r for r in g['runs']
            if not is_unclassified(r)
            and all(r['category'].get(d['key']) == o['key']
                    and (s is None or r['category'].get('sub') == s['key'])
                    for d, o, s in combo)]

def category_leaders():
    """The ids of the run each category board puts first (the #1 ranked run
    on each board, by rank_key), so game pages, home shelves and run sidebars
    cannot disagree."""
    out = set()
    for g in games.values():
        for combo in combo_iter(g['categories']['dimensions']):
            ranked = [r for r in _combo_runs(g, combo) if is_ranked(r)]
            if ranked:
                out.add(min(ranked, key=rank_key)['id'])
    return out

def obsoleted_run_ids():
    """The ids of runs beaten on their own category board by a faster verified
    run: every non-leading verified run (slower authors and same-author
    history alike) and any pending run no faster than the board's verified
    leader. Unclassified runs have no board and are never obsoleted."""
    out = set()
    for g in games.values():
        for combo in combo_iter(g['categories']['dimensions']):
            board = _combo_runs(g, combo)
            ranked = [r for r in board if is_ranked(r)]
            if not ranked:
                continue
            leader = min(ranked, key=rank_key)
            leader_metrics = rank_key(leader)[0]
            for r in board:
                if r['id'] == leader['id']:
                    continue
                if is_ranked(r) or rank_key(r)[0] >= leader_metrics:
                    out.add(r['id'])
    return out

RUN_BY_ID = {r['id']: r for r in runs}

def is_unclassified(r):
    return (r.get('category') or {}).get('goal') == 'unclassified'

def option_of(r):
    """The run's goal option dict (None for Unclassified)."""
    if is_unclassified(r):
        return None
    goal = r['category'].get('goal')
    return next((o for d in r['_game']['categories']['dimensions'] for o in d['options']
                 if o['key'] == goal), None)

def sub_of(r):
    """The run's subcategory dict, when its category has them."""
    o = option_of(r)
    sub = (r.get('category') or {}).get('sub')
    if not o or not sub:
        return None
    return next((s for s in o.get('subcategories', []) if s['key'] == sub), None)

def cat_label(r):
    """What the ranking calls the run's category: the option label, and the
    subcategory after a middle dot when the category has them."""
    if is_unclassified(r):
        return 'Unclassified'
    g = r['_game']
    cat = r.get('category') or {}
    parts = []
    for d in g['categories']['dimensions']:
        val = cat.get(d['key'])
        lbl = next((o['label'] for o in d['options'] if o['key'] == val), None)
        if lbl is not None:
            parts.append(lbl)
        elif val:
            parts.append(str(val))
    label = ' × '.join(parts) or str(cat.get('goal') or 'Unclassified')
    sub = sub_of(r)
    return f'{label} · {sub["label"]}' if sub else label

def nlikes(r):
    return len(r.get('likes', []))

def ncomments(r):
    return len(r.get('comments', []))

def live(acts):
    return [a for a in acts if not a.get('invalidated')]

def earning(acts):
    """The acts that earned their points: all of them. Points once earned
    are kept; an invalidation, by an edit of the run or by an expert finding
    the act faulty, changes the run's status and never anybody's points
    (a pattern of forgery is a human, logged matter, DESIGN.md §7)."""
    return list(acts)

def eff_state(r):
    """(reproduced, verified) derived from rosters; 'imported' passes through.

    Verification is the ranking gate: one live verification, from anybody,
    makes a run verified (no tiers; an expert may later invalidate it). A
    covering expert's live failed verification marks the run unverified
    (unranked, hidden from the front page). Reproduction is a recorded, paid
    act of assurance and gates nothing."""
    st = r.get('status', {})
    if st.get('reproduced') == 'imported':
        return ('imported', 'imported')
    reps = live(r.get('reproductions', []))
    vers = live(r.get('verifications', []))
    rs = 'community' if reps else 'none'
    if any(a.get('failed') for a in vers):
        vs = 'unverified'
    elif vers:
        vs = 'verified'
    else:
        vs = 'none'
    return (rs, vs)

def is_unverified(r):
    """True when a covering expert marked this run as failing verification."""
    return eff_state(r)[1] == 'unverified'

def is_ranked(r):
    # verification alone is the gate; reproduction never was one after
    # 2026-08-19, unverified runs are never ranked, and Unclassified runs rank
    # by likes in their own section
    rs, vs = eff_state(r)
    return vs in ('verified', 'imported')

def arrival_times():
    """When each run actually entered the archive, read from git: the commit
    that first added its run.json. Uses incremental git log when cached."""
    return buildcache.get_arrivals(ARCHIVE)

ARRIVALS = arrival_times()

def archived_at(r):
    """When the run entered this archive. For imported runs `submitted` is the
    original TASVideos publication date (often years old), so anything that
    means "new here" uses the git arrival stamp, falling back to the import
    date and finally to the submission date."""
    stamp = ARRIVALS.get(r['id'])
    if stamp:
        return stamp
    imp = r.get('imported') or {}
    return imp.get('importedAt') or r.get('submitted') or ''

def is_pending(r):
    """Waiting on the one gate there is: verification (2026-08-19).
    Unclassified runs cannot be verified and rank by likes, so nothing gates
    them and they are never pending."""
    rs, vs = eff_state(r)
    if rs == 'imported' or is_unclassified(r):
        return False
    return vs == 'none'

# run visit counts: operational state the archivist keeps beside the
# checkout, never in the archive. Present on the live origin, absent on CI
# and the Pages standby, where the most-viewed shelf simply does not render.
_default_visits_dir = (ARCHIVE.parent / 'state') if (ARCHIVE.parent / 'state').is_dir() else ARCHIVE.parent
_VISITS_FILE = pathlib.Path(os.environ.get('SITE_VISITS_FILE',
                                           str(_default_visits_dir / 'visits.json')))
try:
    _raw_visits = json.loads(_VISITS_FILE.read_text(encoding='utf-8'))
    if not isinstance(_raw_visits, dict):
        raise ValueError('visits root is not an object')
    _visits = {
        k: int(v) for k, v in _raw_visits.items()
        if isinstance(k, str) and isinstance(v, (int, float))
        and not isinstance(v, bool) and v >= 0
    }
    visits_known = True
except (OSError, ValueError):
    _visits = {}
    visits_known = False   # no host state: cards hide the eye entirely

def nvisits(r):
    return int(_visits.get(r['id'], 0))

def days_pending(r):
    d = parse_date(r.get('submitted'))
    return max(0, (TODAY - d).days) if d else 0

def repro_bounty(r):
    """Current first-reproduction payout for a still-unreproduced run."""
    return min(PT_REPRO_FIRST + days_pending(r) * PT_NEGLECT_PER_DAY, PT_REPRO_MAX)

def verify_bounty(r):
    """Current first-verification payout for a still-unverified run:
    the base, plus one point per day waiting, up to its cap."""
    return min(PT_VERIFY + days_pending(r) * PT_VERIFY_AGE_PER_DAY, PT_VERIFY_MAX)

def contrib_tier(pts):
    """One badge, earned by the first tAr point: Contributor. The medals
    carry the honors (top of the week, act counts); the badge only says this
    member has done something here."""
    return ('Contributor', 'tier-first') if pts >= 1 else None

# ---- the ledger: every tAr point, traced to the fact that earned it ----
# user(lower) -> {'user', 'points', 'by': {source: n}, 'acts': [...]}. An act
# is {'date', 'desc', 'pts', 'source', 'run' (or None), 'where' (text when
# there is no run), 'href' (a link when there is no run)}. Sources:
#   curation    reproducing and verifying runs
#   authorship  being credited on an archived run, and what happened to it
#   received    stars and comments on your runs
#   library     games, groups, systems and categories you created
#   audience    stars you gave and runs you commented on, summed, never
#               itemised: a profile is not a trail of what you looked at
SOURCES = ('curation', 'authorship', 'received', 'library', 'audience')
SOURCE_WORDS = {'curation': 'reproducing and verifying',
                'authorship': 'runs you authored',
                'received': 'stars and comments on your runs',
                'library': 'games, groups, systems and categories you created',
                'audience': 'stars you gave and runs you commented on'}

points = {}

def award(user, pts, desc, r, date, source, where='', href=''):
    if not pts:
        return
    p = points.setdefault(canon(user), {'user': user, 'points': 0, 'acts': [],
                                        'by': {k: 0 for k in SOURCES}})
    p['points'] += pts
    p['by'][source] += pts
    p['acts'].append({'date': date or '', 'desc': desc, 'pts': pts, 'source': source,
                      'run': r, 'where': where, 'href': href})

def _run_date(r):
    return archived_at(r)

for r in runs:
    imported = r.get('status', {}).get('reproduced') == 'imported'
    # the credited member authors; a credit without a record is text, and
    # earns when its owner claims the name (the next build sees the record)
    author_names = [a['user'] for a in r['authors'] if canon(a['user']) in authors]
    for a in author_names:
        award(a, PT_AUTHORSHIP, 'authorship', r, _run_date(r), 'authorship')
    if not imported:
        reps = sorted(earning(r.get('reproductions', [])), key=lambda a: a.get('date') or '')
        sub = parse_date(r.get('submitted'))
        for i, act in enumerate(reps):
            if i == 0:
                ad = parse_date(act.get('date'))
                neglect = (ad - sub).days * PT_NEGLECT_PER_DAY if ad and sub and ad > sub else 0
                award(act['user'], min(PT_REPRO_FIRST + neglect, PT_REPRO_MAX),
                      'first reproduction', r, act.get('at') or act.get('date'), 'curation')
                for a in author_names:
                    award(a, PT_RUN_REPRODUCED, 'your run was reproduced', r,
                          act.get('at') or act.get('date'), 'authorship')
            else:
                award(act['user'], PT_REPRO_LATER, 'reproduction', r,
                      act.get('at') or act.get('date'), 'curation')
        vers = sorted(earning(r.get('verifications', [])), key=lambda a: a.get('date') or '')
        author_verified_paid = False
        for i, act in enumerate(vers):
            failed = bool(act.get('failed'))
            if i == 0:
                ad = parse_date(act.get('date'))
                aged = (ad - sub).days * PT_VERIFY_AGE_PER_DAY if ad and sub and ad > sub else 0
                desc = 'first verification (unverified)' if failed else 'first verification'
                award(act['user'], min(PT_VERIFY + aged, PT_VERIFY_MAX), desc,
                      r, act.get('at') or act.get('date'), 'curation')
            else:
                desc = 'verification (unverified)' if failed else 'verification'
                award(act['user'], PT_VERIFY_LATER, desc, r,
                      act.get('at') or act.get('date'), 'curation')
            if not failed and not author_verified_paid:
                author_verified_paid = True
                for a in author_names:
                    award(a, PT_RUN_VERIFIED, 'your run was verified', r,
                          act.get('at') or act.get('date'), 'authorship')
    # the audience: a star or a comment pays its giver and every author.
    # Imported runs take both (they refuse acts, never a mood).
    for like in r.get('likes', []):
        when = like.get('at') or like.get('date')
        award(like['user'], PT_LIKE_GIVEN, 'star given', None, when, 'audience')
        for a in author_names:
            award(a, PT_LIKE_RECEIVED, f'star from {like["user"]}', r, when, 'received')
    for c in r.get('comments', []):
        when = c.get('at') or c.get('date')
        award(c['user'], PT_COMMENT_GIVEN, 'run commented on', None, when, 'audience')
        for a in author_names:
            award(a, PT_COMMENT_RECEIVED, f'comment from {c["user"]}', r, when, 'received')

# the library: what somebody created here, as long as it still stands. A
# creation an expert deleted as junk leaves with its record, and so does its
# payout. Imported games and groups name no creator and pay nobody.
for g in games.values():
    if g.get('createdBy') and not g.get('removed'):
        award(g['createdBy'], PT_CREATE_GAME, 'created a game', None,
              g.get('createdAt', ''), 'library', g['title'], f'games/{g["key"]}/')
for gr in groups:
    if gr.get('createdBy') and not gr.get('removed'):
        award(gr['createdBy'], PT_CREATE_GROUP, 'created a group', None,
              gr.get('createdAt', ''), 'library', gr['title'], f'groups/{gr["key"]}/')
# A system has a page once a game is on it (views/games_index.py makes one per
# system its games name), so only then is it linked: a system created before
# its first game is named, and a link to it would lead nowhere.
system_pages = {g['system'] for g in games.values()
                if not g.get('removed') and not g.get('rejected')}
for skey, sdoc in systems.items():
    if sdoc.get('createdBy'):
        award(sdoc['createdBy'], PT_CREATE_SYSTEM, 'created a system', None,
              sdoc.get('createdAt', ''), 'library', sdoc['name'],
              f'systems/{skey}/' if skey in system_pages else '')
for _e in edit_events:
    # a category added is logged as an edit event on the game; a key with a
    # slash under the game is a subcategory. The game must still exist.
    if _e.get('kind') == 'category' and _e.get('field') == 'added' and _e.get('by'):
        _gk, _, _opt = _e.get('key', '').partition(':')
        if _gk in games and not games[_gk].get('removed'):
            award(_e['by'], PT_CREATE_SUBCATEGORY if '/' in _opt else PT_CREATE_CATEGORY,
                  'added a subcategory' if '/' in _opt else 'added a category', None,
                  _e.get('date', ''), 'library',
                  f'{games[_gk]["title"]} · {_e.get("to") or _opt}', f'games/{_gk}/')

def points_of(name):
    """A member's tAr points, 0 when they have none."""
    return points.get(canon(name), {}).get('points', 0)

# ---- medals: achievements read off the acts above (issue #59) ----
# Nothing is stored: every medal is recomputed from the recorded acts at
# build time, so the board cannot disagree with the archive. Each is
# (key, metal, mark, words); the words are the tooltip.
MEDAL_RULES = [
    ('repro-10',    'bronze', 'R', 10,  'reproduction',         'Reproducer: ten reproductions'),
    ('repro-100',   'silver', 'R', 100, 'reproduction',         'Reproducer: a hundred reproductions'),
    ('repro-500',   'gold',   'R', 500, 'reproduction',         'Reproducer: five hundred reproductions'),
    ('verify-10',   'bronze', 'V', 10,  'verification',         'Verifier: ten verifications'),
    ('verify-100',  'silver', 'V', 100, 'verification',         'Verifier: a hundred verifications'),
    ('verify-500',  'gold',   'V', 500, 'verification',         'Verifier: five hundred verifications'),
    ('first-25',    'silver', '1', 25,  'first',                'Pathfinder: the first to reproduce or verify twenty-five runs'),
    ('first-100',   'gold',   '1', 100, 'first',                'Pathfinder: the first to reproduce or verify a hundred runs'),
]

def _act_kind(desc):
    return 'reproduction' if 'reproduction' in desc else 'verification'

def _recent_leaders(days):
    """Who earned the most tAr points, from any source, in the last `days`
    days (ties share it). Bounded by TODAY so a future-dated entry can never
    permanently hold a rolling medal."""
    since = (TODAY - datetime.timedelta(days=days)).isoformat()
    until = TODAY.isoformat()
    tally = {}
    for p in points.values():
        got = sum(a['pts'] for a in p['acts']
                  if since <= (a['date'] or '')[:10] <= until)
        if got > 0:
            tally[p['user'].lower()] = got
    if not tally:
        return {}
    best = max(tally.values())
    return {u: n for u, n in tally.items() if n == best}

_week_leaders = _recent_leaders(7)
_month_leaders = _recent_leaders(30)

def medals_of(user):
    """The medals a member holds right now: [(key, metal, mark, words)]."""
    p = points.get(canon(user))
    if not p:
        return []
    out = []
    low = p['user'].lower()
    if low in _week_leaders:
        out.append(('week', 'gold', 'W', f'Top of the week: {_week_leaders[low]:,} tAr points in the last seven days'))
    if low in _month_leaders:
        out.append(('month', 'gold', 'M', f'Top of the month: {_month_leaders[low]:,} tAr points in the last thirty days'))
    counts = {}
    for a in p['acts']:
        if a['source'] != 'curation':
            continue
        counts[_act_kind(a['desc'])] = counts.get(_act_kind(a['desc']), 0) + 1
        if a['desc'].startswith('first '):
            counts['first'] = counts.get('first', 0) + 1
    best = {}   # one medal per family: the highest earned
    for key, metal, mark, need, kind, words in MEDAL_RULES:
        if counts.get(kind, 0) >= need:
            best[mark] = (key, metal, mark, words)
    out.extend(best.values())
    return out

# ---- author news: events on your runs (reproduced / verified / liked / commented) ----
author_news = {}
for r in runs:
    a_low = [canon(a['user']) for a in r['authors']]
    events = ([('reproduced', act) for act in r.get('reproductions', [])]
              + [('unverified' if act.get('failed') else 'verified', act)
                 for act in r.get('verifications', [])]
              + [('liked', l) for l in r.get('likes', [])]
              + [('commented', c) for c in r.get('comments', [])])
    for kind, act in events:
        for uname in a_low:
            author_news.setdefault(uname, []).append(
                {'date': act.get('date', ''), 'at': act.get('at') or '',
                 'kind': kind, 'actor': act['user'], 'run': r['id'],
                 'title': r['_game']['title']})
for lst in author_news.values():
    # the arrival second when the record carries one, the day otherwise;
    # ISO strings order correctly either way
    lst.sort(key=lambda e: e['at'] or e['date'], reverse=True)

# ---- which tool a run was made with, as a family ----
# A run states its tool in its own words ("BizHawk 2.11", "Bizhawk-2.3.1",
# "bizhawk 2.9 (Core: Gambatte)"), so filtering by tool needs a family those
# spellings share. The catalog the experts curate already knows them: each
# tool lists the aliases its name is written under. A run belongs to the
# tool whose alias its text begins with, the longest alias first, so
# "snes9x-rr" is not taken for "snes9x". A text no alias claims is a family
# of its own under its first word, and a run that states none has none.
# Nothing stored is read differently or changed: this is a reading of it.
_tool_aliases = sorted(
    {(str(alias).strip().lower(), str(tool.get('id') or ''), str(tool.get('name') or tool.get('id') or ''))
     for tool in emulators.get('catalog', []) if isinstance(tool, dict) and tool.get('id')
     for alias in list(tool.get('aliases') or []) + [tool.get('name') or '', tool.get('id')]
     if str(alias).strip()},
    key=lambda entry: (-len(entry[0]), entry[0]))

def tool_family(r):
    """(key, name) of the tool family a run was made with; ('', '') if it states none."""
    stated = ' '.join(str((r.get('contract') or {}).get('emulator') or '').split())
    if not stated:
        return '', ''
    low = stated.lower()
    for alias, key, name in _tool_aliases:
        if low.startswith(alias):
            return key, name
    first = re.split(r'[\s(]', stated, maxsplit=1)[0]
    return 'other-' + re.sub(r'[^a-z0-9]+', '-', first.lower()).strip('-'), first

def board_date(r):
    """The date a board shows and sorts by (#39, #47): the completion date
    the authors stated, the submission day otherwise. One rule for both, so
    a list never looks unsorted against its own column."""
    return (r.get('completed') or '').strip() or (r.get('submitted') or '')[:10]

# ---- author stats (menu + profiles) ----
runs_by_author = {}
for _r in runs:
    _seen_u = set()
    for _x in _r['authors']:
        _u = canon(_x['user'])
        if _u not in _seen_u:
            _seen_u.add(_u)
            runs_by_author.setdefault(_u, []).append(_r)

author_stats = {}
for uname, a in authors.items():
    mine = runs_by_author.get(uname, [])
    author_stats[uname] = {
        'runs': len(mine),
        'likes': sum(nlikes(r) for r in mine),    # stars on their runs
        'views': sum(nvisits(r) for r in mine),   # across every run they authored
        'points': points.get(uname, {}).get('points', 0),   # tAr points
        'by': points.get(uname, {}).get('by', {k: 0 for k in SOURCES}),
    }


live_groups = [gr for gr in groups if has_page(gr)]
if unclassified_shown():
    live_groups = live_groups + [unclassified_group()]

