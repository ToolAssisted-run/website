"""View: games index, system pages and group pages (renders on import; see
views/__init__). Markup lives in templates/games_*.html and _game_cards.html."""
import buildcache
from config import OUT
from model import (
    authors,
    chimera_cores,
    nvisits,
    cat_label,
    covering_experts,
    diff_games,
    edits_of,
    experts_reg,
    games,
    group_games,
    group_runs,
    groups_by_game,
    groups_by_key,
    has_page,
    is_ranked,
    live_groups,
    nlikes,
    systems,
    emulators,
    tool_family,
    visits_known,
    withdrawn_by_game,
)
from movieparse.common import BIZ_TO_TASV
from render import (
    SITE_URL,
    SHIPPED_GAME_THUMBS,
    breadcrumb_ld,
    card_thumb_webp,
    game_blurhash,
    game_card_webp,
    game_data_url,
    thumb_alt,
    page,
    thumb_blurhash,
    thumb_data_url,
    thumb_url,
    tpl,
    write_page_cached,
)


def stars_of(rlist): return sum(nlikes(r) for r in rlist)
def views_of(rlist): return sum(nvisits(r) for r in rlist)
def runs_of(gms): return [r for g in gms for r in g['runs']]
def nsystems(gms): return len({g['system'] for g in gms})

def newest_thumb(g):
    """The game's most recently submitted run that has a thumbnail."""
    return max((r for r in g['runs'] if r.get('thumbnail')),
               key=lambda r: r.get('submitted') or '', default=None)

def best_thumb(rlist):
    """The most liked run with a thumbnail: the face of a page for SEO."""
    return max((r for r in rlist if thumb_url(r)),
               key=lambda r: (nlikes(r), r.get('submitted') or ''), default=None)

def collage_tiles(ggames):
    """Up to four games, one tile each, each showing that game's most
    starred run: the face of a family (a group) or a library (a system),
    drawn from distinct games, best liked first."""
    tiles = []
    for g in sorted(ggames, key=lambda g: (-stars_of(g['runs']), g['title'])):
        best = max((r for r in g['runs'] if r.get('thumbnail')),
                   key=lambda r: (nlikes(r), r.get('submitted') or ''), default=None)
        if best:
            tiles.append(best)
        if len(tiles) == 4:
            break
    return tiles

def ranked_rows(rlist):
    return sorted((r for r in rlist if is_ranked(r)),
                  key=lambda r: (r['_game']['title'], cat_label(r)))

def plural(n, word): return f'{n} {word}{"s" if n != 1 else ""}'

HELPERS = dict(stars_of=stars_of, views_of=views_of, runs_of=runs_of,
               nsystems=nsystems, newest_thumb=newest_thumb,
               collage_tiles=collage_tiles, SHIPPED_GAME_THUMBS=SHIPPED_GAME_THUMBS)

def crumb(name): return tpl('games_crumb.html', title=name).rstrip()

# ---- games index ----
visible_games = {k: g for k, g in games.items() if not g.get('removed') and not g.get('rejected')}
by_sys = {}
for key, g in visible_games.items():
    by_sys.setdefault(g['system'], []).append(g)

def _abs_url(u):
    if not u:
        return None
    return u if u.startswith(('http://', 'https://')) else SITE_URL + u


def _game_card_sig(g):
    face = SHIPPED_GAME_THUMBS.get(g['key'])
    nt = newest_thumb(g)
    return [
        g['key'], g['title'], g['system'], bool(g.get('unofficial')), g.get('released'),
        len(g['runs']), stars_of(g['runs']), views_of(g['runs']) if visits_known else None,
        face,
        (game_blurhash(g), game_data_url(g), game_card_webp(g)) if face else None,
        (nt['id'], thumb_url(nt), card_thumb_webp(nt), thumb_blurhash(nt),
         thumb_data_url(nt), 'sexual' in nt.get('contentWarnings', []),
         thumb_alt(nt)) if (not face and nt) else None,
    ]


def _log_runs_sig(rlist):
    return [[r_['id'], r_['_game']['key'], r_['_game']['title'], cat_label(r_),
             r_.get('reports'), r_.get('cases'), r_.get('reproductions'),
             r_.get('verifications'), r_.get('withdrawn')] for r_ in rlist]


def _group_edit_refs(edits):
    refs = []
    for e in edits:
        if e.get('field') == 'games':
            d = diff_games(e.get('from', ''), e.get('to', ''), e.get('reason', ''))
            for item in d['removed']:
                g_ = games.get(item['key'])
                tg = item.get('to_group')
                tgr = groups_by_key.get(tg) if tg else None
                refs.append(('-', item['key'], g_['title'] if g_ else None,
                             g_['system'] if g_ else None, tgr['title'] if tgr else tg))
            for item in d['added']:
                g_ = games.get(item['key'])
                fg = item.get('from_group')
                fgr = groups_by_key.get(fg) if fg else None
                refs.append(('+', item['key'], g_['title'] if g_ else None,
                             g_['system'] if g_ else None, fgr['title'] if fgr else fg))
    return refs


def render_system_log(skey, sname, sgames, sruns, sysexperts, site_experts):
    rel_out = f'systems/{skey}/logs/index.html'
    seo_path = f'systems/{skey}/logs/'
    lrel = '../../../'
    sys_edits_raw = (edits_of.get(('system', skey.lower()), [])
                     + [e for e in edits_of.get(('system', skey), [])
                        if e not in edits_of.get(('system', skey.lower()), [])])
    w_runs = [r for g in sgames for r in withdrawn_by_game.get(g['key'], [])]
    all_system_runs = sruns + w_runs
    log_fp = buildcache.fp_hash([
        'sys_log', skey, sname, len(sgames), len(sruns),
        stars_of(sruns), views_of(sruns) if visits_known else None,
        sysexperts, site_experts, sys_edits_raw, _log_runs_sig(all_system_runs),
    ])

    def _build():
        sys_edits = sorted(sys_edits_raw, key=lambda e: e.get('at') or e.get('date', ''), reverse=True)
        sys_reports = sorted(
            ((rep, r_) for r_ in all_system_runs for rep in r_.get('reports', [])),
            key=lambda x: x[0].get('at') or x[0].get('date', ''), reverse=True
        )
        sys_reports.sort(key=lambda x: x[0].get('status') != 'open')
        sys_cases = [(c, r_) for r_ in all_system_runs for c in r_.get('cases', [])]
        sys_cases.sort(key=lambda x: x[0].get('date') or x[0].get('opened', ''), reverse=True)
        sys_cases.sort(key=lambda x: x[0].get('status') != 'open')
        sys_mods = []
        for r_ in all_system_runs:
            for kind, roster in [
                ('reproduction', 'reproductions'),
                ('verification', 'verifications'),
            ]:
                for a in r_.get(roster, []):
                    inv = a.get('invalidated')
                    if inv and inv.get('by') != 'case' and inv.get('cause') != 'edit' and inv['by'].lower() != a['user'].lower():
                        sys_mods.append((inv.get('at') or inv.get('date', ''), inv['by'], kind, a['user'], inv.get('reason', ''), r_))
        sys_mods.sort(key=lambda e: e[0], reverse=True)
        totals = {
            'edits': len(sys_edits),
            'reports': len(sys_reports),
            'cases': len(sys_cases),
            'mods': len(sys_mods),
        }
        body = tpl('system_log.html', skey=skey, sname=sname, rel=lrel, sgames=sgames, sruns=sruns,
                   all_system_runs=all_system_runs, sysexperts=sysexperts,
                   site_experts=site_experts, sys_edits=sys_edits,
                   sys_reports=sys_reports, sys_cases=sys_cases, sys_mods=sys_mods,
                   totals=totals, stars_of=stars_of, views_of=views_of)
        c = tpl('system_log_crumb.html', sname=sname, rel=lrel).strip()
        title = f'Log · {sname} (System)'
        seo_desc = f'Audit log, system revisions, reports, disputes, and moderation history for {sname} on toolAssisted.run.'
        ld = [breadcrumb_ld([('Games', 'games/'), (sname, f'systems/{skey}/'),
                              ('Log', seo_path)])]
        return page(title, body, lrel, c, 'Games', wide=True,
                    seo={'path': seo_path, 'description': seo_desc, 'ld': ld})

    write_page_cached(rel_out, log_fp, seo_path, _build)


# ---- systems index: every system, and what runs it ----
# One row per system the archive keeps, plus the machines a Chimera core runs
# that the archive has no games on yet. A core states its machines under
# Chimera's own ids; a project's Platform header is that same id, so the map
# intake uses to place a project (BIZ_TO_TASV) places a core's machine too,
# and a machine it cannot place is simply not in the archive yet.
def core_system_key(chimera_id):
    key = BIZ_TO_TASV.get(str(chimera_id).lower(), str(chimera_id).lower())
    return key if key in systems else None

cores_by_sys, cores_elsewhere = {}, {}
for core in chimera_cores:
    for machine in core.get('systems', []):
        key = core_system_key(machine['id'])
        held = (cores_by_sys.setdefault(key, []) if key
                else cores_elsewhere.setdefault(machine['name'], []))
        if core['name'] not in [c['name'] for c in held]:
            held.append(core)

def tools_in_runs(rlist):
    """The tool families a system's runs were made with, most used first."""
    tally = {}
    for r in rlist:
        key, name = tool_family(r)
        if key and key != 'chimera':
            tally[name] = tally.get(name, 0) + 1
    return sorted(tally.items(), key=lambda kv: (-kv[1], kv[0].lower()))

system_rows = []
for skey, sysrec in systems.items():
    sgames_ = by_sys.get(skey, [])
    sruns_ = runs_of(sgames_)
    system_rows.append({'key': skey, 'name': sysrec['name'], 'page': bool(sgames_),
                        'cores': cores_by_sys.get(skey, []), 'tools': tools_in_runs(sruns_),
                        'games': len(sgames_), 'runs': len(sruns_)})
for machine_name, machine_cores in cores_elsewhere.items():
    system_rows.append({'key': '', 'name': machine_name, 'page': False,
                        'cores': machine_cores, 'tools': [], 'games': 0, 'runs': 0})
system_rows.sort(key=lambda row: row['name'].lower())
(OUT / 'systems').mkdir(parents=True, exist_ok=True)
(OUT / 'systems' / 'index.html').write_text(page(
    'Systems, and the cores that run them',
    tpl('systems_index.html', rows=system_rows,
        n_archived=sum(1 for row in system_rows if row['key'])),
    '../', tpl('systems_crumb.html').rstrip(), 'Games',
    styles=['page-system.css'],
    seo={'path': 'systems/',
         'description': ('Every system on toolAssisted.run: its games and runs, the Chimera '
                         'cores that run it, and the other tools its runs were made with.'),
         'ld': [breadcrumb_ld([('Games', 'games/'), ('Systems', 'systems/')])]}), encoding='utf-8')

# ---- system pages: a system's whole library, exactly like a group page ----
_emu_fp = buildcache.fp_hash(emulators)
for skey in sorted(by_sys):
    sgames = sorted(by_sys[skey], key=lambda g: g['title'].lower())
    sruns = runs_of(sgames)
    sname = systems[skey]['name']
    sysexperts = sorted({e['user'] for e in experts_reg if e['scope'] == skey}, key=str.lower)
    shown_sys = {u.lower() for u in sysexperts}
    site_experts_sys = sorted({e['user'] for e in experts_reg if e['scope'] == 'site'
                               and e['user'].lower() not in shown_sys}, key=str.lower)
    sbest = best_thumb(sruns)
    sys_rel = f'systems/{skey}/index.html'
    sys_seo = f'systems/{skey}/'
    sys_fp = buildcache.fp_hash([
        'sys_main', skey, sname, sysexperts, site_experts_sys, _emu_fp,
        thumb_url(sbest) if sbest else None,
        [_game_card_sig(g) for g in sgames],
    ])

    def _build_sys(sname=sname, skey=skey, sgames=sgames, sruns=sruns,
                   sysexperts=sysexperts, site_experts_sys=site_experts_sys,
                   sbest=sbest, sys_seo=sys_seo):
        sbody = tpl('games_system.html', sname=sname, skey=skey, sgames=sgames, sruns=sruns,
                    sysexperts=sysexperts, site_experts=site_experts_sys,
                    emulatordata=emulators, **HELPERS)
        return page(
            f'{sname} TAS runs and leaderboards', sbody, '../../', crumb(sname), 'Games',
            scripts=['page-system.js'],
            styles=['page-system.css'],
            seo={'path': sys_seo,
                 'description': (f'Tool-assisted speedruns on {sname}: '
                                 f'{plural(len(sgames), "game")}, '
                                 f'{plural(len(sruns), "run")}, leaderboards, '
                                 f'encodes and movie files.'),
                 'image': _abs_url(thumb_url(sbest)) if sbest else None,
                 'ld': [breadcrumb_ld([('Games', 'games/'),
                                       (sname, sys_seo)])]})

    write_page_cached(sys_rel, sys_fp, sys_seo, _build_sys)
    render_system_log(skey, sname, sgames, sruns, sysexperts, site_experts_sys)



def render_group_log(gr, ggames, grunts, group_experts, site_experts, synthetic):
    rel_out = f'groups/{gr["key"]}/logs/index.html'
    seo_path = f'groups/{gr["key"]}/logs/'
    lrel = '../../../'
    gr_edits_raw = (edits_of.get(('group', gr['key'].lower()), [])
                    + [e for e in edits_of.get(('group', gr['key']), [])
                       if e not in edits_of.get(('group', gr['key'].lower()), [])])
    w_runs = [r for g in ggames for r in withdrawn_by_game.get(g['key'], [])]
    all_group_runs = grunts + w_runs
    log_fp = buildcache.fp_hash([
        'group_log', gr, synthetic, len(ggames), len(grunts), stars_of(grunts),
        group_experts, site_experts, gr_edits_raw, _group_edit_refs(gr_edits_raw),
        _log_runs_sig(all_group_runs),
    ])

    def _build():
        gr_edits = sorted(gr_edits_raw, key=lambda e: e.get('at') or e.get('date', ''), reverse=True)
        gr_reports = sorted(
            ((rep, r_) for r_ in all_group_runs for rep in r_.get('reports', [])),
            key=lambda x: x[0].get('at') or x[0].get('date', ''), reverse=True
        )
        gr_reports.sort(key=lambda x: x[0].get('status') != 'open')
        gr_cases = [(c, r_) for r_ in all_group_runs for c in r_.get('cases', [])]
        gr_cases.sort(key=lambda x: x[0].get('date') or x[0].get('opened', ''), reverse=True)
        gr_cases.sort(key=lambda x: x[0].get('status') != 'open')
        gr_mods = []
        for r_ in all_group_runs:
            for kind, roster in [
                ('reproduction', 'reproductions'),
                ('verification', 'verifications'),
            ]:
                for a in r_.get(roster, []):
                    inv = a.get('invalidated')
                    if inv and inv.get('by') != 'case' and inv.get('cause') != 'edit' and inv['by'].lower() != a['user'].lower():
                        gr_mods.append((inv.get('at') or inv.get('date', ''), inv['by'], kind, a['user'], inv.get('reason', ''), r_))
        gr_mods.sort(key=lambda e: e[0], reverse=True)
        gr_removals = sorted(gr.get('removalRequests', []),
                             key=lambda x: x.get('at') or x.get('date', ''),
                             reverse=True)
        gr_removals.sort(key=lambda x: x.get('status') != 'open')
        totals = {
            'edits': len(gr_edits),
            'reports': len(gr_reports),
            'cases': len(gr_cases),
            'mods': len(gr_mods),
        }
        body = tpl('group_log.html', gr=gr, rel=lrel, ggames=ggames, grunts=grunts,
                   all_group_runs=all_group_runs, gexperts=group_experts,
                   site_experts=site_experts, synthetic=synthetic,
                   gr_edits=gr_edits, gr_reports=gr_reports, gr_cases=gr_cases,
                   gr_mods=gr_mods, gr_removals=gr_removals,
                   totals=totals, stars_of=stars_of)
        c = tpl('group_log_crumb.html', gr=gr, rel=lrel).strip()
        title = f'Log · {gr["title"]} (Group)'
        seo_desc = f'Audit log, group revisions, reports, disputes, and moderation history for {gr["title"]} group on toolAssisted.run.'
        ld = [breadcrumb_ld([('Games', 'games/'), (gr['title'], f'groups/{gr["key"]}/'),
                              ('Log', seo_path)])]
        return page(title, body, lrel, c, 'Games', wide=True,
                    seo={'path': seo_path, 'description': seo_desc, 'ld': ld})

    write_page_cached(rel_out, log_fp, seo_path, _build)


if live_groups:
    (OUT / 'groups').mkdir(parents=True, exist_ok=True)
    for gr in live_groups:
        ggames = group_games(gr)
        grunts = group_runs(gr)
        gexperts = sorted({u for g in ggames for u in covering_experts(g['key'])})
        group_experts = sorted({e['user'] for e in experts_reg
                                if e['scope'] == 'group:' + gr['key']}, key=str.lower)
        shown_grp = {u.lower() for u in group_experts}
        site_experts = sorted({e['user'] for e in experts_reg
                               if e['scope'] == 'site'
                               and e['user'].lower() not in shown_grp}, key=str.lower)
        group_permissions = sorted(
            set(gexperts)
            | {u.lower() for u in group_experts}
            | {e.lower() for e in site_experts})
        gact_data = {'group': gr['key'], 'experts': group_permissions}
        gnsys = nsystems(ggames)
        gbest = best_thumb(grunts)
        grp_rel = f'groups/{gr["key"]}/index.html'
        grp_seo = f'groups/{gr["key"]}/'
        grp_fp = buildcache.fp_hash([
            'group_main', gr, bool(gr.get('synthetic')), group_experts, site_experts,
            gact_data, gnsys, thumb_url(gbest) if gbest else None,
            [_game_card_sig(g) for g in ggames],
        ])

        def _build_grp(gr=gr, ggames=ggames, grunts=grunts, group_experts=group_experts,
                       site_experts=site_experts, gact_data=gact_data, gnsys=gnsys,
                       gbest=gbest, grp_seo=grp_seo):
            gbody = tpl('games_group.html', gr=gr, ggames=ggames, grunts=grunts,
                        gexperts=group_experts, site_experts=site_experts,
                        synthetic=bool(gr.get('synthetic')),
                        gact_data=gact_data, **HELPERS)
            return page(
                f'{gr["title"]} TAS runs across {plural(gnsys, "system")}',
                gbody, '../../', crumb(gr['title']), 'Games',
                seo={'path': grp_seo,
                     'description': (f'{gr["title"]} tool-assisted speedruns across '
                                     f'{plural(gnsys, "system")}: {plural(len(ggames), "game")}, '
                                     f'{plural(len(grunts), "run")}, leaderboards and records.'),
                     'image': _abs_url(thumb_url(gbest)) if gbest else None,
                     'ld': [breadcrumb_ld([('Games', 'games/'),
                                           (gr['title'], grp_seo)])]},
                scripts=['page-library.js'])

        write_page_cached(grp_rel, grp_fp, grp_seo, _build_grp)
        render_group_log(gr, ggames, grunts, group_experts, site_experts, bool(gr.get('synthetic')))


# the list view: every visible game alphabetically, with the groups that hold it
list_games = [(g, [gr for gr in groups_by_game.get(g['key'], []) if has_page(gr)])
              for g in sorted(visible_games.values(), key=lambda g: g['title'].lower())]
site_experts_now = sorted({e['user'].lower() for e in experts_reg if e['scope'] == 'site'})
body = tpl('games_index.html', by_sys=by_sys,
           sys_keys=sorted(by_sys, key=lambda k: systems[k]['name']),
           ngroups=sum(1 for gr in live_groups if not gr.get('synthetic')),
           n_visible_games=len(visible_games),
           list_games=list_games, site_experts_now=site_experts_now, **HELPERS)
(OUT / 'games' / 'index.html').write_text(page(
    'Games with TAS runs', body, '../', '', 'Games',
    seo={'path': 'games/',
         'description': (f'{len(visible_games)} games across {len(by_sys)} systems with tool-assisted '
                         f'speedruns on toolAssisted.run, by system, by game group, and as a list.'),
         'ld': [breadcrumb_ld([('Games', 'games/')])]},
     scripts=['page-library.js']), encoding='utf-8')

# The expert roster is not a page of its own: a role is a property of a
# member, so it shows as a badge on the members list and as a history at the
# bottom of that member's own page. scope_label survives because the role log
# uses it.
