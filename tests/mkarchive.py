"""Build a minimal, fully-controlled archive for tests.

The other suites layer their fixtures on a copy of the real archive, which is
right for coverage but useless when a test must assert an exact number (points,
stars) or that NO generated prose contains something (em dashes, "Legacy") —
real member content would drown the signal. Here every byte is ours.

Hermetic: writes into a caller-provided temp dir, touches nothing else.
"""
import json
import pathlib
import re

PNG = b'\x89PNG\r\n\x1a\n' + b'\0' * 60
JPG = b'\xff\xd8\xff' + b'\0' * 60

# Frame rates match the real systems.json values so clock() output is realistic.
DEFAULT_SYSTEMS = {
    'nes': {'name': 'Nintendo Entertainment System', 'fps': 60.0988138974405},
    'dos': {'name': 'DOS', 'fps': 60.0, 'hardToReproduce': True},
}


_movie_seq = [100]


def unique_movie():
    """A bk2 no other test has submitted. Intake refuses a movie the archive
    already holds, so fixtures that expect to succeed need distinct bytes and
    a distinct frame count (the same-work check looks at frames too)."""
    import io
    import zipfile
    _movie_seq[0] += 1
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('Header.txt', 'Platform NES\nrerecordCount 42\n')
        z.writestr('Input Log.txt', 'LogKey:#Reset|Power|\n' + '|..|........|\n' * _movie_seq[0])
    return buf.getvalue()


def prune_superseded(root):
    """Delete member records whose name another record supersedes (claimedBy).

    Suites that copy the live archive need this until the live backfill lands:
    approving a claim deletes the record it replaces, and validate.py errs on
    a name that is both a member record and a superseded alias."""
    root = pathlib.Path(root)
    recs = {}
    for af in (root / 'authors').glob('*.json'):
        recs[af] = json.loads(af.read_text())
    by_name = {r['username'].lower(): af for af, r in recs.items()}
    alias = {}
    for r in recs.values():
        by = (r.get('claimedBy') or '').lower()
        if by and by != r['username'].lower():
            alias[by] = r['username'].lower()
            if by in by_name:
                by_name[by].unlink(missing_ok=True)
    # A live self-act that only the rename reveals (author under the old name,
    # act under the new, or the reverse). The remedy on the live archive is an
    # expert invalidation; the fixture applies the same so suites keep testing
    # the code rather than live drift the archive's own CI polices.
    canon = lambda n: alias.get(n.lower(), n.lower())
    for rj in root.glob('games/*/*/runs/*/run.json'):
        r = json.loads(rj.read_text())
        if r.get('status', {}).get('reproduced') == 'imported':
            continue
        anames = {canon(a['user']) for a in r.get('authors', [])}
        changed = False
        for kind in ('reproductions', 'verifications'):
            for act in r.get(kind, []):
                if canon(act['user']) in anames and not act.get('invalidated'):
                    act['invalidated'] = {'by': 'fixture', 'date': '2026-08-19',
                                          'reason': 'self-act through a rename'}
                    changed = True
        for roster in ('likes', 'comments'):
            r.setdefault(roster, [])
            kept = [l for l in r[roster] if canon(l['user']) not in anames]
            if kept != r[roster]:
                r[roster] = kept
                changed = True
            if not r[roster]:
                r.pop(roster)
        if changed:
            live_v = [a for a in r.get('verifications', []) if not a.get('invalidated')]
            live_r = [a for a in r.get('reproductions', []) if not a.get('invalidated')]
            if r['status'].get('reproduced') != 'not-applicable':
                r['status']['reproduced'] = 'community' if live_r else 'none'
            r['status']['verified'] = ('confirmed' if any(a.get('expert') for a in live_v)
                                       else 'provisional' if live_v else 'none')
            rj.write_text(json.dumps(r, indent=1) + '\n')


def validator_accepts_edit_retries(result, root):
    """Accept an older validator only for retries after edit-obsoleted acts."""
    if result.returncode == 0:
        return True
    output = result.stdout
    if isinstance(output, bytes):
        output = output.decode('utf-8', errors='replace')
    problems = [line for line in output.splitlines() if '\u2717' in line]
    if not problems:
        return False

    root = pathlib.Path(root)
    rosters = {
        'reproduction': 'reproductions',
        'verification': 'verifications',
    }
    for problem in problems:
        match = re.search(
            r'/runs/(M\d+): duplicate '
            r'(reproduction|verification) by \'([^\']+)\'',
            problem.replace('\\', '/'))
        if not match:
            return False
        run_id, kind, username = match.groups()
        run_files = list(root.glob(f'games/*/*/runs/{run_id}/run.json'))
        if len(run_files) != 1:
            return False
        acts = [
            act for act in json.loads(run_files[0].read_text()).get(rosters[kind], [])
            if act['user'].lower() == username.lower()
        ]
        live = [act for act in acts if not act.get('invalidated')]
        obsolete = [act for act in acts if act.get('invalidated')]
        if (len(live) != 1 or not obsolete
                or any(act['invalidated'].get('cause') != 'edit'
                       for act in obsolete)):
            return False
    return True


MOVIE_EXTS = {'.3ct', '.bk2', '.bkm', '.chimeraproject', '.ctas', '.ctm',
              '.dft', '.dof', '.dsm', '.dtm', '.fbm', '.fcm', '.fm2', '.fm3',
              '.fmv', '.gbmv', '.gmtas', '.gmv', '.gzm', '.hltas', '.htas',
              '.inputs', '.itf', '.jrsr', '.lmp', '.lsmv', '.ltm', '.m64',
              '.mar', '.mc2', '.mcm', '.mctas', '.mmo', '.mmv', '.nmv', '.omr',
              '.otts', '.p2m2', '.p2tas', '.pjm', '.pxm', '.qtas', '.rec',
              '.replay', '.ronr', '.smv', '.srctas', '.tas', '.tasproj',
              '.vbm', '.vmv', '.wtf', '.ymv', '.zmv'}


def lighten(root, keep_under=1024 * 1024):
    """Shrink the movie blobs in a COPY of the archive.

    A suite that copies and then clones the archive several times was moving
    hundreds of megabytes around, one file of it 98 MB, and CI started killing
    the job mid-clone. No suite reads a movie's bytes: they are checked for
    existence and size, so a placeholder is as good as the real thing and the
    fixture stops being the heaviest part of the run.

    Only ever call this on a throwaway copy.
    """
    freed = 0
    for f in root.rglob('*'):
        if f.is_file() and f.suffix.lower() in MOVIE_EXTS:
            size = f.stat().st_size
            if size > keep_under:
                f.write_bytes(b'PK\x03\x04 placeholder for a movie the tests never read')
                freed += size
    return freed


def copy_lightened(src, dst, keep_under=1024 * 1024):
    """Copy an archive while writing minimal placeholders for movies over keep_under.

    Avoids copying hundreds of megabytes of binary movie files across disk only to
    immediately replace them with placeholders.
    """
    import shutil
    src = pathlib.Path(src)
    dst = pathlib.Path(dst)

    def _copy(s, d):
        sp = pathlib.Path(s)
        if sp.suffix.lower() in MOVIE_EXTS and sp.stat().st_size > keep_under:
            with open(d, 'wb') as f:
                f.write(b'PK\x03\x04 placeholder for a movie the tests never read')
        else:
            shutil.copy2(s, d)

    shutil.copytree(src, dst, ignore=shutil.ignore_patterns('.git'), copy_function=_copy)


def copy_archivist_slice(src, dst, keep_games=('nes/pinball',), keep_under=1024 * 1024):
    """Copy a minimal, self-consistent slice of a real archive for test_archivist.py.

    Keeps the real validator, schema, systems catalog, requested games, plus at
    most one game with a real imported run and one with a forum-topic run so
    every archivist endpoint and sitebuild check runs identically in a fraction
    of the time (full-archive builds are covered by test_output, test_generator,
    and test_incremental_build).
    """
    import shutil
    src = pathlib.Path(src)
    dst = pathlib.Path(dst)
    dst.mkdir(parents=True, exist_ok=True)

    def _copy(s, d):
        sp = pathlib.Path(s)
        if sp.suffix.lower() in MOVIE_EXTS and sp.stat().st_size > keep_under:
            with open(d, 'wb') as f:
                f.write(b'PK\x03\x04 placeholder for a movie the tests never read')
        else:
            shutil.copy2(s, d)

    for name in ('validate.py', 'systems.json', 'emulators.json', 'LICENSE', 'README.md'):
        p = src / name
        if p.is_file():
            shutil.copy2(p, dst / name)
    if (src / 'schema').is_dir():
        shutil.copytree(src / 'schema', dst / 'schema')

    selected = []
    for gk in keep_games:
        if (src / 'games' / gk).is_dir() and gk not in selected:
            selected.append(gk)

    def _game_flags(gkey):
        has_imp, has_topic = False, False
        for rj in (src / 'games' / gkey / 'runs').glob('*/run.json'):
            try:
                d = json.loads(rj.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if d.get('imported') and not any(
                    (a.get('user') or '').lower() == 'fan' for a in d.get('authors', [])):
                has_imp = True
            if (d.get('forum') or {}).get('topicId') and not d.get('withdrawn'):
                has_topic = True
        return has_imp, has_topic

    need_imp, need_topic = True, True
    for gk in selected:
        hi, ht = _game_flags(gk)
        if hi:
            need_imp = False
        if ht:
            need_topic = False

    if (need_imp or need_topic) and (src / 'games').is_dir():
        for gjson in sorted((src / 'games').glob('*/*/game.json')):
            gk = f'{gjson.parent.parent.name}/{gjson.parent.name}'
            if gk in selected:
                continue
            hi, ht = _game_flags(gk)
            if (need_imp and hi) or (need_topic and ht):
                selected.append(gk)
                if hi:
                    need_imp = False
                if ht:
                    need_topic = False
                if not (need_imp or need_topic):
                    break

    for gk in selected:
        shutil.copytree(src / 'games' / gk, dst / 'games' / gk, copy_function=_copy)

    # Collect every username referenced by kept games/runs so claimed author records
    # (and their claimedBy aliases) stay valid under validate.py.
    ref_users = set()
    kept_rids = set()
    for gk in selected:
        gj_path = dst / 'games' / gk / 'game.json'
        if gj_path.is_file():
            try:
                gd = json.loads(gj_path.read_text(encoding='utf-8'))
                if gd.get('createdBy'):
                    ref_users.add(gd['createdBy'].lower())
            except (OSError, ValueError):
                pass
        for rj in (dst / 'games' / gk / 'runs').glob('*/run.json'):
            try:
                rd = json.loads(rj.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if rd.get('id'):
                kept_rids.add(rd['id'])
            for a in rd.get('authors', []):
                if a.get('user'):
                    ref_users.add(a['user'].lower())
            if rd.get('submittedBy'):
                ref_users.add(rd['submittedBy'].lower())
            for roster in ('reproductions', 'verifications', 'likes', 'comments'):
                for item in rd.get(roster, []):
                    if item.get('user'):
                        ref_users.add(item['user'].lower())
                    inv = item.get('invalidated') or {}
                    if inv.get('by'):
                        ref_users.add(inv['by'].lower())
            for rep in rd.get('reports', []):
                for k in ('by', 'resolvedBy'):
                    if rep.get(k):
                        ref_users.add(rep[k].lower())
            for case in rd.get('cases', []):
                if case.get('openedBy'):
                    ref_users.add(case['openedBy'].lower())
                for v in case.get('verifiers', []):
                    ref_users.add(v.lower())
                for r_ in case.get('reaffirmations', []):
                    if r_.get('user'):
                        ref_users.add(r_['user'].lower())

    # Drop dangling cross-game related run pointers so sitebuild stays clean.
    for gk in selected:
        for rj in (dst / 'games' / gk / 'runs').glob('*/run.json'):
            try:
                rd = json.loads(rj.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if rd.get('related'):
                kept_rel = [rid for rid in rd['related'] if rid in kept_rids]
                if kept_rel != rd['related']:
                    if kept_rel:
                        rd['related'] = kept_rel
                    else:
                        rd.pop('related', None)
                    rj.write_text(json.dumps(rd, indent=1) + '\n', encoding='utf-8')

    (dst / 'authors').mkdir(exist_ok=True)
    if (src / 'authors').is_dir():
        for af in sorted((src / 'authors').glob('*.json')):
            try:
                rec = json.loads(af.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if not rec.get('claimed'):
                continue
            ul = (rec.get('username') or '').lower()
            cb = (rec.get('claimedBy') or '').lower()
            if ul in ref_users or (cb and cb in ref_users):
                shutil.copy2(af, dst / 'authors' / af.name)

    # Fresh logs and empty groups so live archive drift (like nes/pinball joining
    # a real group) never breaks the suite.
    (dst / 'groups.json').write_text('{"groups": []}\n', encoding='utf-8')
    (dst / 'edits.json').write_text('{"events": []}\n', encoding='utf-8')
    (dst / 'deletions.json').write_text('{"events": []}\n', encoding='utf-8')
    (dst / 'claims.json').write_text('{"requests": []}\n', encoding='utf-8')
    (dst / 'roles.json').write_text('{"events": []}\n', encoding='utf-8')


def temp_dir():
    """A TemporaryDirectory that picks a location with enough free space.

    If the system default temp directory is low on space (< 2 GB) but the repository's
    drive has more space, places the temporary directory under .tmp in the repo.
    """
    import os
    import shutil
    import tempfile
    override = os.environ.get('TAR_TEST_TMP')
    if override:
        return tempfile.TemporaryDirectory(dir=override)
    try:
        _, _, temp_free = shutil.disk_usage(tempfile.gettempdir())
        if temp_free < 2 * 1024 * 1024 * 1024:
            repo_root = pathlib.Path(__file__).resolve().parent.parent
            _, _, repo_free = shutil.disk_usage(str(repo_root))
            if repo_free > temp_free:
                scratch = repo_root / '.tmp'
                scratch.mkdir(exist_ok=True)
                return tempfile.TemporaryDirectory(dir=str(scratch))
    except Exception:
        pass
    return tempfile.TemporaryDirectory()


def run_spec(rid, game='nes/testgame', goal='fastest', authors=('Ada',),
             frames=6000, **extra):
    """One run; `extra` overrides or adds any run.json field."""
    spec = {'id': rid, 'game': game, 'goal': goal, 'authors': list(authors),
            'frames': frames}
    spec.update(extra)
    return spec


def make_archive(root, runs, systems=None, experts=None, authors_extra=None, ratified=None, empty_games=None, claims=None,
                 game_titles=None, categories=None, nonmembers=None, groups=None, role_events=None,
                 game_props=None):
    """Write a valid archive containing exactly `runs`.

    runs: list of dicts from run_spec(). Recognised keys beyond run.json's own
    fields: game ('sys/slug'), goal (category option key), authors (names),
    frames, notes (notes.md body).
    Returns the archive path.
    """
    root = pathlib.Path(root)
    systems = dict(systems or DEFAULT_SYSTEMS)
    # {'sys/slug': {'ratifiedBy': 'Who', 'ratifiedAt': '2026-01-01'}}
    ratified = dict(ratified or {})
    game_titles = dict(game_titles or {})
    game_props = dict(game_props or {})   # game key -> extra game.json fields (#44)
    (root / 'authors').mkdir(parents=True, exist_ok=True)
    (root / 'systems.json').write_text(json.dumps(systems, indent=1) + '\n')
    # roles are a log of grants, so a fixture roster is a list of grant events
    events = [{'user': e['user'], 'role': 'expert', 'scope': e['scope'],
               'action': 'granted', 'by': e.get('appointedBy', 'founder'),
               'date': e.get('appointedAt', '2026-01-01'),
               'reason': e.get('reason', 'fixture appointment')}
              for e in (experts or [{'user': 'Root', 'scope': 'site'}])]
    events += list(role_events or [])
    (root / 'roles.json').write_text(json.dumps({'events': events}, indent=1) + '\n')
    if groups:
        (root / 'groups.json').write_text(json.dumps({'groups': list(groups)}, indent=1) + '\n')
    # a game with no runs yet, exactly as /api/game/create writes one: an
    # empty goal list and nothing else. The build crashed on the first real
    # one, so every fixture archive can carry one from now on.
    for gk in (empty_games or []):
        gdir = root / 'games' / gk
        (gdir / 'runs').mkdir(parents=True, exist_ok=True)
        (gdir / 'game.json').write_text(json.dumps(
            {'title': gk.split('/')[1].replace('-', ' ').title(),
             'system': gk.split('/')[0], 'established': True,
             'ratifiedBy': 'Root', 'ratifiedAt': '2026-03-01'}, indent=1) + '\n')
        (gdir / 'categories.json').write_text(json.dumps(
            {'dimensions': [{'key': 'goal', 'name': 'Goal', 'options': []}]},
            indent=1) + '\n')
    if claims is not None:
        (root / 'claims.json').write_text(json.dumps({'requests': list(claims)},
                                                     indent=1) + '\n')

    names = {}
    for spec in runs:
        for a in spec['authors']:
            names.setdefault(a.lower(), a)
        for act in ('reproductions', 'verifications'):
            for x in spec.get(act, []):
                names.setdefault(x['user'].lower(), x['user'])
        for l in spec.get('likes', []) + spec.get('comments', []):
            names.setdefault(l['user'].lower(), l['user'])
    for e in (experts or []):          # an expert is a member like anyone else
        names.setdefault(e['user'].lower(), e['user'])
    for a in (authors_extra or []):
        names.setdefault(a.lower(), a)
    # authors/ is the member list: a name credited on a run without a record is
    # a non-member, and gets nothing but the credit
    outsiders = {n.lower() for n in (nonmembers or [])}
    for low, canon in names.items():
        if low in outsiders:
            continue
        safe_low = ''.join(c if c.isalnum() or c in '._-' else '_' for c in low)
        (root / 'authors' / f'{safe_low}.json').write_text(json.dumps(
            {'username': canon, 'claimed': True}, indent=1) + '\n')

    seen_games = {}
    for spec in runs:
        sys_slug, gslug = spec['game'].split('/')
        gdir = root / 'games' / sys_slug / gslug
        if spec['game'] not in seen_games:
            gdir.mkdir(parents=True, exist_ok=True)
            (gdir / 'game.json').write_text(json.dumps(
                {'title': game_titles.get(spec['game'], gslug.replace('-', ' ').title()),
                 'system': sys_slug, 'established': True,
                 **(ratified.get(spec['game']) or {}),
                 **(game_props.get(spec['game']) or {})}, indent=1) + '\n')
            seen_games[spec['game']] = categories.copy() if categories else {
                'dimensions': [{'key': 'goal', 'name': 'Goal', 'options': []}]}
        cats = seen_games[spec['game']]
        goal_dim = cats['dimensions'][0]
        if spec['goal'] != 'unclassified' and spec['goal'] not in {
                o['key'] for o in goal_dim['options']}:
            goal_dim['options'].append({'key': spec['goal'],
                                        'label': spec['goal'].replace('-', ' '),
                                        'rule': 'Test rule.',
                                        **({'metrics': spec['goal_metrics']}
                                           if spec.get('goal_metrics') is not None else {})})
        # how the selectors are offered (buttons by default, or a dropdown)
        if spec.get('selector'):
            goal_dim['selector'] = spec['selector']
        if spec.get('sub_selector'):
            next(o for o in goal_dim['options'] if o['key'] == spec['goal'])['subSelector'] = spec['sub_selector']
        # a subcategory (#43): the run names it, the option defines it
        if spec.get('sub'):
            opt = next(o for o in goal_dim['options'] if o['key'] == spec['goal'])
            subs = opt.setdefault('subcategories', [])
            if spec['sub'] not in {x['key'] for x in subs}:
                subs.append({'key': spec['sub'], 'label': spec['sub'].replace('-', ' '),
                             'rule': f"Sub rule {spec['sub']}."})

        rid = spec['id']
        rdir = gdir / 'runs' / rid
        rdir.mkdir(parents=True, exist_ok=True)
        video_only = bool(spec.get('videoOnly'))
        if not video_only:
            (rdir / f'{rid}.bk2').write_bytes(b'PK\x03\x04 test movie')
        (rdir / 'thumb.png').write_bytes(PNG)
        run = {
            'id': rid, 'game': spec['game'],
            'category': {'goal': spec['goal'], **({'sub': spec['sub']} if spec.get('sub') else {})},
            'authors': [{'user': a} for a in spec['authors']],
            **({} if video_only else
               {'movie': {'file': f'{rid}.bk2', 'format': 'bk2',
                          'frames': spec['frames'], 'rerecords': 10,
                          'start': 'power-on'}}),
            'thumbnail': 'thumb.png',
            'contract': {'emulator': 'BizHawk 2.11'},
            'status': spec.get('status',
                               {'reproduced': 'not-applicable', 'verified': 'none'} if video_only else
                               {'reproduced': 'none', 'verified': 'none'}),
            'encodes': [{'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=abc123DEF45'}],
            'submitted': spec.get('submitted', '2026-01-01T00:00:00Z'),
            'submittedBy': spec['authors'][0],
        }
        for k, v in spec.items():
            if k in ('id', 'game', 'goal', 'sub', 'selector', 'sub_selector', 'authors', 'frames', 'notes', 'goal_metrics'):
                continue
            run[k] = v
        for act, prefix in (('reproductions', 'reproductions'),):
            if run.get(act):
                (rdir / prefix).mkdir(exist_ok=True)
                for i, x in enumerate(run[act], 1):
                    shot = x.setdefault('screenshot', f'{prefix}/{i}-{x["user"]}.png')
                    (rdir / shot).write_bytes(PNG)
        (rdir / 'run.json').write_text(json.dumps(run, indent=1) + '\n')
        if spec.get('notes'):
            (rdir / 'notes.md').write_text(spec['notes'])

    for gkey, cats in seen_games.items():
        sys_slug, gslug = gkey.split('/')
        (root / 'games' / sys_slug / gslug / 'categories.json').write_text(
            json.dumps(cats, indent=1) + '\n')
    return root


def wait_pushed(work, origin, timeout=60):
    """Wait until everything the archivist committed in `work` is on `origin`
    (a bare repository). Writes commit locally and answer; the archivist
    pushes them in the background, so a suite that reads origin waits for
    the push the way a reader waits for the site. Returns True once they
    agree."""
    import subprocess as _sp
    import time as _t
    deadline = _t.time() + timeout
    gitdir = pathlib.Path(work) / '.git'
    while True:
        # the branch, not HEAD: while the archivist puts its commits on top of
        # something pushed from elsewhere, HEAD passes through origin's own
        # commit and would match before the rebased commits are pushed
        mid_rebase = (gitdir / 'rebase-merge').exists() or (gitdir / 'rebase-apply').exists()
        head = _sp.run(['git', 'rev-parse', 'refs/heads/main'], cwd=str(work),
                       capture_output=True, text=True).stdout.strip()
        there = _sp.run(['git', '--git-dir', str(origin), 'rev-parse', 'main'],
                        capture_output=True, text=True).stdout.strip()
        if head and head == there and not mid_rebase:
            return True
        if _t.time() > deadline:
            return False
        _t.sleep(0.2)
