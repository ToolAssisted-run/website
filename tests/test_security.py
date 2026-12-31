#!/usr/bin/env python3
"""Archivist security and branch-coverage tests.

test_archivist.py walks the happy paths of the community loop. This suite goes
after the ways the service could be made to misbehave: cross-site writes,
forged or expired sessions, tampered SSO responses, names that try to shape
filesystem paths, files that lie about what they are, bodies that are too big,
and the expert-scope rules that decide who may act on what.

Everything runs against a scratch bare git remote and a local mock of the
outside world: no real archive is touched, nothing is pushed anywhere.

Usage: tests/test_security.py
"""
import base64
import hashlib
import hmac
import http.server
import io
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
REAL_ARCHIVE = pathlib.Path(sys.argv[1] if len(sys.argv) > 1
                            else pathlib.Path.home() / 'ToolAssisted-archive')
KEY = 'testkey'
SSO_SECRET = 'testssosecret'
SESSION_SECRET = 'testsessionsecret'
SITE_ORIGIN = 'https://toolassisted.run'
FORUM_ORIGIN = None   # set to the local mock once its port is known
PNG = mkarchive.PNG
JPG = b'\xff\xd8\xff' + b'\0' * 60

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))
    if not cond:
        failures.append(name)


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def bk2():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('Header.txt', 'Platform NES\nrerecordCount 7\n')
        z.writestr('Input Log.txt', 'LogKey:#Reset|Power|\n' + '|..|........|\n' * 60)
    return buf.getvalue()


def call(url, data=None, files=None, cookie=None, origin=None, method='POST'):
    boundary = 'secboundary42'
    body = b''
    for k, v in (data or {}).items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                 f'\r\n\r\n{v}\r\n').encode()
    for k, (fn, content) in (files or {}).items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
                 f'filename="{fn}"\r\nContent-Type: application/octet-stream'
                 f'\r\n\r\n').encode() + content + b'\r\n'
    body += f'--{boundary}--\r\n'.encode()
    req = urllib.request.Request(url, body if (data or files) else None, method=method,
                                 headers={'Content-Type': f'multipart/form-data; boundary={boundary}'})
    if cookie:
        req.add_header('Cookie', cookie)
    if origin:
        req.add_header('Origin', origin)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b'{}'), dict(r.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw), dict(e.headers)
        except json.JSONDecodeError:
            return e.code, {'raw': raw[:120].decode(errors='replace')}, dict(e.headers)
    except Exception as e:                                   # noqa: BLE001
        return 0, {'error': f'{e.__class__.__name__}: {e}'}, {}


def session_cookie(username, ttl=14 * 24 * 3600, sig_ok=True, exp='auto', fields=3):
    exp_v = int(time.time()) + ttl if exp == 'auto' else exp
    parts = [username, '7', str(exp_v)][:fields]
    body = '|'.join(parts)
    sig = hmac.new(SESSION_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not sig_ok:
        sig = ('0' if sig[0] != '0' else '1') + sig[1:]
    return f'tar_session={body}|{sig}'


def main():
    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)

        # ---------- the day the second-factor rule takes force (#111) ----------
        # A calendar question, so it is asked of the function with the days
        # given, never of today: the suite must read the same in a year.
        probe = subprocess.run(
            [sys.executable, '-c',
             'import identity, json; f = identity.role_2fa_enforced; print(json.dumps(['
             'f("2026-10-26", "2026-10-27"), f("2026-10-27", "2026-10-27"), '
             'f("2031-01-01", "2026-10-27"), f("2031-01-01", "never"), f("2031-01-01", ""), '
             'f("2031-01-01", "soon"), identity.session_token("a", "7", True).split("|")[3], '
             'identity.session_token("a", "7", False).split("|")[3], '
             'identity.session_token("a", "7").split("|")[3]]))'],
            cwd=str(REPO / 'archivist'), capture_output=True, text=True,
            env=dict(os.environ, SESSION_SECRET='x' * 32, SUBMIT_KEY='probe',
                     ARCHIVE_DIR=str(td)))
        got = json.loads(probe.stdout) if probe.returncode == 0 else probe.stderr[-300:]
        ck('the second-factor rule is not in force before its day', got[:1] == [False], str(got))
        ck('it is in force on its day and after', got[1:3] == [True, True], str(got))
        ck('"never", no day and a day that is no date all mean never', got[3:6] == [False] * 3, str(got))
        ck('a session carries what the forum said at login: on, off, or not asked',
           got[6:9] == ['1', '0', '?'], str(got))

        # ---------- scratch archive + bare remote ----------
        seed = td / 'seed'
        mkarchive.make_archive(seed, [
            mkarchive.run_spec('M900401', frames=5000, authors=['Ada'],
                               forum={'topicId': 401, 'url': 'https://forum.example/t/401'}),
            mkarchive.run_spec('M900402', game='dos/hardgame', frames=6000, authors=['Bo'],
                               forum={'topicId': 402, 'url': 'https://forum.example/t/402'}),
        ], experts=[{'user': 'SiteExpert', 'scope': 'site'},
                    {'user': 'NesExpert', 'scope': 'nes'},
                    {'user': 'GroupExpert', 'scope': 'group:fam'}],
            groups=[{'key': 'fam', 'title': 'Fam', 'games': ['nes/testgame']}])
        # Seed a Founder and a sitting Committee member so governance security
        # gates can be tested without copying live governance.
        roles_doc = json.loads((seed / 'roles.json').read_text())
        roles_doc['events'].extend([
            {'user': 'FounderOne', 'role': 'founder', 'action': 'granted',
             'by': 'FounderOne', 'date': '2026-08-01', 'reason': 'fixture founder'},
            {'user': 'CommA', 'role': 'committee', 'action': 'granted',
             'by': 'FounderOne', 'date': '2026-08-01', 'reason': 'fixture committee'},
            {'user': 'CommB', 'role': 'committee', 'action': 'granted',
             'by': 'FounderOne', 'date': '2026-08-01', 'reason': 'fixture committee'},
            {'user': 'CommC', 'role': 'committee', 'action': 'granted',
             'by': 'FounderOne', 'date': '2026-08-01', 'reason': 'fixture committee'},
        ])
        (seed / 'roles.json').write_text(json.dumps(roles_doc, indent=1) + '\n')
        shutil.copy2(REAL_ARCHIVE / 'validate.py', seed / 'validate.py')
        shutil.copytree(REAL_ARCHIVE / 'schema', seed / 'schema', dirs_exist_ok=True)
        for u in ('Member', 'Rep', 'SiteExpert', 'NesExpert', 'FounderOne', 'CommA', 'CommB', 'CommC'):
            (seed / 'authors' / f'{u.lower()}.json').write_text(
                json.dumps({'username': u, 'claimed': True}, indent=1))
        for cmd in (['git', 'init', '-q', '-b', 'main'],
                    ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A'],
                    ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'seed']):
            subprocess.run(cmd, cwd=seed, check=True)
        origin = td / 'origin.git'
        subprocess.run(['git', 'clone', '-q', '--bare', str(seed), str(origin)], check=True)
        work = td / 'work'
        subprocess.run(['git', 'clone', '-q', '--no-hardlinks', str(origin), str(work)], check=True)
        subprocess.run(['git', 'config', 'user.name', 'sec-test'], cwd=work, check=True)
        subprocess.run(['git', 'config', 'user.email', 't@t'], cwd=work, check=True)

        # ---------- mock outside world ----------
        pages = td / 'mock'
        (pages / 'thumbs' / 'goodvid12345').mkdir(parents=True)
        (pages / 'thumbs' / 'goodvid12345' / 'maxresdefault.jpg').write_bytes(JPG)
        (pages / 'thumbs' / 'hqonly12345').mkdir(parents=True)
        (pages / 'thumbs' / 'hqonly12345' / 'hqdefault.jpg').write_bytes(JPG)
        (pages / 'thumbs' / 'htmlonly1234').mkdir(parents=True)
        for v in ('maxresdefault.jpg', 'hqdefault.jpg'):
            (pages / 'thumbs' / 'htmlonly1234' / v).write_bytes(b'<html>404</html>')
        hport = free_port()
        global FORUM_ORIGIN
        FORUM_ORIGIN = f'http://127.0.0.1:{hport}'
        FORUM_TOPIC_HEADERS = []
        FORUM_PATHS_SEEN = []
        DISCORD_SEEN = []

        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def _send_json(self, obj, code=200):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):                   # noqa: N802
                FORUM_PATHS_SEEN.append(self.path)
                if self.path == '/site.json':
                    return self._send_json({'categories': [
                        {'id': 5, 'read_restricted': False},
                        {'id': 99, 'read_restricted': True},
                    ]})
                if self.path == '/t/401.json':
                    FORUM_TOPIC_HEADERS.append(dict(self.headers))
                    return self._send_json({
                        'id': 401, 'title': 'Run M900401', 'archetype': 'regular',
                        'post_stream': {'posts': [
                            {'id': 10, 'post_number': 1, 'post_type': 1, 'username': 'Ada',
                             'avatar_template': '/user_avatar/ada/{size}/1.png',
                             'cooked': '<p id="actzone" onclick="alert(1)">Hi '
                                       '<a href="/u/ada">Ada</a>'
                                       '<a href="javascript:alert(1)">bad</a>'
                                       '<script>evil()</script>'
                                       '<iframe src="https://evil.example"></iframe></p>',
                             'created_at': '2026-08-01T00:00:00Z'},
                            {'id': 11, 'post_number': 2, 'post_type': 4, 'username': 'CommA',
                             'cooked': '<p>SECRET WHISPER</p>',
                             'created_at': '2026-08-01T00:01:00Z'},
                            {'id': 12, 'post_number': 3, 'post_type': 1, 'hidden': True,
                             'username': 'Member', 'cooked': '<p>HIDDEN POST</p>',
                             'created_at': '2026-08-01T00:02:00Z'},
                        ]},
                    })
                if self.path == '/t/402.json':
                    FORUM_TOPIC_HEADERS.append(dict(self.headers))
                    return self._send_json({
                        'id': 402, 'title': 'Private PM', 'archetype': 'private_message',
                        'post_stream': {'posts': [
                            {'id': 20, 'post_number': 1, 'post_type': 1, 'username': 'FounderOne',
                             'cooked': '<p>TOP SECRET PM</p>', 'created_at': '2026-08-01T00:00:00Z'},
                        ]},
                    })
                if self.path == '/posts/801.json':
                    # Valid closed Committee poll authored by CommA
                    return self._send_json({'id': 801, 'username': 'CommA', 'polls': [{
                        'status': 'closed', 'public': True, 'type': 'regular',
                        'groups': 'committee', 'voters': 3,
                        'options': [{'html': 'Grant', 'votes': 3}, {'html': 'No', 'votes': 0}],
                    }]})
                if self.path == '/posts/802.json':
                    # Poll-group bypass attempt: committee + trust_level_0
                    return self._send_json({'id': 802, 'username': 'CommA', 'polls': [{
                        'status': 'closed', 'public': True, 'type': 'regular',
                        'groups': 'committee,trust_level_0', 'voters': 3,
                        'options': [{'html': 'Grant', 'votes': 3}],
                    }]})
                if self.path == '/posts/803.json':
                    # Multi-choice poll
                    return self._send_json({'id': 803, 'username': 'CommA', 'polls': [{
                        'status': 'closed', 'public': True, 'type': 'multiple',
                        'groups': 'committee', 'voters': 3,
                        'options': [{'html': 'Grant', 'votes': 3}],
                    }]})
                if self.path == '/posts/804.json':
                    # Poll authored by non-Committee Member
                    return self._send_json({'id': 804, 'username': 'Member', 'polls': [{
                        'status': 'closed', 'public': True, 'type': 'regular',
                        'groups': 'committee', 'voters': 3,
                        'options': [{'html': 'Grant', 'votes': 3}],
                    }]})
                if self.path == '/posts/805.json':
                    # Negated / substring trap options ("Before", "Do not revoke")
                    return self._send_json({'id': 805, 'username': 'CommA', 'polls': [{
                        'status': 'closed', 'public': True, 'type': 'regular',
                        'groups': 'committee', 'voters': 3,
                        'options': [{'html': 'Do not revoke', 'votes': 3},
                                    {'html': 'Before', 'votes': 0}],
                    }]})
                if self.path == '/admin/site_settings.json':
                    return self._send_json({'site_settings': [
                        {'setting': 'reserved_usernames', 'value': 'HeldUser'}]})
                if self.path.startswith('/u/') and self.path.endswith('.json'):
                    return self._send_json({'user': {'id': 77, 'username': self.path[3:-5]}})
                if self.path == '/groups.json':
                    return self._send_json({'groups': []})
                return super().do_GET()

            def do_POST(self):                  # noqa: N802
                n = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(n).decode(errors='replace')
                if self.path == '/discord-hook':
                    DISCORD_SEEN.append(body)
                    return self._send_json({'ok': True})
                if self.path == '/posts.json':
                    return self._send_json({'topic_id': 401, 'post_number': 2, 'id': 99})
                return self._send_json({})

            def log_message(self, *a):          # keep CI output readable
                pass

        httpd = http.server.ThreadingHTTPServer(
            ('127.0.0.1', hport),
            lambda *a, **k: QuietHandler(*a, directory=str(pages), **k))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        # ---------- launch the archivist ----------
        port = free_port()
        env = dict(os.environ)
        env.update(dict(SUBMIT_KEY=KEY, ARCHIVE_DIR=str(work), ARCHIVIST_BRANCH='main',
                        GIT_SSH_COMMAND='ssh', PORT=str(port), DISCOURSE_KEY='seckey',
                        DISCOURSE_HOOK_SECRET='sechook',
                        DISCORD_WEBHOOK_URL=f'{FORUM_ORIGIN}/discord-hook',
                        # sessions here are minted by hand and no forum stands behind
                        # them, so the second-factor rule has nobody to ask
                        ROLE_2FA_FROM='never',
                        CLAIM_FETCH_BASE=f'http://127.0.0.1:{hport}/',
                        THUMB_FETCH_BASE=f'http://127.0.0.1:{hport}/thumbs/',
                        DISCOURSE_CONNECT_SECRET=SSO_SECRET, SESSION_SECRET=SESSION_SECRET,
                        SELF_URL=f'http://127.0.0.1:{port}', SITE_ORIGIN=SITE_ORIGIN,
                        DISCOURSE_URL=FORUM_ORIGIN,
                        HOME=str(td)))
        log = (td / 'log').open('w')
        proc = subprocess.Popen([sys.executable, str(REPO / 'archivist/archivist.py')],
                                env=env, stdout=log, stderr=subprocess.STDOUT)
        U = f'http://127.0.0.1:{port}'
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

            cookie = session_cookie('Member')

            # ---------------- CSRF matrix ----------------
            # Cookie-authenticated writes must be refused from foreign origins,
            # allowed from ours, and allowed with no Origin at all (scripted
            # clients carry no ambient cookie authority).
            endpoints = [
                ('/api/reproduce', {'run': 'M900401', 'dry_run': '1'}),
                ('/api/verify', {'run': 'M900401', 'dry_run': '1'}),
                ('/api/like', {'run': 'M900401', 'dry_run': '1'}),
                ('/api/edit', {'run': 'M900401', 'notes': 'x', 'dry_run': '1'}),
                ('/api/report', {'run': 'M900401', 'kind': 'other', 'details': 'x', 'dry_run': '1'}),
                ('/api/case/open', {'run': 'M900401', 'reason': 'x', 'dry_run': '1'}),
                ('/api/case/vote', {'run': 'M900401', 'case': '1', 'reaffirm': '1', 'dry_run': '1'}),
                ('/api/expert/appoint', {'user': 'someone', 'scope': 'nes/testgame',
                                         'reason': 'a stated reason', 'dry_run': '1'}),
                ('/api/expert/resign', {'scope': 'nes/testgame', 'dry_run': '1'}),
                ('/api/claim/attest', {'member': 'someone', 'identity': 'Someone',
                                       'method': 'a stated method, long enough',
                                       'dry_run': '1'}),
                ('/api/invalidate', {'run': 'M900401', 'kind': 'verification',
                                     'user': 'x', 'reason': 'y', 'dry_run': '1'}),
                ('/api/category/add', {'game': 'nes/testgame', 'label': 'X',
                                       'rule': 'A rule for the csrf probe.',
                                       'dry_run': '1'}),
                ('/api/game/edit-batch', {'game': 'nes/testgame', 'reason': 'csrf probe reason',
                                          'ops': '[{"op":"game_field","field":"title","value":"X"}]',
                                          'dry_run': '1'}),
                ('/api/import/scan', {}),
                ('/api/import/run', {}),
                ('/api/discussion/reply', {'topic': '1', 'body': 'a reply here'}),
            ]
            evil = []
            for path, data in endpoints:
                code, r, _ = call(U + path, data, cookie=cookie, origin='https://evil.example')
                if code != 403 or 'cross-origin' not in str(r.get('error', '')):
                    evil.append(f'{path}: {code} {r.get("error")}')
            ck('every cookie-authed write refuses a foreign origin', not evil, str(evil[:4]))

            allowed = []
            for path, data in endpoints:
                for ok_origin in (SITE_ORIGIN, FORUM_ORIGIN, None):
                    code, r, _ = call(U + path, data, cookie=cookie, origin=ok_origin)
                    if code == 403 and 'cross-origin' in str(r.get('error', '')):
                        allowed.append(f'{path} origin={ok_origin}')
            ck('our own origins and origin-less clients are accepted',
               not allowed, str(allowed[:4]))

            # the shared key must never be able to speak as somebody else
            code, r, _ = call(U + '/api/discussion/reply',
                              {'key': KEY, 'user': 'Member', 'topic': '1',
                               'body': 'posting as someone else'})
            ck('the submitter key cannot post to the forum', code == 403, str(r)[:120])

            # ---------------- session forgery ----------------
            bad_sessions = {
                'tampered signature': session_cookie('Member', sig_ok=False),
                'expired': session_cookie('Member', exp=int(time.time()) - 10),
                'non-numeric expiry': session_cookie('Member', exp='soon'),
                'truncated token': session_cookie('Member', fields=2),
            }
            leaks = []
            for label, c in bad_sessions.items():
                code, r, _ = call(U + '/api/me', method='GET', cookie=c)
                if r.get('loggedIn'):
                    leaks.append(label)
                code, r, _ = call(U + '/api/like', {'run': 'M900401', 'dry_run': '1'}, cookie=c)
                if code == 200:
                    leaks.append(f'{label} (write accepted)')
            ck('forged and expired sessions are anonymous', not leaks, str(leaks))

            # ---------------- cookie + CORS headers ----------------
            code, _, h = call(U + '/api/me', method='GET', cookie=cookie)
            ck('CORS allows only our origin',
               h.get('Access-Control-Allow-Origin') == SITE_ORIGIN, str(h.get('Access-Control-Allow-Origin')))
            # the site answers on www too, and a browser there is on another
            # origin: it is ours, and it is echoed back rather than listed,
            # because a credentialed response may name exactly one
            code, _, h = call(U + '/api/me', method='GET', cookie=cookie,
                              origin='https://www.toolassisted.run')
            ck('CORS answers the www origin as its own',
               h.get('Access-Control-Allow-Origin') == 'https://www.toolassisted.run',
               str(h.get('Access-Control-Allow-Origin')))
            code, _, h = call(U + '/api/me', method='GET', cookie=cookie,
                              origin='https://toolassisted.run.evil.example')
            ck('and a lookalike origin is answered with ours, never its own',
               h.get('Access-Control-Allow-Origin') == SITE_ORIGIN,
               str(h.get('Access-Control-Allow-Origin')))
            code, r, _ = call(U + '/api/like', {'run': 'M900401', 'dry_run': '1'},
                              cookie=cookie, origin='https://www.toolassisted.run')
            ck('a write from www is not cross-origin',
               not (code == 403 and 'cross-origin' in str(r.get('error', ''))), str(r)[:120])
            ck('CORS allows credentials', h.get('Access-Control-Allow-Credentials') == 'true')

            # ---------------- SSO negatives ----------------
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None

            def sso_login():
                op = urllib.request.build_opener(NoRedirect)
                try:
                    r = op.open(U + '/login', timeout=15)
                    return r.headers.get('Location', ''), r.headers.get('Set-Cookie', '')
                except urllib.error.HTTPError as e:
                    return e.headers.get('Location', ''), e.headers.get('Set-Cookie', '')

            def fresh_nonce():
                loc, sc = sso_login()
                q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
                sso = q.get('sso', [''])[0]
                if not sso:
                    return '', ''
                nonce_val = urllib.parse.parse_qs(base64.b64decode(sso).decode()).get('nonce', [''])[0]
                m_c = re.match(r'tar_sso_nonce=([^;]+)', sc or '')
                return nonce_val, (f'tar_sso_nonce={m_c.group(1)}' if m_c else '')
            nonce, nonce_cookie = fresh_nonce()
            ck('login redirect carries a signed nonce and login-CSRF cookie',
               bool(nonce) and bool(nonce_cookie))

            def callback(payload, sig=None, sso_cookie=None):
                b64 = base64.b64encode(urllib.parse.urlencode(payload).encode()).decode()
                s = sig or hmac.new(SSO_SECRET.encode(), b64.encode(), hashlib.sha256).hexdigest()
                url = U + '/login/callback?' + urllib.parse.urlencode({'sso': b64, 'sig': s})
                req = urllib.request.Request(url)
                if sso_cookie:
                    req.add_header('Cookie', sso_cookie)
                try:
                    with urllib.request.urlopen(req, timeout=15) as r:
                        return r.status, dict(r.headers)
                except urllib.error.HTTPError as e:
                    return e.code, dict(e.headers)

            n1, c1 = fresh_nonce()
            code, _ = callback({'nonce': n1, 'username': 'x'}, sig='deadbeef' * 8, sso_cookie=c1)
            ck('SSO rejects a bad signature', code == 403, str(code))
            code, _ = callback({'nonce': 'not-a-real-nonce', 'username': 'x'},
                               sso_cookie='tar_sso_nonce=not-a-real-nonce')
            ck('SSO rejects an unknown nonce', code == 403, str(code))
            n_csrf, _ = fresh_nonce()
            code, _ = callback({'nonce': n_csrf, 'username': 'x'})
            ck('SSO rejects login CSRF callback without matching nonce cookie', code == 403, str(code))
            n2, c2 = fresh_nonce()
            code, _ = callback({'nonce': n2}, sso_cookie=c2)
            ck('SSO rejects a response without a username', code == 502, str(code))
            # Check Cache-Control: no-store and Vary: Cookie on /api/me, plus cross-site logout refusal
            _, _, me_h = call(U + '/api/me', method='GET', cookie=cookie)
            me_h_l = {k.lower(): v for k, v in me_h.items()}
            ck('/api/me sets Cache-Control: no-store and Vary: Cookie',
               'no-store' in me_h_l.get('cache-control', '')
               and 'cookie' in me_h_l.get('vary', '').lower(), str(me_h_l))
            req_lo = urllib.request.Request(U + '/logout', headers={'Sec-Fetch-Site': 'cross-site'})
            try:
                urllib.request.urlopen(req_lo, timeout=10)
                lo_code = 200
            except urllib.error.HTTPError as e:
                lo_code = e.code
            ck('cross-site GET /logout is refused with 403', lo_code == 403, str(lo_code))
            req_hlp = urllib.request.Request(U + '/api/encode/check?url=https://youtu.be/goodvid12345&key=' + KEY)
            try:
                urllib.request.urlopen(req_hlp, timeout=10)
                hlp_code = 200
            except urllib.error.HTTPError as e:
                hlp_code = e.code
            ck('submit helper refuses ?key= in URL query string', hlp_code == 403, str(hlp_code))

            # ---------------- path traversal ----------------
            traversal = session_cookie('../../../../etc/passwd')
            code, r, _ = call(U + '/api/reproduce', {'run': 'M900401'},
                              files={'screenshot': ('s.png', PNG)}, cookie=traversal)
            ck('a path-shaped session username cannot act', code >= 400, f'{code} {r}')
            longname = session_cookie('a' * 200)
            code, r, _ = call(U + '/api/like', {'run': 'M900401'}, cookie=longname)
            ck('an absurdly long session username cannot act', code >= 400, f'{code} {r}')
            escaped = [p for p in work.rglob('*') if 'etc' in str(p) and 'passwd' in str(p)]
            ck('nothing was written outside the run tree', not escaped, str(escaped[:2]))

            sub = {'key': KEY, 'submitter': 'Member', 'game': 'nes/testgame',
                   'goal': 'fastest',
                   'authors': 'Member', 'consent': 'yes', 'dry_run': '1', 'time': '1:00.000',
                   'encode': 'https://youtu.be/goodvid12345'}
            create = {'key': KEY, 'user': 'Member', 'system': 'nes', 'dry_run': '1'}
            code, r, _ = call(U + '/api/game/create', dict(create, title='../../etc/passwd'))
            ck('a traversal game title cannot escape the tree',
               code == 200 and '..' not in str(r.get('would_create', '')), str(r)[:160])
            code, r, _ = call(U + '/api/game/create', dict(create, title='!!!'))
            ck('a title with no usable characters is refused', code == 400, str(r)[:120])

            # Creation is everybody's; expert or member, the game is real on
            # arrival and the record reads the same either way.
            for who, why in (('Member', 'a member'), ('NesExpert', 'the system expert')):
                code, r, _ = call(U + '/api/game/create',
                                  {'key': KEY, 'user': who, 'system': 'nes',
                                   'title': f'Fresh Game By {who}'})
                ck(f'{why} creates a game', code == 200, str(r)[:160])
                gj = work / 'games' / 'nes' / f'fresh-game-by-{who.lower()}' / 'game.json'
                doc_ = json.loads(gj.read_text()) if gj.exists() else {}
                ck(f'a game created by {why} is real on arrival, no gate',
                   gj.exists() and 'established' not in doc_, str(doc_))

            # An address is shown to the Committee to be recognised, not to be
            # read: the whole thing never leaves the forum, and neither form is
            # ever stored. This is the function that promise rests on.
            sys.path.insert(0, str(REPO / 'archivist'))
            import importlib
            # importing it needs the env it runs with; nothing here starts a
            # server, the module only defines things at import time
            os.environ.setdefault('SUBMIT_KEY', 'unit-check')
            os.environ.setdefault('ARCHIVE_DIR', str(work))
            arch_mod = importlib.import_module('identity')     # email masking
            notify_mod = importlib.import_module('notify')
            for raw, want in (
                    ('johndoe@email.com', 'jo***oe@e****.com'),
                    ('a@b.c', 'a*@b*.c'),
                    ('notanemail', ''),
                    ('', '')):
                got = arch_mod.mask_email(raw)
                ck(f'{raw!r} is shown as {want!r}', got == want, repr(got))
            ck('a masked address keeps nothing readable of the local part',
               'johndoe' not in arch_mod.mask_email('johndoe@email.com'))

            # A Discord message that carries a link waits for the page behind
            # it: the site rebuilds after every archive change, and a link
            # posted before the deploy lands is a 404 with our name on it.
            import threading as _threading
            site_dir = pages / 'fakesite' / 'runs' / 'M1'
            probe = f'{FORUM_ORIGIN}/fakesite/runs/M1/'
            ck('wait_until_live gives up honestly on a page that never comes',
               notify_mod.wait_until_live(probe, time.time() + 2, poll=0.5) is False)
            def build_late():
                time.sleep(1.5)
                site_dir.mkdir(parents=True, exist_ok=True)
                (site_dir / 'index.html').write_text('here now')
            _threading.Thread(target=build_late, daemon=True).start()
            ck('and holds until the deploy lands when it does',
               notify_mod.wait_until_live(probe, time.time() + 10, poll=0.5) is True)

            # a waiting notification survives the process: spooled to disk
            # first, unspooled only after the delivery attempt
            entry = {'id': 'spool-test', 'text': 'x', 'wait_for': None,
                     'image': None, 'deadline': None}
            notify_mod._spool_add(entry)
            ck('a pending notification is spooled to disk',
               any(x.get('id') == 'spool-test' for x in notify_mod._spool_read()),
               str(notify_mod.SPOOL))
            notify_mod._spool_drop('spool-test')
            ck('and unspooled once delivered',
               all(x.get('id') != 'spool-test' for x in notify_mod._spool_read()))

            # ---------------- files that lie ----------------
            code, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'Rep', 'run': 'M900401',
                                                    'dry_run': '1'},
                              files={'screenshot': ('shot.png', JPG)})
            ck('a jpeg named .png is refused', code == 400, str(r)[:120])
            code, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'Rep', 'run': 'M900401',
                                                    'dry_run': '1'},
                              files={'screenshot': ('shot.jpg', PNG)})
            ck('a png named .jpg is refused', code == 400, str(r)[:120])
            code, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'Rep', 'run': 'M900401',
                                                    'dry_run': '1'},
                              files={'screenshot': ('shot.png', PNG + b'\0' * (600 * 1024))})
            ck('an oversized screenshot is refused', code == 400, str(r)[:120])

            # ---------------- encode links ----------------
            for shape in ('https://www.youtube.com/watch?v=goodvid12345',
                          'https://youtu.be/goodvid12345',
                          'https://www.youtube.com/shorts/goodvid12345',
                          'https://www.youtube.com/watch?list=PL1&v=goodvid12345'):
                code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame',
                                                          goal='fastest', encode=shape),
                                  files={'movie': ('m.bk2', bk2())})
                ck(f'accepts encode shape {shape.split("/")[-1][:22]}', code == 200, str(r)[:120])
            for bad in ('https://evil.example/#youtu.be/goodvid12345',
                        'https://notyoutube.com/watch?v=goodvid12345'):
                code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame',
                                                          goal='fastest', encode=bad),
                                  files={'movie': ('m.bk2', bk2())})
                ck(f'refuses a non-YouTube host ({bad.split("/")[2]})', code == 400, str(r)[:120])
            code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame', goal='fastest',
                                                     encode='https://youtu.be/hqonly12345'),
                              files={'movie': ('m.bk2', bk2())})
            ck('falls back to the hq thumbnail', code == 200, str(r)[:140])
            code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame', goal='fastest',
                                                     encode='https://youtu.be/htmlonly1234'),
                              files={'movie': ('m.bk2', bk2())})
            ck('an encode whose thumbnail is not an image is refused', code == 400, str(r)[:140])

            # ---------------- expert scope ----------------
            # scope is probed through expert/edit (category creation is open
            # to every member now; editing what exists is the scoped act)
            def addcat(expert, game):
                return call(U + '/api/expert/edit',
                            {'key': KEY, 'expert': expert, 'kind': 'game',
                             'target': game, 'field': 'title',
                             'value': 'Scope Probe Title',
                             'reason': 'probing the scope wall',
                             'dry_run': '1'})
            code, r, _ = addcat('NesExpert', 'nes/testgame')
            ck('system expert may act inside their system', code == 200, str(r)[:140])
            code, r, _ = addcat('NesExpert', 'dos/hardgame')
            ck('system expert may not act in another system', code == 403, str(r)[:140])
            code, r, _ = addcat('SiteExpert', 'dos/hardgame')
            ck('site expert may act anywhere', code == 200, str(r)[:140])
            code, r, _ = addcat('Member', 'nes/testgame')
            ck('a member holds no scope at all', code == 403, str(r)[:140])
            code, r, _ = addcat('GroupExpert', 'nes/testgame')
            ck('group expert may act on a game in their group', code == 200, str(r)[:140])
            code, r, _ = addcat('GroupExpert', 'dos/hardgame')
            ck('group expert may not act outside their group', code == 403, str(r)[:140])
            code, r, _ = addcat('SiteExpert', 'nes/nosuchgame')
            ck('acting on an unknown game is a 404', code == 404, str(r)[:140])

            # ---------------- branch coverage on rejections ----------------
            rejections = [
                ('report kind must be known',
                 '/api/report', {'key': KEY, 'user': 'Member', 'run': 'M900401',
                                 'kind': 'made-up', 'dry_run': '1'}, 400),
                ('report other needs details',
                 '/api/report', {'key': KEY, 'user': 'Member', 'run': 'M900401',
                                 'kind': 'other', 'dry_run': '1'}, 400),
                ('report on an unknown run is 404',
                 '/api/report', {'key': KEY, 'user': 'Member', 'run': 'M999999',
                                 'kind': 'other', 'details': 'x', 'dry_run': '1'}, 404),
                ('invalidate needs a reason',
                 '/api/invalidate', {'key': KEY, 'user': 'SiteExpert', 'run': 'M900401',
                                     'kind': 'verification', 'target': 'Rep', 'dry_run': '1'}, 400),
                ('invalidate needs a known kind',
                 '/api/invalidate', {'key': KEY, 'user': 'SiteExpert', 'run': 'M900401',
                                     'kind': 'nonsense', 'target': 'Rep',
                                     'reason': 'x', 'dry_run': '1'}, 400),
                ('edit needs something to change',
                 '/api/edit', {'key': KEY, 'user': 'Ada', 'run': 'M900401', 'dry_run': '1'}, 400),
                ('edit needs at least one author',
                 '/api/edit', {'key': KEY, 'user': 'Ada', 'run': 'M900401',
                               'authors': '', 'dry_run': '1'}, 400),
                ('case vote needs a numeric case id',
                 '/api/case/vote', {'key': KEY, 'user': 'Ver', 'run': 'M900401',
                                    'case': 'abc', 'reaffirm': '1', 'dry_run': '1'}, 400),
                ('case vote on an unknown case is 404',
                 '/api/case/vote', {'key': KEY, 'user': 'Ver', 'run': 'M900401',
                                    'case': '99', 'reaffirm': '1', 'dry_run': '1'}, 404),
                ('a case needs live verifications',
                 '/api/case/open', {'key': KEY, 'user': 'Member', 'run': 'M900401',
                                    'reason': 'nothing to dispute', 'dry_run': '1'}, 400),
                ('like on an unknown run is 404',
                 '/api/like', {'key': KEY, 'user': 'Member', 'run': 'M999999', 'dry_run': '1'}, 404),
            ]
            wrong = []
            for label, path, data, want in rejections:
                code, r, _ = call(U + path, data)
                if code != want:
                    wrong.append(f'{label}: got {code} want {want} ({str(r)[:60]})')
            ck('rejection branches answer with the right status', not wrong, str(wrong[:5]))

            # ---------------- request size cap ----------------
            # Incompressible on purpose: a movie is refused for what it would
            # cost a clone, so 33 MB of zeros is accepted (it packs to 32 KB)
            # and only 33 MB that stays 33 MB is over the line.
            code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame', goal='fastest'),
                              files={'movie': ('m.bk2', os.urandom(33 * 1024 * 1024))})
            ck('an oversized movie is refused', code in (400, 413), f'{code} {str(r)[:80]}')
            # ...and a small movie holding a file that unpacks past 50 MB is
            # refused for that, by name, before it is read whole
            bomb = io.BytesIO()
            with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
                z.writestr('Header.txt', b'\0' * (60 * 1024 * 1024))
                z.writestr('Input Log.txt', '|.|\n')
            code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame', goal='fastest'),
                              files={'movie': ('m.bk2', bomb.getvalue())})
            ck('a movie that unpacks past 50 MB is refused, saying so',
               code == 400 and 'unpacks to more than 50 MB' in str(r), f'{code} {str(r)[:160]}')

            # ---------------- C1: /api/discussion IDOR, whispers, HTML sanitization ----------------
            code, r, _ = call(U + '/api/discussion?topic=999999', method='GET')
            ck('discussion refuses unarchived topic ids with 404', code == 404, f'{code} {r}')
            code, r, _ = call(U + '/api/discussion?topic=402', method='GET')
            ck('discussion refuses non-regular archetype (PM)', code == 404, f'{code} {r}')
            code, r, _ = call(U + '/api/discussion?topic=401', method='GET')
            ck('discussion fetches archived public topic anonymously without Api-Key',
               code == 200 and FORUM_TOPIC_HEADERS
               and all('Api-Key' not in h and 'Api-Username' not in h for h in FORUM_TOPIC_HEADERS),
               f'{code} {FORUM_TOPIC_HEADERS}')
            posts_401 = r.get('posts') or []
            html_401 = posts_401[0]['html'] if posts_401 else ''
            ck('discussion filters out whispers and hidden posts',
               len(posts_401) == 1 and 'SECRET WHISPER' not in str(posts_401)
               and 'HIDDEN POST' not in str(posts_401), str(posts_401))
            ck('discussion sanitizes cooked HTML (strips script, iframe, id, onclick, javascript:)',
               '<script' not in html_401 and '<iframe' not in html_401
               and 'id=' not in html_401 and 'onclick' not in html_401
               and 'javascript:' not in html_401
               and f'{FORUM_ORIGIN}/u/ada' in html_401, html_401)

            # ---------------- C2: governance poll security ----------------
            code, r, _ = call(U + '/api/role/decide',
                              {'target': 'Member', 'role': 'committee', 'action': 'granted',
                               'post': '801'}, cookie=cookie)
            ck('ordinary member cannot invoke /api/role/decide', code == 403, f'{code} {r}')
            code, r, _ = call(U + '/api/expert/annul',
                              {'target': 'NesExpert', 'scope': 'nes', 'post': '801'},
                              cookie=cookie)
            ck('ordinary member cannot invoke /api/expert/annul', code == 403, f'{code} {r}')
            comm_cookie = session_cookie('CommA')
            code, r, _ = call(U + '/api/role/decide',
                              {'target': 'Member', 'role': 'moderator', 'action': 'granted',
                               'post': '802'}, cookie=comm_cookie)
            ck('poll open to extra groups (committee,trust_level_0) is refused',
               code == 409 and 'exclusively' in str(r), f'{code} {r}')
            code, r, _ = call(U + '/api/role/decide',
                              {'target': 'Member', 'role': 'moderator', 'action': 'granted',
                               'post': '803'}, cookie=comm_cookie)
            ck('multi-choice poll is refused for governance decisions',
               code == 409 and 'single-choice' in str(r), f'{code} {r}')
            code, r, _ = call(U + '/api/role/decide',
                              {'target': 'Member', 'role': 'moderator', 'action': 'granted',
                               'post': '804'}, cookie=comm_cookie)
            ck('poll authored by non-Committee member is refused',
               code == 409 and 'not a sitting Committee' in str(r), f'{code} {r}')
            code, r, _ = call(U + '/api/expert/annul',
                              {'target': 'NesExpert', 'scope': 'nes', 'post': '805'},
                              cookie=comm_cookie)
            ck('negated poll option ("Do not revoke") is not counted as annul',
               code == 409 and '0 of the 3 votes cast' in str(r), f'{code} {r}')
            code, r, _ = call(U + '/api/role/decide',
                              {'target': 'Member', 'role': 'moderator', 'action': 'granted',
                               'post': '801'}, cookie=comm_cookie)
            ck('Committee member records valid closed poll 801', code == 200, f'{code} {r}')
            code, r, _ = call(U + '/api/role/decide',
                              {'target': 'Rep', 'role': 'moderator', 'action': 'granted',
                               'post': '801'}, cookie=comm_cookie)
            ck('replaying already-recorded poll 801 against another target is refused',
               code == 409 and 'already been recorded' in str(r), f'{code} {r}')

            # ---------------- H5: /api/name/status traversal ----------------
            paths_before = len(FORUM_PATHS_SEEN)
            code, r, _ = call(U + '/api/name/status?name=../admin/users/list/active', method='GET')
            ck('name/status refuses path traversal without contacting Discourse',
               code == 400 and len(FORUM_PATHS_SEEN) == paths_before,
               f'{code} {r} {FORUM_PATHS_SEEN[paths_before:]}')

            # ---------------- H6: /api/member/delete slug collision ----------------
            code, r, _ = call(U + '/api/member/delete',
                              {'target': 'FounderOne.', 'reason': 'collision bypass test'},
                              cookie=comm_cookie)
            ck('member/delete refuses punctuated slug collision against Founder',
               code == 404, f'{code} {r}')
            code, r, _ = call(U + '/api/member/delete',
                              {'target': 'CommA.', 'reason': 'self-delete collision test'},
                              cookie=comm_cookie)
            ck('member/delete refuses punctuated self-delete collision',
               code == 404, f'{code} {r}')

            # ---------------- H7: Discourse webhook whispers, private categories & dedup ----------------
            def send_hook(post_obj, event='post_created', event_id=''):
                raw = json.dumps({'post': post_obj}).encode()
                sig = 'sha256=' + hmac.new(b'sechook', raw, hashlib.sha256).hexdigest()
                hdrs = {'Content-Type': 'application/json',
                        'X-Discourse-Event': event,
                        'X-Discourse-Event-Signature': sig}
                if event_id:
                    hdrs['X-Discourse-Event-Id'] = event_id
                req = urllib.request.Request(U + '/api/hooks/discourse', data=raw,
                                             method='POST', headers=hdrs)
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read())

            disc_before = len(DISCORD_SEEN)
            c, r = send_hook({'id': 501, 'username': 'CommA', 'topic_archetype': 'regular',
                              'post_type': 4, 'category_id': 5, 'topic_title': 'Whisper',
                              'topic_id': 401, 'post_number': 2, 'cooked': '<p>mod note</p>'})
            ck('discourse hook ignores moderator whispers (post_type=4)',
               c == 200 and r.get('ignored') and len(DISCORD_SEEN) == disc_before, str(r))
            c, r = send_hook({'id': 502, 'username': 'CommA', 'topic_archetype': 'regular',
                              'post_type': 1, 'category_id': 99, 'topic_title': 'Committee Private',
                              'topic_id': 888, 'post_number': 1, 'cooked': '<p>private cat</p>'})
            ck('discourse hook refuses private category posts',
               c == 200 and r.get('ignored') == 'not a public category'
               and len(DISCORD_SEEN) == disc_before, str(r))
            c, r = send_hook({'id': 503, 'username': 'Member', 'topic_archetype': 'regular',
                              'post_type': 1, 'category_id': 5, 'topic_title': 'Public Post',
                              'topic_id': 777, 'post_number': 1, 'cooked': '<p>hello world</p>'},
                             event_id='evt-503')
            deadline = time.time() + 5
            while time.time() < deadline and len(DISCORD_SEEN) == disc_before:
                time.sleep(0.05)
            after_first = len(DISCORD_SEEN)
            c2, r2 = send_hook({'id': 503, 'username': 'Member', 'topic_archetype': 'regular',
                                'post_type': 1, 'category_id': 5, 'topic_title': 'Public Post',
                                'topic_id': 777, 'post_number': 1, 'cooked': '<p>hello world</p>'},
                               event_id='evt-503')
            time.sleep(0.2)
            ck('discourse hook relays public category once and deduplicates retries',
               c == 200 and after_first == disc_before + 1
               and r2.get('ignored') == 'duplicate delivery'
               and len(DISCORD_SEEN) == after_first, f'{r} / {r2}')

            # ---------------- H8: scope traversal & M6: movie ext + zip symlinks ----------------
            code, r, _ = call(U + '/api/expert/appoint',
                              {'key': KEY, 'expert': 'NesExpert', 'user': 'Member',
                               'scope': 'nes/../dos/hardgame',
                               'reason': 'scope traversal probe', 'dry_run': '1'})
            ck('expert/appoint refuses path-traversal scope', code == 400, f'{code} {r}')
            code, r, _ = call(U + '/api/group/edit',
                              {'key': KEY, 'expert': 'SiteExpert',
                               'group': 'fam', 'add': 'nes/../dos/hardgame',
                               'reason': 'group traversal probe', 'dry_run': '1'})
            ck('group/edit refuses path-traversal game key', code == 400, f'{code} {r}')
            code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame', goal='fastest'),
                              files={'movie': ('bad:ext.a:b', bk2())})
            ck('submit refuses invalid movie extension characters', code == 400, f'{code} {r}')
            sym_zip = io.BytesIO()
            with zipfile.ZipFile(sym_zip, 'w') as zf:
                zi = zipfile.ZipInfo('link.lua')
                zi.create_system = 3
                zi.external_attr = (0o120777 << 16)
                zf.writestr(zi, '/etc/passwd')
            code, r, _ = call(U + '/api/submit', dict(sub, game='nes/testgame', goal='fastest'),
                              files={'movie': ('m.bk2', bk2()),
                                     'attachments': ('sym.zip', sym_zip.getvalue())})
            ck('zip attachment containing a Unix symlink is refused',
               code == 400 and 'not a regular file' in str(r), f'{code} {r}')

            # ---------------- Wave 2: atomic game/edit-batch, build/wait, inspect_token ----------------
            # Non-expert cannot call /api/game/edit-batch
            code, r, _ = call(U + '/api/game/edit-batch', {
                'game': 'nes/testgame',
                'reason': 'non-expert batch attempt',
                'ops': json.dumps([{'op': 'game_field', 'field': 'released', 'value': '1991'}]),
            }, cookie=cookie)
            ck('game/edit-batch refuses non-expert with 403', code == 403, f'{code} {r}')

            # Atomic rollback on mid-batch failure (op 1 valid, op 2 invalid -> 0 commits)
            def _git(*args):
                return subprocess.run(['git', *args], cwd=str(work), check=True,
                                      capture_output=True, text=True).stdout.strip()
            before_head = _git('rev-parse', 'HEAD')
            code, r, _ = call(U + '/api/game/edit-batch', {
                'key': KEY, 'expert': 'NesExpert',
                'game': 'nes/testgame',
                'reason': 'atomic rollback verification',
                'ops': json.dumps([
                    {'op': 'game_field', 'field': 'released', 'value': '1991'},
                    {'op': 'category_delete', 'option': 'fastest'},  # holds runs -> 409!
                ]),
            })
            after_head = _git('rev-parse', 'HEAD')
            ck('game/edit-batch rolls back atomically on mid-batch error',
               code == 409 and before_head == after_head, f'{code} {r}')

            # Multi-op atomic commit: game property + new category + subcategory in ONE commit!
            code, r, _ = call(U + '/api/game/edit-batch', {
                'key': KEY, 'expert': 'NesExpert',
                'game': 'nes/testgame',
                'reason': 'atomic batch edit of game and categories',
                'ops': json.dumps([
                    {'op': 'game_field', 'field': 'released', 'value': '1991'},
                    {'op': 'category_add', 'label': 'Low Score', 'rule': 'Lowest score wins.'},
                    {'op': 'subcategory_add', 'parent': 'low-score', 'label': 'Warpless', 'rule': 'No warps.'},
                ]),
            })
            after_batch = _git('rev-parse', 'HEAD')
            commits_n = int(_git('rev-list', '--count', f'{before_head}..{after_batch}'))
            ed_events = json.loads((work / 'edits.json').read_text()).get('events', [])
            ck('game/edit-batch commits multi-op changes atomically with per-field audit log',
               code == 200 and r.get('count') == 3 and commits_n == 1
               and isinstance(r.get('serial'), int)
               and len([e for e in ed_events if e.get('reason') == 'atomic batch edit of game and categories']) == 3,
               f'{code} commits={commits_n} {r}')

            # /api/build/wait validates serial and answers immediately for serial=0
            code, r, _ = call(U + '/api/build/wait?serial=0', method='GET')
            ck('build/wait answers ok for serial=0', code == 200 and r.get('ok') and r.get('live'), f'{code} {r}')
            code, r, _ = call(U + '/api/build/wait?serial=abc', method='GET')
            ck('build/wait rejects non-integer serial', code == 400, f'{code} {r}')

            # /api/movie/inspect token -> /api/submit without re-uploading movie, and cross-user isolation
            code, ri, _ = call(U + '/api/movie/inspect', {'game': 'nes/testgame'},
                               files={'movie': ('tok.bk2', bk2())}, cookie=cookie)
            tok = ri.get('inspect_token')
            ck('movie/inspect returns inspect_token', code == 200 and bool(tok), f'{code} {ri}')
            # Different user cannot steal Member's inspect_token
            other_cookie = session_cookie('CommA')
            code, rs_bad, _ = call(U + '/api/submit',
                                   dict(sub, game='nes/testgame', goal='fastest', inspect_token=tok, dry_run='1'),
                                   cookie=other_cookie)
            ck('inspect_token cannot be used by a different user', code == 400, f'{code} {rs_bad}')
            # Same user can submit dry_run using inspect_token with no movie upload
            code, rs_ok, _ = call(U + '/api/submit',
                                  dict(sub, game='nes/testgame', goal='fastest', inspect_token=tok, dry_run='1'),
                                  cookie=cookie)
            ck('submit accepts inspect_token from same user without re-uploading movie',
               code == 200 and rs_ok.get('dry_run') and not rs_ok.get('run', {}).get('videoOnly'),
               f'{code} {rs_ok}')

            # Non-finite scoring metrics (NaN / Infinity) must be rejected with 400
            code, rc, _ = call(U + '/api/category/add', {
                'key': KEY, 'user': 'NesExpert', 'game': 'nes/testgame',
                'label': 'High Score', 'rule': 'Highest score wins.',
                'reason': 'add scored category for NaN rejection test',
                'metrics': json.dumps([{'key': 'score', 'label': 'Score', 'type': 'number', 'better': 'higher'}]),
            })
            ck('scored category added for metric validation checks', code == 200, f'{code} {rc}')
            for bad_metric in ('NaN', 'inf', '-inf', 'Infinity'):
                code, rm, _ = call(U + '/api/submit',
                                   dict(sub, game='nes/testgame', goal='high-score',
                                        metric_score=bad_metric, dry_run='1'),
                                   files={'movie': ('m.bk2', bk2())})
                ck(f'submit refuses non-finite metric {bad_metric!r}',
                   code == 400 and 'finite' in str(rm).lower(), f'{code} {rm}')

            # Author-list edit permissions: authors, Steering Committee, and site-wide
            # experts may revise authors (non-authors need a public reason); scoped
            # experts cannot edit authors; Committee without expert scope edits authors only.
            for who_lbl, ck_cookie, exp_auth in (
                ('NesExpert', session_cookie('NesExpert'), False),
                ('GroupExpert', session_cookie('GroupExpert'), False),
                ('CommA', session_cookie('CommA'), True),
                ('SiteExpert', session_cookie('SiteExpert'), True),
            ):
                c_rec, r_rec, _ = call(U + '/api/run/record?run=M900401',
                                       cookie=ck_cookie, method='GET')
                ck(f'/api/run/record reports may.authors={exp_auth} for {who_lbl}',
                   c_rec == 200 and r_rec.get('may', {}).get('authors') is exp_auth,
                   f'{c_rec} {r_rec.get("may")}')
            for scoped_user in ('NesExpert', 'GroupExpert'):
                code, r_sc, _ = call(U + '/api/edit', {
                    'key': KEY, 'user': scoped_user, 'run': 'M900401',
                    'authors': 'Ada, CoAuthor', 'reason': 'Scoped expert trying author edit.',
                    'dry_run': '1',
                })
                ck(f'{scoped_user} (scoped expert) is refused author-list edit with 403',
                   code == 403, f'{code} {r_sc}')
            code, r_ce, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'CommA', 'run': 'M900401',
                'emulator': 'Mesen 2.0', 'reason': 'Committee without expert scope trying emulator edit.',
                'dry_run': '1',
            })
            ck('Steering Committee without expert scope is refused non-author run edit with 403',
               code == 403, f'{code} {r_ce}')
            code, r_cnr, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'CommA', 'run': 'M900401',
                'authors': 'Ada, CoAuthor', 'dry_run': '1',
            })
            ck('Steering Committee author-list edit without public reason is refused with 400',
               code == 400 and 'reason' in str(r_cnr), f'{code} {r_cnr}')
            code, r_ca, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'CommA', 'run': 'M900401',
                'authors': 'Ada, CoAuthor', 'reason': 'Committee adding credited co-author.',
                'dry_run': '1',
            })
            ck('Steering Committee can edit run author list with public reason',
               code == 200 and r_ca.get('would_change') == ['authors'], f'{code} {r_ca}')
            code, r_sa, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'SiteExpert', 'run': 'M900401',
                'authors': 'Ada, CoAuthor', 'reason': 'Site-wide expert fixing run attribution.',
                'dry_run': '1',
            })
            ck('Site-wide expert can edit run author list with public reason',
               code == 200 and r_sa.get('would_change') == ['authors'], f'{code} {r_sa}')

            # Derivative-work attribution (derivedFrom): Experts & Steering Committee only after archival
            for who_lbl, ck_cookie, exp_df in (
                ('Ada (author)', session_cookie('Ada'), False),
                ('NesExpert (scoped)', session_cookie('NesExpert'), True),
                ('CommA (committee)', session_cookie('CommA'), True),
                ('SiteExpert (site)', session_cookie('SiteExpert'), True),
            ):
                c_rec, r_rec, _ = call(U + '/api/run/record?run=M900401',
                                       cookie=ck_cookie, method='GET')
                ck(f'/api/run/record reports may.derivedFrom={exp_df} for {who_lbl}',
                   c_rec == 200 and r_rec.get('may', {}).get('derivedFrom') is exp_df,
                   f'{c_rec} {r_rec.get("may")}')
            code, r_df403, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'Ada', 'run': 'M900401',
                'derived_from': 'Built on https://tasvideos.org/1234M by Bob',
                'dry_run': '1',
            })
            ck('non-expert author cannot edit derivative attribution after archival (403)',
               code == 403, f'{code} {r_df403}')
            code, r_df400, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'CommA', 'run': 'M900401',
                'derived_from': 'x', 'reason': 'ok', 'dry_run': '1',
            })
            ck('1-char derivative attribution is refused with 400',
               code == 400, f'{code} {r_df400}')
            code, r_dfc, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'CommA', 'run': 'M900401',
                'derived_from': 'Built on https://tasvideos.org/1234M by Bob (CC BY 2.0); AI ending.',
                'reason': 'ok',
            })
            ck('Steering Committee can add derivative attribution with a 2-char reason without voiding acts',
               code == 200 and r_dfc.get('changed') == ['derivedFrom'] and not r_dfc.get('voided'),
               f'{code} {r_dfc}')
            code, r_df_clr, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'NesExpert', 'run': 'M900401',
                'derived_from': '', 'reason': 'ok',
            })
            ck('covering expert can clear derivative attribution via /api/edit',
               code == 200 and r_df_clr.get('changed') == ['derivedFrom'], f'{code} {r_df_clr}')

            # Atomic category transitions in /api/edit: unclassified <-> defined category
            code, r_g403, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'Ada', 'run': 'M900401',
                'goal': 'unclassified', 'goalDescription': 'Author trying category change.',
                'dry_run': '1',
            })
            ck('non-expert author cannot change run category via /api/edit',
               code == 403, f'{code} {r_g403}')
            code, r_u0, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'NesExpert', 'run': 'M900401',
                'goal': 'unclassified', 'goalDescription': '',
                'reason': 'Trying to unclassify without a description.',
                'dry_run': '1',
            })
            ck('moving to unclassified via /api/edit requires a goalDescription',
               code == 400 and 'goalDescription' in str(r_u0), f'{code} {r_u0}')
            code, r_to_u, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'NesExpert', 'run': 'M900401',
                'goal': 'unclassified', 'goalDescription': 'Playaround demo run.',
                'reason': 'Move run to unclassified with description.',
            })
            ck('expert can move run to unclassified with description in one /api/edit commit',
               code == 200 and 'goal' in r_to_u.get('changed', [])
               and 'goalDescription' in r_to_u.get('changed', []), f'{code} {r_to_u}')
            code, r_keep_u, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'NesExpert', 'run': 'M900401',
                'goalDescription': '',
                'reason': 'Trying to blank description while staying unclassified.',
                'dry_run': '1',
            })
            ck('staying unclassified still refuses clearing goalDescription',
               code == 400 and 'cannot lose' in str(r_keep_u), f'{code} {r_keep_u}')
            code, r_from_u, _ = call(U + '/api/edit', {
                'key': KEY, 'user': 'NesExpert', 'run': 'M900401',
                'goal': 'high-score', 'goalDescription': '', 'metric_score': '4200',
                'reason': 'Categorizing unclassified run into High Score.',
            })
            ck('expert can move unclassified run to scored category while clearing description',
               code == 200 and 'goal' in r_from_u.get('changed', [])
               and 'goalDescription' in r_from_u.get('changed', [])
               and 'metric:score' in r_from_u.get('changed', []), f'{code} {r_from_u}')
            r401_doc = json.loads((work / 'games/nes/testgame/runs/M900401/run.json').read_text())
            ck('categorized run cleared goalDescription and saved destination category metric',
               r401_doc.get('category') == {'goal': 'high-score'}
               and 'goalDescription' not in r401_doc
               and (r401_doc.get('metrics') or {}).get('score') == 4200.0,
               str(r401_doc))
            # Restore M900401 back to fastest so downstream checks stay clean
            call(U + '/api/edit', {
                'key': KEY, 'user': 'NesExpert', 'run': 'M900401',
                'goal': 'fastest', 'reason': 'Restore M900401 category after test.',
            })

            # ---------------- expert failed verification (unverified, #132) ----------------
            code, r_uf_mem, _ = call(U + '/api/verify', {
                'run': 'M900401', 'outcome': 'fail',
                'notes': 'Non-expert trying to fail verification.',
            }, cookie=session_cookie('Member'))
            ck('non-expert cannot mark a run unverified',
               code == 403, f'{code} {r_uf_mem}')
            code, r_uf_scope, _ = call(U + '/api/verify', {
                'run': 'M900402', 'outcome': 'fail',
                'notes': 'NES expert trying to fail a DOS run.',
            }, cookie=session_cookie('NesExpert'))
            ck('out-of-scope expert cannot mark a run unverified',
               code == 403, f'{code} {r_uf_scope}')
            code, r_uf_short, _ = call(U + '/api/verify', {
                'run': 'M900401', 'outcome': 'fail', 'notes': 'x',
            }, cookie=session_cookie('NesExpert'))
            ck('marking unverified requires a public reason of at least 2 characters',
               code == 400, f'{code} {r_uf_short}')
            # First pass-verify M900401 as Member so we test failing an already-verified run
            code, r_vpass, _ = call(U + '/api/verify', {
                'run': 'M900401', 'notes': 'Looks fine at first glance.',
            }, cookie=session_cookie('Member'))
            ck('member can pass-verify pending run before expert review',
               code == 200 and r_vpass.get('status', {}).get('verified') == 'provisional',
               f'{code} {r_vpass}')
            # Covering expert marks the already-verified run unverified directly
            code, r_uf_ok, _ = call(U + '/api/verify', {
                'run': 'M900401', 'outcome': 'fail',
                'notes': 'In-game timer jumps forward; footage appears cut.',
            }, cookie=session_cookie('NesExpert'))
            ck('covering expert can mark an already-verified run unverified directly',
               code == 200 and r_uf_ok.get('outcome') == 'fail'
               and r_uf_ok.get('status', {}).get('verified') == 'unverified',
               f'{code} {r_uf_ok}')
            r401_unv = json.loads((work / 'games/nes/testgame/runs/M900401/run.json').read_text())
            live_v401 = [v for v in r401_unv.get('verifications', []) if not v.get('invalidated')]
            ck('prior live pass was invalidated and live failed entry recorded with expert flag',
               len(live_v401) == 1 and live_v401[0].get('failed') is True
               and live_v401[0].get('expert') is True
               and live_v401[0].get('user') == 'NesExpert',
               str(r401_unv.get('verifications')))
            # While unverified, non-experts cannot verify it and experts must invalidate first
            code, r_vblk_mem, _ = call(U + '/api/verify', {
                'run': 'M900401', 'notes': 'Trying to override expert fail.',
            }, cookie=session_cookie('Rep'))
            ck('non-expert cannot verify an unverified run',
               code == 403, f'{code} {r_vblk_mem}')
            code, r_vblk_exp, _ = call(U + '/api/verify', {
                'run': 'M900401', 'notes': 'Trying direct pass without invalidating.',
            }, cookie=session_cookie('SiteExpert'))
            ck('expert cannot pass-verify an unverified run without invalidating the failure first',
               code == 400, f'{code} {r_vblk_exp}')
            code, r_cblk, _ = call(U + '/api/case/open', {
                'run': 'M900401', 'reason': 'Cannot open verifier dispute on unverified run.',
            }, cookie=session_cookie('Rep'))
            ck('cannot open a verifier dispute case on an unverified run',
               code == 400, f'{code} {r_cblk}')
            # Expert invalidates the failed verification -> returns to pending
            code, r_inv_uf, _ = call(U + '/api/invalidate', {
                'run': 'M900401', 'kind': 'verification', 'target': 'NesExpert',
                'reason': 'Author confirmed the jump is normal game behavior.',
            }, cookie=session_cookie('SiteExpert'))
            ck('invalidating a failed verification returns the run to pending',
               code == 200 and r_inv_uf.get('status', {}).get('verified') == 'none',
               f'{code} {r_inv_uf}')
            # And after invalidation, the expert can pass-verify it cleanly
            code, r_vagain, _ = call(U + '/api/verify', {
                'run': 'M900401', 'notes': 'Confirmed uncut after review.',
            }, cookie=session_cookie('NesExpert'))
            ck('after invalidation the expert can pass-verify the run cleanly',
               code == 200 and r_vagain.get('status', {}).get('verified') == 'confirmed',
               f'{code} {r_vagain}')

            # Non-mutating POSTs (/api/visit, /api/preview) carry no spurious serial
            code, rv, _ = call(U + '/api/visit', {'run': 'M900401'})
            ck('visit POST carries no spurious archive serial',
               code == 200 and 'serial' not in rv, f'{code} {rv}')

            # atomic_write_text falls back to in-place write when a writable
            # state file sits inside a read-only parent directory (for example
            # if a state file's parent directory is locked down), while still
            # refusing read-only files.
            sys.path.insert(0, str(REPO / 'archivist'))
            import webutil as _webutil
            if os.geteuid() != 0:
                ro_dir = td / 'ro_parent'
                ro_dir.mkdir()
                wf = ro_dir / 'visits.json'
                wf.write_text('{"a": 1}', encoding='utf-8')
                rf = ro_dir / 'locked.json'
                rf.write_text('{"b": 2}', encoding='utf-8')
                os.chmod(rf, 0o444)
                os.chmod(ro_dir, 0o555)
                try:
                    _webutil.atomic_write_text(wf, '{"a": 2}')
                    ck('atomic_write_text updates writable file inside read-only parent dir',
                       wf.read_text(encoding='utf-8') == '{"a": 2}')
                    blocked = False
                    try:
                        _webutil.atomic_write_text(rf, '{"b": 3}')
                    except PermissionError:
                        blocked = True
                    ck('atomic_write_text still refuses read-only file inside read-only parent dir',
                       blocked)
                finally:
                    os.chmod(ro_dir, 0o755)
                    os.chmod(rf, 0o644)

            # ---------------- the archive is still sane ----------------
            # writes go out to origin in the background: the check reads origin
            ck('every write reached origin', mkarchive.wait_pushed(work, origin, timeout=120))
            check = td / 'check'
            # file:// forces the git transport instead of copying pack files out of
            # origin.git, which races with the archivist repacking it mid-push
            subprocess.run(['git', 'clone', '-q', f'file://{origin}', str(check)],
                           check=True)
            v = subprocess.run([sys.executable, str(check / 'validate.py')],
                               capture_output=True, text=True)
            ck('archive still validates after the hostile pass', v.returncode == 0,
               v.stdout[-300:])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            log.close()
            httpd.shutdown()

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
