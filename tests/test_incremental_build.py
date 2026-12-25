#!/usr/bin/env python3
"""Incremental & warm-worker build correctness tests.

Verifies that persistent warm-worker builds (`generator/worker.py`) with
per-page hardlink reuse, wall JPEG caching, notes HTML caching, and
incremental git arrivals produce output that is byte-for-byte identical
(via `tools/golden_diff.py`) to fresh cold standalone `generator/build.py`
builds across real archive mutations:
  1. Baseline build
  2. Liking a run (updates run, author, home, browse; reuses unrelated pages)
  3. Notes edit with cross-run [M#] reference, then editing the referenced run
  4. Adding a game category and editing a game title
  5. Role change in roles.json (global chrome invalidation)
  6. Visit count update in visits.json (no git commit)

Usage: tests/test_incremental_build.py [real_archive_dir]
"""
import json
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
ARCHIVE = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path.home() / 'ToolAssisted-archive')
BUILD_PY = REPO / 'generator' / 'build.py'
WORKER_PY = REPO / 'generator' / 'worker.py'
GOLDEN_DIFF = REPO / 'tools' / 'golden_diff.py'

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''), flush=True)
    if not cond:
        failures.append(name)


def _git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo, msg):
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-q', '-m', msg)
    return _git(repo, 'rev-parse', 'HEAD')


def _cold_build(repo, out, visits):
    env = dict(os.environ, SITE_VISITS_FILE=str(visits))
    for k in ('SITE_CACHE_DIR', 'SITE_PREV_BUILD', 'SITE_CLEAN_TREE_SHA'):
        env.pop(k, None)
    r = subprocess.run([sys.executable, '-X', 'utf8', str(BUILD_PY), str(repo), str(out)],
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(f'cold build failed: {r.stderr or r.stdout}')


def _golden_ok(cold_dir, inc_dir):
    r = subprocess.run([sys.executable, str(GOLDEN_DIFF), str(cold_dir), str(inc_dir), '--show'],
                       capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr)[:1200]


def main():
    with mkarchive.temp_dir() as td:
        td = pathlib.Path(td)
        repo = td / 'archive'
        cache_dir = td / 'cache'
        visits = td / 'visits.json'
        visits.write_text(json.dumps({}), encoding='utf-8')

        mkarchive.copy_lightened(ARCHIVE, repo)
        # Keep only a manageable slice of games + synthetic fixture runs so the
        # 6 cold+incremental golden diffs complete in ~10 seconds.
        keep_games = sorted(repo.glob('games/*/*/game.json'))[:18]
        keep_dirs = {g.parent for g in keep_games}
        for g in list(repo.glob('games/*/*/game.json')):
            if g.parent not in keep_dirs:
                import shutil
                shutil.rmtree(g.parent, ignore_errors=True)
        # Drop empty system dirs and trim groups.json to surviving games
        surviving = {f'{g.parent.parent.name}/{g.parent.name}' for g in repo.glob('games/*/*/game.json')}
        gpath = repo / 'groups.json'
        if gpath.is_file():
            gdoc = json.loads(gpath.read_text(encoding='utf-8'))
            for gr in gdoc.get('groups', []):
                gr['games'] = [k for k in gr.get('games', []) if k in surviving]
            gpath.write_text(json.dumps(gdoc, indent=1), encoding='utf-8')

        # Ensure at least two known runs exist
        all_runs = sorted(repo.glob('games/*/*/runs/*/run.json'))
        ck('fixture has at least 2 runs', len(all_runs) >= 2, str(len(all_runs)))
        r1_path, r2_path = all_runs[0], all_runs[1]
        r1_doc = json.loads(r1_path.read_text(encoding='utf-8'))
        r2_doc = json.loads(r2_path.read_text(encoding='utf-8'))
        r1_id, r2_id = r1_doc['id'], r2_doc['id']

        # Ensure a known member exists for liking/roles
        (repo / 'authors' / 'incrtester.json').write_text(
            json.dumps({'username': 'IncrTester', 'claimed': True}, indent=1) + '\n',
            encoding='utf-8',
        )

        _git(repo, 'init', '-q', '-b', 'main')
        _git(repo, 'config', 'user.email', 'test@toolassisted.run')
        _git(repo, 'config', 'user.name', 'Test')
        sha = _commit(repo, 'Initial fixture')

        worker = subprocess.Popen(
            [sys.executable, '-X', 'utf8', str(WORKER_PY)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
        )

        def warm_build(name, sha_cur, prev_dir):
            out = td / f'warm-{name}'
            req = {
                'archive': str(repo),
                'out': str(out),
                'visits': str(visits),
                'cache_dir': str(cache_dir),
                'prev_build': str(prev_dir) if prev_dir else '',
                'clean_sha': sha_cur,
                'blurhash_cache': str(cache_dir / 'blurhash.json'),
            }
            worker.stdin.write(json.dumps(req) + '\n')
            worker.stdin.flush()
            line = worker.stdout.readline()
            res = json.loads(line)
            if not res.get('ok'):
                raise RuntimeError(f'warm build {name} failed: {res}')
            return out, res['stats']

        try:
            # 1. Baseline
            w1, st1 = warm_build('1', sha, None)
            c1 = td / 'cold-1'
            _cold_build(repo, c1, visits)
            ok, diff = _golden_ok(c1, w1)
            ck('baseline warm worker build matches cold build byte-for-byte', ok, diff)

            # 2. Like a run
            r1_doc = json.loads(r1_path.read_text(encoding='utf-8'))
            r1_doc.setdefault('likes', []).append({'user': 'IncrTester', 'date': '2026-12-25'})
            r1_path.write_text(json.dumps(r1_doc, indent=1), encoding='utf-8')
            sha = _commit(repo, f'Like {r1_id}')
            w2, st2 = warm_build('2', sha, w1)
            c2 = td / 'cold-2'
            _cold_build(repo, c2, visits)
            ok, diff = _golden_ok(c2, w2)
            ck('like mutation reuses unchanged pages', st2['reused'] > 0 and st2['wall_hits'] > 0, str(st2))
            ck('like mutation incremental build matches cold build byte-for-byte', ok, diff)

            # 3. Cross-reference [M#] in notes.md, then edit referenced run
            (r1_path.parent / 'notes.md').write_text(
                f'Comparing routes against [{r2_id}] and [user:IncrTester].\n',
                encoding='utf-8',
            )
            r1_doc['notesFormat'] = 'markdown'
            r1_path.write_text(json.dumps(r1_doc, indent=1), encoding='utf-8')
            sha = _commit(repo, f'Add cross-ref note on {r1_id}')
            w3a, _ = warm_build('3a', sha, w2)
            # Now mutate the referenced run r2 (change its duration/game title)
            r2_gpath = r2_path.parent.parent.parent / 'game.json'
            r2_gdoc = json.loads(r2_gpath.read_text(encoding='utf-8'))
            r2_gdoc['title'] = r2_gdoc['title'] + ' DX'
            r2_gpath.write_text(json.dumps(r2_gdoc, indent=1), encoding='utf-8')
            sha = _commit(repo, f'Rename referenced game for {r2_id}')
            w3b, st3b = warm_build('3b', sha, w3a)
            c3b = td / 'cold-3b'
            _cold_build(repo, c3b, visits)
            ok, diff = _golden_ok(c3b, w3b)
            ck('cross-referenced [M#] run page invalidates cleanly when target changes', ok, diff)
            ck('cross-reference mutation still reuses unrelated pages', st3b['reused'] > 0, str(st3b))

            # 4. Add category to a game
            g1_dir = r1_path.parent.parent.parent
            cpath = g1_dir / 'categories.json'
            cdoc = json.loads(cpath.read_text(encoding='utf-8'))
            cdoc['dimensions'][0]['options'].append({
                'key': 'low-percent', 'label': 'Low%', 'rule': f'Beat the game; see [{r2_id}].',
            })
            cpath.write_text(json.dumps(cdoc, indent=1), encoding='utf-8')
            sha = _commit(repo, 'Add category low-percent')
            w4, st4 = warm_build('4', sha, w3b)
            c4 = td / 'cold-4'
            _cold_build(repo, c4, visits)
            ok, diff = _golden_ok(c4, w4)
            ck('category add incremental build matches cold build byte-for-byte', ok, diff)

            # 5. Role grant in roles.json (global chrome change)
            roles_path = repo / 'roles.json'
            roles_doc = json.loads(roles_path.read_text(encoding='utf-8')) if roles_path.is_file() else {'events': []}
            roles_doc['events'].append({
                'user': 'IncrTester', 'role': 'expert', 'scope': 'site',
                'action': 'granted', 'by': 'committee', 'date': '2026-12-25',
                'reason': 'incremental test grant',
            })
            roles_path.write_text(json.dumps(roles_doc, indent=1), encoding='utf-8')
            sha = _commit(repo, 'Grant site expert to IncrTester')
            w5, st5 = warm_build('5', sha, w4)
            c5 = td / 'cold-5'
            _cold_build(repo, c5, visits)
            ok, diff = _golden_ok(c5, w5)
            ck('role change invalidates global chrome cleanly', st5['reused'] == 0, str(st5))
            ck('role change incremental build matches cold build byte-for-byte', ok, diff)

            # 6. Visit count update (no git commit!)
            visits.write_text(json.dumps({r1_id: 42, r2_id: 7}), encoding='utf-8')
            w6, st6 = warm_build('6', sha, w5)
            c6 = td / 'cold-6'
            _cold_build(repo, c6, visits)
            ok, diff = _golden_ok(c6, w6)
            ck('visit update reuses visit-independent pages', st6['reused'] > 0, str(st6))
            ck('visit update incremental build matches cold build byte-for-byte', ok, diff)
        finally:
            try:
                worker.stdin.write(json.dumps({'cmd': 'quit'}) + '\n')
                worker.stdin.flush()
                worker.wait(timeout=5)
            except Exception:
                worker.kill()

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
