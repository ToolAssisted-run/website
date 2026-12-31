"""View: run pages (renders on import; see views/__init__)."""
import datetime
import hashlib
import re
from urllib.parse import quote
import buildcache
import providers  # noqa: E402  (config put archivist/ on the path)
from config import ARCHIVE_RAW, OUT
from model import (
    archived_at,
    canon,
    cat_label,
    groups,
    nlikes,
    nvisits,
    covering_experts,
    edits_of,
    eff_state,
    is_ranked,
    is_unclassified,
    is_unverified,
    live,
    metric_value,
    obsoleted_run_ids,
    run_metric_defs,
    run_seconds,
    runs,
    systems,
    withdrawn_runs,
)
from render import (
    SHIPPED_ALT_THUMBS,
    SITE_URL,
    authors_text,
    breadcrumb_ld,
    main_alternate,
    own_thumb_url,
    page,
    primary_metric_text,
    run_card_fp,
    run_clock,
    run_encodes,
    shot_blurhash,
    shot_data_url,
    shot_url,
    thumb_blurhash,
    thumb_data_url,
    thumb_url,
    tpl,
    write_page_cached,
)

# ---- run pages ----
# ---- "You may also like": eight runs, closest first ----
# Buckets in priority order: the run's own designated picks (related, kept
# in the author's order), same category different subcategory, same game,
# same group, same system, then the site's most liked, most viewed, most
# recent. Within every computed bucket the verified come first, then the
# most liked, then the most recent.
REEL_SIZE = 8
_runs_by_id = {r_['id']: r_ for r_ in runs}
_group_of_game = {}
for _gr in groups:
    for _k in _gr.get('games', []):
        _group_of_game.setdefault(_k, set()).add(_gr['key'])


def _bucket_order(cands):
    c = sorted(cands, key=lambda x: x.get('submitted') or '', reverse=True)
    c = sorted(c, key=nlikes, reverse=True)
    return sorted(c, key=is_ranked, reverse=True)


# Pre-sort all computed buckets once in O(N log N) instead of re-sorting per
# run. Computed buckets exclude obsoleted runs (slower entries in a category
# that already has a faster verified leader); explicit author-designated
# `related` picks read `_runs_by_id` and remain unfiltered.
_obsoleted_ids = obsoleted_run_ids()
_reel_runs = [r_ for r_ in runs if r_['id'] not in _obsoleted_ids and not is_unverified(r_)]
_runs_ordered = _bucket_order(_reel_runs)
_runs_by_game = {}
_runs_by_game_goal = {}
_runs_by_group = {}
_runs_by_system = {}
for r_ in _runs_ordered:
    _runs_by_game.setdefault(r_['game'], []).append(r_)
    _runs_by_game_goal.setdefault((r_['game'], (r_.get('category') or {}).get('goal')), []).append(r_)
    for _gk in _group_of_game.get(r_['game'], ()):
        _runs_by_group.setdefault(_gk, []).append(r_)
    _runs_by_system.setdefault(r_['game'].split('/')[0], []).append(r_)

_rest_submitted = sorted(_reel_runs, key=lambda x: x.get('submitted') or '', reverse=True)
_fallback_liked = sorted(sorted(_rest_submitted, key=nlikes, reverse=True), key=is_ranked, reverse=True)
_fallback_viewed = sorted(sorted(_rest_submitted, key=nvisits, reverse=True), key=is_ranked, reverse=True)
_fallback_recent = sorted(_rest_submitted, key=is_ranked, reverse=True)


def reel_for(r):
    picked = []
    seen = {r['id']}

    def take(cands):
        for c in cands:
            if len(picked) >= REEL_SIZE:
                return
            if c['id'] in seen:
                continue
            seen.add(c['id'])
            picked.append(c)
    take(_runs_by_id[i] for i in r.get('related', []) if i in _runs_by_id)
    if len(picked) < REEL_SIZE:
        goal = (r.get('category') or {}).get('goal')
        sub = (r.get('category') or {}).get('sub')
        take(x for x in _runs_by_game_goal.get((r['game'], goal), ())
             if (x.get('category') or {}).get('sub') != sub)
    if len(picked) < REEL_SIZE:
        take(_runs_by_game.get(r['game'], ()))
    if len(picked) < REEL_SIZE:
        my_groups = _group_of_game.get(r['game'], set())
        if len(my_groups) == 1:
            take(_runs_by_group.get(next(iter(my_groups)), ()))
        elif my_groups:
            take(x for x in _runs_ordered if _group_of_game.get(x['game'], set()) & my_groups)
    if len(picked) < REEL_SIZE:
        take(_runs_by_system.get(r['game'].split('/')[0], ()))
    if len(picked) < REEL_SIZE:
        take(_fallback_liked)                     # most liked
        take(_fallback_viewed)                    # most viewed
        take(_fallback_recent)                    # most recent
    return picked


def _run_doc_fp(r):
    oid = buildcache.blob_oid(r['_dir'] / 'run.json') if '_dir' in r else None
    if oid:
        return oid
    return buildcache.fp_hash({k: v for k, v in r.items() if not k.startswith('_')})


def _notes_fp(r):
    oid = buildcache.blob_oid(r['_dir'] / 'notes.md') if '_dir' in r else None
    if oid:
        return oid
    return hashlib.sha1(r.get('_notes', '').encode('utf-8')).hexdigest()[:16]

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


def _run_cat_href(r, g, rel):
    """Link from a run page (or run log) to this run's category board on its game page."""
    base = f'{rel}games/{g["key"]}/'
    if is_unclassified(r):
        return f'{base}#unclassified'
    cat = r.get('category') or {}
    parts = []
    for d in (g.get('categories') or {}).get('dimensions', []):
        k = cat.get(d['key'])
        if not k:
            return base
        opt = next((o for o in d.get('options', []) if o['key'] == k), None)
        if not opt:
            return base
        sub = cat.get('sub') if opt.get('subcategories') else None
        parts.append(f'{k}/{sub}' if sub else k)
    if not parts:
        return base
    return f'{base}?cat={quote("|".join(parts), safe="/")}'


def render_run_log(r):
    g = r['_game']
    cl = cat_label(r)
    cat_href = _run_cat_href(r, g, '../../../')
    rel_out = f'runs/{r["id"]}/logs/index.html'
    seo_path = f'runs/{r["id"]}/logs/'
    r_edits_raw = edits_of.get(('run', r['id']), [])
    log_fp = buildcache.fp_hash([
        'run_log',
        _run_doc_fp(r),
        g['title'],
        g['system'],
        g['key'],
        cl,
        cat_href,
        r_edits_raw,
    ])

    def _build():
        r_edits = sorted(
            r_edits_raw,
            key=lambda e: e.get('at') or e.get('date', ''),
            reverse=True,
        )
        r_reports = sorted(
            r.get('reports', []),
            key=lambda rep: (rep.get('at') or rep.get('date', ''), rep['id']),
            reverse=True,
        )
        r_reports.sort(key=lambda rep: rep.get('status') != 'open')
        r_cases = sorted(
            r.get('cases', []),
            key=lambda c: c.get('date') or c.get('opened', ''),
            reverse=True,
        )
        r_cases.sort(key=lambda c: c.get('status') != 'open')
        r_mods = []
        for kind, roster in [
            ('reproduction', 'reproductions'),
            ('verification', 'verifications'),
        ]:
            for a in r.get(roster, []):
                inv = a.get('invalidated')
                if inv and inv.get('by') != 'case' and inv.get('cause') != 'edit' and inv['by'].lower() != a['user'].lower():
                    r_mods.append((inv.get('at') or inv.get('date', ''), inv['by'], kind, a['user'], inv.get('reason', '')))
        r_mods.sort(key=lambda e: e[0], reverse=True)
        r_withdrawn = r.get('withdrawn')
        totals = {
            'edits': len(r_edits),
            'reports': len(r_reports),
            'cases': len(r_cases),
            'mods': len(r_mods),
        }
        body = tpl('run_log.html', r=r, g=g, cl=cl, cat_href=cat_href,
                   r_edits=r_edits, r_reports=r_reports, r_cases=r_cases,
                   r_mods=r_mods, r_withdrawn=r_withdrawn, totals=totals,
                   REPORT_LABELS=REPORT_LABELS, REPORT_CHIPS=REPORT_CHIPS)
        crumb = tpl('run_log_crumb.html', r=r, g=g).strip()
        sysname = systems[g['system']]['name']
        title = f'Log · {g["title"]} ({g["system"].upper()}) · {r["id"]}'
        seo_desc = f'Audit log, revisions, reports, and moderation history for {g["title"]} TAS ({r["id"]}) on toolAssisted.run.'
        ld = [breadcrumb_ld([('Games', 'games/'), (sysname, f'systems/{g["system"]}/'),
                             (g['title'], f'games/{g["key"]}/'), (f'{cl} ({r["id"]})', f'runs/{r["id"]}/'),
                             ('Log', seo_path)])]
        return page(title, body, '../../../', crumb, 'Runs', wide=True,
                    seo={'path': seo_path, 'description': seo_desc, 'ld': ld})

    write_page_cached(rel_out, log_fp, seo_path, _build)


for r in runs:
    g = r['_game']
    reel = reel_for(r)
    rel_out = f'runs/{r["id"]}/index.html'
    seo_path = f'runs/{r["id"]}/'
    run_edits = edits_of.get(('run', r['id']), [])
    alt_sig = [(enc.get('thumbnail'), SHIPPED_ALT_THUMBS.get((r['id'], enc.get('thumbnail'))))
               for enc in (r.get('encodes') or [])[1:] if isinstance(enc, dict)]
    shot_sig = [(a.get('screenshot'), shot_url(r, a['screenshot']),
                 shot_blurhash(r, a['screenshot']), shot_data_url(r, a['screenshot']))
                for a in r.get('reproductions', []) if a.get('screenshot')]
    run_fp = buildcache.fp_hash([
        'run_page',
        _run_doc_fp(r),
        _notes_fp(r),
        archived_at(r),
        g['title'],
        g['system'],
        g['key'],
        g['categories'],
        covering_experts(g['key']),
        len(run_edits),
        thumb_url(r),
        own_thumb_url(r),
        thumb_blurhash(r),
        thumb_data_url(r),
        alt_sig,
        shot_sig,
        [run_card_fp(rr) for rr in reel],
    ])

    def _build_run(r=r, g=g, reel=reel, nrev=len(run_edits), seo_path=seo_path):
        t = run_clock(r)
        cl = cat_label(r)
        rs, vs = eff_state(r)
        # the encode the player opens on: the main one (an alternate marked main,
        # or else the verification encode, or the first one a platform serves)
        enc = main_alternate(r) or next((e for e in r.get('encodes', []) if providers.resolve(e['url'])), None)
        enc_url = (r.get('encodes') or [{}])[0].get('url', '')
        pv = providers.resolve(enc['url']) if enc else None
        warns = r.get('contentWarnings', [])
        # the files the movie was made against: the list on new records, the
        # legacy single rom (shown as one row) on older ones
        contract = r.get('contract', {})
        files = contract.get('files') or ([contract['rom']] if contract.get('rom') else [])
        files = [f for f in files if f.get('name') or f.get('sha1')]
        imported = r.get('imported', {})
        is_leg = rs == 'imported'
        reps = sorted(r.get('reproductions', []), key=lambda a: a.get('date') or '')
        vers = sorted(r.get('verifications', []), key=lambda a: a.get('date') or '')
        # each case with the verifiers who have not voted on it yet
        cases = []
        for c in sorted(r.get('cases', []), key=lambda c: c['id']):
            voted = {v['user'].lower() for v in c.get('reaffirmations', [])}
            cases.append((c, [u for u in c['verifiers'] if u.lower() not in voted]))
        forum = r.get('forum') or {}
        live_vers = live(r.get('verifications', []))
        fail_ver = next((a for a in live_vers if a.get('failed')), None)
        nrep = len(live(r.get('reproductions', [])))
        nver = len([a for a in live_vers if not a.get('failed')])
        open_case = next((c for c in r.get('cases', []) if c['status'] == 'open'), None)
        # the secondary metrics of the run's category, with the stated value of each
        metric_rows = [(m, metric_value(r, m)) for m in run_metric_defs(r) if m['key'] != 'time']

        # session-aware act forms (revealed by app.js based on identity/eligibility)
        act_data = {
            'run': r['id'],
            'imported': is_leg,
            'authors': [canon(a['user']) for a in r['authors']],
            'authorsDisplay': [a['user'] for a in r['authors']],
            'reproduced': [a['user'].lower() for a in r.get('reproductions', [])
                           if not a.get('invalidated') or a['invalidated'].get('cause') != 'edit'],
            'verified': [a['user'].lower() for a in r.get('verifications', [])
                         if not a.get('failed')
                         and (not a.get('invalidated') or a['invalidated'].get('cause') != 'edit')],
            'unverified': bool(fail_ver),
            'failedVerifier': fail_ver['user'] if fail_ver else None,
            'experts': covering_experts(r['_game']['key']),
            'hasEncode': bool(enc) and not is_unclassified(r),
            'liveVerifs': nver,
            'openCase': ({'id': open_case['id'],
                          'verifiers': [u.lower() for u in open_case['verifiers']],
                          'voted': [v['user'].lower() for v in open_case.get('reaffirmations', [])]}
                         if open_case else None),
            'emulator': r.get('contract', {}).get('emulator') or '',
            'categories': [{'key': o['key'], 'label': o['label'],
                            'subcategories': [{'key': x['key'], 'label': x['label']}
                                              for x in o.get('subcategories', [])]}
                           for d in g['categories']['dimensions'] for o in d['options']],
            'goal': (r.get('category') or {}).get('goal', ''),
            'sub': (r.get('category') or {}).get('sub', ''),
            'completed': r.get('completed') or '',
            'notesUrl': f'{ARCHIVE_RAW}/games/{g["key"]}/runs/{r["id"]}/notes.md',
            'videoOnly': bool(r.get('videoOnly')),
            'reproducedNames': [a['user'] for a in r.get('reproductions', [])
                                if not a.get('invalidated')],
            'verifiedNames': [a['user'] for a in live_vers],
            'openReports': [{'id': x['id'], 'kind': x['kind'], 'by': x['by']}
                            for x in r.get('reports', []) if x['status'] == 'open'],
        }
        needs_help = not is_ranked(r) and not is_unclassified(r) and not is_unverified(r)
        like_data = {'run': r['id'],
                     'authors': [canon(a['user']) for a in r['authors']],
                     'likes': [l['user'].lower() for l in r.get('likes', [])]}
        body = tpl('run_pages.html', r=r, g=g, t=t, cl=cl,
                   cat_href=_run_cat_href(r, g, '../../'),
                   rs=rs, vs=vs, enc=enc, enc_url=enc_url,
                   encs=run_encodes(r),
                   reel=reel,
                   pv=pv, warns=warns, files=files, imported=imported, is_leg=is_leg,
                   reps=reps, vers=vers, cases=cases, fail_ver=fail_ver,
                   topic=forum.get('topicId'), forum_url=forum.get('url'),
                   nrep=nrep, nver=nver,
                   open_case=open_case, metric_rows=metric_rows, nrev=nrev,
                   atts=r.get('attachments', []),
                   n_open_reports=len(act_data['openReports']),
                   act_data=act_data, like_data=like_data, needs_help=needs_help)
        crumb = tpl('run_pages_crumb.html', r=r, g=g).strip()
        who = authors_text(r)
        sysname = systems[g['system']]['name']
        secs = run_seconds(r)
        tu = thumb_url(r)
        abs_tu = (tu if tu.startswith(('http://', 'https://')) else SITE_URL + tu) if tu else None
        pmt = primary_metric_text(r)
        seo_title = (f'{g["title"]} ({g["system"].upper()}) TAS'
                     + (f' in {pmt}' if pmt and pmt != '—' else '')
                     + f' by {who} · {cl}')
        state_word = ('Verified' if (is_leg or is_ranked(r)) else
                      'Unverified (failed verification)' if is_unverified(r) else
                      'Pending verification')
        seo_desc = (f'{g["title"]} ({sysname}) tool-assisted speedrun, {cl}, '
                    + (f'{pmt} ' if pmt and pmt != '—' else '')
                    + f'by {who}. {state_word}. Watch the encode'
                    + ('' if r.get('videoOnly') else ' and download the movie file')
                    + ' on toolAssisted.run.')
        ld = [breadcrumb_ld([('Games', 'games/'), (sysname, f'systems/{g["system"]}/'),
                             (g['title'], f'games/{g["key"]}/'), (cl, seo_path)])]
        if enc:
            video = {'@context': 'https://schema.org', '@type': 'VideoObject',
                     'name': seo_title, 'description': seo_desc,
                     'uploadDate': (r.get('submitted') or '')[:10],
                     'url': f'{SITE_URL}/{seo_path}',
                     'embedUrl': providers.resolve(enc['url'])['embed']}
            if abs_tu:
                video['thumbnailUrl'] = abs_tu
            if secs:
                video['duration'] = f'PT{int(secs // 3600)}H{int(secs % 3600 // 60)}M{int(secs % 60)}S'
            ld.append(video)
        return page(seo_title, body, '../../', crumb, 'Runs', wide=True,
                    seo={'path': seo_path, 'description': seo_desc,
                         'image': abs_tu, 'type': 'video.other' if enc else 'article',
                         'ld': ld}, scripts=['page-run.js'], styles=['page-run.css', 'page-run-video-float.css'])

    write_page_cached(rel_out, run_fp, seo_path, _build_run)
    render_run_log(r)


for r in withdrawn_runs:
    render_run_log(r)
