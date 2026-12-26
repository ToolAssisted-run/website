#!/usr/bin/env python3
"""Robustness tests: what happens when git, concurrency or the outside world
misbehave.

Intake holds a single git checkout and a global lock. The failure that matters
is not one bad request but one bad request that leaves the checkout wedged, so
every later submission fails too. These tests break things on purpose and then
assert the service still works.

Hermetic: scratch bare remote in a temp dir, no network, no real archive.

Usage: tests/test_robustness.py [real_archive_dir]
"""
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402
from test_security import call, free_port, KEY   # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
if len(sys.argv) > 1:
    REAL_ARCHIVE = pathlib.Path(sys.argv[1])
elif (pathlib.Path.home() / 'ToolAssisted-archive').exists():
    REAL_ARCHIVE = pathlib.Path.home() / 'ToolAssisted-archive'
elif (pathlib.Path.home() / '~' / 'ToolAssisted-archive').exists():
    REAL_ARCHIVE = pathlib.Path.home() / '~' / 'ToolAssisted-archive'
else:
    REAL_ARCHIVE = pathlib.Path.home() / 'ToolAssisted-archive'
JPG = b'\xff\xd8\xff' + b'\0' * 60

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))
    if not cond:
        failures.append(name)


def git(*args, cwd, check=True):
    return subprocess.run(['git', *args], cwd=str(cwd), check=check,
                          capture_output=True, text=True)


def other_pushes(other, filename, text):
    """Somebody else commits to the same branch, from their own clone. The
    archivist pushes in the background, so like any other writer this one
    may find origin moved under it, and simply tries again."""
    for attempt in range(10):
        git('fetch', '-q', 'origin', cwd=other)
        git('reset', '-q', '--hard', 'origin/main', cwd=other)
        (other / filename).write_text(text, encoding='utf-8')
        git('add', '-A', cwd=other)
        git('-c', 'user.name=o', '-c', 'user.email=o@o', 'commit', '-qm',
            f'other work: {filename}', cwd=other)
        if git('push', '-q', 'origin', 'main', cwd=other, check=False).returncode == 0:
            return
        time.sleep(0.5)
    raise RuntimeError(f'could not push {filename} from outside')


def main():
    import http.server
    with mkarchive.temp_dir() as td:
        td = pathlib.Path(td)
        seed = td / 'seed'
        mkarchive.make_archive(seed, [
            mkarchive.run_spec('M900501', frames=5000, authors=['Ada']),
        ])
        shutil.copy2(REAL_ARCHIVE / 'validate.py', seed / 'validate.py')
        shutil.copytree(REAL_ARCHIVE / 'schema', seed / 'schema', dirs_exist_ok=True)
        (seed / 'authors' / 'member.json').write_text(
            json.dumps({'username': 'Member', 'claimed': True}, indent=1))
        git('init', '-q', '-b', 'main', cwd=seed)
        git('-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A', cwd=seed)
        git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'seed', cwd=seed)
        origin = td / 'origin.git'
        subprocess.run(['git', 'clone', '-q', '--bare', str(seed), str(origin)], check=True)
        work = td / 'work'
        subprocess.run(['git', 'clone', '-q', f'file://{origin}', str(work)], check=True)
        git('config', 'user.name', 'robust-test', cwd=work)
        git('config', 'user.email', 't@t', cwd=work)

        # a second clone stands in for "somebody else pushing"
        other = td / 'other'
        subprocess.run(['git', 'clone', '-q', f'file://{origin}', str(other)], check=True)
        git('config', 'user.name', 'other', cwd=other)
        git('config', 'user.email', 'o@o', cwd=other)

        pages = td / 'mock'
        (pages / 'thumbs' / 'goodvid12345').mkdir(parents=True)
        (pages / 'thumbs' / 'goodvid12345' / 'maxresdefault.jpg').write_bytes(JPG)
        hport = free_port()

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

        httpd = http.server.ThreadingHTTPServer(
            ('127.0.0.1', hport), lambda *a, **k: Quiet(*a, directory=str(pages), **k))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        port = free_port()
        import os
        env = dict(os.environ) if os.name == 'nt' else dict(PATH='/usr/bin:/bin')
        env.update(dict(SUBMIT_KEY=KEY, ARCHIVE_DIR=str(work), ARCHIVIST_BRANCH='main',
                   GIT_SSH_COMMAND='ssh', PORT=str(port), DISCOURSE_KEY='',
                   ROLE_2FA_FROM='never',
                   CLAIMS_FILE=str(td / 'claims.json'),
                   CLAIM_FETCH_BASE=f'http://127.0.0.1:{hport}/',
                   THUMB_FETCH_BASE=f'http://127.0.0.1:{hport}/thumbs/',
                   SESSION_SECRET='x', SELF_URL=f'http://127.0.0.1:{port}',
                   SITE_ORIGIN='https://toolassisted.run',
                   ARCHIVE_REFRESH_SECONDS='1',
                   HOME=str(td)))
        if os.name != 'nt':
            env['PATH'] = '/usr/bin:/bin'
        if 'PYTHONPATH' in os.environ:
            env['PYTHONPATH'] = os.environ['PYTHONPATH']
        log = (td / 'log').open('w')
        proc = subprocess.Popen([sys.executable, str(REPO / 'archivist/archivist.py')],
                                env=env, stdout=log, stderr=subprocess.STDOUT)
        U = f'http://127.0.0.1:{port}'
        sub = {'key': KEY, 'submitter': 'Member', 'game': 'nes/testgame',
               'goal': 'fastest', 'authors': 'Member', 'consent': 'yes', 'time': '1:00.000',
               'encode': 'https://youtu.be/goodvid12345'}
        try:
            for _ in range(60):
                try:
                    urllib.request.urlopen(U + '/api/me', timeout=5)
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                print((td / 'log').read_text()[-2000:])
                sys.exit('archivist did not start')

            # ---------- a concurrent push must not wedge intake ----------
            # somebody else commits to the same branch behind the archivist's back
            other_pushes(other, 'CONCURRENT.md', 'another writer\n')

            code, r, _ = call(U + '/api/submit', dict(sub), files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('submission still succeeds after someone else pushed', code == 200, str(r)[:160])
            first_id = r.get('id')

            # ---------- a wedged checkout heals itself ----------
            # What a crashed request leaves behind: modified tracked files in
            # the worktree. If the same file also moved upstream, a plain
            # `git checkout -B` refuses ("local changes would be overwritten")
            # and every later request fails the same way until someone
            # intervenes on the server.
            other_pushes(other, 'CONFLICT.md', 'remote content\n')
            (work / 'CONFLICT.md').write_text('half-written local content\n')
            (work / 'systems.json').write_text('{"corrupt": true}\n')
            git('fetch', '-q', 'origin', cwd=work)
            wedged = git('checkout', '-q', '-B', 'main', 'origin/main',
                         cwd=work, check=False).returncode != 0
            ck('the simulated state really does wedge a plain checkout', wedged)

            code, r, _ = call(U + '/api/submit', dict(sub), files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('intake recovers from a wedged checkout', code == 200, str(r)[:140])
            ck('the half-written file never reached the archive',
               json.loads((work / 'systems.json').read_text()) != {'corrupt': True},
               (work / 'systems.json').read_text()[:80])
            second_id = r.get('id')
            ck('ids keep advancing', first_id and second_id and second_id != first_id,
               f'{first_id} then {second_id}')

            # ---------- concurrent submissions get distinct ids ----------
            results = []

            def submit_one(n):
                c, rr, _ = call(U + '/api/submit', dict(sub), files={'movie': ('m.bk2', mkarchive.unique_movie())})
                results.append((c, rr.get('id')))

            threads = [threading.Thread(target=submit_one, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=180)
            ok_ids = [i for c, i in results if c == 200 and i]
            ck('every concurrent submission is archived', len(ok_ids) == 6,
               str(sorted(results)))
            ck('concurrent submissions never share an id',
               len(set(ok_ids)) == len(ok_ids), str(sorted(ok_ids)))

            # ---------- a rejected request leaves nothing behind ----------
            # writes go out to origin in the background: let the last ones land
            ck('the writes so far reached origin', mkarchive.wait_pushed(work, origin))
            before = git('rev-parse', 'HEAD', cwd=other).stdout.strip()
            git('fetch', '-q', 'origin', cwd=other)
            before = git('rev-parse', 'origin/main', cwd=other).stdout.strip()
            code, r, _ = call(U + '/api/submit', dict(sub, encode='https://example.com/nope'),
                              files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('a bad submission is rejected', code == 400, str(r)[:120])
            git('fetch', '-q', 'origin', cwd=other)
            after = git('rev-parse', 'origin/main', cwd=other).stdout.strip()
            ck('a rejected submission commits nothing', before == after, f'{before[:8]} -> {after[:8]}')

            # and the next good one still works
            code, r, _ = call(U + '/api/submit', dict(sub), files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('intake still healthy after a rejection', code == 200, str(r)[:120])

            # ---------- a write the archive's own rules reject ----------
            # The gate is in commit_push: validate.py runs over the tree
            # before the commit, and a complaint naming a path this request
            # wrote refuses it, so an invalid state never reaches history
            # (2.8.2 leaves nothing to be rewritten afterwards). The rule is
            # pushed like any other content, because a refusal resets the
            # checkout and anything merely planted in it would go with it.
            canary = (work / 'validate.py').read_text(encoding='utf-8')
            # the archive stops accepting one text format: intake has to stop
            # taking it too, at the door, without waiting for the commit gate
            ck('the fixture validator lists .lua', "'.lua'," in canary)
            canary = canary.replace("'.lua',", '', 1).replace(
                'if errors:',
                "for _p in ROOT.glob('games/*/*/runs/M*'):\n"
                "    if 'gatecanary' in ((_p / 'notes.md').read_text(encoding='utf-8')\n"
                "                         if (_p / 'notes.md').exists() else ''):\n"
                "        err(f'{_p}: fixture canary refuses this run')\n"
                '\nif errors:', 1)
            other_pushes(other, 'validate.py', canary)
            for _ in range(60):     # the checkout refreshes on its own clock
                if 'gatecanary' in (work / 'validate.py').read_text(encoding='utf-8'):
                    break
                try:    # a read refreshes the checkout on its own clock
                    urllib.request.urlopen(
                        U + '/api/categories?game=nes/testgame', timeout=5).read()
                except OSError:
                    pass
                time.sleep(1)
            ck('the planted rule reached the checkout',
               'gatecanary' in (work / 'validate.py').read_text(encoding='utf-8'))
            mkarchive.wait_pushed(work, origin)
            git('fetch', '-q', 'origin', cwd=other)
            before = git('rev-parse', 'origin/main', cwd=other).stdout.strip()
            code, r, _ = call(U + '/api/submit', dict(sub),
                              files={'movie': ('m.bk2', mkarchive.unique_movie()),
                                     'attachments': ('helper.lua', b'-- helper\n')})
            ck('intake refuses what the archive no longer accepts, at the door',
               code == 400 and 'allowed' in str(r.get('error', '')), str(r)[:200])
            code, r, _ = call(U + '/api/submit', dict(sub, notes='gatecanary'),
                              files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('a write the archive would refuse is refused', code == 422, str(r)[:200])
            ck('and the member is told what the archive said',
               'canary' in str(r.get('detail', '')), str(r)[:200])
            git('fetch', '-q', 'origin', cwd=other)
            after = git('rev-parse', 'origin/main', cwd=other).stdout.strip()
            ck('a refused write commits nothing', before == after,
               f'{before[:8]} -> {after[:8]}: '
               + git('log', '--format=%s', f'{before}..{after}', cwd=other).stdout.strip()[:300])
            # the refusal put the checkout back the way origin has it:
            # intake is healthy, not wedged, and takes the next write
            code, r, _ = call(U + '/api/submit', dict(sub),
                              files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('intake still healthy after a refused write', code == 200, str(r)[:120])

            # ---------- origin unreachable: the write is kept, and goes out later ----------
            # A write commits on the server and answers; GitHub is reached
            # in the background. So an origin that cannot be reached (a
            # revoked deploy key, a GitHub outage) refuses nothing: the act
            # is committed and validated here, and goes out once origin
            # answers again. Before, every write failed for as long as
            # GitHub did.
            mkarchive.wait_pushed(work, origin)
            git('fetch', '-q', 'origin', cwd=other)
            before = git('rev-parse', 'origin/main', cwd=other).stdout.strip()
            good_url = git('remote', 'get-url', 'origin', cwd=work).stdout.strip()
            git('remote', 'set-url', 'origin', str(td / 'no-such-origin.git'), cwd=work)
            code, r, _ = call(U + '/api/submit', dict(sub),
                              files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('a write is accepted while origin cannot be reached', code == 200, str(r)[:200])
            held_id = r.get('id')
            ck('and it is committed on the server',
               held_id and git('log', '-1', '--format=%s', cwd=work).stdout.find(held_id) >= 0,
               git('log', '-1', '--format=%s', cwd=work).stdout[:120])
            time.sleep(2)
            git('fetch', '-q', 'origin', cwd=other)
            ck('nothing reached origin while it was unreachable',
               before == git('rev-parse', 'origin/main', cwd=other).stdout.strip())
            health = json.loads(urllib.request.urlopen(U + '/api/health', timeout=10).read())
            ck('the health check says commits are waiting, and why',
               (health.get('sync') or {}).get('unpushed_since')
               and (health.get('sync') or {}).get('error'), str(health.get('sync')))
            git('remote', 'set-url', 'origin', good_url, cwd=work)
            ck('the held write goes out once origin answers again',
               mkarchive.wait_pushed(work, origin, timeout=90))
            git('fetch', '-q', 'origin', cwd=other)
            ck('and it is on origin',
               held_id in git('log', '-3', '--format=%s', 'origin/main', cwd=other).stdout)
            code, r, _ = call(U + '/api/submit', dict(sub),
                              files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('intake carries on', code == 200, str(r)[:120])

            # ---------- a file the service may not write: said, not a crash ----------
            # The deploy pulled the archive as root, so a file a direct push
            # had changed came back root's: the unprivileged service could
            # read systems.json and never write it. write_text raised
            # PermissionError, no handler knew it, Flask answered with an
            # HTML page, and the page (which parses every answer as JSON)
            # told somebody adding a system "network error; the archivist may
            # be unreachable" about a service that was up. Only the two
            # failures somebody had already met answered in JSON, so the rule
            # is the general one now: nothing unforeseen answers in anything
            # else. A process that is root ignores the mode, so there is
            # nothing to refuse there.
            if os.name == 'nt' or os.geteuid() != 0:
                mkarchive.wait_pushed(work, origin)
                git('fetch', '-q', 'origin', cwd=other)
                before = git('rev-parse', 'origin/main', cwd=other).stdout.strip()
                systems_file = work / 'systems.json'
                was = systems_file.stat().st_mode
                newsys = {'key': KEY, 'expert': 'Member', 'name': 'Probe Machine'}
                systems_file.chmod(0o444)
                try:
                    code, r, hdrs = call(U + '/api/system/create', dict(newsys),
                                         origin='https://toolassisted.run')
                finally:
                    systems_file.chmod(was)
                ck('a file the service may not write is a refusal it can state',
                   code == 500 and 'raw' not in r and r.get('ok') is False, str(r)[:200])
                ck('and it names the file, so the operator knows where to look',
                   'systems.json' in str(r.get('error', '')), str(r)[:200])
                ck('and says nothing was written, and that trying again will not help',
                   'nothing was written' in str(r.get('error', '')).lower()
                   and 'again' in str(r.get('error', '')), str(r)[:300])
                ck('and the page is allowed to read it (CORS survives the failure)',
                   {k.lower(): v for k, v in hdrs.items()}.get(
                       'access-control-allow-origin') == 'https://toolassisted.run',
                   str(hdrs)[:200])
                ck('and no path on the server is given away',
                   str(work) not in json.dumps(r), str(r)[:300])
                git('fetch', '-q', 'origin', cwd=other)
                ck('nothing was committed by the write that could not happen',
                   before == git('rev-parse', 'origin/main', cwd=other).stdout.strip())
                code, r, _ = call(U + '/api/system/create', dict(newsys))
                ck('the same request lands once the file is the service\'s again',
                   code == 200 and r.get('key') == 'probe-machine', str(r)[:200])

            # ---------- git failing in the middle of a write ----------
            # The other half of the same cause: an object directory root made
            # is one the service cannot add to, so `git add` fails for
            # whichever write happens to hash into it, after the files are
            # already changed on disk. That is an error nobody foresaw by
            # name, and it still has to answer in JSON, commit nothing, and
            # not leave what it half wrote to be read as the record.
            if os.name != 'nt' and os.geteuid() != 0:
                mkarchive.wait_pushed(work, origin)
                git('fetch', '-q', 'origin', cwd=other)
                before = git('rev-parse', 'origin/main', cwd=other).stdout.strip()
                objects = work / '.git' / 'objects'
                locked = [objects] + [d for d in objects.iterdir() if d.is_dir()]
                modes = {d: d.stat().st_mode for d in locked}
                second = {'key': KEY, 'expert': 'Member', 'name': 'Second Probe'}
                for d in locked:
                    d.chmod(0o555)
                try:
                    code, r, _ = call(U + '/api/system/create', dict(second))
                finally:
                    for d, mode in modes.items():
                        d.chmod(mode)
                ck('a failure nobody foresaw still answers in JSON',
                   code == 500 and 'raw' not in r and r.get('ok') is False, str(r)[:200])
                ck('and does not claim the service is unreachable',
                   'unreachable' not in str(r.get('error', '')), str(r)[:200])
                ck('and carries a reference the operator can find in the log',
                   re.fullmatch(r'[0-9a-f]{8}', str(r.get('ref', ''))) is not None
                   and str(r.get('ref')) in (td / 'log').read_text(), str(r)[:200])
                ck('and gives away neither the path nor the error text',
                   str(work) not in json.dumps(r) and 'insufficient' not in json.dumps(r),
                   str(r)[:300])
                git('fetch', '-q', 'origin', cwd=other)
                ck('nothing was committed by the write git could not store',
                   before == git('rev-parse', 'origin/main', cwd=other).stdout.strip())
                # what it half wrote is still on disk; the very next request
                # must read origin's record, not that
                code, r, _ = call(U + '/api/system/create', dict(second, dry_run='1'))
                ck('what a failed write left behind is not read as the record',
                   code == 200 and 'second-probe' in r.get('would_create', {}), str(r)[:200])
                code, r, _ = call(U + '/api/submit', dict(sub),
                                  files={'movie': ('m.bk2', mkarchive.unique_movie())})
                ck('intake is healthy after git failed mid-write', code == 200, str(r)[:120])

            # ---------- Flask's own refusals are JSON under /api/ too ----------
            # A route that is not there, the wrong method: HTML pages as well,
            # and so "network error" to the page that asked.
            code, r, _ = call(U + '/api/no/such/thing', {'key': KEY})
            ck('a route that is not there says so in JSON',
               code == 404 and 'raw' not in r and r.get('ok') is False
               and bool(r.get('error')), str(r)[:200])
            code, r, _ = call(U + '/api/me', {'x': '1'})
            ck('the wrong method says so in JSON',
               code == 405 and 'raw' not in r and r.get('ok') is False
               and bool(r.get('error')), str(r)[:200])
            code, r, _ = call(U + '/no-such-page', method='GET')
            ck('a page outside the API keeps the answer a browser expects',
               code == 404 and 'raw' in r, str(r)[:200])

            # ---------- /api/build/wait returns a real boolean `live`, never a tuple ----------
            code, wb, _ = call(U + '/api/build/wait?serial=999999999&timeout=0.5', method='GET')
            ck('/api/build/wait timeout returns boolean live=False (never a 2-tuple)',
               code == 200 and wb.get('ok') is True and wb.get('live') is False, str(wb)[:200])

            # ---------- /api/health reports worker threads and circuit state ----------
            h2 = json.loads(urllib.request.urlopen(U + '/api/health', timeout=10).read())
            ck('/api/health reports live sync thread and degraded list',
               h2.get('ok') is True and isinstance(h2.get('degraded'), list)
               and (h2.get('threads') or {}).get('sync', {}).get('alive') is True,
               str(h2)[:300])

            # ---------- corrupt validate-cache.json self-heals automatically ----------
            mkarchive.wait_pushed(work, origin)
            (work / '.git' / 'validate-cache.json').write_text('{corrupt truncated json', encoding='utf-8')
            code, r, _ = call(U + '/api/submit', dict(sub),
                              files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('corrupt validate-cache.json self-heals instead of wedging writes',
               code == 200 and bool(r.get('id')), str(r)[:200])

            # ---------- fresh (0s-old) .git/index.lock is reaped on restart ----------
            mkarchive.wait_pushed(work, origin)
            proc.terminate()
            proc.wait(timeout=10)
            (work / '.git' / 'index.lock').write_text('simulated crash lock\n', encoding='utf-8')
            (work / '.git' / 'refs' / 'heads' / 'main.lock').write_text('simulated ref lock\n', encoding='utf-8')
            proc = subprocess.Popen([sys.executable, str(REPO / 'archivist/archivist.py')],
                                    env=env, stdout=log, stderr=subprocess.STDOUT)
            for _ in range(60):
                try:
                    urllib.request.urlopen(U + '/api/me', timeout=5)
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                ck('archivist restarted cleanly with fresh stale git locks', False)
            code, r, _ = call(U + '/api/submit', dict(sub),
                              files={'movie': ('m.bk2', mkarchive.unique_movie())})
            ck('fresh (0s-old) .git/index.lock and ref lock are reaped on startup',
               code == 200 and bool(r.get('id'))
               and not (work / '.git' / 'index.lock').exists()
               and not (work / '.git' / 'refs' / 'heads' / 'main.lock').exists(),
               str(r)[:200])
            ck('post-restart write reaches origin cleanly', mkarchive.wait_pushed(work, origin))

            # ---------- Discord 429 / 500 retry preserves spooled notifications ----------
            hook_attempts = []
            hook_port = free_port()

            class HookHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def do_POST(self):
                    length = int(self.headers.get('Content-Length') or 0)
                    body = self.rfile.read(length)
                    hook_attempts.append(json.loads(body.decode('utf-8')))
                    n = len(hook_attempts)
                    if n == 1:
                        self.send_response(429)
                        self.send_header('Retry-After', '1')
                        self.end_headers()
                    elif n == 2:
                        self.send_response(503)
                        self.end_headers()
                    else:
                        self.send_response(204)
                        self.end_headers()

            hook_srv = http.server.ThreadingHTTPServer(('127.0.0.1', hook_port), HookHandler)
            threading.Thread(target=hook_srv.serve_forever, daemon=True).start()
            try:
                sub_env = dict(env)
                sub_env['DISCORD_WEBHOOK_URL'] = f'http://127.0.0.1:{hook_port}/hook'
                sub_env['NOTIFY_SPOOL'] = str(td / 'retry-spool.json')
                sub_env['NOTIFY_LINK_WAIT_SECONDS'] = '0'
                probe = subprocess.run(
                    [sys.executable, '-c',
                     f'import sys, time; sys.path.insert(0, {str(REPO / "archivist")!r}); '
                     'import notify; '
                     'notify.notify_discord("retry-probe"); '
                     'deadline = time.time() + 20; '
                     'exec("while time.time() < deadline and notify._spool_read(): time.sleep(0.2)")'],
                    env=sub_env, capture_output=True, text=True, timeout=30,
                )
                ck('Discord 429 and 503 responses retry until delivered instead of dropping',
                   probe.returncode == 0 and len(hook_attempts) == 3
                   and not json.loads((td / 'retry-spool.json').read_text(encoding='utf-8')),
                   f'rc={probe.returncode} attempts={len(hook_attempts)} err={probe.stderr[-200:]}')
            finally:
                hook_srv.shutdown()

            # ---------- the archive is valid throughout ----------
            check = td / 'check'
            subprocess.run(['git', 'clone', '-q', f'file://{origin}', str(check)], check=True)
            v = subprocess.run([sys.executable, str(check / 'validate.py')],
                               capture_output=True, text=True)
            ck('archive validates after the whole ordeal', v.returncode == 0, v.stdout[-400:])
            ck('no junk file was published',
               not (check / 'CONFLICT.md').exists() or (check / 'CONCURRENT.md').exists(),
               'unexpected worktree leftovers were pushed')
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
            try:
                log.close()
            except Exception:
                pass
            httpd.shutdown()

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
