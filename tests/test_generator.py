#!/usr/bin/env python3
"""Generator rendering tests: build a synthetic archive covering every state
(imported, pending, provisional, full, disputed, invalidated) and assert the
generated pages show what they must.

Usage: tests/test_generator.py [real_archive_dir]
The synthetic archive is layered on top of a copy of the real archive
(default ~/ToolAssisted-archive) so imported pages are exercised too.
"""
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
ARCHIVE = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path.home() / 'ToolAssisted-archive')
PNG = b'\x89PNG\r\n\x1a\n' + b'\0' * 50

failures = []
def ck(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        failures.append(name)


def make_run(tmp, rid, frames, status, extra):
    rd = tmp / 'games/nes/pinball/runs' / rid
    rd.mkdir(parents=True)
    (rd / f'{rid}.bk2').write_bytes(b'test')
    (rd / 'thumb.png').write_bytes(PNG)
    status = dict(status)
    run = {'id': rid, 'game': 'nes/pinball', 'category': {'goal': '100k-glitched'},
           'authors': [{'user': 'TestAuthor'}],
           'movie': {'file': f'{rid}.bk2', 'format': 'bk2', 'frames': frames,
                     'rerecords': 10, 'start': 'power-on'},
           'thumbnail': 'thumb.png',
           'contract': {'emulator': 'BizHawk 2.11'},
           'status': status,
           'encodes': [{'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=abc123DEF45'}],
           'submitted': '2026-08-01T10:00:00Z', 'submittedBy': 'TestAuthor'}
    run.update(extra)
    (rd / 'run.json').write_text(json.dumps(run, indent=1))
    return rd


def main():
    with mkarchive.temp_dir() as td:
        tmp = pathlib.Path(td) / 'archive'
        out = pathlib.Path(td) / 'out'
        mkarchive.copy_lightened(ARCHIVE, tmp)
        # authors/ is the member list: everyone who acts on a run is a member,
        # and a copy of an archive predating that rule carries records that no
        # longer belong to anybody
        for af in (tmp / 'authors').glob('*.json'):
            if not json.loads(af.read_text()).get('claimed'):
                af.unlink()
        mkarchive.prune_superseded(tmp)
        vpy = tmp / 'validate.py'
        if vpy.exists():
            vtxt = vpy.read_text(encoding='utf-8')
            if 'str(f.relative_to(rdir))' in vtxt:
                vpy.write_text(vtxt.replace('str(f.relative_to(rdir))', 'f.relative_to(rdir).as_posix()'), encoding='utf-8')
        for member in ('TestAuthor', 'helper', 'watcher', 'second', 'skeptic', 'fan'):
            (tmp / 'authors' / f'{member.lower()}.json').write_text(
                json.dumps({'username': member, 'claimed': True}, indent=1) + '\n')

        make_run(tmp, 'M900001', 12345, {'reproduced': 'none', 'verified': 'none'},
                 {'reports': [{'id': 900001, 'by': 'fan', 'date': '2026-08-05',
                               'kind': 'missing-content-warnings', 'status': 'open'}]})
        # a member who claimed a name: the run is credited to the name they
        # registered under, whose record the approval deleted
        (tmp / 'authors' / 'newstar.json').write_text(json.dumps(
            {'username': 'NewStar', 'claimed': True, 'claimedBy': 'OldTimer',
             'claimedAt': '2026-08-19', 'claimMethod': 'committee',
             'attestedBy': 'Root',
             'attestation': 'fixture: OldTimer claimed the name NewStar'},
            indent=1) + '\n')
        rd4 = make_run(tmp, 'M900004', 4444, {'reproduced': 'none', 'verified': 'none'},
                       {'authors': [{'user': 'OldTimer'}], 'submittedBy': 'OldTimer',
                        'completed': '2021-10-26'})
        # submitted after M900004 but finished years earlier: the profile must
        # list it below, since the date it shows is the older one (#47)
        make_run(tmp, 'M900006', 5000, {'reproduced': 'none', 'verified': 'none'},
                 {'authors': [{'user': 'OldTimer'}], 'submittedBy': 'OldTimer',
                  'submitted': '2026-08-21T00:00:00Z', 'completed': '2015-01-01'})
        make_run(tmp, 'M900005', 1317419, {'reproduced': 'none', 'verified': 'none'},
                 {'movie': {'file': 'M900005.bk2', 'format': 'bk2', 'frames': 1317419,
                            'fps': 1000.0, 'rerecords': 1, 'start': 'power-on'}})
        (rd4 / 'notes.md').write_text(
            'See [=GameResources/NES/Pinball|the resource page] and [=6243M], '
            'plus [UserFiles/Info/639132572975439962] and '
            '[Forum/Posts/482332|a post], and [10255S|GTA2 movies]. '
            '[not a link] stays prose.\n')
        rd = make_run(tmp, 'M900002', 11000,
                      {'reproduced': 'community', 'verified': 'provisional'},
                      {'reproductions': [{'user': 'helper', 'date': '2026-08-10',
                                          'screenshot': 'reproductions/1-helper.png',
                                          'emulator': 'BizHawk 2.11', 'notes': 'Synced.'}],
                       'verifications': [{'user': 'watcher', 'date': '2026-08-11'}]})
        (rd / 'reproductions').mkdir()
        (rd / 'reproductions/1-helper.png').write_bytes(PNG)
        rd = make_run(tmp, 'M900003', 10000,
                      {'reproduced': 'community', 'verified': 'provisional'},
                      {'reproductions': [{'user': 'helper', 'date': '2026-08-10',
                                          'screenshot': 'reproductions/1-helper.png'}],
                       'verifications': [{'user': 'watcher', 'date': '2026-08-11'},
                                         {'user': 'second', 'date': '2026-08-12'}],
                       'cases': [{'id': 1, 'openedBy': 'skeptic', 'date': '2026-08-13',
                                  'reason': 'Render test open case.',
                                  'verifiers': ['watcher', 'second'],
                                  'reaffirmations': [], 'status': 'open'}]})
        (rd / 'reproductions').mkdir()
        (rd / 'reproductions/1-helper.png').write_bytes(PNG)
        # a game that moved to another address (website issue 114): game.json
        # names the old one, and the log has an edit made under it
        mdir = tmp / 'games/nes/moved-here'
        mdir.mkdir(parents=True)
        (mdir / 'game.json').write_text(json.dumps(
            {'title': 'Moved Here', 'system': 'nes', 'formerKeys': ['nes/moved-from']}, indent=1) + '\n')
        (mdir / 'categories.json').write_text(json.dumps({'dimensions': [{
            'key': 'goal', 'name': 'Goal', 'options': [
                {'key': 'baseline', 'label': 'fastest completion', 'rule': 'Finish.'}]}]}, indent=1) + '\n')
        edits_file = tmp / 'edits.json'
        edits_doc = (json.loads(edits_file.read_text()) if edits_file.exists()
                     else {'events': []})
        edits_doc['events'].append({
            'kind': 'game', 'key': 'nes/moved-from', 'field': 'website',
            'from': '', 'to': 'https://example.org/moved', 'by': 'TestAuthor',
            'date': '2026-08-02', 'at': '2026-08-02T00:00:00Z',
            'reason': 'fixture: an edit logged under the old address'})
        edits_file.write_text(json.dumps(edits_doc, indent=1) + '\n')
        # a member whose name carries an accent: the address keeps the letter
        (tmp / 'authors' / 'zoefold.json').write_text(
            json.dumps({'username': 'Zoëfold', 'claimed': True}, indent=1) + '\n')
        make_run(tmp, 'M900007', 7000, {'reproduced': 'none', 'verified': 'none'},
                 {'authors': [{'user': 'Zoëfold'}]})

        r = subprocess.run([sys.executable, str(REPO / 'generator/build.py'), str(tmp), str(out)],
                           capture_output=True, text=True)
        validation = subprocess.run(
            [sys.executable, '-X', 'utf8', str(tmp / 'validate.py')], capture_output=True)
        ck('validate accepts synthetic archive',
           mkarchive.validator_accepts_edit_retries(validation, tmp))
        ck('build succeeds', r.returncode == 0)
        if r.returncode:
            print(r.stderr[-2000:])
            sys.exit(1)

        rd = lambda p: (out / p).read_text(encoding='utf-8')
        home = rd('index.html')
        ck('home cards mark unavailable views without claiming zero',
           'title="Views" aria-label="Views, count unknown">' in home
           and '</svg>—</span>' in home)
        # Random picks hold only the best run of a category (or an
        # Unclassified run), so a pending run is never among them
        picks_sec = home.split('Random picks')[1].split('<section')[0] if 'Random picks' in home else ''
        ck('the picks shelf never shows a pending card', 'class="pendsm"' not in picks_sec)
        ren = rd('runs/M900004/index.html')
        ck('wiki-relative links resolve to the site the notes were written on',
           'href="https://tasvideos.org/GameResources/NES/Pinball">the resource page</a>' in ren
           and 'href="https://tasvideos.org/6243M"' in ren and '[=' not in ren)
        ck('bare wiki paths resolve too, and bracketed prose stays prose',
           'href="https://tasvideos.org/UserFiles/Info/639132572975439962"' in ren
           and 'href="https://tasvideos.org/Forum/Posts/482332">a post</a>' in ren
           and 'href="https://tasvideos.org/10255S">GTA2 movies</a>' in ren
           and '[not a link]' in ren)
        ck('a credit under a former name links to the member it became',
           'authors/newstar/"' in ren and '>OldTimer</a>' in ren)
        ck('the members list has no row for the superseded name',
           'OldTimer' not in rd('authors/index.html'))
        ck('the member page carries the run credited to the former name',
           'M900004' in rd('authors/newstar/index.html'))
        ck('a stated completion date shows beside the submission date',
           '<dt>Completed</dt><dd>26-Oct-2021</dd>' in ren)
        ck('the board leads with the completion date when one is stated',
           'title="completion date">26-Oct-2021' in rd('games/nes/pinball/index.html'))
        ck('so does the profile listing (#39)',
           'title="completion date">26-Oct-2021' in rd('authors/newstar/index.html'))
        prof = rd('authors/newstar/index.html')
        ck('the profile sorts by the date it shows, most recent first (#47)',
           0 < prof.find('M900004') < prof.find('M900006'))
        # 1317419 frames at 1000/s is 22 minutes, not 6 hours
        ck('a movie with its own frame rate runs on its own clock',
           '21:57.419' in rd('runs/M900005/index.html'))
        stats = json.loads(rd('assets/authorstats.json'))
        ck('stats count the former-name run for the member',
           stats.get('newstar', {}).get('runs') == 2)   # M900004 and the #47 fixture
        ck('home hero', 'Speedruns beyond limits' in home)
        ck('home stats strip', 'statstrip' in home)
        ck('nav auth probe', 'navauth' in home)
        browse = rd('browse/index.html')
        ck('browse states', all(f'"state": "{s}"' in browse
                                for s in ('pending', 'verified'))
           and '"state": "provisional"' not in browse and '"state": "imported"' not in browse)
        r1 = rd('runs/M900001/index.html')
        ck('pending run bounty CTA', 'tAr points' in r1)
        ck('home cards use thumbnails the site serves itself', 'src="/thumbs/' in home)
        r2 = rd('runs/M900002/index.html')
        ck('roster + screenshot', '/shots/M900002-reproductions-1-helper.png' in r2)
        ck('community-verified status line says verified, plainly',
           'Verified: ranked' in r2
           and '(provisional)' not in r2 and '(expert)' not in r2)
        r3 = rd('runs/M900003/index.html')
        ck('dispute banner', 'under dispute' in r3)
        leg = rd('runs/M7229/index.html')
        ck('import notice at the bottom: provenance and license',
           'class="rules fullw importnote"' in leg and 'Creative Commons Attribution 2.0' in leg
           and 'voluntary import</a> by one of its authors' in leg
           and 'responsibility for importing a collaborative work' in leg)
        ck('the status lines say only "at a trusted site", linked',
           leg.count('>a trusted site</a>') >= 2 and 'Imported from TASVideos' not in leg
           and 'it was imported from' not in leg)
        ck('the notice comes after the status box',
           leg.index('importnote') > leg.index('<h4>Status</h4>'))
        game = rd('games/nes/pinball/index.html')
        ck('category selector', 'dimsel' in game)
        ck('pending table', 'Pending' in game)
        contrib = rd('contribute/index.html')
        ck('needs-reproduction row', 'M900001' in contrib)
        ck('open-cases box', 'Open cases' in contrib)
        ck('moderation log page exists', (out / 'policy/moderation-log/index.html').exists())
        ck('act zone on community run', 'actzone' in r2 and 'f-repro' in r2)
        ck('the run page links the edit mode of the submit form', 'submit/?edit=M900002' in r2 and 'id="f-edit-wrap"' in r2)
        ck('imported act zone: edit only, no community acts', 'actzone' in leg
           and 'f-edit' in leg and 'f-repro' not in leg and 'f-expertnote' not in leg)
        ck('vote form present with open case', 'f-vote' in r3)
        ck('submit page generated', 'submitform' in rd('submit/index.html'))
        claimp = rd('claim/index.html')
        ck('claim page says who answers a claim and points at the log',
           'Steering Committee answers' in claimp and 'site-log/#claims' in claimp)
        # the disclaimer has to say what they actually see, not merely that
        # somebody sees something
        ck('claim page warns that the Committee sees a masked address',
           'jo***oe@e****.com' in claimp and 'obfuscated' in claimp)
        ck('claim page no longer hands out a token',
           'one-time code' not in claimp and 'claim-start' not in claimp)
        ck('app.js emitted', (out / 'assets/app.js').exists())

        # website issue 114: addresses keep an accented letter's letter, and
        # the address a game had before keeps forwarding
        rd0 = lambda p: rd(p) if (out / p).is_file() else ''
        moved = rd0('games/nes/moved-from/index.html')
        ck("a moved game's old address forwards to its page now",
           'http-equiv="refresh" content="1; url=../../../games/nes/moved-here/"' in moved
           and 'noindex' in moved)
        ck('and so does its old log page',
           'url=../../../../games/nes/moved-here/logs/"' in rd0('games/nes/moved-from/logs/index.html'))
        ck("an edit logged under the old address shows in the game's log",
           'https://example.org/moved' in rd0('games/nes/moved-here/logs/index.html'))
        ck('an accent keeps its letter in a profile address',
           (out / 'authors/zoefold/index.html').exists()
           and 'M900007' in rd0('authors/zoefold/index.html')
           and 'authors/zoefold/"' in rd0('runs/M900007/index.html'))
        ck('a moved game edit address forwards too',
           'url=../../../../games/nes/moved-here/edit/"' in rd0('games/nes/moved-from/edit/index.html'))
        ck('a renamed member old address forwards to their claimed profile',
           'url=../../authors/newstar/"' in rd0('authors/oldtimer/index.html')
           and 'noindex' in rd0('authors/oldtimer/index.html'))
        ck('and so does their old member log page',
           'url=../../../authors/newstar/logs/"' in rd0('authors/oldtimer/logs/index.html'))
        # a run report without an optional details field must not crash
        # member log rendering under Jinja2 StrictUndefined
        ck('member logs render reports that omit details',
           'missing content warnings' in rd0('authors/testauthor/logs/index.html').lower()
           and 'missing content warnings' in rd0('authors/fan/logs/index.html').lower())

        # Resilience: corrupt visits.json, impossible calendar date, and chunked
        # <sitemapindex> (well below 50,000-URL protocol cap) must all build cleanly.
        import os
        bad_visits = pathlib.Path(td) / 'bad-visits.json'
        bad_visits.write_text('["not-a-dict"]', encoding='utf-8')
        tiny_arch = mkarchive.make_archive(pathlib.Path(td) / 'tiny-chunk', [
            mkarchive.run_spec('M900099', frames=4200, authors=['Ada'],
                               submitted='2026-02-30T00:00:00Z', completed='2026-02-30'),
            mkarchive.run_spec('M900098', frames=4300, authors=['Bo']),
        ])
        out_chunk = pathlib.Path(td) / 'out-chunk'
        env_chunk = dict(os.environ, SITE_VISITS_FILE=str(bad_visits), SITEMAP_MAX_URLS='5')
        rc = subprocess.run([sys.executable, str(REPO / 'generator/build.py'),
                             str(tiny_arch), str(out_chunk)],
                            capture_output=True, text=True, env=env_chunk)
        ck('corrupt visits.json + impossible date build cleanly without crashing',
           rc.returncode == 0)
        sidx = (out_chunk / 'sitemap.xml').read_text(encoding='utf-8') if (out_chunk / 'sitemap.xml').is_file() else ''
        ck('oversized sitemaps automatically split into <sitemapindex> chunks',
           '<sitemapindex' in sidx and '/sitemaps/sitemap-1.xml' in sidx
           and (out_chunk / 'sitemaps' / 'sitemap-1.xml').is_file()
           and (out_chunk / 'sitemaps' / 'sitemap-1.xml.gz').is_file())

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
