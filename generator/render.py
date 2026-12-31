"""The View helpers: everything that turns model facts into HTML.

Escaping, the page chrome (page()), chips and badges, wiki-markup
rendering, thumbnails (shipped to the output and registered here), and
the datalist builders behind the pick-never-type rule. Views compose
these; the model never calls them."""
import concurrent.futures
import datetime
import hashlib
import html
import io
import os
import json
import pathlib
import re
import shutil
import urllib.parse
import jinja2
from markupsafe import Markup
import buildcache
from fast_blurhash import (
    encode_blurhash_file,
    blurhash_to_data_url,
    get_blurhash_and_data_url,
    get_data_url_for_file,
    get_file_content_hash,
)
import model
from config import (
    ARCHIVE,
    ARCHIVE_RAW,
    ARCHIVE_REF,
    ARCHIVIST,
    FORUM,
    MONTH_ABBR,
    OUT,
    SITE_COMMIT,
    TODAY,
)
from model import (
    BADGED_ROLES,
    board_date,
    visits_known,
    ROLES_NOW,
    ROLE_LABEL,
    RUN_BY_ID,
    authors,
    canon,
    cat_label,
    contrib_tier,
    points_of,
    medals_of,
    credited,
    eff_state,
    experts_reg,
    games,
    groups,
    groups_of,
    is_member,
    is_ranked,
    is_unclassified,
    is_unverified,
    metric_value,
    moved_game_keys,
    nlikes,
    nvisits,
    points,
    profile_slug,
    roles_of,
    run_metric_defs,
    run_seconds,
    runs,
    scopes_over,
    systems,
    withdrawn_runs,
)

def role_badges(name):
    """What a member is, as chips, in as few words as the truth allows.

    Steering Committee, Expert, and the earned Contributor badge.
    Expert says 'Expert' and stops: it used to name the scope, which reads
    well for one game and falls apart for the real case, since scopes need
    not be related, so the chip either lies by naming one of them or turns
    into a list. Contributor is earned rather than granted, by the first
    tAr point. No Founder or Moderator chip.
    """
    # one chip per role, not per scope: three expert scopes is still one Expert
    held = {role for role, scope in roles_of(name)}
    out = [f'<span class="rolechip role-{role}">{ROLE_LABEL[role]}</span>'
           for role in BADGED_ROLES if role in held]
    tier = contrib_tier(points_of(name))
    if tier:
        out.append(f'<span class="rolechip role-contrib {tier[1]}" '
                   f'title="{esc(tier[0])}: has earned tAr points here">'
                   f'{esc(tier[0])}</span>')
    return ''.join(out)

def group_chip(game_key, rel='../../'):
    """The 'part of' line shown on a game's page."""
    mine = groups_of(game_key)
    if not mine:
        return ''
    links = ', '.join(f'<a href="{rel}groups/{gr["key"]}/">{esc(gr["title"])}</a>'
                      for gr in mine)
    return f'<p class="grpline">Part of {links}</p>'

def scope_badge(label, users, rel):
    """A segmented pill badge for an expert tier: scope label prefix in one
    color segment, list of experts in a second segment."""
    dot = '<span class="u-sep">·</span>'
    chips = ''.join(
        f'<span class="u-item">{member_chip(u, rel)}{dot if i < len(users) - 1 else ""}</span>'
        for i, u in enumerate(users))
    return (f'<span class="scopebadge">'
            f'<span class="scopetag">{esc(label)}</span>'
            f'<span class="scopeusers">{chips}</span>'
            f'</span>')

def expert_line(game_key, rel):
    """Who speaks for this game, closest scope first: its own experts (Game),
    then its group's (Group), then its system's (System), followed by a quiet
    count of site-wide experts. No line renders when nobody holds a game, group,
    or system scope."""
    own = sorted({e['user'] for e in experts_reg if e['scope'] == game_key},
                 key=str.lower)
    group_scopes = {'group:' + gr['key'] for gr in groups
                    if game_key in gr.get('games', [])}
    shown = {u.lower() for u in own}
    grp = sorted({e['user'] for e in experts_reg if e['scope'] in group_scopes
                  and e['user'].lower() not in shown}, key=str.lower)
    shown |= {u.lower() for u in grp}
    sys_scope = game_key.split('/')[0]
    sysexp = sorted({e['user'] for e in experts_reg if e['scope'] == sys_scope
                     and e['user'].lower() not in shown}, key=str.lower)
    shown |= {u.lower() for u in sysexp}
    site = sorted({e['user'] for e in experts_reg if e['scope'] == 'site'
                   and e['user'].lower() not in shown}, key=str.lower)
    if not own and not grp and not sysexp:
        return ''
    parts = []
    if own:
        parts.append(scope_badge('Game', own, rel))
    if grp:
        parts.append(scope_badge('Group', grp, rel))
    if sysexp:
        parts.append(scope_badge('System', sysexp, rel))
    tail = (f' <span class="actmeta scopetail" title="{esc(", ".join(site))}">'
            f'+{len(site)} site-wide</span>' if site else '')
    return (f'<p class="authline authline-experts">'
            f'<span class="exp-label">Experts:</span>'
            f'<span class="scopegrid">{" ".join(parts)}{tail}</span>'
            f'</p>')

def esc(s): return html.escape(str(s), quote=True)


def format_date(s):
    """Standardized military date: DD-Mmm-YYYY (e.g. 15-Sep-2026)."""
    if not s:
        return ''
    s = str(s).strip()
    if 'T' in s:
        s = s.split('T')[0]
    if ' ' in s:
        s = s.split(' ')[0]
    parts = s.split('-')
    if len(parts) == 3 and len(parts[0]) == 4:
        try:
            m_idx = int(parts[1]) - 1
            if 0 <= m_idx < 12:
                day_digits = ''.join(c for c in parts[2] if c.isdigit())
                if day_digits:
                    day = str(int(day_digits)).zfill(2)
                    return f'{day}-{MONTH_ABBR[m_idx]}-{parts[0]}'
        except (ValueError, IndexError):
            pass
    return s


def moment(s):
    """A stamp for log rows: the day, and the clock when the record carries
    one ('20-Aug-2026 14:32:07', UTC). Day-only records show the day alone."""
    s = str(s or '').strip()
    if 'T' in s:
        d, t = s.split('T', 1)
        t_clean = t.rstrip('Z')
        return f'{format_date(d[:10])} {t_clean[:8]}'
    if ' ' in s:
        d, t = s.split(' ', 1)
        return f'{format_date(d[:10])} {t[:8]}'
    return format_date(s[:10])

MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
          'August', 'September', 'October', 'November', 'December']

def release_text(released):
    """A release date as people say it, at the precision the record has:
    '1989', 'March 1989' or '3 March 1989'."""
    parts = (released or '').split('-')
    if not parts[0]:
        return ''
    if len(parts) == 1:
        return parts[0]
    try:
        mi = int(parts[1])
        month = MONTHS[mi - 1] if 1 <= mi <= 12 else parts[1]
        if len(parts) == 2:
            return f'{month} {parts[0]}'
        return f'{int(parts[2])} {month} {parts[0]}'
    except (ValueError, IndexError):
        return released or ''

def clock(frames, fps):
    total = frames / fps
    ms = int(round((total % 1) * 1000))
    s = int(total) % 60
    m = int(total) // 60 % 60
    h = int(total) // 3600
    body = f'{m:02d}:{s:02d}.{ms:03d}'
    return (f'{h}:' + body) if h else body

# the metrics editor skeleton the creation pages and the game editor share;
# app.js (initMetricsEd) builds the rows and keeps the hidden input as JSON
METRICS_ED = '''<div class="metricsbox metriced">
  <h4 class="medtitle">Metrics</h4>
  <p class="rules fullw medhint">Ranks by up to 4 metrics, in tie-break order, the first shown where a time shows; leave empty for classic: real time, lower wins. A metric named Time is the run's classic time, stated by the author (importable from the movie or the encode on demand). Tick No metric for a purely artistic category that still requires verification and ranks by stars alone.</p>
  <label class="check med-none-wrap"><input type="checkbox" class="med-none"> No metric (artistic: ranked by ★ stars only)</label>
  <div class="mrows"></div>
  <div class="medbtns">
    <button type="button" class="btn quiet med-add">+ Add a metric</button>
  </div>
  <input type="hidden" name="metrics">
</div>'''

def sec_clock(s):
    if s is None:
        return '—'
    ms = int(round((s % 1) * 1000))
    body = f'{int(s) // 60 % 60:02d}:{int(s) % 60:02d}.{ms:03d}'
    return f'{int(s) // 3600}:{body}' if s >= 3600 else body

def run_clock(r):
    return sec_clock(run_seconds(r))

def fmt_metric(v, mdef):
    """One metric value for display: a clock for time-typed metrics, a
    unit-suffixed number otherwise, the dash when nothing is stated."""
    if v is None:
        return '—'
    if mdef['type'] == 'time':
        return sec_clock(v)
    n = f'{v:,.3f}'.rstrip('0').rstrip('.')
    unit = mdef.get('unit')
    return f'{n}<span class="u"> {esc(unit)}</span>' if unit else n

def primary_metric_html(r):
    """The run's primary metric, rendered: what the coalesced browse column,
    thumbnail badges and leaderboards lead with."""
    mdefs = run_metric_defs(r)
    if not mdefs:
        return '—'
    m = mdefs[0]
    return fmt_metric(metric_value(r, m), m)

def primary_metric_text(r):
    """Same, plain text (thumbnail badges, meta descriptions)."""
    mdefs = run_metric_defs(r)
    if not mdefs:
        return '—'
    m = mdefs[0]
    v = metric_value(r, m)
    if v is None:
        return '—'
    if m['type'] == 'time':
        return sec_clock(v)
    n = f'{v:,.3f}'.rstrip('0').rstrip('.')
    return f'{n} {m["unit"]}' if m.get('unit') else n

EYE_ICON = ('<svg class="eyeic" viewBox="0 0 24 24" aria-hidden="true">'
            '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6z"/>'
            '<circle cx="12" cy="12" r="2.6"/></svg>')

# the home page's other counters, drawn like the eye: a frame-advance mark
# for runs, a pad for games, a chip for systems, a head for authors
def _stat_icon(paths):
    return f'<svg class="static" viewBox="0 0 24 24" aria-hidden="true">{paths}</svg>'
RUNS_ICON = _stat_icon('<path d="M5 5l10 7-10 7z"/><path d="M19 5v14"/>')
GAMES_ICON = _stat_icon('<rect x="2" y="7" width="20" height="11" rx="5"/>'
                        '<path d="M7 10.5v4M5 12.5h4"/>'
                        '<circle cx="16" cy="11" r="0.8"/><circle cx="18" cy="14" r="0.8"/>')
SYSTEMS_ICON = _stat_icon('<rect x="6" y="6" width="12" height="12" rx="2"/>'
                          '<path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>')
AUTHORS_ICON = _stat_icon('<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-7 8-7s8 3 8 7"/>')

def card_views(n, show_unknown=False):
    """The little eye a card carries. Home shelves keep its place when host
    visit state is absent, marking the count unknown instead of claiming 0."""
    if not visits_known and not show_unknown:
        return ''
    eye = ('<svg class="eyeic" viewBox="0 0 24 24" aria-hidden="true">'
           '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6z"/>'
           '<circle cx="12" cy="12" r="2.6"/></svg>')
    if not visits_known:
        return ('<span class="cview" title="Views" '
                'aria-label="Views, count unknown">' + eye + '—</span>')
    return '<span class="cview" title="number of visits">' + eye + f'{n:,}</span>'

def chip_views(n):
    """The eye as a heading chip: cumulative visits for a band of games.
    Same rule as card_views: no host state, no chip."""
    if not visits_known:
        return ''
    return ('<span class="chip viewchip" title="number of visits">'
            '<svg class="eyeic" viewBox="0 0 24 24" aria-hidden="true">'
            '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6z"/>'
            '<circle cx="12" cy="12" r="2.6"/></svg> '
            + f'{n:,}</span>')


def run_date_cell(r):
    """The run's primary date on a board: the completion date the authors
    stated when they stated one, the submission day otherwise. A future
    history tab wants the same rule."""
    d = board_date(r)
    formatted = format_date(d)
    if (r.get('completed') or '').strip():
        return f'<td data-sort="{esc(d)}" title="completion date">{esc(formatted)}</td>'
    return f'<td data-sort="{esc(d)}" title="submission date">{esc(formatted)}</td>'

def frames_html(r):
    """The frames cell: a count for a movie, a dash for a video-only run,
    which has no frames because it has no input."""
    if r.get('videoOnly'):
        return '<span class="u" title="video-only: no input movie">video</span>'
    if not r['movie'].get('frames'):
        return '<span class="u" title="the movie format could not be read; time as stated">—</span>'
    return f'<b>{r["movie"]["frames"]:,}</b><span class="u">f</span>'

import markup  # noqa: E402  (config put archivist/ on the path)
import notes_upgrade  # noqa: E402
import providers  # noqa: E402
import wikitext  # noqa: E402

def wiki_html(text, rel='../../'):
    """The published rendering: the shared dialect with this site's
    cross-references resolved against the archive."""
    return wikitext.wiki_html(text, refs=lambda s: resolve_refs(s, rel))

_ACTIVE_RUN_REFS = None
_ACTIVE_USER_REFS = None
_RUN_REF_SIG_CACHE = {}


def run_ref_sig(rid):
    """Exact signature of what run_ref_html renders for `rid`."""
    sig = _RUN_REF_SIG_CACHE.get(rid)
    if sig is not None:
        return sig
    r = RUN_BY_ID.get(rid)
    if not r:
        sig = None
    else:
        bh, durl = _thumb_bh_durl(r)
        sig = buildcache.fp_hash([
            r['_game']['title'],
            cat_label(r),
            primary_metric_text(r),
            authors_text(r),
            thumb_url(r),
            bh,
            durl,
        ])
    _RUN_REF_SIG_CACHE[rid] = sig
    return sig


def user_ref_sig(name):
    key = name.strip()
    mem = is_member(key)
    return [mem, profile_slug(key) if mem else '']


def run_ref_html(number, rel):
    """A run written about in text: game · category in time by authors, with a
    hover thumbnail; None when the archive has no such run."""
    rid = 'M' + str(number)
    if _ACTIVE_RUN_REFS is not None:
        _ACTIVE_RUN_REFS.append(rid)
    r = RUN_BY_ID.get(rid)
    if not r:
        return None
    pm = primary_metric_text(r)
    label = (f"{r['_game']['title']} · {cat_label(r)}"
             + (f' in {pm}' if pm != '—' else '')
             + f' by {authors_text(r)}')
    tu = thumb_url(r)
    bh, durl = _thumb_bh_durl(r)
    bh_attr = f' data-blurhash="{esc(bh)}"' if bh else ''
    style_attr = (f' style="background-image:url(&#39;{esc(durl)}&#39;);background-size:cover;"'
                  if bh and durl and durl.startswith('data:image/') else '')
    card = (f'<span class="refcard"{style_attr}><img{bh_attr} src="{esc(tu)}" loading="lazy" alt="" onload="this.classList.add(&#39;blurhash-loaded&#39;)"></span>'
            if tu else '')
    return f'<a class="runref" href="{rel}runs/{rid}/">{html.escape(label)}{card}</a>'

def user_ref_html(name, rel, label=None):
    """A member written about in text: their profile when they have one."""
    name = name.strip()
    if _ACTIVE_USER_REFS is not None:
        _ACTIVE_USER_REFS.append(name)
    shown = html.escape(label or name)
    if is_member(name):
        return f'<a class="au" href="{rel}authors/{profile_slug(name)}/">{shown}</a>'
    return f'<span class="au">{shown}</span>'

class SiteRefs:
    """The references of the current language, resolved against the archive."""

    def __init__(self, rel):
        self.rel = rel

    def run(self, number, label):
        found = run_ref_html(number, self.rel)
        if found is not None and not label:
            return found
        if found is not None or RUN_BY_ID.get('M' + str(number)):
            return f'<a class="runref" href="{self.rel}runs/M{number}/">{html.escape(label or "M" + str(number))}</a>'
        return None

    def user(self, name, label):
        return user_ref_html(name, self.rel, label)

def run_attachments(r):
    """Map attachment filenames to their raw archive URLs for notes linking."""
    atts = r.get('attachments') or []
    if not atts or not r.get('_game'):
        return None
    base = f'{ARCHIVE_RAW}/games/{r["_game"]["key"]}/runs/{r["id"]}'
    return {a['file'].split('/')[-1]: f'{base}/{a["file"]}'
            for a in atts if a.get('file')}

def notes_html(r, rel='../../'):
    """A run's notes as published: in the language the run's flag names. The
    archive's own header (an import's disclaimer, the leading quote block) is
    not the author's text and is left out of both."""
    global _ACTIVE_RUN_REFS, _ACTIVE_USER_REFS
    text = r.get('_notes', '')
    legacy = notes_upgrade.is_legacy(r)
    atts = run_attachments(r)
    notes_oid = (buildcache.blob_oid(r['_dir'] / 'notes.md')
                 if '_dir' in r else None) or hashlib.sha1(text.encode('utf-8')).hexdigest()
    ckey = buildcache.fp_hash([
        buildcache.code_fp(), rel, legacy, notes_oid,
        sorted(atts.items()) if atts else None,
    ])
    hit = buildcache.notes_cache_get(ckey, run_ref_sig, user_ref_sig)
    if hit is not None:
        html_out, rids = hit
        if _ACTIVE_RUN_REFS is not None and rids:
            _ACTIVE_RUN_REFS.extend(rids)
        return html_out

    prev_rr, prev_ur = _ACTIVE_RUN_REFS, _ACTIVE_USER_REFS
    rr_list, ur_list = [], []
    _ACTIVE_RUN_REFS, _ACTIVE_USER_REFS = rr_list, ur_list
    try:
        if legacy:
            html_out = wiki_html(re.sub(r'^>.*$', '', text, flags=re.M), rel)
        else:
            lines = text.split('\n')
            n = 0
            while n < len(lines) and lines[n].startswith('>'):
                n += 1
            html_out = markup.render('\n'.join(lines[n:]), refs=SiteRefs(rel),
                                     attachments=atts)
    finally:
        _ACTIVE_RUN_REFS, _ACTIVE_USER_REFS = prev_rr, prev_ur

    uniq_rr = sorted(set(rr_list))
    uniq_ur = sorted(set(ur_list))
    if _ACTIVE_RUN_REFS is not None and uniq_rr:
        _ACTIVE_RUN_REFS.extend(uniq_rr)
    if _ACTIVE_USER_REFS is not None and uniq_ur:
        _ACTIVE_USER_REFS.extend(uniq_ur)
    buildcache.notes_cache_put(
        ckey, html_out,
        [[rid, run_ref_sig(rid)] for rid in uniq_rr],
        [[u, user_ref_sig(u)] for u in uniq_ur],
    )
    return html_out

def md_html(text):
    """Rules and act notes: the current language, references resolved from
    the site root (these render at several depths)."""
    return markup.render(text, refs=SiteRefs('/'))

def resolve_refs(s, rel):
    """Cross-references in the legacy dialect: [M100001] or [6012M] resolve
    to a rich run link (game · category in time by authors) with a hover
    thumbnail; unknown ones and [1234S] submissions link out; [user:Name]
    links the profile."""
    def run_link(m, tasv_fallback):
        found = run_ref_html(m.group(1), rel)
        if found is not None:
            return found
        if tasv_fallback:
            return (f'<a class="runref ext" href="https://tasvideos.org/{m.group(1)}M">'
                    f'{m.group(1)}M (TASVideos)</a>')
        return m.group(0)
    s = re.sub(r'\[M([0-9]+)\]', lambda m: run_link(m, False), s)
    s = re.sub(r'\[([0-9]+)M\]', lambda m: run_link(m, True), s)
    s = re.sub(r'\[([0-9]+)S\]',
               r'<a class="runref ext" href="https://tasvideos.org/\1S">\1S (TASVideos submission)</a>', s)
    # the same refs written with their own label: [10255S|GTA2 movies]
    s = re.sub(r'\[([0-9]+[SM])\|([^\]]+)\]',
               r'<a class="runref ext" href="https://tasvideos.org/\1">\2</a>', s)
    s = re.sub(r'\[user:([A-Za-z0-9. _-]{2,40})\]', lambda m: user_ref_html(m.group(1), rel), s)
    return s

def inline(s, rel='../../'):
    return wikitext.inline(s, refs=lambda t: resolve_refs(t, rel))

def derived_tip(r):
    """Single-line hover preview of a run's derivative-work attribution."""
    df = (r.get('derivedFrom') or '').strip()
    if not df:
        return ''
    tip = ' '.join(df.split())
    return (tip[:177] + '…') if len(tip) > 180 else tip

def authors_text(r):
    """Plain-text byline for cards, SEO, alt text, and run references."""
    who = ', '.join(a['user'] for a in r['authors'])
    return f'{who} and others' if r.get('derivedFrom') else who

def authors_html(r, rel):
    """Author chips separated by middots, appending 'and others' with a
    hover tooltip naming the derivative attribution when derivedFrom is set."""
    out = ' · '.join(author_chip(a['user'], rel) for a in r['authors'])
    tip = derived_tip(r)
    if tip:
        out += f' <span class="au-others" title="{esc(tip)}">and others</span>'
    return out

def author_chip(name, rel):
    """A credit. Members link to their profile; everyone else is their name,
    exactly as the run spells it, and nothing else. Nobody gets a page here
    they never asked for."""
    if is_member(name):
        cur = authors[canon(name)]['username']
        return f'<a class="au" href="{rel}authors/{esc(profile_slug(cur))}/">{esc(name)}</a>'
    return f'<span class="au">{esc(name)}</span>'

def member_chip(name, rel):
    """A community member acting on a run (reproducer/verifier)."""
    a = authors.get(canon(name))
    if a and a.get('claimed'):
        return f'<a class="au" href="{rel}authors/{esc(profile_slug(a["username"]))}/">{esc(name)}</a>'
    return f'<span class="au">{esc(name)}</span>'

CW_LABELS = {'mature-violence': 'Mature / violent content',
             'sexual': 'Sexual content',
             'photosensitivity': 'Photosensitivity warning: flashing lights',
             'strong-language': 'Strong language'}

SHIPPED_THUMBS = {}      # run id -> the file name we serve it under
SHIPPED_ALT_THUMBS = {}  # (run id, an alternate encode's thumbnail) -> the file name we serve it under

SHIPPED_GAME_THUMBS = {} # game key -> the expert-set game face, if any
SHIPPED_CARD_THUMBS = {} # shipped thumb filename -> 480x270 WebP filename (c-<stem>.webp)

SHIPPED_SHOTS = {}       # (run id, screenshot path) -> the file name we serve

def _contained_file(base_dir, rel_path, rel_arch=None):
    """Resolve rel_path inside base_dir, returning None on traversal or missing file."""
    if not rel_path or '\x00' in str(rel_path):
        return None
    rp = str(rel_path)
    # Fast path on clean git snapshots: git ls-tree already proved the exact
    # archive-relative path is a tracked blob inside base_dir (still reject
    # traversal segments or leading slashes).
    if (rel_arch and not rp.startswith(('/', '\\')) and '..' not in pathlib.PurePosixPath(rp).parts
            and buildcache.has_clean_blob(rel_arch)):
        return base_dir / rp
    try:
        base = base_dir.resolve()
        src = (base / rp).resolve()
        if not src.is_relative_to(base) or not src.is_file():
            return None
        return src
    except (OSError, ValueError):
        return None


def shot_url(r, rel_path):
    """A reproduction proof, served by us.

    Same reason as the thumbnails: these are images a page loads, and raw
    .githubusercontent is not something to load images from.
    """
    key = (r['id'], rel_path)
    if key in SHIPPED_SHOTS:
        return f'/shots/{SHIPPED_SHOTS[key]}'
    src = _contained_file(r['_dir'], rel_path)
    if src is None:
        return f'{ARCHIVE_RAW}/games/{r["_game"]["key"]}/runs/{r["id"]}/{urllib.parse.quote(str(rel_path), safe="/")}'
    safe = re.sub(r'[^A-Za-z0-9._-]+', '-', rel_path)
    name = f'{r["id"]}-{safe}'
    buildcache.link_or_copy_media(src, OUT / 'shots' / name, profile='shot')
    SHIPPED_SHOTS[key] = name
    return f'/shots/{name}'

def ship_thumbnails():
    """Ship every run thumbnail, alternate encode thumbnail, game face, and
    reproduction screenshot into the build (hardlinked from immutable cache
    when available, otherwise deterministically optimized/copied in parallel),
    along with cached 480x270 WebP card variants for fast shelf/grid loading.
    Upfront shot shipping keeps shot_url() pure so incremental builds can
    hardlink unchanged run pages."""
    dest = OUT / 'thumbs'
    dest.mkdir(parents=True, exist_ok=True)
    media_jobs = []
    webp_jobs = []
    seen_webp = set()

    def _queue_media(src, dst_path, rel_arch, profile):
        linked, cache_name = buildcache.try_link_media(src, dst_path, rel_arch, profile=profile)
        if not linked:
            media_jobs.append((src, dst_path, cache_name, profile))

    def _queue_webp(src, shipped_name, rel_arch):
        if shipped_name in seen_webp:
            return
        seen_webp.add(shipped_name)
        webp_name = f'c-{pathlib.Path(shipped_name).stem}.webp'
        webp_dst = dest / webp_name
        linked, cache_key = buildcache.try_link_card_webp(src, webp_dst, rel_arch)
        if linked:
            SHIPPED_CARD_THUMBS[shipped_name] = webp_name
        else:
            webp_jobs.append((src, webp_dst, cache_key, shipped_name, webp_name))

    for r in runs:
        t = r.get('thumbnail')
        if not t:
            continue
        rel_arch = f'games/{r["_game"]["key"]}/runs/{r["id"]}/{t}'
        src = _contained_file(r['_dir'], t, rel_arch)
        if src is None:
            continue
        name = f"{r['id']}{pathlib.Path(t).suffix.lower()}"
        _queue_media(src, dest / name, rel_arch, 'thumb')
        SHIPPED_THUMBS[r['id']] = name
        _queue_webp(src, name, rel_arch)
    # the selector thumbnails of a run's alternate encodes, beside the run's own
    for r in runs:
        for enc in (r.get('encodes') or [])[1:]:
            t = enc.get('thumbnail') if isinstance(enc, dict) else None
            if not t or pathlib.PurePosixPath(t).name != t:
                continue
            rel_arch = f'games/{r["_game"]["key"]}/runs/{r["id"]}/{t}'
            src = _contained_file(r['_dir'], t, rel_arch)
            if src is None:
                continue
            name = f"{r['id']}-{t.lower()}"
            _queue_media(src, dest / name, rel_arch, 'thumb')
            SHIPPED_ALT_THUMBS[(r['id'], t)] = name
            _queue_webp(src, name, rel_arch)
    # a game an expert gave its own face to
    for g_ in games.values():
        t = g_.get('thumbnail')
        if not t:
            continue
        rel_arch = f'games/{g_["key"]}/{t}'
        src = _contained_file(ARCHIVE / 'games' / g_['key'], t, rel_arch)
        if src is None:
            continue
        name = f"g-{g_['key'].replace('/', '-')}{pathlib.Path(t).suffix.lower()}"
        _queue_media(src, dest / name, rel_arch, 'thumb')
        SHIPPED_GAME_THUMBS[g_['key']] = name
        _queue_webp(src, name, rel_arch)

    # proof screenshots for non-imported runs (live and invalidated), upfront
    shots_dest = OUT / 'shots'
    for r in runs:
        if r.get('status', {}).get('reproduced') == 'imported':
            continue
        for act in r.get('reproductions', []):
            rel_path = act.get('screenshot')
            if not rel_path:
                continue
            key = (r['id'], rel_path)
            if key in SHIPPED_SHOTS:
                continue
            rel_arch = f'games/{r["_game"]["key"]}/runs/{r["id"]}/{rel_path}'
            src = _contained_file(r['_dir'], rel_path, rel_arch)
            if src is None:
                continue
            safe = re.sub(r'[^A-Za-z0-9._-]+', '-', rel_path)
            name = f'{r["id"]}-{safe}'
            _queue_media(src, shots_dest / name, rel_arch, 'shot')
            SHIPPED_SHOTS[key] = name

    # Deduplicate identical cache keys within the batch so duplicate thumbnails
    # encode once and hardlink to every extra destination cleanly.
    unique_media, dup_media = [], []
    seen_media_keys = set()
    for job in media_jobs:
        ckey = job[2]
        if ckey and ckey in seen_media_keys:
            dup_media.append(job)
        else:
            if ckey:
                seen_media_keys.add(ckey)
            unique_media.append(job)

    unique_webp, dup_webp = [], []
    seen_webp_keys = set()
    for job in webp_jobs:
        ckey = job[2]
        if ckey and ckey in seen_webp_keys:
            dup_webp.append(job)
        else:
            if ckey:
                seen_webp_keys.add(ckey)
            unique_webp.append(job)

    total_jobs = len(unique_media) + len(unique_webp)
    if total_jobs:
        if total_jobs <= 2:
            for src, dst_path, cache_name, profile in unique_media:
                buildcache.write_optimized_media(src, dst_path, cache_name, profile=profile)
            for src, webp_dst, cache_key, shipped_name, webp_name in unique_webp:
                if buildcache.write_card_webp(src, webp_dst, cache_key):
                    SHIPPED_CARD_THUMBS[shipped_name] = webp_name
        else:
            workers = min(8, os.cpu_count() or 4)
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                mfuts = [
                    pool.submit(buildcache.write_optimized_media, src, dst_path, cache_name, profile)
                    for src, dst_path, cache_name, profile in unique_media
                ]
                wfuts = [
                    (pool.submit(buildcache.write_card_webp, src, webp_dst, cache_key),
                     shipped_name, webp_name)
                    for src, webp_dst, cache_key, shipped_name, webp_name in unique_webp
                ]
                for fut in mfuts:
                    fut.result()
                for fut, shipped_name, webp_name in wfuts:
                    if fut.result():
                        SHIPPED_CARD_THUMBS[shipped_name] = webp_name
        # Hardlink any duplicate OIDs from the freshly populated cache.
        for src, dst_path, cache_name, profile in dup_media:
            linked, _ = buildcache.try_link_media(src, dst_path, None, profile=profile)
            if not linked:
                buildcache.write_optimized_media(src, dst_path, cache_name, profile=profile)
        for src, webp_dst, cache_key, shipped_name, webp_name in dup_webp:
            linked, _ = buildcache.try_link_card_webp(src, webp_dst)
            if linked or buildcache.write_card_webp(src, webp_dst, cache_key):
                SHIPPED_CARD_THUMBS[shipped_name] = webp_name
        if unique_webp:
            buildcache.record_webp_misses(len(unique_webp))

def main_alternate(r):
    """The alternate encode marked main, when the page can show it: on a
    platform we know, with its thumbnail on disk. None leaves the
    verification encode (the first) the main one, as it is by default.

    The main encode is the one the run page opens on, and its thumbnail
    stands for the run everywhere (cards, walls, page previews); the
    verification encode stays first in the record and is the one verifiers
    judge. Worked out once per run.
    """
    if '_main_alt' not in r:
        found = None
        for enc in (r.get('encodes') or [])[1:]:
            if not isinstance(enc, dict) or enc.get('main') is not True:
                continue
            t = enc.get('thumbnail')
            if (isinstance(t, str) and pathlib.PurePosixPath(t).name == t and '_dir' in r
                    and (r['_dir'] / t).is_file() and providers.resolve(enc.get('url', ''))):
                found = enc
            break
        r['_main_alt'] = found
    return r['_main_alt']

def face_file(r):
    """The file of the run's folder whose picture stands for the run: the
    main alternate's thumbnail, or the run's own (the verification
    encode's)."""
    enc = main_alternate(r)
    return enc['thumbnail'] if enc else r.get('thumbnail')

def run_encodes(r):
    """The encodes a run page can play, the main one first.

    The first encode is the verification encode, the one verifiers judge,
    and the main one unless an alternate is marked main: the page opens on
    the main one and its thumbnail stands for the run. The rest follow in
    the order the record keeps, each an alternate under the title and
    description its author gave it and a thumbnail of its own. An encode on
    no platform we know cannot be embedded and is left out; an alternate
    that came with no title (an imported run's second link) is named for
    what it is.
    """
    main_alt = main_alternate(r)
    listed = []
    for n, enc in enumerate(r.get('encodes') or []):
        provider = providers.resolve(enc.get('url', '')) if isinstance(enc, dict) else None
        if not provider:
            continue
        verify = n == 0
        shipped = SHIPPED_ALT_THUMBS.get((r['id'], enc.get('thumbnail')))
        listed.append({
            'url': enc['url'], 'embed': provider['embed'], 'name': provider['name'],
            'main': enc is main_alt if main_alt else verify,
            'verify': verify,
            'title': 'Verification encode' if verify else (enc.get('title') or 'Alternate encode'),
            'description': '' if verify else (enc.get('description') or ''),
            'thumb': own_thumb_url(r) if verify else (f'/thumbs/{shipped}' if shipped else None),
        })
    # the main one first; the others keep their order
    listed.sort(key=lambda e: not e['main'])
    return listed

def own_thumb_url(r):
    """The run's own thumbnail: a frame of the verification encode."""
    t = r.get('thumbnail')
    if not t:
        return None
    # root-relative: the same string works from a page at any depth, and the
    # site is always served from the root of its domain
    shipped = SHIPPED_THUMBS.get(r['id'])
    if shipped:
        return f'/thumbs/{shipped}'
    return f'{ARCHIVE_RAW}/games/{r["_game"]["key"]}/runs/{r["id"]}/{t}'

def thumb_url(r):
    """The picture that stands for the run: a frame of its main encode."""
    enc = main_alternate(r)
    if enc:
        shipped = SHIPPED_ALT_THUMBS.get((r['id'], enc['thumbnail']))
        if shipped:
            return f'/thumbs/{shipped}'
        return f'{ARCHIVE_RAW}/games/{r["_game"]["key"]}/runs/{r["id"]}/{enc["thumbnail"]}'
    return own_thumb_url(r)

_BH_FILE_CACHE = {}    # str(path) -> (bh, durl)
_RUN_BH_CACHE = {}     # run_id -> (bh, durl)
_GAME_BH_CACHE = {}    # game_key -> (bh, durl)


def _img_bh_durl(src):
    pstr = str(src)
    cached = _BH_FILE_CACHE.get(pstr)
    if cached is not None:
        return cached
    oid, chash_hint = buildcache.chash_for_path(src)
    if chash_hint is None and not src.is_file():
        res = (None, None)
        _BH_FILE_CACHE[pstr] = res
        return res
    bh, durl, chash = get_blurhash_and_data_url(src, chash_hint=chash_hint)
    if oid and chash:
        buildcache.remember_chash(oid, chash)
    res = (bh, durl)
    _BH_FILE_CACHE[pstr] = res
    return res


def _thumb_bh_durl(r):
    rid = r.get('id')
    if rid is not None and rid in _RUN_BH_CACHE:
        return _RUN_BH_CACHE[rid]
    t = face_file(r)
    if not t or '_dir' not in r:
        res = (None, None)
    else:
        res = _img_bh_durl(r['_dir'] / t)
    if rid is not None:
        _RUN_BH_CACHE[rid] = res
    return res


def _game_bh_durl(g):
    gk = g.get('key')
    if gk is not None and gk in _GAME_BH_CACHE:
        return _GAME_BH_CACHE[gk]
    res = (None, None)
    t = g.get('thumbnail')
    if t:
        bh, durl = _img_bh_durl(ARCHIVE / 'games' / g['key'] / t)
        if bh or durl:
            res = (bh, durl)
    if res == (None, None):
        for r in g.get('runs', []):
            if r.get('thumbnail'):
                bh, durl = _thumb_bh_durl(r)
                if bh or durl:
                    res = (bh, durl)
                    break
    if gk is not None:
        _GAME_BH_CACHE[gk] = res
    return res


def thumb_blurhash(r):
    """Return Blurhash string for the picture that stands for a run, or None."""
    return _thumb_bh_durl(r)[0]

def game_blurhash(g):
    """Return Blurhash string for a game's thumbnail face, falling back to newest run."""
    return _game_bh_durl(g)[0]

def shot_blurhash(r, rel_path):
    """Return Blurhash string for a proof screenshot, or None."""
    if '_dir' not in r:
        return None
    return _img_bh_durl(r['_dir'] / rel_path)[0]

def thumb_data_url(r):
    """Return data URL (16x9 WebP LQIP) decoded from run thumbnail Blurhash, or None."""
    return _thumb_bh_durl(r)[1]

def game_data_url(g):
    """Return data URL (16x9 WebP LQIP) decoded from game face Blurhash, or None."""
    return _game_bh_durl(g)[1]

def shot_data_url(r, rel_path):
    """Return data URL decoded from screenshot Blurhash, or None."""
    if '_dir' not in r:
        return None
    return _img_bh_durl(r['_dir'] / rel_path)[1]

def thumb_alt(r):
    """What the thumbnail is, for image search and screen readers."""
    g = r['_game']
    return f'{g["title"]} ({g["system"].upper()}) TAS by {authors_text(r)}'

def card_thumb_webp(r):
    """Root-relative URL of the 480x270 WebP card thumbnail for a run, if built."""
    enc = main_alternate(r)
    shipped = (SHIPPED_ALT_THUMBS.get((r['id'], enc['thumbnail'])) if enc
               else SHIPPED_THUMBS.get(r['id']))
    webp = SHIPPED_CARD_THUMBS.get(shipped) if shipped else None
    return f'/thumbs/{webp}' if webp else None

def game_card_webp(g):
    """Root-relative URL of the 480x270 WebP card thumbnail for a game face, if built."""
    shipped = SHIPPED_GAME_THUMBS.get(g['key'])
    webp = SHIPPED_CARD_THUMBS.get(shipped) if shipped else None
    return f'/thumbs/{webp}' if webp else None

def thumb_html(r, dur='', eager=False):
    """Card thumbnail: the frame derived from the encode, with the system code
    beneath as the fallback while it loads (or for runs still missing one).
    Uses a 480x270 WebP <source> inside <picture> with the original frame as
    fallback. Sexual-content flags blur it behind the 18+ gate."""
    tu = thumb_url(r)
    wu = card_thumb_webp(r)
    nsfw = 'sexual' in r.get('contentWarnings', [])
    bh, durl = _thumb_bh_durl(r)
    bh_attr = f' data-blurhash="{esc(bh)}"' if bh else ''
    style_attr = (f' style="background-image:url(&#39;{esc(durl)}&#39;);background-size:cover;"'
                  if bh and durl and durl.startswith('data:image/') else '')
    load_attrs = 'loading="eager" fetchpriority="high"' if eager else 'loading="lazy"'
    if tu:
        img = (f'<img class="{"nsfwblur" if nsfw else ""}"{bh_attr} src="{esc(tu)}" '
               f'alt="{esc(thumb_alt(r))}" width="480" height="270" decoding="async" '
               f'{load_attrs} onload="this.classList.add(&#39;blurhash-loaded&#39;)">')
        media = (f'<picture><source srcset="{esc(wu)}" type="image/webp">{img}</picture>'
                 if wu else img)
    else:
        media = ''
    badge = '<span class="nsfw18">18+</span>' if nsfw else ''
    return (f'<span class="thumb"{style_attr}><span class="sys">{esc(r["_game"]["system"].upper())}</span>'
            f'{media}{badge}{dur}</span>')

FULL_TICK = '<span class="tick full" title="Verified: a member confirmed the goal is met">✓</span>'

NONE_TICK = '<span class="tick none" title="Not yet: this run is pending">—</span>'

FAIL_TICK = '<span class="tick fail" title="Unverified: failed expert verification">✗</span>'

def tick(state):
    # an import is verified, full stop: where it was verified is the run
    # page's Status box to tell, not a badge (stored enum stays 'imported')
    if state in ('imported', 'community', 'verified'): return FULL_TICK
    if state == 'unverified': return FAIL_TICK
    return NONE_TICK

def state_chip(r):
    rs, vs = eff_state(r)
    if is_unclassified(r):
        return '<span class="chip unclchip">Unclassified</span>'
    if vs == 'unverified':
        return '<span class="chip unvchip">Unverified</span>'
    if is_ranked(r):
        return '<span class="chip verchip">Verified</span>'
    return '<span class="chip pendchip">Pending</span>'

def medals(name):
    """The member's medals as little discs, each naming its achievement in
    its tooltip (issue #59); nothing when they hold none."""
    out = [f'<span class="medal medal-{metal}" title="{esc(words)}" '
           f'aria-label="{esc(words)}">{esc(mark)}</span>'
           for key, metal, mark, words in medals_of(name)]
    return (' <span class="medals">' + ''.join(out) + '</span>') if out else ''

EXPERT_NAMES_JS = json.dumps(sorted({e['user'].lower() for e in experts_reg})).replace('<', '\\u003c')

COMMITTEE_NAMES_JS = json.dumps(sorted({ev['user'].lower()
                                        for (u, role, sc), ev in ROLES_NOW.items()
                                        if role == 'committee'})).replace('<', '\\u003c')

FOUNDER_NAMES_JS = json.dumps(sorted({ev['user'].lower()
                                      for (u, role, sc), ev in ROLES_NOW.items()
                                      if role == 'founder'})).replace('<', '\\u003c')

NAV_LINKS = [('browse/', 'Runs'), ('games/', 'Games'), ('authors/', 'Members'),
             ('contribute/', 'Contribute'), ('tools/', 'Tools'), ('submit/', 'Submit'),
             ('|', ''),   # separator: the everyday in-site links end here
             (FORUM, 'Forum'), ('https://discord.gg/VsKDT9XB6u', 'Discord')]

def dl_members(exclude=()):
    """Members as a datalist, minus the ones the form would refuse anyway.

    The pattern on top of the pattern: a registered thing is picked from a
    list you can type into, and the list never offers a choice the archivist
    would answer with an error. Offering it teaches people the form is not to
    be trusted."""
    low = {e.lower() for e in exclude}
    opts = ''.join(f'<option value="{esc(a["username"])}"></option>'
                   for a in sorted(authors.values(), key=lambda x: x['username'].lower())
                   if a['username'].lower() not in low)
    return f'<datalist id="dl-members">{opts}</datalist>'

def dl_games():
    """Games a new group could take: ungrouped, and neither refused nor
    removed. A game already in a group would be refused (a game belongs to
    one), so it is not offered."""
    grouped = {gk for gr in groups for gk in gr.get('games', [])}
    opts = ''.join(f'<option value="{esc(k)}" label="{esc(g["title"])}"></option>'
                   for k, g in sorted(games.items())
                   if k not in grouped and not g.get('rejected') and not g.get('removed'))
    return f'<datalist id="dl-games">{opts}</datalist>'

SITE_URL = 'https://toolassisted.run'
DEFAULT_IMAGE = SITE_URL + '/assets/avatar-512-dark.png'

def seo_head(seo):
    """The search-engine and share-card head block. `seo` carries:
    path (site-relative, ends with /), description, image (absolute URL),
    ld (a list of JSON-LD objects), noindex (bool), type (og:type).
    Every public page gets a canonical, a description, Open Graph and a
    Twitter card; content pages add structured data on top."""
    if not seo:
        return ''
    url = SITE_URL + '/' + seo.get('path', '').lstrip('/')
    desc = esc(seo.get('description', ''))
    img = esc(seo.get('image') or DEFAULT_IMAGE)
    out = []
    if seo.get('noindex'):
        out.append('<meta name="robots" content="noindex">')
    out.append(f'<link rel="canonical" href="{esc(url)}">')
    if desc:
        out.append(f'<meta name="description" content="{desc}">')
    out.append(f'<meta property="og:site_name" content="toolAssisted.run">')
    out.append(f'<meta property="og:type" content="{esc(seo.get("type", "website"))}">')
    out.append(f'<meta property="og:url" content="{esc(url)}">')
    out.append(f'<meta property="og:title" content="{esc(seo.get("title", ""))}">')
    if desc:
        out.append(f'<meta property="og:description" content="{desc}">')
    out.append(f'<meta property="og:image" content="{img}">')
    out.append('<meta name="twitter:card" content="summary_large_image">')
    out.append(f'<meta name="twitter:title" content="{esc(seo.get("title", ""))}">')
    if desc:
        out.append(f'<meta name="twitter:description" content="{desc}">')
    out.append(f'<meta name="twitter:image" content="{img}">')
    for obj in seo.get('ld', []):
        out.append('<script type="application/ld+json">'
                   + json.dumps(obj, ensure_ascii=False).replace('<', '\\u003c')
                   + '</script>')
    return '\n'.join(out)

def breadcrumb_ld(items):
    """items: [(name, site-relative path), ...] from the home down."""
    return {'@context': 'https://schema.org', '@type': 'BreadcrumbList',
            'itemListElement': [
                {'@type': 'ListItem', 'position': i + 1, 'name': n,
                 'item': SITE_URL + '/' + p.lstrip('/')} for i, (n, p) in enumerate(items)]}

INDEXED_PAGES = set()

# ---------------- the walls of run frames behind the pages ----------------
# The front page's hero stands on a wall of the archive's own frames, and
# every other page on a shorter one of its own: a page reads as part of a
# TAS archive before a word of it is read. Each wall is composed at build
# time into one JPEG from one thumbnail per game, so a page costs one image,
# not dozens. The games are dealt in an order fixed by run id (the same
# archive builds the same walls): the home wall takes the first, then each
# page wall the next ones, so no two walls repeat a game while the archive
# has games enough. A page wears the wall its title hashes to. Without
# Pillow (CI and the host have it) there are no walls.
WALL_COLS = 11
WALL_TILE = (160, 90)          # one tile, 16:9 like the thumbnails
WALL_GAP = 8
HOME_WALL_ROWS = 8
PAGE_WALLS, PAGE_WALL_ROWS = 8, 5

def wall_order():
    """One run per game with a thumbnail on disk, in run-id hash order."""
    seen, order = set(), []
    for r in sorted(runs, key=lambda r: hashlib.sha1(r['id'].encode()).hexdigest()):
        if is_unverified(r):
            continue
        t = face_file(r)
        if not t or r['_game']['key'] in seen or not (r['_dir'] / t).is_file():
            continue
        seen.add(r['_game']['key'])
        order.append(r)
    return order

def wall_slice(order, start, count):
    """count runs of the order from start, round again when it runs out."""
    return [order[(start + i) % len(order)] for i in range(count)] if order else []

def _fit_wall_tile(src_path):
    from PIL import Image, ImageOps
    try:
        with Image.open(src_path) as im:
            return ImageOps.fit(im.convert('RGB'), WALL_TILE, Image.Resampling.LANCZOS)
    except Exception:
        # Catch DecompressionBombError, ValueError, SyntaxError, and OSError so
        # one malformed or oversized thumbnail can never halt site builds.
        return None


def compose_wall(wall_runs, rows, rel_path):
    """Compose the runs' thumbnails into one JPEG at rel_path under the build
    and return its stamped URL (relative to the site root), or None.

    Uses content-addressed caching under SITE_CACHE_DIR/walls/ (hit < 1 ms)
    and parallel Pillow tile resizing on cold cache misses while pasting in
    strictly deterministic order so output is byte-identical."""
    try:
        from PIL import Image
    except ImportError:
        return None
    if not wall_runs:
        return None
    picked = wall_runs[:WALL_COLS * rows]
    tile_paths = [r['_dir'] / face_file(r) for r in picked]
    key_items = []
    for p in tile_paths:
        oid = buildcache.blob_oid(p)
        key_items.append(oid or get_file_content_hash(p) or str(p))
    wall_key = buildcache.fp_hash([WALL_COLS, WALL_TILE, WALL_GAP, rows, key_items])

    out = OUT / rel_path
    cached_v = buildcache.wall_cache_get(wall_key, out)
    if cached_v is not None:
        return f'{rel_path}?v={cached_v}'

    tw, th = WALL_TILE
    wall = Image.new('RGB', (WALL_COLS * (tw + WALL_GAP), rows * (th + WALL_GAP)), (5, 8, 15))
    workers = min(8, os.cpu_count() or 4, len(tile_paths))
    if workers > 1 and len(tile_paths) >= 8:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            tiles = list(pool.map(_fit_wall_tile, tile_paths))
    else:
        tiles = [_fit_wall_tile(p) for p in tile_paths]
    for i, tile in enumerate(tiles):
        if tile is None:
            continue
        x, y = i % WALL_COLS, i // WALL_COLS
        wall.paste(tile, (x * (tw + WALL_GAP) + WALL_GAP // 2, y * (th + WALL_GAP) + WALL_GAP // 2))
    buf = io.BytesIO()
    wall.save(buf, 'JPEG', quality=60, optimize=True, progressive=True)
    v = buildcache.wall_cache_put(wall_key, out, buf.getvalue())
    return f'{rel_path}?v={v}'

_PAGE_WALLS = None

def page_walls():
    """The page walls, composed on first use (after the thumbnails ship)."""
    global _PAGE_WALLS
    if _PAGE_WALLS is None:
        order = wall_order()
        home = WALL_COLS * HOME_WALL_ROWS
        per = WALL_COLS * PAGE_WALL_ROWS
        _PAGE_WALLS = [u for u in (compose_wall(wall_slice(order, home + k * per, per),
                                                PAGE_WALL_ROWS, f'assets/walls/{k}.jpg')
                                   for k in range(PAGE_WALLS)) if u]
    return _PAGE_WALLS

def page(title, body, rel='', crumb='', active='', head_extra='', wide=False,
         seo=None, full_title=False, scripts=None, styles=None, wall=True):
    """The site chrome around a page body: head, nav, footer (templates/base.html).
    wall=False leaves the page without a wall of frames (the home page has its own)."""
    full = title if full_title else title + ' · toolAssisted.run'
    if seo and 'path' in seo and not seo.get('noindex'):
        INDEXED_PAGES.add(seo['path'].lstrip('/'))
    walls = page_walls() if wall else []
    pick = int(hashlib.sha1(full.encode()).hexdigest(), 16) % len(walls) if walls else 0
    return tpl('base.html', title=full, body=body, rel=rel, crumb=crumb, active=active,
               head_extra=head_extra, wide=wide,
               page_wall=walls[pick] if walls else None, page_wall_n=pick,
               page_scripts=scripts or ['page-core.js'],
               page_styles=styles or [],
               seo_block=seo_head(dict(seo, title=seo.get('title') or full)) if seo else '')


# ---------------- templates ----------------
# Every page is a Jinja2 template under generator/templates/, rendered with
# autoescaping on: a template writes {{ value }} and gets text, always. The
# helpers above that build HTML (chips, ticks, thumbnails, datalists) are
# exposed to templates as safe, so {{ tick(state) }} is markup and {{ title }}
# is not; nothing else is trusted. Views prepare data and call tpl().
TEMPLATES = pathlib.Path(__file__).resolve().parent / 'templates'

_HTML_HELPERS = (
    'role_badges group_chip expert_line scope_badge card_views chip_views md_html run_date_cell '
    'frames_html wiki_html notes_html inline author_chip authors_html member_chip thumb_html run_card_html '
    'tick state_chip medals dl_members dl_games '
    'primary_metric_html seo_head fmt_metric').split()
_TEXT_HELPERS = (
    'format_date moment clock sec_clock run_clock release_text primary_metric_text thumb_url own_thumb_url '
    'authors_text derived_tip '
    'card_thumb_webp game_card_webp thumb_alt shot_url breadcrumb_ld thumb_blurhash game_blurhash shot_blurhash '
    'thumb_data_url game_data_url shot_data_url').split()
_HTML_CONSTANTS = ('METRICS_ED FULL_TICK NONE_TICK FAIL_TICK EYE_ICON RUNS_ICON GAMES_ICON '
                   'SYSTEMS_ICON AUTHORS_ICON').split()
_TEXT_CONSTANTS = ('CW_LABELS NAV_LINKS SITE_URL DEFAULT_IMAGE EXPERT_NAMES_JS '
                   'COMMITTEE_NAMES_JS FOUNDER_NAMES_JS MONTH_ABBR ARCHIVE_RAW ARCHIVE_REF ARCHIVIST '
                   'FORUM SITE_COMMIT').split()

def _safe(fn):
    def wrapped(*a, **k):
        return Markup(fn(*a, **k))
    wrapped.__name__ = fn.__name__
    return wrapped

_CARD_HTML_CACHE = {}
_CARD_FP_CACHE = {}
_CARD_MACRO = None


def run_card_html(r, prefix='runs/', counts_in_thumb=False, eager=False):
    """Memoized run_card rendering backed by templates/_cards.html."""
    global _CARD_MACRO
    key = (r['id'], prefix, bool(counts_in_thumb), bool(eager))
    cached = _CARD_HTML_CACHE.get(key)
    if cached is not None:
        return cached
    if _ENV is None:
        _ensure_env()
    if _CARD_MACRO is None:
        _CARD_MACRO = buildcache.get_template(_ENV, '_cards.html').module.run_card
    out = str(_CARD_MACRO(r, prefix, counts_in_thumb, eager))
    _CARD_HTML_CACHE[key] = out
    return out


def run_card_fp(r):
    """Compact deterministic fingerprint of every fact a run_card renders."""
    rid = r['id']
    fp = _CARD_FP_CACHE.get(rid)
    if fp is not None:
        return fp
    bh, durl = _thumb_bh_durl(r)
    fp = buildcache.fp_hash([
        rid,
        r['_game']['title'],
        r['_game']['system'],
        cat_label(r),
        r.get('goalDescription') if is_unclassified(r) else None,
        bool(run_metric_defs(r)),
        primary_metric_text(r),
        authors_text(r),
        derived_tip(r),
        eff_state(r),
        is_unclassified(r),
        nlikes(r),
        nvisits(r) if visits_known else None,
        thumb_url(r),
        card_thumb_webp(r),
        bh,
        durl,
        'sexual' in r.get('contentWarnings', []),
    ])
    _CARD_FP_CACHE[rid] = fp
    return fp


def _env_globals():
    g = globals()
    out = {}
    for name in _HTML_HELPERS: out[name] = _safe(g[name])
    for name in _TEXT_HELPERS: out[name] = g[name]
    for name in _HTML_CONSTANTS: out[name] = Markup(g[name])
    for name in _TEXT_CONSTANTS: out[name] = g[name]
    # the model's derivations are text facts, never markup; templates may ask
    # them directly (nlikes(r), eff_state(r)) instead of having every view
    # precompute a parallel structure
    for name, obj in vars(model).items():
        if not name.startswith('_') and name not in out:
            out[name] = obj
    out['json_blob'] = json_blob
    out['Markup'] = Markup
    return out

def json_blob(data):
    """JSON for an embedded <script type="application/json"> block: '<' is
    escaped so the data can never close its own tag."""
    return Markup(json.dumps(data).replace('<', chr(92) + 'u003c'))

_ENV = None

def _ensure_env():
    global _ENV
    _ENV = buildcache.get_jinja_env(TEMPLATES, _env_globals(), {'tojson_blob': json_blob})
    return _ENV

def tpl(name, **ctx):
    """Render templates/<name> with ctx; HTML helpers are already in scope."""
    env = _ENV if _ENV is not None else _ensure_env()
    return buildcache.get_template(env, name).render(**ctx)


def init_page_reuse():
    """Compute the global chrome fingerprint and arm incremental page hardlinking."""
    authors_basic = sorted(
        (u, a.get('username', ''), bool(a.get('claimed')),
         a.get('claimedBy', ''), a.get('country', ''))
        for u, a in authors.items()
    )
    global_fp = buildcache.fp_hash([
        buildcache.code_fp(),
        SITE_COMMIT,
        ARCHIVE_REF,
        TODAY.isoformat(),
        visits_known,
        EXPERT_NAMES_JS,
        COMMITTEE_NAMES_JS,
        FOUNDER_NAMES_JS,
        page_walls(),
        systems,
        sorted(model.system_pages),
        moved_game_keys,
        authors_basic,
    ])
    buildcache.start_page_reuse(global_fp)


def write_page_cached(rel_out, page_fp, seo_path, render_fn):
    """Reuse OUT/rel_out via hardlink if its exact fingerprint + refs match,
    otherwise render, record dependencies, and write."""
    global _ACTIVE_RUN_REFS
    if buildcache.try_reuse_page(rel_out, page_fp, run_sig_fn=run_ref_sig):
        if seo_path:
            INDEXED_PAGES.add(seo_path.lstrip('/'))
        return True
    prev_rr = _ACTIVE_RUN_REFS
    rr_list = []
    _ACTIVE_RUN_REFS = rr_list
    try:
        html_out = render_fn()
    finally:
        _ACTIVE_RUN_REFS = prev_rr
    dst = OUT / rel_out
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(html_out, encoding='utf-8')
    deps = [[rid, run_ref_sig(rid)] for rid in sorted(set(rr_list))] if rr_list else None
    buildcache.record_page(rel_out, page_fp, deps=deps)
    return False
