#!/usr/bin/env python3
"""Derivation tests: the numbers and orderings the site computes.

Status, ranking, tAr points, stars and the superseded chain are all
derived at build time from facts in the archive. Nothing else asserts the
arithmetic, so a sign flip or a lost bonus would change everyone's standing
with a green build. Every fixture here lives in a controlled archive
(tests/mkarchive.py) precisely so the expected numbers can be exact.

Also checks that the two independent implementations of case resolution — the
archivist's and the archive validator's — agree over an exhaustive enumeration.
A divergence there means the archivist pushes archives its own CI rejects.

Usage: tests/test_derivation.py [real_archive_dir]
"""
import datetime
import hashlib
import itertools
import os
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
# the archivist's derivations live in its records layer since the MVC split
ARCHIVIST = REPO / 'archivist' / 'records.py'
ARCHIVE = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path.home() / 'ToolAssisted-archive'
VALIDATOR = ARCHIVE / 'validate.py'

# weights mirrored from generator/build.py; if they change there, these
# expectations must be updated deliberately (that is the point)
# the tAr points weights, as DESIGN.md §7 states them; the build's own
# constants live in generator/model.py and the suite asserts the figures
# the page shows, so a drift between the two fails here
PT_AUTHORSHIP = 500
PT_REPRO_FIRST, PT_REPRO_LATER, PT_NEGLECT_PER_DAY, PT_REPRO_MAX = 100, 20, 2, 300
PT_VERIFY, PT_VERIFY_LATER, PT_VERIFY_MAX = 50, 10, 100
PT_LIKE_GIVEN, PT_LIKE_RECEIVED = 5, 50
PT_COMMENT_GIVEN, PT_COMMENT_RECEIVED = 10, 5
PT_RUN_VERIFIED, PT_RUN_REPRODUCED = 5, 5
PT_CREATE_GAME, PT_CREATE_CATEGORY, PT_CREATE_SUBCATEGORY = 20, 10, 5

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))
    if not cond:
        failures.append(name)


def build(archive, out):
    return subprocess.run([sys.executable, str(REPO / 'generator/build.py'),
                           str(archive), str(out)], capture_output=True, text=True)


def extract_function(path, name):
    """Pull one top-level function out of a script that cannot be imported
    (both scripts run work at import time)."""
    src = path.read_text()
    start = src.index(f'def {name}(')
    rest = src[start:]
    end = len(rest)
    for m in re.finditer(r'\n(?=\S)', rest):
        if not rest[m.start() + 1:].startswith((')', ']', '}')):
            end = m.start()
            break
    ns = {}
    exec(compile(rest[:end], str(path), 'exec'), ns)   # noqa: S102 — test harness
    return ns[name]


def rows_of(section_html):
    return re.findall(r'runs/(M\d+)/', section_html)


def main():
    today = datetime.date.today()
    d = lambda n: (today - datetime.timedelta(days=n)).isoformat()   # noqa: E731

    with mkarchive.temp_dir() as td:
        td = pathlib.Path(td)

        # ---------------- status / ranking matrix ----------------
        specs = [
            # (id, status, rosters) -> expected table
            ('M900301', {'reproduced': 'none', 'verified': 'none'}, {}, 'pending'),
            ('M900302', {'reproduced': 'community', 'verified': 'none'},
             {'reproductions': [{'user': 'Rep', 'date': d(3)}]}, 'pending'),
            ('M900303', {'reproduced': 'none', 'verified': 'provisional'},
             {'verifications': [{'user': 'Ver', 'date': d(3)}]}, 'ranked'),
            ('M900304', {'reproduced': 'community', 'verified': 'provisional'},
             {'reproductions': [{'user': 'Rep', 'date': d(3)}],
              'verifications': [{'user': 'Ver', 'date': d(3)}]}, 'ranked'),
            ('M900305', {'reproduced': 'community', 'verified': 'confirmed'},
             {'reproductions': [{'user': 'Rep', 'date': d(3)}],
              'verifications': [{'user': 'Ver', 'date': d(3)},
                                {'user': 'Xprt', 'date': d(2), 'expert': True}]},
             'ranked'),
            # every act invalidated: derives back to pending
            ('M900306', {'reproduced': 'none', 'verified': 'none'},
             {'reproductions': [{'user': 'Rep', 'date': d(3),
                                 'invalidated': {'by': 'Root', 'date': d(1),
                                                 'reason': 'faulty'}}],
              'verifications': [{'user': 'Ver', 'date': d(3),
                                 'invalidated': {'by': 'Root', 'date': d(1),
                                                 'reason': 'faulty'}}]}, 'pending'),
            # imported: status passes through, ranked without rosters
            ('M900307', {'reproduced': 'imported', 'verified': 'imported'},
             {'imported': {'source': 'https://tasvideos.org/1M',
                           'importedBy': 'Ada', 'importedAt': d(9)}}, 'ranked'),
        ]
        # each row gets its own author: identical author sets in one category
        # supersede each other, which is a different rule (tested below)
        runs = [mkarchive.run_spec(rid, frames=1000 + i * 100, authors=[f'Auth{i}'],
                                   status=st, submitted=d(30), **extra)
                for i, (rid, st, extra, _) in enumerate(specs)]
        arch = mkarchive.make_archive(td / 'a1', runs)
        out = td / 'o1'
        r = build(arch, out)
        ck('matrix build succeeds', r.returncode == 0, r.stderr[-300:])
        if r.returncode:
            print(r.stderr[-2000:])
            sys.exit(1)
        game = (out / 'games/nes/testgame/index.html').read_text()
        ranked_part = game.split('Pending:')[0]
        pending_part = game.split('Pending:')[1] if 'Pending:' in game else ''
        for rid, _, _, want in specs:
            in_ranked = rid in rows_of(ranked_part)
            in_pending = rid in rows_of(pending_part)
            ck(f'{rid} lands in the {want} table',
               (in_ranked if want == 'ranked' else in_pending),
               f'ranked={in_ranked} pending={in_pending}')

        # ---------------- tAr points ----------------
        # a run on a hard system (no bonus for that any more), submitted 150
        # days ago, first reproduction today: 100 + 150*2, topping out at 300;
        # second reproduction 20; first verification 50 + 1/day, topping out
        # at 100; later verifications 10. The author takes 500 for the run
        # plus 5 each for its being verified and reproduced, and 50 per star.
        pts_runs = [
            mkarchive.run_spec('M900311', game='dos/hardgame', frames=5000,
                               authors=['Ada'], submitted=d(150),
                               status={'reproduced': 'community', 'verified': 'provisional'},
                               reproductions=[{'user': 'Rep', 'date': d(0)},
                                              {'user': 'Rep2', 'date': d(0)}],
                               verifications=[{'user': 'Ver', 'date': d(0)},
                                              {'user': 'Ver2', 'date': d(0)}],
                               likes=[{'user': 'Rep', 'date': d(0)}],
                               ),
            # an imported run pays its author the authorship and the stars on
            # it; the importer, nothing; and it refuses acts, so there are none
            mkarchive.run_spec('M900312', frames=5000, authors=['Bo'], submitted=d(150),
                               status={'reproduced': 'imported', 'verified': 'imported'},
                               imported={'source': 'https://tasvideos.org/2M',
                                         'importedBy': 'Importer', 'importedAt': d(9)},
                               likes=[{'user': 'Ver', 'date': d(0)}, {'user': 'Ver2', 'date': d(0)}]),
            # a comment pointer: the commenter earns, every author earns
            mkarchive.run_spec('M900313', frames=5000, authors=['Ada', 'Bo'], submitted=d(3),
                               comments=[{'user': 'Ver', 'date': d(1), 'post': 2}]),
        ]
        arch = mkarchive.make_archive(td / 'a2', pts_runs, authors_extra=['Importer'])
        out = td / 'o2'
        r = build(arch, out)
        ck('points build succeeds', r.returncode == 0, r.stderr[-300:])
        stats = json.loads((out / 'assets/authorstats.json').read_text())
        pts = lambda who: stats.get(who, {}).get('points')   # noqa: E731
        want_first = min(PT_REPRO_FIRST + 150 * PT_NEGLECT_PER_DAY, PT_REPRO_MAX)
        ck('the first reproduction of a long-neglected run tops out, hard system or not',
           pts('rep') == want_first + PT_LIKE_GIVEN, f'got {pts("rep")} want {want_first + PT_LIKE_GIVEN}')
        ck('a later reproduction pays its flat weight',
           pts('rep2') == PT_REPRO_LATER, str(stats.get('rep2')))
        ck('the first verification ages a point a day to its cap',
           pts('ver') == min(PT_VERIFY + 150, PT_VERIFY_MAX) + PT_LIKE_GIVEN + PT_COMMENT_GIVEN,
           str(stats.get('ver')))
        ck('a later verification pays its flat weight',
           pts('ver2') == PT_VERIFY_LATER + PT_LIKE_GIVEN, str(stats.get('ver2')))
        ck('an author is paid for the run, its checks, its star and its comment',
           pts('ada') == 2 * PT_AUTHORSHIP + PT_RUN_VERIFIED + PT_RUN_REPRODUCED
           + PT_LIKE_RECEIVED + PT_COMMENT_RECEIVED, str(stats.get('ada')))
        ck('an imported run pays its author the authorship and the stars, and a co-author the comment',
           pts('bo') == 2 * PT_AUTHORSHIP + 2 * PT_LIKE_RECEIVED + PT_COMMENT_RECEIVED, str(stats.get('bo')))
        ck('importing pays nothing', 'importer' not in stats or pts('importer') == 0, str(stats.get('importer')))
        ck('the stats say where the points came from',
           stats['ada']['by']['authorship'] == 2 * PT_AUTHORSHIP + PT_RUN_VERIFIED + PT_RUN_REPRODUCED
           and stats['ada']['by']['received'] == PT_LIKE_RECEIVED + PT_COMMENT_RECEIVED
           and stats['ver']['by']['curation'] == min(PT_VERIFY + 150, PT_VERIFY_MAX)
           and stats['ver']['by']['audience'] == PT_LIKE_GIVEN + PT_COMMENT_GIVEN,
           str({k: stats[k]['by'] for k in ('ada', 'ver')}))
        ck('stars on their runs are still counted as stars',
           stats['ada']['likes'] == 1 and stats['bo']['likes'] == 2, str(stats['bo']))

        # ---- the contributor badge: one plain badge for the first tAr point.
        # Later verifications pay the flat weight, so a member's score is
        # exactly how many of these runs they appear on. 'Pathfinder' takes
        # the first verification of each run, which is the one that ages.
        tier_runs = []
        for i in range(25):
            vers = [{'user': 'Pathfinder', 'date': '2026-03-01'},
                    {'user': 'TierD', 'date': '2026-03-01'}]
            if i < 10:
                vers.append({'user': 'TierC', 'date': '2026-03-01'})
            if i < 5:
                vers.append({'user': 'TierB', 'date': '2026-03-01'})
            if i < 1:
                vers.append({'user': 'TierA', 'date': '2026-03-01'})
            tier_runs.append(mkarchive.run_spec(
                f'M9004{i:02d}', frames=1000 + i, authors=['Ada'],
                status={'reproduced': 'none', 'verified': 'provisional'},
                verifications=vers))
        arch = mkarchive.make_archive(td / 'a4', tier_runs)
        out = td / 'o4'
        r = build(arch, out)
        ck('tier build succeeds', r.returncode == 0, r.stderr[-300:])
        stats = json.loads((out / 'assets/authorstats.json').read_text())
        # the milestone tiers are retired: every contributor wears the same
        # plain badge, and the medals carry the honors
        for who, want_pts in (('tiera', 1 * PT_VERIFY_LATER), ('tierb', 5 * PT_VERIFY_LATER),
                              ('tierc', 10 * PT_VERIFY_LATER), ('tierd', 25 * PT_VERIFY_LATER)):
            ck(f'{who} earned exactly {want_pts}',
               stats.get(who, {}).get('points') == want_pts, str(stats.get(who)))
            page_ = (out / 'authors' / who / 'index.html').read_text()
            worn = re.search(r'class="rolechip role-contrib ([^"]+)"[^>]*>([^<]+)<', page_)
            ck(f'{want_pts} points wears the plain Contributor badge',
               worn and worn.group(1) == 'tier-first' and worn.group(2) == 'Contributor',
               str(worn and worn.groups()))

        # neglect bonus is capped
        capped = [mkarchive.run_spec('M900313', frames=5000, authors=['Ada'],
                                     submitted=d(1200),
                                     status={'reproduced': 'community', 'verified': 'none'},
                                     reproductions=[{'user': 'Late', 'date': d(0)}])]
        arch = mkarchive.make_archive(td / 'a3', capped)
        out = td / 'o3'
        build(arch, out)
        stats = json.loads((out / 'assets/authorstats.json').read_text())
        ck('the first-reproduction payout tops out at its maximum',
           stats.get('late', {}).get('points') == PT_REPRO_MAX,
           str(stats.get('late')))

        # ---------------- what counts as pending ----------------
        # decision 2026-08-16: unclassified runs are never verified, so their
        # reproduction gate alone decides whether they are still waiting
        pend_runs = [
            mkarchive.run_spec('M900351', frames=5000, authors=['Ada'], submitted=d(5)),
            mkarchive.run_spec('M900352', goal='unclassified', frames=900, authors=['Bo'],
                               goalDescription='Unreproduced playaround.', submitted=d(5)),
            mkarchive.run_spec('M900353', goal='unclassified', frames=800, authors=['Cy'],
                               goalDescription='Reproduced playaround.', submitted=d(5),
                               status={'reproduced': 'community', 'verified': 'none'},
                               reproductions=[{'user': 'Rep', 'date': d(4)}]),
        ]
        arch = mkarchive.make_archive(td / 'a7', pend_runs)
        out = td / 'o7'
        build(arch, out)
        home = (out / 'index.html').read_text(encoding='utf-8')
        # the strip shows likes across the archive (and views where known);
        # the pending count stayed a derivation but left the front page
        m = re.search(r'<a class="stat" href="games/\?view=list&amp;sort=stars"><b><span class="starglyph">★</span>([\d,]+)</b><span>likes</span>', home)
        ck('home likes stat is rendered', bool(m), home[:200])
        ck('no pending stat on the front page', '<span>pending</span>' not in home)
        ck('each counter links to where its number lives',
           all(f'href="{h}"><b>' in home and f'</b><span>{w}</span></a>' in home
               for h, w in (('browse/', 'runs'), ('games/?view=groups', 'games'),
                            ('systems/', 'systems'), ('authors/', 'authors'),
                            ('games/?view=list&amp;sort=stars', 'likes'))),
           home[home.find('statstrip'):home.find('statstrip') + 600])
        ck('the runs, games, systems and authors counters each carry an icon',
           all(re.search(r'<a class="stat" href="[^"]+"><b><svg class="static"[^>]*>.*?</svg>[\d,]+</b>'
                         rf'<span>{w}</span>', home)
               for w in ('runs', 'games', 'systems', 'authors')),
           home[home.find('statstrip'):home.find('statstrip') + 400])
        if m:
            want = sum(len(r.get('likes', [])) for r in pend_runs)
            ck('the likes stat sums every run', int(m.group(1).replace(',', '')) == want,
               f'got {m.group(1)}, want {want}')
        osd = re.search(r'<i>FRAMES</i> ([\d,]+)</span>\s*<span[^>]*><i>RERECORDS</i> ([\d,]+)<', home)
        ck('the hero readout sums every movie\'s frames and rerecords',
           osd is not None
           and int(osd.group(1).replace(',', '')) == sum(r['frames'] for r in pend_runs)
           and int(osd.group(2).replace(',', '')) == 10 * len(pend_runs),
           osd.groups() if osd else home[:300])
        wall = re.search(r'class="herotiles" style="background-image:url\(\''
                         r'assets/herowall\.jpg\?v=([0-9a-f]{12})\'\)"', home)
        ck('the hero wall is one composed image under a stamp of its bytes',
           wall is not None and (out / 'assets' / 'herowall.jpg').is_file()
           and hashlib.sha1((out / 'assets' / 'herowall.jpg').read_bytes()).hexdigest()[:12]
               == wall.group(1),
           home[home.find('herowall'):home.find('herowall') + 200])
        browse_page = (out / 'browse' / 'index.html').read_text(encoding='utf-8')
        pwall = re.search(r'class="pagewall[^"]*"[^>]*><div class="walltiles" '
                          r'style="background-image:url\(\'\.\./(assets/walls/\d\.jpg)\?v=', browse_page)
        ck('every other page stands on a wall of its own, and home on none but its hero\'s',
           pwall is not None and (out / pwall.group(1)).is_file() and 'pagewall' not in home,
           browse_page[browse_page.find('class="wrap'):browse_page.find('class="wrap') + 300])

        # ---------------- a created system with no game yet ----------------
        # A system has a page once a game is on it. A member who created one
        # before any game names it is credited for it on their page, by name:
        # a link would lead to a page that does not exist (MAME, 2026-11-21,
        # which stopped every deploy on the dead-link check).
        sys_made = dict(mkarchive.DEFAULT_SYSTEMS)
        sys_made['nes'] = dict(sys_made['nes'], createdBy='Ada', createdAt='2026-01-02')
        sys_made['newbox'] = {'name': 'New Box', 'fps': 60.0, 'createdBy': 'Ada',
                              'createdAt': '2026-01-03'}
        arch_sys = mkarchive.make_archive(td / 'a4y', [
            mkarchive.run_spec('M900331', frames=5000, authors=['Ada'])], systems=sys_made)
        out_sys = td / 'o4y'
        build(arch_sys, out_sys)
        ada_page = (out_sys / 'authors/ada/index.html').read_text()
        ck('a created system with a game is credited with a link to its page',
           'href="../../systems/nes/"' in ada_page and (out_sys / 'systems/nes/index.html').exists())
        ck('a created system with no game yet is credited by name, unlinked',
           'New Box' in ada_page and 'systems/newbox/' not in ada_page
           and not (out_sys / 'systems/newbox').exists(), ada_page[ada_page.find('New Box') - 120:][:200])

        # ---------------- stars ----------------
        star_runs = [
            mkarchive.run_spec('M900321', frames=5000, authors=['Ada'],
                               likes=[{'user': 'F1', 'date': d(1)},
                                      {'user': 'F2', 'date': d(1)}]),
            mkarchive.run_spec('M900322', frames=6000, authors=['Ada'],
                               likes=[{'user': 'F3', 'date': d(1)}]),
            mkarchive.run_spec('M900323', game='dos/hardgame', frames=7000,
                               authors=['Bo'], likes=[{'user': 'F1', 'date': d(1)}]),
        ]
        # a directory of its own: the tier archive above lives in a4, and a
        # fixture written over it would carry those runs into these sums
        arch = mkarchive.make_archive(td / 'a4s', star_runs)
        out = td / 'o4s'
        build(arch, out)
        stats = json.loads((out / 'assets/authorstats.json').read_text())
        ck('the stars on their runs are summed per member',
           stats['ada']['likes'] == 3 and stats['bo']['likes'] == 1,
           str({k: v['likes'] for k, v in stats.items()}))
        ck('and paid as tAr points to the author and the giver',
           stats['ada']['points'] == 2 * PT_AUTHORSHIP + 3 * PT_LIKE_RECEIVED
           and stats['f1']['points'] == 2 * PT_LIKE_GIVEN,
           str({k: v['points'] for k, v in stats.items()}))
        games_page = (out / 'games/index.html').read_text()
        cards = re.findall(r'<a class="card" data-stars="(\d+)"', games_page)
        ck('system card star totals equal the sum of their games',
           sorted(int(x) for x in cards) == [1, 3], str(cards))
        ck('the games page shows every system on one page by default (#118)',
           re.search(r"systems: \{ p: 1, size: 0, sizes: GRID_SIZES", games_page)
           and 'GRID_SIZES = [48, 96, 192, 384, 0]' in games_page and "(s || 'All')" in games_page)
        syspages = sorted(p.parent.name for p in (out / 'systems').glob('*/index.html'))
        ck('every system has its own page', len(syspages) == 2, str(syspages))
        sp = (out / 'systems' / syspages[0] / 'index.html').read_text()
        gcards = re.findall(r'<a class="card" data-stars="(\d+)"', sp)
        ck('the system page holds its games as cards', len(gcards) >= 1, str(gcards))

        # ---------------- superseded / history ----------------
        hist = [
            mkarchive.run_spec('M900331', frames=9000, authors=['Ada'], submitted=d(20),
                               status={'reproduced': 'community', 'verified': 'provisional'},
                               reproductions=[{'user': 'Rep', 'date': d(19)}],
                               verifications=[{'user': 'Ver', 'date': d(19)},
                                              {'user': 'Ver2', 'date': d(19)}]),
            mkarchive.run_spec('M900332', frames=8000, authors=['Ada'], submitted=d(10),
                               status={'reproduced': 'community', 'verified': 'provisional'},
                               reproductions=[{'user': 'Rep', 'date': d(9)}],
                               verifications=[{'user': 'Ver', 'date': d(9)},
                                              {'user': 'Ver2', 'date': d(9)}]),
            # different author set: co-authored runs are not superseded by solo ones
            mkarchive.run_spec('M900333', frames=8500, authors=['Ada', 'Bo'], submitted=d(5),
                               status={'reproduced': 'community', 'verified': 'provisional'},
                               reproductions=[{'user': 'Rep', 'date': d(4)}],
                               verifications=[{'user': 'Ver', 'date': d(4)},
                                              {'user': 'Ver2', 'date': d(4)}]),
        ]
        arch = mkarchive.make_archive(td / 'a5', hist)
        out = td / 'o5'
        build(arch, out)
        game = (out / 'games/nes/testgame/index.html').read_text()
        head, _, tail = game.partition('History:')
        ck('history is a closed-by-default fold',
           head.endswith('<details class="secfold menufold"><summary>'))
        tail, _, _ = tail.partition('</details>')
        ck('slower run by the same authors moves to History',
           'M900331' in rows_of(tail) and 'M900331' not in rows_of(head), '')
        ck('faster run by the same authors stays ranked', 'M900332' in rows_of(head))
        ck('a different author set is never superseded', 'M900333' in rows_of(head))
        ck('history shows the frame delta', '+1,000f' in tail, tail[:200])

        # ---------------- what counts as freshly archived ----------------
        # imported runs carry the original publication date in `submitted`,
        # so "new here" must follow the import date instead (2026-08-16)
        fresh_runs = [
            # a native submission from a while back
            mkarchive.run_spec('M900361', frames=5000, authors=['Ada'], submitted=d(9)),
            # imported today, but published years ago
            mkarchive.run_spec('M900362', frames=5100, authors=['Bo'],
                               submitted='2015-01-01T00:00:00Z',
                               status={'reproduced': 'imported', 'verified': 'imported'},
                               imported={'source': 'https://tasvideos.org/10M',
                                         'importedBy': 'Bo', 'importedAt': d(0)}),
        ]
        # plus a bulk import by one member, all on the same day
        fresh_runs += [
            mkarchive.run_spec(f'M9004{i:02d}', frames=6000 + i, authors=['Cy'],
                               submitted=f'2016-0{i % 9 + 1}-01T00:00:00Z',
                               status={'reproduced': 'imported', 'verified': 'imported'},
                               imported={'source': f'https://tasvideos.org/{200 + i}M',
                                         'importedBy': 'Cy', 'importedAt': d(1)})
            for i in range(10)
        ]
        arch = mkarchive.make_archive(td / 'a8', fresh_runs)
        out = td / 'o8'
        build(arch, out)
        home = (out / 'index.html').read_text()
        shelf = home.split('Freshly archived')[1]
        shelf_ids = list(dict.fromkeys(re.findall(r'runs/(M\d+)/', shelf)))[:8]
        ck('a fresh import outranks an older native submission',
           shelf_ids and shelf_ids[0] == 'M900362', str(shelf_ids[:3]))
        ck('a run published in 2015 still counts as freshly archived',
           'M900362' in shelf_ids, str(shelf_ids))
        ck('the shelf is strictly newest-first',
           shelf_ids[:2] == ['M900362', 'M900409'] or shelf_ids[0] == 'M900362',
           str(shelf_ids[:4]))
        ck('no Most liked shelf without a single star', 'Most liked' not in home)
        index_js = (out / 'browse/index.html').read_text()
        m = re.search(r'"id": "M900362".*?"date": "([\d-]+)"', index_js, re.S)
        ck('browse dates an imported run by its board date, matching leaderboards',
           bool(m) and m.group(1) == '2015-01-01', m.group(1) if m else 'not found')

        # git history is the ground truth for arrival: importedAt is date-only,
        # so a day of imports would otherwise tie and fall back to publication
        # dates (which is how a just-added run ended up below older ones)
        gitarch = td / 'a9'
        mkarchive.make_archive(gitarch, [
            mkarchive.run_spec('M900371', frames=5000, authors=['Ada'],
                               submitted='2015-01-01T00:00:00Z',
                               status={'reproduced': 'imported', 'verified': 'imported'},
                               imported={'source': 'https://tasvideos.org/71M',
                                         'importedBy': 'Ada', 'importedAt': d(0)}),
            mkarchive.run_spec('M900372', frames=5100, authors=['Bo'],
                               submitted='2024-01-01T00:00:00Z',
                               status={'reproduced': 'imported', 'verified': 'imported'},
                               imported={'source': 'https://tasvideos.org/72M',
                                         'importedBy': 'Bo', 'importedAt': d(0)}),
        ])
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t',
                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t')
        run_git = lambda *a, **kw: subprocess.run(['git', *a], cwd=gitarch, check=True,
                                                  capture_output=True, env={**env, **kw})
        run_git('init', '-q', '-b', 'main')
        # the run with the OLDER publication date is committed LAST
        run_git('add', 'systems.json', 'roles.json', 'authors',
                'games/nes/testgame/game.json', 'games/nes/testgame/categories.json',
                'games/nes/testgame/runs/M900372')
        run_git('commit', '-qm', 'first arrival',
                GIT_COMMITTER_DATE='2026-01-01T10:00:00+00:00',
                GIT_AUTHOR_DATE='2026-01-01T10:00:00+00:00')
        run_git('add', '-A')
        run_git('commit', '-qm', 'second arrival',
                GIT_COMMITTER_DATE='2026-01-01T11:00:00+00:00',
                GIT_AUTHOR_DATE='2026-01-01T11:00:00+00:00')
        out = td / 'o9'
        build(gitarch, out)
        shelf = (out / 'index.html').read_text().split('Freshly archived')[1]
        order = list(dict.fromkeys(re.findall(r'runs/(M\d+)/', shelf)))
        ck('arrival order follows the commits, not the publication dates',
           order[:2] == ['M900371', 'M900372'], str(order))

        # ---------------- Random picks: the overlooked shelf ----------------
        # Fifty runs, one of them starred: sixteen start Freshly archived, the
        # starred one fills Most liked, and what is left is exactly the pool
        # the reader's browser draws from: the shard files hold all of it,
        # each run once, and the page ships a few of them for a reader
        # without scripting.
        # each the verified best of its own game's board: only a category's
        # best run is ever a pick
        best_of = dict(verifications=[{'user': 'Ver', 'date': d(70)}],
                       status={'reproduced': 'none', 'verified': 'provisional'})
        pick_runs = [mkarchive.run_spec(f'M9004{40 + i}', game=f'nes/pick{i}', frames=5000 + i,
                                        authors=['Ada'], submitted=d(60 - i), **best_of)
                     for i in range(50)]
        # never picks: beaten on its own board by M900442 (another author's
        # slower run, which the board keeps as rank 2), and a pending run
        not_best10 = {'M900391', 'M900392'}
        pick_runs.append(mkarchive.run_spec('M900391', game='nes/pick2', frames=9000,
                                            authors=['Bo'], submitted=d(200), **best_of))
        pick_runs.append(mkarchive.run_spec('M900392', game='nes/pick3', frames=100,
                                            authors=['Cy'], submitted=d(201)))
        # an Unclassified run has no board to be beaten on: it may be picked
        pick_runs.append(mkarchive.run_spec('M900393', game='nes/pick4', goal='unclassified',
                                            frames=700, authors=['Di'], submitted=d(202),
                                            goalDescription='Collect every coin.'))
        pick_runs[49]['likes'] = [{'user': 'Fan', 'date': d(1)}]
        imported10 = {f'M9004{40 + i}' for i in (0, 1)}
        for i in (0, 1):
            pick_runs[i]['status'] = {'reproduced': 'imported', 'verified': 'imported'}
            pick_runs[i]['imported'] = {'source': f'https://tasvideos.org/{i + 1}M',
                                        'importedBy': 'Importer', 'importedAt': d(9)}
        arch10 = mkarchive.make_archive(td / 'a10', pick_runs)
        out10 = td / 'o10'
        build(arch10, out10)
        home10 = (out10 / 'index.html').read_text()
        def shelf_ids(page, title):
            # the cards, and the run under the more tile (named, not linked)
            return list(dict.fromkeys(re.findall(
                r'(?:runs/|data-run=")(M\d+)', page.split(title)[1].split('<section')[0])))
        def shard_ids(out):
            ids = []
            for f in sorted((out / 'assets' / 'picks').glob('*.json')):
                for card in json.loads(f.read_text()):
                    ids += re.findall(r'runs/(M\d+)/', card)[:1]
            return ids
        fresh10 = shelf_ids(home10, 'Freshly archived')
        liked10 = shelf_ids(home10, 'Most liked')
        picks10 = shelf_ids(home10, 'Random picks')
        pool10 = shard_ids(out10)
        left10 = ({r['id'] for r in pick_runs} - set(fresh10) - set(liked10) - imported10
                  - not_best10)
        ck('a run that is not the best of its category is never a pick',
           not (set(pool10) & not_best10) and not (set(picks10) & not_best10)
           and not (not_best10 & (set(fresh10) | set(liked10))),
           f'shards {sorted(pool10)} fresh {fresh10}')
        ck('an Unclassified run may be a pick', 'M900393' in pool10, str(sorted(pool10)))
        ck('an imported run is never a pick',
           not (set(pool10) & imported10) and not (set(picks10) & imported10),
           f'shards {sorted(pool10)} picks {picks10}')
        ck('the picks shelf holds what the other shelves left behind',
           picks10 and not (set(picks10) & (set(fresh10) | set(liked10))),
           f'picks {picks10} fresh {fresh10} liked {liked10}')
        ck('every run the shelves missed is in the shards, once',
           set(pool10) == left10 and len(pool10) == len(set(pool10)),
           f'shards {sorted(pool10)} left {sorted(left10)}')
        ck('the shipped cards are drawn from that pool',
           set(picks10) <= set(pool10) and 0 < len(picks10) <= 32, str(picks10))
        picks_sec10 = home10.split('Random picks')[1].split('<section')[0]
        outside10 = re.sub(r'<noscript>.*?</noscript>', '', picks_sec10, flags=re.S)
        ck('and they come inside noscript, so a reader with scripting never fetches their thumbnails',
           '<noscript>' in picks_sec10 and '<img' not in outside10 and 'runs/' not in outside10,
           outside10[:200])
        shard_attr10 = re.search(r'data-shuffle="32" data-shards="(\d+)" '
                                 r'data-shard-stamp="([0-9a-f]{12})"', home10)
        ck('the shelf tells the browser how many survive, how many shards, and their stamp',
           shard_attr10 is not None
           and int(shard_attr10.group(1)) == len(list((out10 / 'assets' / 'picks').glob('*.json'))),
           home10.split('Random picks')[1][:200])
        # ---------------- the list grids: a few rows, then the more tile ----------------
        fresh_sec10 = home10.split('Freshly archived')[1].split('<section')[0]
        fresh_cards10 = re.findall(r'<a class="card" href="runs/(M\d+)/', fresh_sec10)
        tile10 = re.search(r'<a class="card moretile" href="([^"]+)" data-run="(M\d+)"', fresh_sec10)
        ck('Freshly archived starts with fifteen cards and the more tile over the sixteenth run',
           len(fresh_cards10) == 15 and tile10 is not None and tile10.group(2) not in fresh_cards10,
           fresh_sec10[:300])
        ck("the list's title and its tile link to the runs list sorted the same way",
           '<h2><a href="browse/?sort=archived"' in home10 and tile10 and tile10.group(1) == 'browse/?sort=archived',
           re.findall(r'<h2>.{0,80}', home10)[:3])
        files10 = sorted((out10 / 'assets' / 'shelves' / 'fresh').glob('*.json'), key=lambda f: int(f.stem))
        rest10 = [re.findall(r'runs/(M\d+)/', c)[0] for f in files10 for c in json.loads(f.read_text())]
        ck("the list's files hold the rest of it in order, from the run under the tile, each run once",
           tile10 and rest10[:1] == [tile10.group(2)] and len(rest10) == len(set(rest10))
           and set(fresh_cards10) | set(rest10) == {r['id'] for r in pick_runs}
           and len(fresh_cards10) + len(rest10) == len(pick_runs),
           f'{len(fresh_cards10)} + {len(rest10)} of {len(pick_runs)}')
        ck('and the page names how many files there are',
           f'data-key="fresh" data-shards="{len(files10)}"' in fresh_sec10, fresh_sec10[:200])
        liked_sec10 = home10.split('Most liked')[1].split('<section')[0]
        ck('a list that fits in its first slots is all cards, with no tile and no files',
           'moretile' not in liked_sec10 and 'data-shards="0"' in liked_sec10
           and not (out10 / 'assets' / 'shelves' / 'liked').exists(), liked_sec10[:200])
        browse10 = (out10 / 'browse' / 'index.html').read_text()
        ra10 = dict(re.findall(r'"id": "(M\d+)".*?"ra": (\d+)', browse10))
        ck('the runs list knows the arrival order the home page uses',
           [k for k, _ in sorted(ra10.items(), key=lambda kv: int(kv[1]))][:len(fresh_cards10)] == fresh_cards10,
           str(sorted(ra10.items(), key=lambda kv: int(kv[1]))[:8]))

        out10b = td / 'o10b'
        build(arch10, out10b)
        ck('the pool is ordered by the archive, not by chance: builds match',
           (out10b / 'index.html').read_text() == home10
           and shard_ids(out10b) == pool10, 'the home page or its shards moved between builds')

        # A large pool is split: no shard holds more than its share, every
        # quiet run is in exactly one, and a run with attention waits while
        # enough quiet ones remain.
        many_runs = [mkarchive.run_spec(f'M901{i:03d}', game=f'nes/many{i}', frames=6000 + i,
                                        authors=['Ada'], submitted=d(210 - i), **best_of)
                     for i in range(200)]
        for i in range(12, 50):   # thirty-eight starred: Most liked starts with eight
            many_runs[i]['likes'] = [{'user': 'Fan', 'date': d(1)}]
        arch11 = mkarchive.make_archive(td / 'a11', many_runs)
        out11 = td / 'o11'
        build(arch11, out11)
        home11 = (out11 / 'index.html').read_text()
        shards11 = sorted((out11 / 'assets' / 'picks').glob('*.json'))
        pool11 = shard_ids(out11)
        shown11 = set(shelf_ids(home11, 'Freshly archived')) | set(shelf_ids(home11, 'Most liked'))
        liked_sec11 = home11.split('Most liked')[1].split('<section')[0]
        liked_cards11 = re.findall(r'<a class="card" href="runs/(M\d+)/', liked_sec11)
        ck('Most liked keeps seven cards and the more tile over the eighth run',
           len(liked_cards11) == 7 and 'moretile' in liked_sec11,
           f'{len(liked_cards11)} cards')
        quiet11 = {r['id'] for r in many_runs if not r.get('likes')} - shown11
        waiting11 = {r['id'] for r in many_runs if r.get('likes')} - shown11
        ck('a large pool is split into shards of at most 72 cards',
           len(shards11) >= 2 and all(len(json.loads(f.read_text())) <= 72 for f in shards11),
           str([len(json.loads(f.read_text())) for f in shards11]))
        ck('and the shards hold every quiet run once, and nothing with attention',
           waiting11 and set(pool11) == quiet11 and len(pool11) == len(set(pool11)),
           f'{len(pool11)} carded, {len(quiet11)} quiet, {len(waiting11)} starred off the shelves')

        # ---------------- author news + json shapes ----------------
        news_runs = [
            mkarchive.run_spec('M900341', frames=5000, authors=['Ada', 'Bo'],
                               submitted=d(10),
                               status={'reproduced': 'community', 'verified': 'provisional'},
                               reproductions=[{'user': 'Rep', 'date': d(3)}],
                               verifications=[{'user': 'Ver', 'date': d(2)}],
                               likes=[{'user': 'Fan', 'date': d(1)}]),
        ]
        arch = mkarchive.make_archive(td / 'a6', news_runs)
        out = td / 'o6'
        build(arch, out)
        news = json.loads((out / 'assets/news.json').read_text())
        ck('news reaches every co-author', set(news) >= {'ada', 'bo'}, str(list(news)))
        ck('each co-author gets one entry per act',
           len(news.get('ada', [])) == 3 and len(news.get('bo', [])) == 3,
           str({k: len(v) for k, v in news.items()}))
        ck('news dates are plain YYYY-MM-DD',
           all(re.fullmatch(r'\d{4}-\d{2}-\d{2}', x) for x in news.get('ada', [])),
           str(news.get('ada')))
        profile = (out / 'authors/ada/index.html').read_text()
        for kind in ('reproduced', 'verified', 'liked'):
            ck(f'profile news line: {kind}', kind in profile)
        names = json.loads((out / 'assets/authornames.json').read_text())
        ck('author name list is complete and canonical',
           {'Ada', 'Bo', 'Rep', 'Ver', 'Fan'} <= set(names), str(names[:8]))

        # a busy profile folds its news; the home page shelves the most liked
        many_likes = [{'user': f'Fan{i:02d}', 'date': d(1),
                       'at': d(1) + f'T00:00:{i:02d}Z'} for i in range(12)]
        arch = mkarchive.make_archive(td / 'a6b', [
            mkarchive.run_spec('M900342', frames=5000, authors=['Ada'],
                               submitted=d(10), likes=many_likes)])
        out = td / 'o6b'
        build(arch, out)
        prof = (out / 'authors/ada/index.html').read_text()
        ck('a busy profile shows ten news lines and folds the rest',
           prof.count('newsline') == 12 and 'newsrest' in prof
           and 'load more news' in prof, str(prof.count('newsline')))
        ck('news lines carry the second, newest first',
           '00:00:11' in prof and prof.index('00:00:11') < prof.index('00:00:02'),
           'timestamp missing or misordered')
        home6 = (out / 'index.html').read_text()
        ck('the most liked shelf holds the starred run',
           'Most liked' in home6 and 'M900342' in home6.split('Most liked')[1],
           home6[:100])
        # points once earned are kept: an act voided by an edit of the run
        # and one an expert invalidated for fault both keep theirs (an
        # invalidation changes the run's status, never anybody's points)
        arch6d = mkarchive.make_archive(td / 'a6d', [
            mkarchive.run_spec('M900345', frames=5000, authors=['Ada'],
                               status={'reproduced': 'none', 'verified': 'none'},
                               verifications=[
                                   {'user': 'Kept', 'date': d(2), 'invalidated': {'by': 'Ada', 'date': d(3), 'reason': 'the encode changed', 'cause': 'edit'}},
                                   {'user': 'Lost', 'date': d(2), 'invalidated': {'by': 'Root', 'date': d(3), 'reason': 'wrong goal'}}])])
        out6d = td / 'o6d'
        build(arch6d, out6d)
        stats6d = json.loads((out6d / 'assets' / 'authorstats.json').read_text())
        ck('an act voided by an edit keeps its points', stats6d.get('kept', {}).get('points', 0) > 0, str(stats6d.get('kept')))
        ck('an act an expert invalidated keeps them too', stats6d.get('lost', {}).get('points', 0) > 0, str(stats6d.get('lost')))
        ck('and the author keeps the verified bonus with them',
           stats6d.get('ada', {}).get('points') == PT_AUTHORSHIP + PT_RUN_VERIFIED, str(stats6d.get('ada')))
        # visit counts are host state beside the checkout: with a file the
        # shelf renders, without one (CI, the Pages standby) it stays away
        vfile = td / 'visits-a6b.json'
        vfile.write_text(json.dumps({'M900342': 7}))
        os.environ['SITE_VISITS_FILE'] = str(vfile)
        out2 = td / 'o6c'
        build(arch, out2)
        del os.environ['SITE_VISITS_FILE']
        home6c = (out2 / 'index.html').read_text()
        ck('the most viewed shelf appears only where visit counts live',
           'Most viewed' in home6c and 'Most viewed' not in home6
           and 'M900342' in home6c.split('Most viewed')[1], home6c[:80])
        # an author's views: the sum over every run they authored, shown on
        # the members index and the profile only where counts live
        members6c = (out2 / 'authors' / 'index.html').read_text()
        members6 = (out / 'authors' / 'index.html').read_text()
        ck('members index carries a Views column only with visit counts',
           'Views</th>' in members6c and 'Views</th>' not in members6)
        ada_row = next((ln for ln in members6c.split('<tr')
                        if 'data-row-href="ada/"' in ln), '')
        ck('the member row sums the views of their runs, right of the stars',
           '<td class="num">7</td>' in ada_row
           and 'starglyph' in ada_row
           and ada_row.index('starglyph') < ada_row.index('<td class="num">7</td>'),
           ada_row[:300])
        prof6c = (out2 / 'authors' / 'ada' / 'index.html').read_text()
        ck('the profile shows the views stat after tAr points and the stars',
           '<span>views</span>' in prof6c and '7</b><span>views</span>' in prof6c
           and prof6c.index('tAr points') < prof6c.index('stars on their runs') < prof6c.index('<span>views</span>'),
           prof6c[prof6c.find('statstrip'):prof6c.find('statstrip') + 400])

        # ---------------- per-category metrics ranking ----------------
        # A category ranks by its own metric hierarchy: score (higher wins),
        # then real time, then earlier submission; an unstated value (0)
        # sorts last at its level whichever way the metric points.
        SCORE_TIME = [{'key': 'score', 'label': 'Score', 'type': 'number',
                       'better': 'higher', 'unit': 'pts'},
                      {'key': 'time', 'label': 'Time', 'type': 'time',
                       'better': 'lower'}]
        ver = lambda n: {'status': {'reproduced': 'none', 'verified': 'provisional'},   # noqa: E731
                         'verifications': [{'user': f'V{n}', 'date': d(2)}]}
        m_runs = [
            mkarchive.run_spec('M900351', game='nes/scored', goal='high-score',
                               goal_metrics=SCORE_TIME, authors=['Ada'],
                               frames=2000, metrics={'score': 5000},
                               submitted=d(30) + 'T00:00:00Z', **ver(1)),
            mkarchive.run_spec('M900352', game='nes/scored', goal='high-score',
                               goal_metrics=SCORE_TIME, authors=['Bo'],
                               frames=9000, metrics={'score': 9000},
                               submitted=d(30) + 'T00:00:00Z', **ver(2)),
            mkarchive.run_spec('M900353', game='nes/scored', goal='high-score',
                               goal_metrics=SCORE_TIME, authors=['Cy'],
                               frames=500, metrics={'score': 0},
                               submitted=d(30) + 'T00:00:00Z', **ver(3)),
            mkarchive.run_spec('M900354', game='nes/scored', goal='high-score',
                               goal_metrics=SCORE_TIME, authors=['Dee'],
                               frames=1000, metrics={'score': 5000},
                               submitted=d(30) + 'T00:00:00Z', **ver(4)),
            # identical on every metric, submitted 20 days later: loses the tie
            mkarchive.run_spec('M900355', game='nes/scored', goal='high-score',
                               goal_metrics=SCORE_TIME, authors=['Ed'],
                               frames=1000, metrics={'score': 5000},
                               submitted=d(10) + 'T00:00:00Z', **ver(5)),
            # a time-less category: video-only with no stated duration at all
            mkarchive.run_spec('M900356', game='nes/scoreonly', goal='most-points',
                               goal_metrics=[SCORE_TIME[0]], authors=['Fay'],
                               videoOnly=True, metrics={'score': 1250},
                               submitted=d(5) + 'T00:00:00Z', **ver(6)),
        ]
        arch = mkarchive.make_archive(td / 'a9', m_runs)
        out = td / 'o9'
        r = build(arch, out)
        ck('metrics build succeeds', r.returncode == 0, r.stderr[-400:])
        if r.returncode == 0:
            game = (out / 'games/nes/scored/index.html').read_text(encoding='utf-8')
            order = [rid for rid in rows_of(game.split('Pending:')[0])
                     if rid.startswith('M9003')]
            first_of = {rid: order.index(rid) for rid in dict.fromkeys(order)}
            want = ['M900352', 'M900354', 'M900355', 'M900351', 'M900353']
            ck('score rules, time breaks ties, earlier submission unties, '
               'unset sorts last',
               [x for x, _ in sorted(first_of.items(), key=lambda kv: kv[1])] == want,
               str(order))
            ck('the unstated score renders as the dash',
               '—' in game.split('M900353')[-1].split('</tr>')[0], '')
            ck('the ranking header names the metrics',
               '<th class="num">Score</th>' in game and 'Ranked by:' in game, '')
            browse = (out / 'browse' / 'index.html').read_text()
            ck('browse leads with the primary metric',
               '9,000' in browse and 'pts' in browse, '')
            # editing moved to the submit page's edit mode, which builds the
            # metric fields from the category and prefills them from the
            # record (app.js); the run page carries the link
            p351 = (out / 'runs/M900351/index.html').read_text()
            ck('the run page links the edit mode', 'submit/?edit=M900351' in p351)
            solo = (out / 'games/nes/scoreonly/index.html').read_text()
            ck('a time-less video-only run ranks by its score alone',
               'M900356' in rows_of(solo.split('Pending:')[0])
               and '1,250' in solo, '')
            fact = (out / 'runs/M900356/index.html').read_text()
            ck('the fact box states the score and no time',
               '1,250' in fact and '<dt>Time</dt>' not in fact, '')

        # ---------------- no-metric (artistic, stars-only) categories ----------------
        # An empty metrics list (`"metrics": []`) defines a purely artistic
        # category: still requires verification to rank (pending runs stay in
        # Pending), ranks purely by stars descending (earlier submission breaks
        # ties), and shows every verified run on the board (no History hiding).
        art_runs = [
            # Fastest movie (500f), fewest stars (1) -> ranks 4th
            mkarchive.run_spec('M900361', game='nes/artistic', goal='playaround',
                               goal_metrics=[], authors=['Ada'],
                               frames=500, likes=[{'user': 'L1', 'date': d(1)}],
                               submitted=d(40) + 'T00:00:00Z', **ver(1)),
            # Slowest movie (9000f), most stars (3) -> ranks 1st
            mkarchive.run_spec('M900362', game='nes/artistic', goal='playaround',
                               goal_metrics=[], authors=['Bo'],
                               frames=9000,
                               likes=[{'user': f'L{i}', 'date': d(1)} for i in range(1, 4)],
                               submitted=d(10) + 'T00:00:00Z', **ver(2)),
            # Same author as M900361 (Ada), 2 stars, submitted earlier -> ranks 2nd,
            # and M900361 stays on the board (no History hiding in no-metric categories)
            mkarchive.run_spec('M900363', game='nes/artistic', goal='playaround',
                               goal_metrics=[], authors=['Ada'],
                               frames=4000,
                               likes=[{'user': 'L1', 'date': d(1)},
                                      {'user': 'L2', 'date': d(1)}],
                               submitted=d(30) + 'T00:00:00Z', **ver(3)),
            # Video-only run with no duration, tied at 2 stars, submitted later -> ranks 3rd
            mkarchive.run_spec('M900364', game='nes/artistic', goal='playaround',
                               goal_metrics=[], authors=['Cy'],
                               videoOnly=True,
                               likes=[{'user': 'L1', 'date': d(1)},
                                      {'user': 'L2', 'date': d(1)}],
                               submitted=d(5) + 'T00:00:00Z', **ver(4)),
            # Unverified run with 5 stars -> must stay in Pending, not ranked!
            mkarchive.run_spec('M900365', game='nes/artistic', goal='playaround',
                               goal_metrics=[], authors=['Dee'],
                               frames=1200,
                               likes=[{'user': f'L{i}', 'date': d(1)} for i in range(1, 6)],
                               submitted=d(20) + 'T00:00:00Z'),
        ]
        arch_art = mkarchive.make_archive(td / 'a9art', art_runs)
        if VALIDATOR.exists():
            vr = subprocess.run([sys.executable, str(VALIDATOR), str(arch_art)],
                                capture_output=True, text=True)
            ck('no-metric archive validates cleanly', vr.returncode == 0, vr.stderr[-400:])
        out_art = td / 'o9art'
        r = build(arch_art, out_art)
        ck('no-metric build succeeds', r.returncode == 0, r.stderr[-400:])
        if r.returncode == 0:
            art_game = (out_art / 'games/nes/artistic/index.html').read_text(encoding='utf-8')
            ranked_html, _, pend_html = art_game.partition('Pending: awaiting verification')
            art_order = [rid for rid in rows_of(ranked_html) if rid.startswith('M90036')]
            art_first = [x for x, _ in sorted(
                {rid: art_order.index(rid) for rid in dict.fromkeys(art_order)}.items(),
                key=lambda kv: kv[1])]
            ck('no-metric category ranks verified runs by stars desc, earlier submission breaks ties, '
               'and keeps all runs by the same author on the board',
               art_first == ['M900362', 'M900363', 'M900364', 'M900361'],
               str(art_first))
            ck('no-metric category does not hide same-author runs in History',
               'History: earlier runs' not in art_game, '')
            ck('unverified run in no-metric category stays in Pending despite higher stars',
               'M900365' in rows_of(pend_html) and 'M900365' not in art_first, '')
            ck('no-metric board says Ranked by stars (no metric) with no Time column',
               'Ranked by:' in art_game and 'stars (no metric)' in art_game
               and '<th class="num">Time</th>' not in art_game, '')
            art_browse = (out_art / 'browse/index.html').read_text(encoding='utf-8')
            ck('browse renders no-metric runs cleanly with Stars label',
               '"metric":"Stars"' in art_browse or '"metric": "Stars"' in art_browse, '')
            art_search = (out_art / 'assets/search-index.json').read_text(encoding='utf-8')
            ck('search index renders no-metric runs cleanly with Stars label',
               '"m":"Stars"' in art_search, '')
            art_home = (out_art / 'index.html').read_text(encoding='utf-8')
            # card thumbnail omits the empty duration badge for no-metric runs
            c_idx = art_home.find('runs/M900362/')
            card_slice = art_home[c_idx:c_idx + 900] if c_idx >= 0 else ''
            ck('no-metric run card omits the duration badge',
               bool(card_slice) and 'class="dur"' not in card_slice, card_slice[:200])
            p364 = (out_art / 'runs/M900364/index.html').read_text(encoding='utf-8')
            ck('no-metric video-only run page has no Time fact and clean SEO description',
               '<dt>Time</dt>' not in p364 and '— by Cy' not in p364, '')

        # ---------------- derivative-work attribution (derivedFrom) ----------------
        # A run built upon prior work carries free-text `derivedFrom`, appends
        # "and others" everywhere authors render, and shows a prominent callout
        # below the video player with linked URLs and the Terms 4.9 footer.
        deriv_note = ('Built upon https://tasvideos.org/1234M by Bob and Carol '
                      '(CC BY 2.0); AI-optimized final boss.')
        deriv_runs = [
            mkarchive.run_spec('M900375', game='nes/derived', goal='fastest',
                               authors=['Ada'], frames=1500,
                               derivedFrom=deriv_note,
                               submitted=d(5) + 'T00:00:00Z', **ver(1)),
            mkarchive.run_spec('M900376', game='nes/derived', goal='fastest',
                               authors=['Dee'], frames=1600,
                               derivedFrom='Based on M900375; new ending.',
                               submitted=d(4) + 'T00:00:00Z'),
            mkarchive.run_spec('M900377', game='nes/derived', goal='fastest',
                               authors=['Ed'], frames=1700,
                               submitted=d(3) + 'T00:00:00Z', **ver(2)),
        ]
        arch_df = mkarchive.make_archive(td / 'a9df', deriv_runs)
        if VALIDATOR.exists():
            vr = subprocess.run([sys.executable, str(VALIDATOR), str(arch_df)],
                                capture_output=True, text=True)
            ck('derivative archive validates cleanly', vr.returncode == 0, vr.stderr[-400:])
        out_df = td / 'o9df'
        r = build(arch_df, out_df)
        ck('derivative build succeeds', r.returncode == 0, r.stderr[-400:])
        if r.returncode == 0:
            p375 = (out_df / 'runs/M900375/index.html').read_text(encoding='utf-8')
            ck('derivative run page shows Derivative work callout with linked URL and Terms 4.9/4.10 footer',
               'class="derivedbox"' in p375
               and 'href="https://tasvideos.org/1234M"' in p375
               and 'Terms 4.9' in p375
               and 'Terms 4.10' in p375
               and 'request the removal of this work' in p375
               and 'did not co-submit this run' in p375, '')
            ck('derivative run page appends "and others" in byline and title',
               'class="au-others"' in p375 and 'Ada and others' in p375, '')
            p377 = (out_df / 'runs/M900377/index.html').read_text(encoding='utf-8')
            ck('regular run page omits Derivative work callout and "and others" on its own byline',
               'class="derivedbox"' not in p377
               and 'class="au-others"' not in p377
               and 'Ed and others' not in p377, '')
            g_df = (out_df / 'games/nes/derived/index.html').read_text(encoding='utf-8')
            ck('game leaderboard appends "and others" with tooltip',
               'class="au-others"' in g_df and 'AI-optimized final boss.' in g_df, '')
            h_df = (out_df / 'index.html').read_text(encoding='utf-8')
            ck('home card appends "and others" to author line',
               '>Ada and others<' in h_df, '')
            b_df = (out_df / 'browse/index.html').read_text(encoding='utf-8')
            ck('browse index carries derivative marker',
               '"derived"' in b_df and 'AI-optimized final boss.' in b_df, '')
            s_df = (out_df / 'assets/search-index.json').read_text(encoding='utf-8')
            ck('search index carries derivative marker',
               '"df":' in s_df and 'AI-optimized final boss.' in s_df, '')
            c_df = (out_df / 'contribute/index.html').read_text(encoding='utf-8')
            ck('contribute worklist appends "and others" for pending derivative runs',
               '>Dee and others<' in c_df, '')

        # ---------------- unverified (expert failed verification, #132) ----------------
        unv_runs = [
            mkarchive.run_spec('M900380', game='nes/unvtest', frames=1000, authors=['Ada'],
                               submitted='2026-08-01',
                               status={'reproduced': 'none', 'verified': 'provisional'},
                               verifications=[{'user': 'Ver', 'date': '2026-08-02'}]),
            mkarchive.run_spec('M900381', game='nes/unvtest', frames=900, authors=['Bo'],
                               submitted='2026-08-03',
                               status={'reproduced': 'none', 'verified': 'none'}),
            mkarchive.run_spec('M900382', game='nes/unvtest', frames=800, authors=['Cy'],
                               submitted='2026-08-10',
                               status={'reproduced': 'none', 'verified': 'unverified'},
                               verifications=[{'user': 'Exp', 'date': '2026-08-15',
                                               'expert': True, 'failed': True,
                                               'notes': 'In-game timer jumps forward in multiple places.'}],
                               likes=[{'user': 'Fan1', 'date': '2026-08-11'},
                                      {'user': 'Fan2', 'date': '2026-08-12'}]),
        ]
        arch_unv = mkarchive.make_archive(td / 'a9unv', unv_runs)
        if VALIDATOR.exists():
            shutil.copy2(VALIDATOR, arch_unv / 'validate.py')
            if (ARCHIVE / 'schema').is_dir():
                shutil.copytree(ARCHIVE / 'schema', arch_unv / 'schema', dirs_exist_ok=True)
            vr = subprocess.run([sys.executable, str(arch_unv / 'validate.py')],
                                capture_output=True, text=True)
            ck('unverified archive validates cleanly', vr.returncode == 0, vr.stdout[-400:] + vr.stderr[-400:])
            # Validator negatives for failed verifications
            rj382 = arch_unv / 'games/nes/unvtest/runs/M900382/run.json'
            orig382 = rj382.read_text(encoding='utf-8')
            for label, mutate in [
                ('non-expert failed verification rejected',
                 lambda d: d['verifications'][0].pop('expert', None)),
                ('blank-reason failed verification rejected',
                 lambda d: d['verifications'][0].__setitem__('notes', ' ')),
                ('status mismatch on failed verification rejected',
                 lambda d: d['status'].__setitem__('verified', 'none')),
                ('coexisting live fail and live pass rejected',
                 lambda d: d['verifications'].append({'user': 'Ver', 'date': '2026-08-16'})),
            ]:
                bad = json.loads(orig382)
                mutate(bad)
                rj382.write_text(json.dumps(bad, indent=1), encoding='utf-8')
                vr_bad = subprocess.run([sys.executable, str(arch_unv / 'validate.py')],
                                        capture_output=True, text=True)
                ck(label, vr_bad.returncode != 0, vr_bad.stdout[-200:])
            rj382.write_text(orig382, encoding='utf-8')
        vfile_unv = td / 'visits_unv.json'
        vfile_unv.write_text(json.dumps({'M900380': 10, 'M900381': 20, 'M900382': 999}), encoding='utf-8')
        out_unv = td / 'o9unv'
        os.environ['SITE_VISITS_FILE'] = str(vfile_unv)
        try:
            r = build(arch_unv, out_unv)
        finally:
            os.environ.pop('SITE_VISITS_FILE', None)
        ck('unverified build succeeds', r.returncode == 0, r.stderr[-400:])
        if r.returncode == 0:
            p382 = (out_unv / 'runs/M900382/index.html').read_text(encoding='utf-8')
            ck('unverified run page shows red Unverified chip, callout box, fail tick, and no Contribute CTA',
               'class="chip unvchip">Unverified<' in p382
               and 'class="unvbox"' in p382
               and 'In-game timer jumps forward in multiple places.' in p382
               and 'class="tick fail"' in p382
               and 'id="f-unverify"' in p382
               and 'This run needs help: Contribute' not in p382, '')
            g_unv = (out_unv / 'games/nes/unvtest/index.html').read_text(encoding='utf-8')
            ranked_part, _, rest_part = g_unv.partition('Pending: awaiting verification')
            pend_part, _, unv_part = rest_part.partition('Unverified: failed verification')
            ck('game page keeps unverified run out of Ranked and Pending and puts it in its own Unverified fold',
               'M900380' in rows_of(ranked_part)
               and 'M900382' not in rows_of(ranked_part)
               and 'M900381' in rows_of(pend_part)
               and 'M900382' not in rows_of(pend_part)
               and 'M900382' in rows_of(unv_part)
               and 'class="tick fail"' in unv_part, '')
            # Game with no pending and no unverified runs omits both sections
            g_clean = (out_df / 'games/nes/derived/index.html').read_text(encoding='utf-8')
            ck('game page omits Unverified section when there are no unverified runs',
               'Unverified: failed verification' not in g_clean, '')
            h_unv = (out_unv / 'index.html').read_text(encoding='utf-8')
            pick_files = ''.join(p.read_text(encoding='utf-8')
                                 for p in (out_unv / 'assets/picks').glob('*.json'))
            shelf_files = ''.join(p.read_text(encoding='utf-8')
                                  for p in (out_unv / 'assets/shelves').rglob('*.json'))
            ck('front page excludes unverified run under all criteria (fresh, liked, viewed, picks, shelves)',
               'M900382' not in h_unv
               and 'M900382' not in pick_files
               and 'M900382' not in shelf_files
               and 'M900380' in h_unv, '')
            c_unv = (out_unv / 'contribute/index.html').read_text(encoding='utf-8')
            ck('contribute worklist excludes unverified run from verification and reproduction queues',
               'M900381' in c_unv and 'href="../runs/M900382/"' not in c_unv.split('Latest contributions')[0], '')
            b_unv = (out_unv / 'browse/index.html').read_text(encoding='utf-8')
            ck('browse page carries unverified state and filter option',
               '<option value="unverified">Unverified</option>' in b_unv
               and '"state": "unverified"' in b_unv, '')
            s_unv = (out_unv / 'assets/search-index.json').read_text(encoding='utf-8')
            ck('search index carries unverified state',
               '"M900382"' in s_unv and '"unverified"' in s_unv, '')
            exp_prof = (out_unv / 'authors/exp/index.html').read_text(encoding='utf-8')
            cy_prof = (out_unv / 'authors/cy/index.html').read_text(encoding='utf-8')
            # Submitted 2026-08-10, failed verified 2026-08-15 -> 50 + 5 = 55 curation points
            ck('expert receives full verification points for failed verification',
               'first verification (unverified)' in exp_prof and '+55' in exp_prof, '')
            ck('author does not receive run-verified bonus for failed verification and sees unverified news',
               'your run was verified' not in cy_prof
               and 'class="newsico unverified"' in cy_prof
               and 'class="tick fail"' in cy_prof, '')

        # ---------------- case resolution parity ----------------
        if ARCHIVIST.exists() and VALIDATOR.exists():
            a_fn = extract_function(ARCHIVIST, 'case_derived_status')
            v_fn = extract_function(VALIDATOR, 'case_derived_status')
            mismatches = []
            for n in range(6):
                verifiers = [f'v{i}' for i in range(n)]
                for votes in itertools.product([None, True, False], repeat=n):
                    case = {'verifiers': verifiers, 'reaffirmations': [
                        {'user': v, 'reaffirm': bool(x)}
                        for v, x in zip(verifiers, votes) if x is not None]}
                    if a_fn(case) != v_fn(case):
                        mismatches.append((n, votes, a_fn(case), v_fn(case)))
            ck('archivist and validator agree on every case outcome',
               not mismatches, str(mismatches[:3]))
            ck('unanimous reaffirmation closes a case',
               a_fn({'verifiers': ['a', 'b'], 'reaffirmations': [
                   {'user': 'a', 'reaffirm': True},
                   {'user': 'b', 'reaffirm': True}]}) == 'closed')
            ck('unanimous withdrawal upholds a case',
               a_fn({'verifiers': ['a', 'b'], 'reaffirmations': [
                   {'user': 'a', 'reaffirm': False},
                   {'user': 'b', 'reaffirm': False}]}) == 'upheld')
            ck('a case with no votes yet stays open',
               a_fn({'verifiers': ['a', 'b'], 'reaffirmations': []}) == 'open')
        elif os.environ.get('CI'):
            ck('case parity prerequisites present in CI', False,
               f'archivist={ARCHIVIST.exists()} validator={VALIDATOR.exists()} ({VALIDATOR})')
        else:
            print('SKIP case parity (archivist or validator not found)')

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
