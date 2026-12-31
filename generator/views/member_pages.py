"""View: member pages (renders on import; see views/__init__)."""
import json
import buildcache
from config import ARCHIVE_TREE, OUT
from model import (
    REPORT_CHIPS,
    REPORT_LABELS,
    ROLE_LABEL,
    SOURCE_WORDS,
    SOURCES,
    author_alias,
    author_news,
    author_stats,
    authors,
    board_date,
    canon,
    cat_label,
    diff_games,
    edit_events,
    eff_state,
    games,
    groups_by_key,
    medals_of,
    nlikes,
    points,
    profile_slug,
    role_events_of,
    roles_of,
    runs,
    runs_by_author,
    runs_by_id,
    scope_words,
    system_pages,
    systems,
    withdrawn_runs,
)
from render import (
    SITE_URL,
    breadcrumb_ld,
    page,
    primary_metric_html,
    primary_metric_text,
    role_badges,
    tpl,
    write_page_cached,
)

# the client-side data feeds beside the pages (names for pickers, the news
# dates for the avatar dot, per-member stats for the menu). news.json is
# capped to the latest 50 events per member (matching profile news) so
# logged-in page loads never grow unbounded over years.
(OUT / 'assets' / 'authornames.json').write_text(json.dumps(
    sorted((a['username'] for a in authors.values()), key=str.lower)), encoding='utf-8')
(OUT / 'assets' / 'news.json').write_text(json.dumps(
    {u: [e['date'] for e in lst[:50]] for u, lst in author_news.items()}), encoding='utf-8')
(OUT / 'assets' / 'authorstats.json').write_text(json.dumps(author_stats), encoding='utf-8')

NEWS_ICON = {'reproduced': '↻', 'verified': '✓', 'unverified': '✗', 'liked': '★', 'commented': '💬'}

# Pre-index audit log events across all runs and edits
all_runs = runs + withdrawn_runs

edits_by_author = {}
for e in edit_events:
    b = e.get('by', '').lower()
    if b:
        edits_by_author.setdefault(b, []).append(e)
for lst in edits_by_author.values():
    lst.sort(key=lambda e: e.get('at') or e.get('date', ''), reverse=True)

mods_on_author = {}
mods_by_author = {}
for r_ in all_runs:
    for kind, roster in [
        ('reproduction', 'reproductions'),
        ('verification', 'verifications'),
    ]:
        for a_entry in r_.get(roster, []):
            inv = a_entry.get('invalidated')
            if inv and inv.get('by') != 'case' and inv.get('cause') != 'edit':
                by_u = inv.get('by', '').lower()
                tgt_u = a_entry.get('user', '').lower()
                entry = (inv.get('at') or inv.get('date', ''), inv['by'], kind, a_entry['user'], inv.get('reason', ''), r_)
                if by_u != tgt_u:
                    mods_on_author.setdefault(tgt_u, []).append(entry)
                    mods_by_author.setdefault(by_u, []).append(entry)
for lst in mods_on_author.values():
    lst.sort(key=lambda e: e[0], reverse=True)
for lst in mods_by_author.values():
    lst.sort(key=lambda e: e[0], reverse=True)

reports_on_author = {}
reports_by_author = {}
reports_resolved_by = {}
cases_on_author = {}
cases_opened_by = {}
cases_voted_by = {}

for r_ in all_runs:
    auths = [canon(x['user']) for x in r_.get('authors', [])]
    for rep in r_.get('reports', []):
        for auth in auths:
            reports_on_author.setdefault(auth, []).append((rep, r_))
        rep_by = rep.get('by', '').lower()
        if rep_by:
            reports_by_author.setdefault(rep_by, []).append((rep, r_))
        res_by = rep.get('resolvedBy', '').lower()
        if res_by:
            reports_resolved_by.setdefault(res_by, []).append((rep, r_))

    for c in r_.get('cases', []):
        for auth in auths:
            cases_on_author.setdefault(auth, []).append((c, r_))
        op_by = c.get('openedBy', '').lower()
        if op_by:
            cases_opened_by.setdefault(op_by, []).append((c, r_))
        for v in c.get('reaffirmations', []):
            v_u = v.get('user', '').lower()
            if v_u:
                cases_voted_by.setdefault(v_u, []).append((v, c, r_))

for lst in reports_on_author.values():
    lst.sort(key=lambda x: x[0].get('at') or x[0].get('date', ''), reverse=True)
    lst.sort(key=lambda x: x[0].get('status') != 'open')
for lst in reports_by_author.values():
    lst.sort(key=lambda x: x[0].get('at') or x[0].get('date', ''), reverse=True)
    lst.sort(key=lambda x: x[0].get('status') != 'open')
for lst in reports_resolved_by.values():
    lst.sort(key=lambda x: x[0].get('resolvedAt') or x[0].get('at') or x[0].get('date', ''), reverse=True)

for lst in cases_on_author.values():
    lst.sort(key=lambda x: x[0].get('date') or x[0].get('opened', ''), reverse=True)
    lst.sort(key=lambda x: x[0].get('status') != 'open')
for lst in cases_opened_by.values():
    lst.sort(key=lambda x: x[0].get('date') or x[0].get('opened', ''), reverse=True)
    lst.sort(key=lambda x: x[0].get('status') != 'open')
for lst in cases_voted_by.values():
    lst.sort(key=lambda x: x[0].get('date', ''), reverse=True)

attestations_by_author = {}
for other_uname, other_a in authors.items():
    att_by = other_a.get('attestedBy', '').lower()
    if att_by:
        attestations_by_author.setdefault(att_by, []).append(other_a)


def _run_brief(r):
    return [r['id'], r['_game']['key'], r['_game']['title'], r['_game']['system'],
            r.get('category'), cat_label(r), board_date(r), bool((r.get('completed') or '').strip()),
            r.get('submitted'), primary_metric_html(r), eff_state(r), nlikes(r), r.get('withdrawn')]


def _edit_ref_sig(edits):
    """Titles and link targets resolved dynamically by edit_target_link and diff_games."""
    refs = []
    for e in edits:
        kind = e.get('kind')
        key = e.get('key', '')
        if kind == 'run':
            r_ = runs_by_id.get(key)
            refs.append(('r', key, r_['_game']['title'] if r_ else None))
        elif kind == 'game':
            g_ = games.get(key)
            refs.append(('g', key, g_['title'] if g_ else None))
        elif kind == 'category':
            gk = key.split(':', 1)[0]
            g_ = games.get(gk)
            refs.append(('c', gk, g_['title'] if g_ else None))
        elif kind == 'group':
            gr_ = groups_by_key.get(key)
            refs.append(('gr', key, gr_['title'] if gr_ else None))
            if e.get('field') == 'games':
                d = diff_games(e.get('from', ''), e.get('to', ''), e.get('reason', ''))
                for item in d['removed']:
                    g_ = games.get(item['key'])
                    tg = item.get('to_group')
                    tgr = groups_by_key.get(tg) if tg else None
                    refs.append(('gd-', item['key'], g_['title'] if g_ else None,
                                 g_['system'] if g_ else None, tgr['title'] if tgr else tg))
                for item in d['added']:
                    g_ = games.get(item['key'])
                    fg = item.get('from_group')
                    fgr = groups_by_key.get(fg) if fg else None
                    refs.append(('gd+', item['key'], g_['title'] if g_ else None,
                                 g_['system'] if g_ else None, fgr['title'] if fgr else fg))
        elif kind == 'system':
            s_ = systems.get(key)
            refs.append(('s', key, s_.get('name') if s_ else None, key in system_pages))
    return refs


def render_member_log(uname, a, st, role_rows):
    slug = profile_slug(uname)
    rel_out = f'authors/{slug}/logs/index.html'
    seo_path = f'authors/{slug}/logs/'
    lrel = '../../../'

    m_on = mods_on_author.get(uname, [])
    rep_on = reports_on_author.get(uname, [])
    cas_on = cases_on_author.get(uname, [])

    edits = edits_by_author.get(uname, [])
    m_by = mods_by_author.get(uname, [])
    rep_by = reports_by_author.get(uname, [])
    rep_res = reports_resolved_by.get(uname, [])
    cas_op = cases_opened_by.get(uname, [])
    cas_voted = cases_voted_by.get(uname, [])
    att_by_list = attestations_by_author.get(uname, [])

    log_fp = buildcache.fp_hash([
        'member_log', a, st, role_rows, role_badges(a['username']),
        [(e[:5], e[5]['id'], e[5]['_game']['title'], cat_label(e[5])) for e in m_on],
        [(rep, r_['id'], r_['_game']['title'], cat_label(r_)) for rep, r_ in rep_on],
        [(c, r_['id'], r_['_game']['title'], cat_label(r_)) for c, r_ in cas_on],
        edits,
        _edit_ref_sig(edits),
        [(e[:5], e[5]['id'], e[5]['_game']['title'], cat_label(e[5])) for e in m_by],
        [(rep, r_['id'], r_['_game']['title'], cat_label(r_)) for rep, r_ in rep_by],
        [(rep, r_['id'], r_['_game']['title'], cat_label(r_)) for rep, r_ in rep_res],
        [(c, r_['id'], r_['_game']['title'], cat_label(r_)) for c, r_ in cas_op],
        [(v, c, r_['id'], r_['_game']['title'], cat_label(r_)) for v, c, r_ in cas_voted],
        att_by_list,
    ])

    def _build():
        totals = {
            'roles': len(role_rows),
            'mods_on': len(m_on),
            'reports_on': len(rep_on),
            'cases_on': len(cas_on),
            'edits_by': len(edits),
            'mods_by': len(m_by),
            'reports_by': len(rep_by) + len(rep_res),
            'cases_by': len(cas_op) + len(cas_voted),
            'attestations_by': len(att_by_list),
        }
        body = tpl(
            'member_log.html',
            a=a,
            st=st,
            rel=lrel,
            role_rows=role_rows,
            mods_on=m_on,
            reports_on=rep_on,
            cases_on=cas_on,
            edits_by=edits,
            mods_by=m_by,
            reports_by=rep_by,
            reports_resolved_by=rep_res,
            cases_opened_by=cas_op,
            cases_voted_by=cas_voted,
            attestations_by=att_by_list,
            totals=totals,
            runs_by_id=runs_by_id,
            games=games,
            groups_by_key=groups_by_key,
            systems=systems,
            system_pages=system_pages,
            diff_games=diff_games,
            REPORT_CHIPS=REPORT_CHIPS,
            REPORT_LABELS=REPORT_LABELS,
        )
        crumb = tpl('member_log_crumb.html', a=a, rel=lrel).strip()
        title = f'Log · {a["username"]}'
        seo_desc = f'Audit log, role history, revisions, reports, disputes, and moderation history for {a["username"]} on toolAssisted.run.'
        ld = [
            breadcrumb_ld([
                ('Members', 'authors/'),
                (a['username'], f'authors/{slug}/'),
                ('Log', seo_path),
            ])
        ]
        return page(
            title,
            body,
            lrel,
            crumb,
            'Members',
            seo={
                'path': seo_path,
                'description': seo_desc,
                'ld': ld,
            },
        )

    write_page_cached(rel_out, log_fp, seo_path, _build)


# ---- author pages ----
for uname, a in authors.items():
    mine = sorted(runs_by_author.get(uname, ()),
                  # the date the row shows is the date the list sorts by,
                  # most recent first (#47)
                  key=lambda r: (board_date(r), r.get('submitted') or ''), reverse=True)
    ledger = points.get(uname)
    cpts = ledger['points'] if ledger else 0
    acts = []
    audience = {}
    for e in (ledger['acts'] if ledger else []):
        if e['source'] == 'audience':
            tot = audience.setdefault(e['desc'], {'n': 0, 'pts': 0, 'date': ''})
            tot['n'] += 1
            tot['pts'] += e['pts']
            tot['date'] = max(tot['date'], e['date'])
        else:
            acts.append(e)
    for desc, tot in audience.items():
        what = f'{tot["n"]} star{"s" if tot["n"] != 1 else ""} given' if desc == 'star given' \
            else f'{tot["n"]} run{"s" if tot["n"] != 1 else ""} commented on'
        acts.append({'date': tot['date'], 'desc': what, 'pts': tot['pts'],
                     'source': 'audience', 'run': None, 'where': '', 'href': ''})
    acts.sort(key=lambda e: (e['date'], e['desc'], e['pts'], e['run']['id'] if e['run'] else ''),
              reverse=True)
    by = ledger['by'] if ledger else {k: 0 for k in SOURCES}
    breakdown = [(SOURCE_WORDS[k], by[k]) for k in SOURCES if by[k]]
    role_rows = []
    for ev in reversed(role_events_of(a['username'])):
        what = ROLE_LABEL.get(ev['role'], ev['role'])
        if ev['role'] == 'expert' and ev.get('scope'):
            what += f' · {scope_words(ev["scope"])}'
        by_ev = ev['by']
        role_rows.append(dict(ev, what=what,
                              by_name=authors.get(by_ev.lower(), {}).get('username', by_ev)))
    slug = profile_slug(uname)
    my_news = author_news.get(uname, [])[:50]
    acts_sig = [[e['date'], e['desc'], e['pts'], e['source'],
                 e['run']['id'] if e['run'] else None,
                 e['run']['_game']['title'] if e['run'] else '',
                 e['where'], e['href']] for e in acts]
    mem_fp = buildcache.fp_hash([
        'member_main', a, author_stats[uname],
        [_run_brief(r) for r in mine],
        my_news, cpts, acts_sig, breakdown, role_rows,
        medals_of(a['username']), roles_of(a['username']),
        role_badges(a['username']),
    ])
    rel_out = f'authors/{slug}/index.html'
    seo_path = f'authors/{slug}/'

    def _build_member(uname=uname, a=a, mine=mine, my_news=my_news, cpts=cpts,
                      acts=acts, breakdown=breakdown, role_rows=role_rows,
                      seo_path=seo_path):
        body = tpl('member_pages_author.html', a=a, st=author_stats[uname], mine=mine,
                   my_news=my_news, NEWS_ICON=NEWS_ICON,
                   cpts=cpts, acts=acts, breakdown=breakdown, role_rows=role_rows)
        return page(f'{a["username"]} · TAS runs and contributions', body, '../../',
                    tpl('member_pages_crumb.html', kind='author', label=a['username']), 'Members',
                    seo={'path': seo_path,
                         'description': (f'{a["username"]} on toolAssisted.run: '
                                         f'{len(mine)} tool-assisted speedrun{"s" if len(mine) != 1 else ""}, '
                                         f'{cpts:,} tAr points and role history.'),
                         'type': 'profile',
                         'ld': [{'@context': 'https://schema.org', '@type': 'Person',
                                 'name': a['username'],
                                 'url': f'{SITE_URL}/{seo_path}'}]},
                    scripts=['page-member.js'])

    write_page_cached(rel_out, mem_fp, seo_path, _build_member)
    render_member_log(uname, a, author_stats[uname], role_rows)

# Renamed members (approved name claims via claimedBy): forward old profile
# and log URLs so bookmarks and forum links never 404 after a claim.
live_member_slugs = {profile_slug(u) for u in authors}
for old_name, new_key in sorted(author_alias.items()):
    if new_key not in authors:
        continue
    old_slug = profile_slug(old_name)
    new_slug = profile_slug(new_key)
    if old_slug == new_slug or old_slug in live_member_slugs:
        continue
    canon_user = authors[new_key]['username']
    for sub_path, rel in (('', '../../'), ('logs/', '../../../')):
        target = f'authors/{new_slug}/{sub_path}'
        od = OUT / 'authors' / old_slug / sub_path
        od.mkdir(parents=True, exist_ok=True)
        (od / 'index.html').write_text(page(
            f'Moved: {canon_user}',
            tpl('member_pages_moved.html', rel=rel, target=target, username=canon_user),
            rel, '', 'Members',
            head_extra=tpl('game_pages_moved_head.html', rel=rel, target=target),
            seo={'path': target, 'noindex': True}), encoding='utf-8')

# withdrawn runs still get a page: an honest tombstone, not a 404
for r in withdrawn_runs:
    g = r['_game']
    body = tpl('member_pages_withdrawn.html', r=r, ARCHIVE_TREE=ARCHIVE_TREE)
    d = OUT / 'runs' / r['id']
    d.mkdir(parents=True, exist_ok=True)
    (d / 'index.html').write_text(page(f"{g['title']} (withdrawn)", body, '../../',
                                       tpl('member_pages_crumb.html', kind='run', label=r['id']),
                                       seo={'path': f'runs/{r["id"]}/', 'noindex': True}), encoding='utf-8')
