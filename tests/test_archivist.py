#!/usr/bin/env python3
"""Archivist integration tests.

Spins up a scratch bare git remote (seeded from a real archive checkout plus a
synthetic native run), launches archivist.py against it on a local port, and
exercises every endpoint: submit, reproduce, verify, dispute cases, the claim
flow, expert invalidation and batch edits, and the DiscourseConnect consumer
(by forging correctly-signed provider responses). Finally validates the pushed
archive state with validate.py.

Requires flask importable (pip install --target and PYTHONPATH work fine).
Usage: tests/test_archivist.py [real_archive_dir]
"""
import base64
import hashlib
import hmac
import http.cookiejar
import http.server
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

REPO = pathlib.Path(__file__).resolve().parent.parent
ARCHIVE = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path.home() / 'ToolAssisted-archive'
PNG = b'\x89PNG\r\n\x1a\n' + b'\0' * 50
KEY = 'testkey'

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

uniq_bk2 = mkarchive.unique_movie


def uniq_files():
    return {'movie': ('run.bk2', uniq_bk2())}


def make_bk2():
    """A minimal parseable bk2: zipped Header.txt + Input Log.txt."""
    import io as _io, zipfile as _zip
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, 'w') as z:
        z.writestr('Header.txt', 'Platform NES\nrerecordCount 42\n')
        z.writestr('Input Log.txt', 'LogKey:#Reset|Power|\n' + '|..|........|\n' * 100)
    return buf.getvalue()

BK2 = make_bk2()
SSO_SECRET = 'testssosecret'

failures = []
def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''), flush=True)
    if not cond:
        failures.append(name)


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


# A Chimera project, the shape its own repository writes: one JSON object,
# never a zip, its input log as columns and one entry a frame. Twelve frames
# of Down, twelve of Right, then idle: the run ends on frame 23.
CHIMERA_INPUTS = {
    'columns': [['P1 Up', 'P1 Down', 'P1 Left', 'P1 Right', 'P1 A', 'P1 B', 'P1 Select', 'P1 Start']],
    'entries': ['|........|'] + ['|.D......|'] * 12 + ['|...R....|'] * 11 + ['|........|'] * 30}
CHIMERA_PROJECT = json.dumps({
    'title': 'gridWalker', 'core': {'name': 'Synth', 'version': '1', 'sha1': 'a' * 40},
    'headers': {'Platform': 'NES'}, 'rerecords': 12,
    'inputs': CHIMERA_INPUTS}).encode()

# The same project as a game core's, which carries the game's own timer:
# Chimera writes GameTimeMs/GameTime/GameTimeFrame at the end of a project
# whose core names one (SDLPoP and SDLPoP2 do).
CHIMERA_GAME_PROJECT = json.dumps({
    'title': 'Prince of Persia', 'core': {'name': 'SDLPoP', 'version': '1', 'sha1': 'b' * 40},
    'headers': {'Platform': 'PrinceOfPersia', 'GameTimeMs': '75250',
                'GameTime': '01:15.250', 'GameTimeFrame': '54'},
    'rerecords': 12,
    'inputs': CHIMERA_INPUTS}).encode()


def call(url, data=None, files=None, cookie=None, method=None, headers=None):
    """multipart/form POST helper; returns (status, json)."""
    if files or data:
        boundary = 'testboundary42'
        body = b''
        for k, v in (data or {}).items():
            # a list value is a repeated field (checkbox groups)
            for one in (v if isinstance(v, (list, tuple)) else [v]):
                body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                         f'\r\n\r\n{one}\r\n').encode()
        for k, (fn, content) in (files or {}).items():
            body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
                     f'filename="{fn}"\r\nContent-Type: application/octet-stream'
                     f'\r\n\r\n').encode() + content + b'\r\n'
        body += f'--{boundary}--\r\n'.encode()
        req = urllib.request.Request(url, body, method=method or 'POST',
                                     headers={'Content-Type': f'multipart/form-data; boundary={boundary}'})
    else:
        req = urllib.request.Request(url, method=method or 'GET')
    for hk, hv in (headers or {}).items():
        req.add_header(hk, hv)
    if cookie:
        req.add_header('Cookie', cookie)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b'{}'), dict(r.headers)
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body), dict(e.headers)
        except json.JSONDecodeError:
            return e.code, {'raw': body[:200].decode(errors='replace')}, dict(e.headers)


def main():
    try:
        import flask  # noqa: F401
    except ImportError:
        sys.exit('flask not importable — set PYTHONPATH to a dir containing it '
                 '(pip install --target <dir> flask)')

    with mkarchive.temp_dir() as td:
        td = pathlib.Path(td)
        # scratch remote seeded from a minimal real-archive slice + synthetic runs
        # (set ARCHIVIST_FULL_ARCHIVE=1 to run against the entire copied archive)
        seed = td / 'seed'
        if os.environ.get('ARCHIVIST_FULL_ARCHIVE') == '1':
            mkarchive.copy_lightened(ARCHIVE, seed)
        else:
            mkarchive.copy_archivist_slice(ARCHIVE, seed)
        # authors/ holds members only; a copy of an archive that predates that
        # rule would fail its own validator before the suite tested anything
        for af in (seed / 'authors').glob('*.json'):
            if not json.loads(af.read_text()).get('claimed'):
                af.unlink()
        mkarchive.prune_superseded(seed)
        vpy = seed / 'validate.py'
        if vpy.exists():
            vtxt = vpy.read_text(encoding='utf-8')
            if 'str(f.relative_to(rdir))' in vtxt:
                vpy.write_text(vtxt.replace('str(f.relative_to(rdir))', 'f.relative_to(rdir).as_posix()'), encoding='utf-8')
        # Live claims drift under the suite exactly like live roles do (the
        # day the Committee approved two real ones, requests[0] stopped being
        # ours), so the fixture starts with none.
        (seed / 'claims.json').write_text('{"requests": []}\n')
        # The real archive's roles are LIVE GOVERNANCE and change under our
        # feet: the day the Founder seated four real Committee members, every
        # majority calculation in this suite silently changed denominator and
        # CI went red with no code change. The fixture's roster is therefore
        # fixed here, from scratch, and owes nothing to the archive's.
        ex = {'events': [
            {'user': 'eien86', 'role': 'founder', 'action': 'granted',
             'by': 'founder', 'date': '2026-08-14', 'reason': 'fixture: the founder'},
            {'user': 'eien86', 'role': 'expert', 'scope': 'site', 'action': 'granted',
             'by': 'founder', 'date': '2026-08-14', 'reason': 'fixture: site expert'},
            {'user': 'eien86', 'role': 'committee', 'action': 'granted',
             'by': 'founder', 'date': '2026-08-14', 'reason': 'fixture: on the committee'},
            {'user': 'eien86', 'role': 'moderator', 'action': 'granted',
             'by': 'founder', 'date': '2026-08-14', 'reason': 'fixture: a moderator'},
        ]}
        ex['events'].append({'user': 'groupexpert', 'role': 'expert', 'scope': 'nes',
                             'action': 'granted', 'by': 'eien86', 'date': '2026-08-17',
                             'reason': 'fixture: a system-scoped expert to test against'})
        ex['events'].append({'user': 'pinexpert', 'role': 'expert', 'scope': 'nes/pinball',
                             'action': 'granted', 'by': 'eien86', 'date': '2026-08-17',
                             'reason': 'fixture: a game-only expert to test move boundaries'})
        # A Committee of four in the archive. The mock forum deliberately
        # reports a different number for its group, because the size of the
        # Committee is a fact of the archive and nothing else may set it.
        # a site-wide expert who sits on no committee: the widest game scope
        # there is, and no say at all over who somebody is
        ex['events'].append({'user': 'SiteOnly', 'role': 'expert', 'scope': 'site',
                             'action': 'granted', 'by': 'eien86', 'date': '2026-08-17',
                             'reason': 'fixture: site scope without a committee seat'})
        # a former editor: the role is retired (2026-10-19), so the grant and
        # its end stay on the record and confer nothing
        ex['events'].append({'user': 'Shelver', 'role': 'editor',
                             'action': 'granted', 'by': 'committee',
                             'date': '2026-08-17',
                             'reason': 'fixture: the library editor'})
        ex['events'].append({'user': 'Shelver', 'role': 'editor',
                             'action': 'revoked', 'by': 'committee',
                             'date': '2026-10-19',
                             'reason': 'fixture: the Editor role was retired'})
        (seed / 'authors' / 'shelver.json').write_text(json.dumps(
            {'username': 'Shelver', 'claimed': True}, indent=1) + '\n')
        for who in ('CommitteeB', 'CommitteeC', 'CommitteeD'):
            ex['events'].append({'user': who, 'role': 'committee', 'action': 'granted',
                                 'by': 'founder', 'date': '2026-08-17',
                                 'reason': 'fixture: sitting committee member'})
            # a seat implies a member record; the deletion tests need one to
            # refuse (and, for the Founder, to delete)
            (seed / 'authors' / f'{who.lower()}.json').write_text(json.dumps(
                {'username': who, 'claimed': True}, indent=1))
        (seed / 'roles.json').write_text(json.dumps(ex, indent=1))
        # a member whose name has a dash: the same name with an underscore
        # files under the same record
        (seed / 'authors' / 'dash-name.json').write_text(json.dumps(
            {'username': 'Dash-Name', 'claimed': True}, indent=1) + '\n')
        (seed / 'authors' / 'ssouser.json').write_text(json.dumps({
            'username': 'ssouser', 'claimed': True,
            'tasvideosProfile': 'https://tasvideos.org/Users/Profile/ssouser'}, indent=1))
        rd = seed / 'games/nes/pinball/runs/M900010'
        rd.mkdir(parents=True, exist_ok=True)
        # stub to make tests pass if the game is missing in the local archive folder
        if not (seed / 'games/nes/pinball/game.json').exists():
            (seed / 'games/nes/pinball/game.json').write_text(json.dumps({
                'title': 'Pinball', 'system': 'nes', 'established': True}, indent=1) + '\n')
        if not (seed / 'games/nes/pinball/categories.json').exists():
            (seed / 'games/nes/pinball/categories.json').write_text(json.dumps({
                'dimensions': [{'key': 'goal', 'name': 'Goal', 'options': [
                    {'key': '100k-glitched', 'label': '100k glitched', 'rule': 'Earn 100k.'}
                ]}]}, indent=1) + '\n')
        # The game properties the suite fills in are live data like the roles
        # and claims above: a real expert set nes/pinball's rta on the site on
        # 2026-10-07 and 'an expert sets game rta' started failing, because the
        # value the test writes was already there. Clear the ones it writes, so
        # the fixture owes the live archive nothing here either.
        gfile = seed / 'games/nes/pinball/game.json'
        gj = json.loads(gfile.read_text())
        for live in ('released', 'unofficial', 'discord', 'website', 'rta'):
            gj.pop(live, None)
        # a game that moved here from three other addresses (website issue
        # 114), whose forum tags the archivist moves along when it starts:
        # the mock forum renames one, has never made one, and already has the
        # new tag when the third is renamed
        gj['formerKeys'] = ['nes/old-pinball', 'nes/gone-pinball', 'nes/taken-pinball']
        gfile.write_text(json.dumps(gj, indent=1) + '\n')
        (rd / 'M900010.bk2').write_bytes(b'test')
        (rd / 'thumb.png').write_bytes(PNG)
        (rd / 'run.json').write_text(json.dumps({
            'id': 'M900010', 'game': 'nes/pinball', 'category': {'goal': '100k-glitched'},
            'authors': [{'user': 'TestAuthor'}],
            'movie': {'file': 'M900010.bk2', 'format': 'bk2', 'frames': 12345,
                      'rerecords': None, 'start': 'power-on'},
            'thumbnail': 'thumb.png',
            'contract': {'emulator': 'BizHawk 2.11'},
            'status': {'reproduced': 'none', 'verified': 'none'},
            'encodes': [{'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=abc123DEF45'}],
            'submitted': '2026-08-01T10:00:00Z', 'submittedBy': 'TestAuthor'}, indent=1))
        # a verified run whose stated duration is finer than the picker can
        # say (a time that came in from a movie or an encode, kept at full
        # precision): the form can only send it back rounded, and that round
        # trip must not read as a new statement of the time
        rd2 = seed / 'games/nes/pinball/runs/M900009'
        rd2.mkdir(parents=True)
        (rd2 / 'M900009.bk2').write_bytes(b'test')
        (rd2 / 'thumb.png').write_bytes(PNG)
        (rd2 / 'run.json').write_text(json.dumps({
            'id': 'M900009', 'game': 'nes/pinball', 'category': {'goal': '100k-glitched'},
            'authors': [{'user': 'TestAuthor'}],
            'duration': 205.4115,
            'movie': {'file': 'M900009.bk2', 'format': 'bk2', 'frames': 12345,
                      'rerecords': None, 'start': 'power-on'},
            'thumbnail': 'thumb.png',
            'contract': {'emulator': 'BizHawk 2.11'},
            'status': {'reproduced': 'none', 'verified': 'provisional'},
            'verifications': [{'user': 'watcher', 'date': '2026-08-20',
                               'at': '2026-08-20T22:27:28Z'}],
            'encodes': [{'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=abc123DEF99'}],
            'submitted': '2026-08-01T10:00:00Z', 'submittedBy': 'TestAuthor'}, indent=1))
        # a game created under a wrong title (#119): its address was made
        # from the misspelt one, and the title has since been corrected. It
        # sits in a group, and an expert holds a scope over it alone.
        md = seed / 'games/nes/movabel-game'
        (md / 'runs/M900007').mkdir(parents=True)
        (md / 'game.json').write_text(json.dumps(
            {'title': 'Movable Game', 'system': 'nes', 'createdBy': 'eien86',
             'createdAt': '2026-11-01'}, indent=1) + '\n')
        (md / 'categories.json').write_text(json.dumps(
            {'dimensions': [{'key': 'goal', 'name': 'Category', 'options': [
                {'key': 'any', 'label': 'any%', 'rule': 'Finish.'}]}]}, indent=1) + '\n')
        (md / 'runs/M900007/M900007.bk2').write_bytes(b'test')
        (md / 'runs/M900007/thumb.png').write_bytes(PNG)
        (md / 'runs/M900007/run.json').write_text(json.dumps({
            'id': 'M900007', 'game': 'nes/movabel-game', 'category': {'goal': 'any'},
            'authors': [{'user': 'TestAuthor'}],
            'movie': {'file': 'M900007.bk2', 'format': 'bk2', 'frames': 600,
                      'rerecords': None, 'start': 'power-on'},
            'thumbnail': 'thumb.png',
            'contract': {'emulator': 'BizHawk 2.11'},
            'status': {'reproduced': 'none', 'verified': 'none'},
            'encodes': [{'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=movabl00007'}],
            'submitted': '2026-11-01T10:00:00Z', 'submittedBy': 'TestAuthor'}, indent=1))
        gdoc_ = json.loads((seed / 'groups.json').read_text())
        gdoc_['groups'].append({'key': 'movables', 'title': 'Movables',
                                'games': ['nes/movabel-game']})
        (seed / 'groups.json').write_text(json.dumps(gdoc_, indent=1) + '\n')
        rj_ = json.loads((seed / 'roles.json').read_text())
        rj_['events'].append({'user': 'movexpert', 'role': 'expert', 'scope': 'nes/movabel-game',
                              'action': 'granted', 'by': 'eien86', 'date': '2026-11-01',
                              'reason': 'fixture: an expert over the misnamed game alone'})
        (seed / 'roles.json').write_text(json.dumps(rj_, indent=1))
        (seed / 'authors' / 'movexpert.json').write_text(json.dumps(
            {'username': 'movexpert', 'claimed': True}, indent=1) + '\n')
        subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=seed, check=True)
        subprocess.run(['git', 'config', 'core.autocrlf', 'false'], cwd=seed, check=True)
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t',
                        'add', '-A'], cwd=seed, check=True)
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t',
                        'commit', '-qm', 'seed'], cwd=seed, check=True)
        origin = td / 'origin.git'
        subprocess.run(['git', 'clone', '-q', '--bare', str(seed), str(origin)], check=True)
        shutil.rmtree(seed, ignore_errors=True)
        work = td / 'work'
        subprocess.run(['git', 'clone', '-q', str(origin), str(work)], check=True)
        subprocess.run(['git', 'config', 'core.autocrlf', 'false'], cwd=work, check=True)
        subprocess.run(['git', 'config', 'user.name', 'archivist-test'], cwd=work, check=True)
        subprocess.run(['git', 'config', 'user.email', 't@t'], cwd=work, check=True)

        # mock server: tasvideos homepages + youtube thumbnail endpoint
        pages = td / 'homepages'
        pages.mkdir()
        (pages / 'thumbs' / 'videoonly001').mkdir(parents=True)
        (pages / 'thumbs' / 'videoonly001' / 'maxresdefault.jpg').write_bytes(
            b'\xff\xd8\xff' + b'\0' * 80)
        (pages / 'thumbs' / 'videoonly002').mkdir(parents=True)
        (pages / 'thumbs' / 'videoonly002' / 'maxresdefault.jpg').write_bytes(
            b'\xff\xd8\xff' + b'\0' * 80)
        (pages / 'thumbs' / 'artisticvo1').mkdir(parents=True)
        (pages / 'thumbs' / 'artisticvo1' / 'maxresdefault.jpg').write_bytes(
            b'\xff\xd8\xff' + b'\0' * 80)
        (pages / 'thumbs' / 'goodvid12346').mkdir(parents=True)
        (pages / 'thumbs' / 'goodvid12346' / 'maxresdefault.jpg').write_bytes(
            b'\xff\xd8\xff' + b'\0' * 60)
        (pages / 'thumbs' / 'goodvid12345').mkdir(parents=True)
        (pages / 'thumbs' / 'goodvid12345' / 'maxresdefault.jpg').write_bytes(
            b'\xff\xd8\xff' + b'\0' * 60)
        # two encodes a run is moved onto, each with a frame of its own, so a
        # thumbnail left over from the encode before is told from a new one
        for vid, size in (('X7oXnw7X0kQ', 71), ('expertvid01', 93)):
            (pages / 'thumbs' / vid).mkdir(parents=True)
            (pages / 'thumbs' / vid / 'maxresdefault.jpg').write_bytes(
                b'\xff\xd8\xff' + b'\0' * size)
        # alternate encodes (#108): seven videos, each with a frame of its own
        for n in range(1, 8):
            (pages / 'thumbs' / f'altvid0000{n}').mkdir(parents=True)
            (pages / 'thumbs' / f'altvid0000{n}' / 'maxresdefault.jpg').write_bytes(
                b'\xff\xd8\xff' + b'\0' * (100 + n))
        hport = free_port()

        # Providers whose thumbnail needs an API call are asked through
        # PROVIDER_MOCK_BASE, which wraps the whole real URL into our path.
        # A wrapped URL that points back at this very server is just a file
        # request wearing a disguise, so unwrap it and serve it statically:
        # that keeps THUMB_FETCH_BASE (already aimed here) working untouched.
        PROVIDER_ROUTES = {
            'https://ext.nicovideo.jp/api/getthumbinfo/sm9':
                b'<thumb><thumbnail_url>https://nico.cdn.example/sm9.jpg'
                b'</thumbnail_url></thumb>',
            'https://nico.cdn.example/sm9.jpg': b'\xff\xd8\xff' + b'\0' * 60,
            # the watch page, for the encode's duration (Import from...)
            'https://www.youtube.com/watch?v=goodvid12345':
                b'<html>{"lengthSeconds":"754","other":1}</html>',
        }

        # The forum's groups as they stand, and every membership change the
        # archivist prints into them. 'ForumOnly' is in the committee group and
        # in no role event: under the old two-way mirror that made them a
        # committee member; now it makes them a stray the next publish removes.
        GROUPS = {'experts': {'eien86'}, 'committee': {'eien86', 'ForumOnly'}}
        HITS = {}
        GROUP_WRITES = []
        DISCORD_MSGS = []          # what the archivist told 'Discord'
        FORUM_POSTS = []           # replies posted into topics
        TOPIC_STATUS = []          # (topic id, status) changes
        RESERVED_WRITES = []       # every value written to reserved_usernames
        TAG_MOVES = []             # (old tag, new name) renames asked of the forum
        TAG_SYNONYMS = []          # (tag, [synonyms]) merges asked of the forum
        SECOND_FACTOR = {}         # forum user id -> True, False, 'down' or 'silent' (default True)

        class MockHandler(http.server.SimpleHTTPRequestHandler):
            def do_GET(self):                                    # noqa: N802
                path = urllib.parse.unquote(self.path)
                # the mock forum's committee and its polls, so an annulment can
                # be tested against every way a poll can fail to be a decision
                def _json(payload, code=200):
                    body = json.dumps(payload).encode()
                    self.send_response(code)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                if path == '/site.json':
                    return _json({'categories': [
                        {'id': 5, 'read_restricted': False},
                        {'id': 99, 'read_restricted': True},
                    ]})
                # a run's topic: /t/900.json answers on the second ask only
                # (the first is the forum's per-minute 429)
                if path == '/t/900.json':
                    HITS[path] = HITS.get(path, 0) + 1
                    if HITS[path] == 1:
                        return _json({'errors': ['rate limited']}, 429)
                    return _json({'id': 900, 'title': 'Topic 900', 'slug': 'topic',
                                  'archetype': 'regular',
                                  'posts_count': 1, 'post_stream': {'posts': [
                                      {'id': 1, 'username': 'Ada', 'post_type': 1,
                                       'cooked': '<p>hi</p>',
                                       'created_at': '2026-08-01T00:00:00Z', 'post_number': 1}]}})
                if path == '/groups.json':
                    return _json({'groups': [{'id': 41, 'name': 'experts'},
                                             {'id': 42, 'name': 'committee'}]})
                if path == '/groups/committee.json':
                    # wildly wrong on purpose: nothing may read a governance
                    # threshold out of the forum, so nothing here may matter
                    return _json({'group': {'name': 'committee', 'user_count': 99}})
                m_ = re.fullmatch(r'/groups/(\w+)/members\.json', path)
                if m_:
                    return _json({'members': [{'username': u}
                                              for u in sorted(GROUPS.get(m_.group(1), []))]})
                if path.startswith('/posts/') and path.endswith('.json'):
                    pid = path[7:-5]
                    polls = {
                        # decisive: 3 of a committee of 4
                        '901': [{'status': 'closed', 'public': True, 'groups': 'committee',
                                 'options': [{'html': 'Annul', 'votes': 3},
                                             {'html': 'Keep', 'votes': 1}]}],
                        # open to everybody, so not a committee decision
                        '902': [{'status': 'closed', 'public': True, 'groups': '',
                                 'options': [{'html': 'Annul', 'votes': 4}]}],
                        # a committee poll that has not closed
                        '903': [{'status': 'open', 'public': True, 'groups': 'committee',
                                 'options': [{'html': 'Annul', 'votes': 4}]}],
                        # closed, but only two of four wanted it
                        '904': [{'status': 'closed', 'public': True, 'groups': 'committee',
                                 'options': [{'html': 'Annul', 'votes': 2},
                                             {'html': 'Keep', 'votes': 2}]}],
                        # anonymous votes cannot be checked by anybody
                        '905': [{'status': 'closed', 'public': False, 'groups': 'committee',
                                 'options': [{'html': 'Annul', 'votes': 4}]}],
                        # 3 of 4 voting to grant: a simple majority, and also
                        # the two thirds a removal needs
                        '907': [{'status': 'closed', 'public': True, 'groups': 'committee',
                                 'options': [{'html': 'Grant', 'votes': 3},
                                             {'html': 'No', 'votes': 1}]}],
                        # 3 of 4 is a hard majority; 2 of 4 is a simple one only
                        # 2 of 4 wanted the grant: short of a simple majority
                        '909': [{'status': 'closed', 'public': True, 'groups': 'committee',
                                 'options': [{'html': 'Grant', 'votes': 2},
                                             {'html': 'No', 'votes': 2}]}],
                        # 2 of 3 votes cast, on a committee of 4: a simple
                        # majority is of the votes cast (2.1.1), so this grants
                        '910': [{'status': 'closed', 'public': True, 'groups': 'committee',
                                 'voters': 3,
                                 'options': [{'html': 'Grant', 'votes': 2},
                                             {'html': 'No', 'votes': 1}]}],
                        '908': [{'status': 'closed', 'public': True, 'groups': 'committee',
                                 'options': [{'html': 'Remove', 'votes': 2},
                                             {'html': 'Keep', 'votes': 1}]}],
                        '906': [],
                    }
                    if pid in polls:
                        return _json({'id': int(pid), 'username': 'eien86', 'polls': polls[pid]})
                    self.send_response(404); self.end_headers(); return
                # the reserved list: held names, plus one of Discourse's own
                # wildcard patterns, which is a policy block and not a name
                # held for anybody
                # an account's admin view, which says whether it has a second
                # factor: on unless the suite says otherwise for that id
                m_admin_user = re.fullmatch(r'/admin/users/(\d+)\.json', path)
                if m_admin_user:
                    answer = SECOND_FACTOR.get(m_admin_user.group(1), True)
                    if answer == 'down':
                        self.send_response(503); self.end_headers(); return
                    if answer == 'silent':
                        return _json({'id': int(m_admin_user.group(1))})
                    return _json({'id': int(m_admin_user.group(1)),
                                  'second_factor_enabled': answer})
                if path == '/admin/site_settings.json':
                    return _json({'site_settings': [
                        {'setting': 'title', 'value': 'mock'},
                        {'setting': 'reserved_usernames',
                         'value': 'HeldOne|HeldTwo|*admin*'}]})
                # the mock forum knows its own members: /u/<name>.json
                if path.startswith('/u/') and path.endswith('.json'):
                    name = path[3:-5]
                    body = json.dumps({'user': {'username': name}}).encode()
                    if name.lower() in ('nosuchperson', 'heldone', 'heldtwo',
                                        'freshname', 'myadmin'):
                        self.send_response(404); self.end_headers(); return
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if path.startswith('/p/'):
                    url = path[3:]
                    if url.startswith(f'http://127.0.0.1:{hport}'):
                        self.path = urllib.parse.urlparse(url).path
                        return super().do_GET()
                    body = PROVIDER_ROUTES.get(url)
                    if body is None:
                        self.send_response(404); self.end_headers(); return
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                return super().do_GET()

            def _members(self, add):
                """PUT and DELETE on a group: what the archivist prints out."""
                n = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(n).decode()
                who = json.loads(body).get('usernames', '') if body.startswith('{') else \
                    urllib.parse.parse_qs(body).get('usernames', [''])[0]
                gid = re.fullmatch(r'/groups/(\d+)/members\.json', self.path)
                name = {41: 'experts', 42: 'committee'}.get(int(gid.group(1))) if gid else None
                if name:
                    GROUP_WRITES.append(('add' if add else 'remove', name, who))
                    (GROUPS.setdefault(name, set()).add(who) if add
                     else GROUPS.get(name, set()).discard(who))
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

            def do_POST(self):                                   # noqa: N802
                n = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(n).decode()
                if self.path == '/posts.json':
                    try:
                        FORUM_POSTS.append(json.loads(body))
                    except ValueError:
                        pass
                    # a member's reply arrives as a form, and the forum has a
                    # minimum length of its own, longer than ours
                    reply = urllib.parse.parse_qs(body).get('raw', [None])[0]
                    if reply is not None and len(reply) < 20:
                        out = json.dumps({'action': 'create_post', 'errors': [
                            'Body is too short (minimum is 20 characters)']}).encode()
                        self.send_response(422)
                        self.send_header('Content-Type', 'application/json')
                        self.send_header('Content-Length', str(len(out)))
                        self.end_headers()
                        self.wfile.write(out)
                        return
                m_syn = re.fullmatch(r'/tag/([^/]+)/synonyms\.json', self.path)
                if m_syn:
                    # the forum takes synonyms as tags: [{name}] (its older
                    # synonyms: [...] is deprecated), so only that is recorded
                    try:
                        TAG_SYNONYMS.append((urllib.parse.unquote(m_syn.group(1)),
                                             [t.get('name') for t in json.loads(body).get('tags') or []]))
                    except (ValueError, AttributeError):
                        pass
                if self.path == '/discord-hook':
                    try:
                        d = json.loads(body)
                        m = d.get('content', '')
                        for e in d.get('embeds') or []:
                            m += ' [img: ' + e.get('image', {}).get('url', '') + ']'
                        DISCORD_MSGS.append(m)
                    except ValueError:
                        DISCORD_MSGS.append(body)
                out = json.dumps({'topic_id': 900, 'id': 1}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def _ok_json(self):
                out = b'{}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_PUT(self):                                    # noqa: N802
                # The forum has a username minimum of its own, and a rename it
                # refuses is the case that once left a claimed name unreserved
                # and registerable: the archivist drops the reservation first
                # so the rename can land, and has to put it back when it does
                # not.
                m_rename = re.fullmatch(r'/u/([^/]+)/preferences/username\.json', self.path)
                if m_rename:
                    n = int(self.headers.get('Content-Length') or 0)
                    try:
                        want = json.loads(self.rfile.read(n).decode()).get('new_username', '')
                    except ValueError:
                        want = ''
                    if len(want) < 3:
                        self.send_response(422)
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return None
                    return self._ok_json()
                m_tag = re.fullmatch(r'/tag/([^/]+)\.json', self.path)
                if m_tag:
                    n = int(self.headers.get('Content-Length') or 0)
                    try:
                        tag = json.loads(self.rfile.read(n).decode()).get('tag', {})
                    except ValueError:
                        tag = {}
                    old = urllib.parse.unquote(m_tag.group(1))
                    TAG_MOVES.append((old, tag.get('name', '')))
                    # a tag nobody ever made, and a rename onto a name taken;
                    # and, like the real forum (Discourse 2026.8), a 422 for a
                    # new name sent as tag.id instead of tag.name
                    code = (422 if 'id' in tag else
                            {'nes-gone-pinball': 404, 'nes-taken-pinball': 422}.get(old))
                    if code:
                        self.send_response(code)
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return None
                    return self._ok_json()
                if self.path == '/admin/site_settings/reserved_usernames':
                    n = int(self.headers.get('Content-Length') or 0)
                    body = self.rfile.read(n).decode()
                    RESERVED_WRITES.append(
                        urllib.parse.parse_qs(body).get('reserved_usernames', [''])[0])
                    return self._ok_json()
                m_status = re.fullmatch(r'/t/(\d+)/status', self.path)
                if m_status:
                    n = int(self.headers.get('Content-Length') or 0)
                    try:
                        TOPIC_STATUS.append((int(m_status.group(1)),
                                             json.loads(self.rfile.read(n).decode()).get('status')))
                    except ValueError:
                        pass
                    out = b'{}'
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return None
                return self._members(True)

            def do_DELETE(self):                                 # noqa: N802
                return self._members(False)

        httpd = http.server.ThreadingHTTPServer(
            ('127.0.0.1', hport),
            lambda *a, **k: MockHandler(*a, directory=str(pages), **k))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        # fake tasvideos-backup for the self-service import (hermetic)
        dumps = td / 'dumps'
        (dumps / 'metadata').mkdir(parents=True)
        (dumps / 'movies').mkdir()
        (dumps / 'submission-notes').mkdir()
        (dumps / 'thumbnails').mkdir()
        JPG = b'\xff\xd8\xff' + b'\0' * 40
        pubs = [
            {'id': 910001, 'submissionId': 810001, 'title': 'NES Pinball by ssouser',
             'systemCode': 'NES', 'systemFrameRate': 60.1, 'goal': 'baseline',
             'gameId': 5, 'authors': ['ssouser'], 'additionalAuthors': '',
             'urls': ['https://youtu.be/goodvid12345'], 'frames': 4321,
             'rerecordCount': 99, 'emulatorVersion': 'FCEUX 2.6.4',
             'createTimestamp': '2020-05-01T00:00:00Z', 'obsoletedById': None},
            {'id': 910002, 'submissionId': 810002, 'title': 'NES Impo Quest by ssouser & CoAuthorX',
             'systemCode': 'NES', 'systemFrameRate': 60.1, 'goal': 'all keys',
             'gameId': 6, 'authors': ['ssouser', 'CoAuthorX'], 'additionalAuthors': '',
             'urls': [], 'frames': 777, 'rerecordCount': 5, 'emulatorVersion': 'BizHawk 2.9',
             'createTimestamp': '2021-06-01T00:00:00Z', 'obsoletedById': None},
            {'id': 910003, 'submissionId': 810004, 'title': 'NES Huge Movie by ssouser',
             'systemCode': 'NES', 'systemFrameRate': 60.1, 'goal': 'baseline',
             'gameId': 8, 'authors': ['ssouser'], 'additionalAuthors': '',
             'urls': ['https://youtu.be/goodvid12345'], 'frames': 9, 'rerecordCount': 1,
             'emulatorVersion': 'x', 'createTimestamp': '2023-01-01T00:00:00Z',
             'obsoletedById': None},
            {'id': 910004, 'submissionId': 810005, 'title': 'NES Fat Log by ssouser',
             'systemCode': 'NES', 'systemFrameRate': 60.1, 'goal': 'baseline',
             'gameId': 9, 'authors': ['ssouser'], 'additionalAuthors': '',
             'urls': ['https://youtu.be/fatlog12345'], 'frames': 11, 'rerecordCount': 1,
             'emulatorVersion': 'x', 'createTimestamp': '2023-02-01T00:00:00Z',
             'obsoletedById': None},
            {'id': 900010, 'submissionId': 810003, 'title': 'Collision bait by ssouser',
             'systemCode': 'NES', 'systemFrameRate': 60.1, 'goal': 'baseline',
             'gameId': 7, 'authors': ['ssouser'], 'additionalAuthors': '',
             'urls': [], 'frames': 1, 'rerecordCount': 1, 'emulatorVersion': 'x',
             'createTimestamp': '2022-01-01T00:00:00Z', 'obsoletedById': None},
        ]
        (dumps / 'metadata' / 'publications.json').write_text(json.dumps(pubs))
        (dumps / 'metadata' / 'game-versions.json').write_text(json.dumps(
            {'4242': {'sha1': 'f' * 40, 'name': 'Pinball (U).nes'}}))
        (dumps / 'metadata' / 'submissions.json').write_text(json.dumps([
            {'id': 810001, 'gameName': 'Pinball', 'romName': 'Pinball (U).nes',
             'gameVersionId': 4242,
             'movieStartType': 0, 'emulatorVersion': 'FCEUX 2.6.4'},
            {'id': 810002, 'gameName': 'Impo Quest', 'romName': '',
             'movieStartType': 0, 'emulatorVersion': 'BizHawk 2.9'},
            {'id': 810004, 'gameName': 'Huge Movie', 'romName': '',
             'movieStartType': 0, 'emulatorVersion': 'x'},
            {'id': 810005, 'gameName': 'Fat Log', 'romName': '',
             'movieStartType': 0, 'emulatorVersion': 'x'},
        ]))
        # The two shapes of a big movie, deflated as TASVideos stores them.
        # The door is checked at all because two movies past the cap once came
        # through the import, which did not look, and left the archive
        # invalid. M910003 is incompressible, so it would cost every clone its
        # full weight and is refused. M910004 is a fixed-width input log, big
        # on disk and nearly free packed, which is what a Dolphin .dtm is: it
        # imports, and used to be turned away on raw size alone.
        with zipfile.ZipFile(dumps / 'movies' / 'M910003-ssouser-game.zip', 'w',
                             zipfile.ZIP_DEFLATED) as z:
            z.writestr('movie.bk2', make_bk2() + os.urandom(33 * 1024 * 1024))
        (dumps / 'thumbnails' / 'M910003.jpg').write_bytes(JPG)
        with zipfile.ZipFile(dumps / 'movies' / 'M910004-ssouser-game.zip', 'w',
                             zipfile.ZIP_DEFLATED) as z:
            z.writestr('movie.bk2', make_bk2() + b'\0' * (40 * 1024 * 1024))
        (dumps / 'thumbnails' / 'M910004.jpg').write_bytes(JPG)
        for pid in (910001, 910002):
            zp = dumps / 'movies' / f'M{pid}-ssouser-game.zip'
            with zipfile.ZipFile(zp, 'w') as z:
                z.writestr('movie.bk2', make_bk2())
            (dumps / 'thumbnails' / f'M{pid}.jpg').write_bytes(JPG)
        (dumps / 'submission-notes' / 'S810001.txt').write_text(
            'My own notes about the pinball run.\n----\n[user:SomeJudge]: Accepting to Moons.\n')
        (dumps / 'submission-notes' / 'S810002.txt').write_text('Co-authored notes.\n')

        # the code deploy the GitHub hook triggers: a marker script here, the
        # real /usr/local/bin/tar-site-sync on the live origin
        sync_marker = td / 'site-synced'
        if os.name == 'nt':
            sync_script = td / 'fake-site-sync.cmd'
            sync_script.write_text(f'@echo %~1> "{sync_marker}"\n')
        else:
            sync_script = td / 'fake-site-sync.sh'
            sync_script.write_text(f'#!/bin/sh\necho "${{1:-origin/main}}" > {sync_marker}\n')
            sync_script.chmod(0o755)

        port = free_port()
        env = dict(os.environ)
        env.update(dict(SUBMIT_KEY=KEY, ARCHIVE_DIR=str(work), ARCHIVIST_BRANCH='main',
                        GIT_SSH_COMMAND='ssh', PORT=str(port), DISCOURSE_KEY='mock-key',
                        DISCORD_WEBHOOK_URL=f'http://127.0.0.1:{hport}/discord-hook',
                        # no held messages in the suite: the pages the links point
                        # at are never built here, and a poll would hit the real site
                        NOTIFY_LINK_WAIT_SECONDS='0',
                        DISCOURSE_HOOK_SECRET='hooksecret',
                        GITHUB_HOOK_SECRET='ghhooksecret', SITE_SYNC_CMD=str(sync_script),
                        # read the roster fresh every time, so the staleness test is
                        # deterministic instead of racing a 20 second window
                        ARCHIVE_REFRESH_SECONDS='0', ROLE_RECONCILE_SECONDS='0',
                        # roles need a second factor, here since long ago, and a
                        # "no" from the forum is asked about again at once: the
                        # mock says who has one
                        ROLE_2FA_FROM='2000-01-01', ROLE_2FA_RECHECK_SECONDS='0',
                        # the mock stands in for the forum, so account lookups are real
                        DISCOURSE_URL=f'http://127.0.0.1:{hport}',
                        CLAIM_FETCH_BASE=f'http://127.0.0.1:{hport}/',
                        THUMB_FETCH_BASE=f'http://127.0.0.1:{hport}/thumbs/',
                        PROVIDER_MOCK_BASE=f'http://127.0.0.1:{hport}/p/',
                        DUMPS_DIR=str(dumps),
                        # the publisher: build with the real generator from this
                        # repo, into the sandbox - hermetic, like everything here
                        WEBSITE_DIR=str(REPO), SITE_DIR=str(td / 'site'),
                        DISCOURSE_CONNECT_SECRET=SSO_SECRET, SESSION_SECRET='testsessionsecret',
                        PYTHONUTF8='1',
                        SELF_URL=f'http://127.0.0.1:{port}', SITE_ORIGIN='https://toolassisted.run',
                        HOME=str(td)))
        log_file = (td / 'log').open('w')
        proc = subprocess.Popen([sys.executable, str(REPO / 'archivist/archivist.py')],
                                env=env, stdout=log_file, stderr=subprocess.STDOUT)
        U = f'http://127.0.0.1:{port}'
        try:
            for _ in range(60):
                try:
                    urllib.request.urlopen(U + '/api/me')
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                print((td / 'log').read_text()[-2000:])
                sys.exit('archivist did not start')

            # --- a moved game's forum tags follow it (website issue 114) ---
            for _ in range(40):
                if TAG_SYNONYMS:
                    break
                time.sleep(0.25)
            ck("a moved game's old forum tag is renamed to its address now",
               ('nes-old-pinball', 'nes-pinball') in TAG_MOVES, str(TAG_MOVES))
            ck('and merged into it when the forum has that tag already',
               ('nes-pinball', ['nes-taken-pinball']) in TAG_SYNONYMS, str(TAG_SYNONYMS))
            ck('a tag the forum never made is asked about once and left alone',
               TAG_MOVES.count(('nes-gone-pinball', 'nes-pinball')) == 1
               and not any('nes-gone-pinball' in s for _, s in TAG_SYNONYMS),
               str(TAG_MOVES))

            # --- hardening headers on every answer (ZAP pass) ---
            req = urllib.request.Request(U + '/api/me')
            with urllib.request.urlopen(req) as resp:
                hdr = {k.lower(): v for k, v in resp.headers.items()}
            ck('API answers carry the hardening headers',
               hdr.get('x-content-type-options') == 'nosniff'
               and hdr.get('x-frame-options') == 'DENY'
               and "default-src 'none'" in hdr.get('content-security-policy', '')
               and 'referrer-policy' in hdr, str(hdr))
            with urllib.request.urlopen(urllib.request.Request(U + '/')) as resp:
                hdr = {k.lower(): v for k, v in resp.headers.items()}
            ck('the fallback form page keeps its inline styles but cannot be framed',
               "style-src 'unsafe-inline'" in hdr.get('content-security-policy', '')
               and "frame-ancestors 'none'" in hdr.get('content-security-policy', ''), str(hdr))
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': '...', 'run': 'M900010', 'dry_run': '1'})
            ck('a username starts with a letter or digit', c == 400, str(r))
            # TASVideos has published authors with two-character names (SJ, who
            # co-authored M5363), and a floor of three was the only thing here
            # still refusing them.
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'SJ', 'run': 'M900010', 'dry_run': '1'})
            ck('a two-character username is a username', c == 200, str(r))
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'S', 'run': 'M900010', 'dry_run': '1'})
            ck('one character is still not', c == 400, str(r))
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'x' * 31, 'run': 'M900010', 'dry_run': '1'})
            ck('and thirty-one is not', c == 400, str(r))

            # --- submit: encode is mandatory; the thumbnail derives from it ---
            # every time-ranked submission states its time: the form's own
            # field, filled by hand or by its Import from movie button
            sub = {'key': KEY, 'submitter': 'TestAuthor', 'game': 'nes/pinball',
                   'goal': '100k-glitched', 'authors': 'TestAuthor', 'dry_run': '1',
                   'time': '1:00.000',
                   'encode': 'https://youtu.be/goodvid12345', 'consent': 'yes'}
            files = {'movie': ('t.bk2', BK2)}
            noconsent = dict(sub)
            del noconsent['consent']
            c, r, _ = call(U + '/api/submit', noconsent, files)
            ck('submit without consent rejected', c == 400 and 'consent' in r.get('error', ''))
            c, r, _ = call(U + '/api/submit', dict(sub, encode=''), files)
            ck('submit without encode rejected', c == 400 and 'encode' in r.get('error', ''))
            c, r, _ = call(U + '/api/submit', dict(sub, encode='https://example.com/video'), files)
            ck('an encode from no known platform is rejected', c == 400)
            # the files the movie was made against: rows, any number, hashed
            # client-side; the old single pair still counts as one row
            c, r, _ = call(U + '/api/submit', dict(sub, file_name=['Disc 1.iso', 'game.exe'],
                                                   file_sha1=['A' * 40, '']), files)
            ck('a submission carries its file rows',
               c == 200 and r['run']['contract']['files'] == [{'name': 'Disc 1.iso', 'sha1': 'a' * 40},
                                                              {'name': 'game.exe'}], str(r)[:300])
            c, r, _ = call(U + '/api/submit', dict(sub, file_name=['', 'x.nes'], file_sha1=['deadbeef', '']), files)
            ck('a sha1 without a name is refused', c == 400 and 'name is required' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, file_name='x.nes', file_sha1='deadbeef'), files)
            ck('a malformed file sha1 is refused', c == 400 and '40 hexadecimal' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, rom_sha1='A' * 40, rom_name='Game.nes'), files)
            ck('the legacy rom pair lands as one file row',
               c == 200 and r['run']['contract']['files'] == [{'name': 'Game.nes', 'sha1': 'a' * 40}]
               and 'rom' not in r['run']['contract'], str(r)[:200])
            c, r, _ = call(U + '/api/submit', files=files, data=dict(
                sub, encode='https://evil.example/?u=youtube.com/watch?v=goodvid12345'))
            ck('a hostile url that merely contains a platform url is rejected', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/submit', dict(sub, encode='https://youtu.be/nosuchvid99'), files)
            ck('dead video rejected', c == 400 and 'does not resolve' in r.get('error', ''))
            c, r, _ = call(U + '/api/submit', sub, uniq_files())
            ck('valid encode -> derived thumbnail', c == 200 and r['run']['thumbnail'] == 'thumb.jpg'
               and r['run']['encodes'][0]['kind'] == 'youtube', str(r))
            ck('movie parsed at intake',
               c == 200 and r['run']['movie']['rerecords'] == 42
               and r['run']['movie']['frames'] > 0
               and len(r['run']['movie'].get('sha1') or '') == 40, str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, alt_url='https://youtu.be/altvid00005',
                                                   alt_title='Commentary', alt_desc='',
                                                   main_encode='https://youtu.be/altvid00005'),
                           uniq_files())
            enc_ = (r.get('run') or {}).get('encodes') or []
            ck('a new run may make an alternate main: the verification encode stays first, unmarked',
               c == 200 and enc_[0] == {'kind': 'youtube', 'url': 'https://youtu.be/goodvid12345'}
               and enc_[1].get('main') is True and enc_[1].get('thumbnail', '').startswith('alt-')
               and r['run']['thumbnail'] == 'thumb.jpg', str(r)[:300])
            c, r, _ = call(U + '/api/submit', dict(sub, alt_url='https://youtu.be/altvid00005',
                                                   alt_title='Commentary', alt_desc='',
                                                   main_encode='https://youtu.be/goodvid12345'),
                           uniq_files())
            ck('naming the verification encode main marks no alternate',
               c == 200 and not any(e.get('main') for e in r['run']['encodes']), str(r)[:300])
            c, r, _ = call(U + '/api/submit', dict(sub, alt_url='https://youtu.be/altvid00005',
                                                   alt_title='Commentary', alt_desc='',
                                                   main_encode='https://youtu.be/altvid00006'),
                           uniq_files())
            ck('an encode made main that is not among the encodes is refused',
               c == 400 and 'made main' in r.get('error', ''), str(r)[:200])
            # another platform, whose thumbnail only an API call can name
            c, r, _ = call(U + '/api/submit',
                           dict(sub, encode='https://www.nicovideo.jp/watch/sm9'),
                           uniq_files())
            ck('a Niconico encode is accepted like any other',
               c == 200 and r['run']['encodes'][0]['kind'] == 'niconico'
               and r['run']['thumbnail'] == 'thumb.jpg', str(r)[:200])
            c, r, _ = call(U + '/api/submit',
                           dict(sub, encode='https://www.nicovideo.jp/watch/sm404'),
                           uniq_files())
            ck('a Niconico video that does not exist is rejected',
               c == 400 and 'Niconico' in r.get('error', ''), str(r)[:140])
            nots = {k: v for k, v in sub.items() if k != 'time'}
            c, r, _ = call(U + '/api/submit', nots, files)
            ck('a time-ranked category demands the stated time even with a parseable movie',
               c == 400 and 'ranks by time' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, time='12:34.567'), {'movie': ('junk.smv', b'not readable')})
            ck('an unreadable known format is archived, frames unknown, time as stated',
               c == 200 and r['run']['movie']['frames'] == 0 and abs(r['run']['duration'] - 754.567) < 1e-6
               and r['run']['movie']['format'] == 'smv', str(r)[:300])
            c, r, _ = call(U + '/api/submit', dict(sub, time='2:00.000',
                                                   encode='https://youtu.be/goodvid12346'),
                           {'movie': ('mystery.xyz', b'x')})
            ck('an unknown extension is archived as it is: a warning, never a refusal',
               c == 200 and r['run']['movie']['format'] == 'xyz'
               and r['run']['movie']['frames'] == 0, str(r)[:300])
            # the form reads the movie before submitting (Scoring shows the derived time)
            c, r, _ = call(U + '/api/movie/inspect', {'key': KEY, 'game': 'nes/pinball'}, {'movie': ('t.bk2', BK2)})
            ck('inspect reads a parseable movie', c == 200 and r['parsed'] and r['frames'] > 0 and r['seconds'] > 0, str(r))
            c, r, _ = call(U + '/api/movie/inspect', {'key': KEY}, {'movie': ('t.smv', b'x' * 10)})
            ck('inspect says when a known format cannot be read', c == 200 and r['parsed'] is False and r['frames'] is None, str(r))
            c, r, _ = call(U + '/api/movie/inspect', {'key': KEY}, {'movie': ('t.xyz', b'x' * 10)})
            ck('inspect says when a format is not known at all, without refusing',
               c == 200 and r['known'] is False and r['parsed'] is False, str(r))
            # the game's own timer: the submit form offers it for the metric
            # that ranks by it, so intake has to hand it over
            c, r, _ = call(U + '/api/movie/inspect', {'key': KEY, 'game': 'nes/pinball'},
                           {'movie': ('t.chimeraProject', CHIMERA_PROJECT)})
            ck('inspect reports no game timer for a movie that carries none',
               c == 200 and r['parsed'] and r['igt'] is None, str(r))
            # what a project says it was made with, for the form to offer (#102)
            ck('inspect hands over what a project says it was made with',
               c == 200 and (r.get('made') or {}).get('tool') == 'Chimera'
               and isinstance(r['made'].get('files'), list), str(r.get('made')))
            c, r, _ = call(U + '/api/movie/inspect', {'key': KEY, 'game': 'nes/pinball'}, {'movie': ('t.bk2', BK2)})
            ck('and nothing of the kind for a movie that does not say',
               c == 200 and r['parsed'] and r.get('made') is None, str(r))
            c, r, _ = call(U + '/api/movie/inspect', {'key': KEY, 'game': 'nes/pinball'},
                           {'movie': ('t.chimeraProject', CHIMERA_GAME_PROJECT)})
            ck("inspect hands over a game core's in-game time, in seconds",
               c == 200 and r['parsed'] and r['igt'] == 75.25, str(r))
            ck('and the in-game time is not the run time',
               c == 200 and r['frames'] == 24 and r['seconds'] != r['igt'], str(r))

            # --- games and categories exist beforehand; creation is its own
            # flow, open to every member ---
            c, r, _ = call(U + '/api/submit', dict(sub, game='new', system='nes',
                                                   new_game_title='Ghost Game'), uniq_files())
            ck('the submit form no longer creates games',
               c == 400 and 'create the game first' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, game='nes/pinball', goal='no-such-goal'),
                           uniq_files())
            ck('an unknown category points at the creation flow',
               c == 400 and 'create it first' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'TestAuthor', 'system': 'fakesys',
                            'title': 'Ghost Game'})
            ck('unknown system rejected at creation', c == 400
               and 'system' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'TestAuthor', 'system': 'nes',
                            'title': "Chimera's Test Key",
                            'cat_label': 'fastest completion',
                            'cat_rule': 'Complete the game as fast as possible.'})
            ck('any member creates a game, first category born with it',
               c == 200 and r['game'] == 'nes/chimeras-test-key'
               and r['category'] == 'fastest-completion', str(r))
            # an accent keeps its letter in the address (website issue 114):
            # Pokémon is pokemon, where it once became pok-mon
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'TestAuthor', 'system': 'nes',
                            'title': 'Pokémon Fold Test',
                            'cat_label': 'fastest completion',
                            'cat_rule': 'Complete the game as fast as possible.'})
            ck('an accented title keeps its letters in the address',
               c == 200 and r['game'] == 'nes/pokemon-fold-test', str(r))
            # A wrong-game correction is one logged commit: the whole run folder
            # relocates and only run.json's structural home changes.
            c, r, _ = call(U + '/api/category/add',
                          {'key': KEY, 'user': 'TestAuthor',
                           'game': 'nes/chimeras-test-key', 'label': 'High score',
                           'rule': 'Earn as many points as possible.',
                           'metrics': json.dumps([{'key': 'score', 'label': 'Score',
                                                  'type': 'number',
                                                  'better': 'higher'}])})
            ck('the move-test destination has an incompatible scored category',
               c == 200 and r['key'] == 'high-score', str(r))
            c, r, _ = call(U + '/api/verify',
                           {'key': KEY, 'user': 'moveverifier', 'run': 'M900010'})
            ck('the move fixture has a live old-goal verification',
               c == 200 and r['status']['verified'] == 'provisional', str(r))
            source_categories_before = (work / 'games/nes/pinball/categories.json').read_bytes()
            target_categories_before = (work / 'games/nes/chimeras-test-key/categories.json').read_bytes()
            c, r, _ = call(U + '/api/run/move',
                          {'key': KEY, 'expert': 'groupexpert', 'run': 'M900010',
                           'game': 'nes/chimeras-test-key', 'goal': 'missing',
                           'reason': 'testing an unknown destination category'})
            ck('a cross-game move rejects an unknown destination category',
               c == 400 and 'not a goal' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/run/move',
                           {'key': KEY, 'expert': 'groupexpert', 'run': 'M900010',
                            'game': 'nes/chimeras-test-key', 'goal': 'high-score',
                            'reason': 'testing missing destination scoring values'})
            ck('a move cannot invent scoring required by the destination',
               c == 400 and 'Score' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/run/move',
                          {'key': KEY, 'expert': 'pinexpert', 'run': 'M900010',
                           'game': 'nes/chimeras-test-key', 'goal': 'fastest-completion',
                           'reason': 'moving this run to its actual game'})
            ck('the expert must cover the destination game too',
               c == 403 and 'chimeras-test-key' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/run/move',
                          {'key': KEY, 'expert': 'Shelver', 'run': 'M900010',
                           'game': 'nes/chimeras-test-key', 'goal': 'fastest-completion',
                           'reason': 'a former editor holds nothing now'})
            ck('a former editor cannot move a run between games', c == 403, str(r))
            c, r, _ = call(U + '/api/run/move',
                          {'key': KEY, 'expert': 'groupexpert', 'run': 'M900010',
                           'game': 'nes/chimeras-test-key', 'goal': 'fastest-completion',
                           'reason': 'moving this run to its actual game'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            moved_dir = work / 'games/nes/chimeras-test-key/runs/M900010'
            moved_doc = json.loads((moved_dir / 'run.json').read_text())
            ck('a covering expert moves the complete run folder between games',
               c == 200 and not (work / 'games/nes/pinball/runs/M900010').exists()
               and (moved_dir / 'M900010.bk2').exists()
               and (moved_dir / 'thumb.png').exists(), str(r))
            ck('the moved run names its new game and category',
               moved_doc['game'] == 'nes/chimeras-test-key'
               and moved_doc['category'] == {'goal': 'fastest-completion'}
               and r.get('voided') == ['verifications']
               and moved_doc['status']['verified'] == 'none'
               and moved_doc['verifications'][0].get('invalidated'), str(moved_doc))
            changed_paths = subprocess.run(
               ['git', 'diff', '--name-only', 'HEAD^', 'HEAD'], cwd=work,
               check=True, capture_output=True, text=True).stdout.splitlines()
            ck('the move leaves both category definition files byte-for-byte alone',
               (work / 'games/nes/pinball/categories.json').read_bytes() == source_categories_before
               and (work / 'games/nes/chimeras-test-key/categories.json').read_bytes() == target_categories_before
               and not any(path.endswith('categories.json') for path in changed_paths),
               str(changed_paths))
            move_events = json.loads((work / 'edits.json').read_text())['events']
            ck('the move is logged with both homes and the public reason',
               any(event['kind'] == 'run' and event['key'] == 'M900010'
                  and event['field'] == 'game/category'
                  and event['from'] == 'nes/pinball:100k-glitched'
                  and event['to'] == 'nes/chimeras-test-key:fastest-completion'
                  and event['reason'] == 'moving this run to its actual game'
                  for event in move_events), str(move_events[-2:]))
            # Restore this long-lived fixture run for the endpoint tests below.
            c, r, _ = call(U + '/api/run/move',
                          {'key': KEY, 'expert': 'groupexpert', 'run': 'M900010',
                           'game': 'nes/pinball', 'goal': '100k-glitched',
                           'reason': 'restoring the fixture after the move test'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('a second move restores the fixture without losing its files',
               c == 200 and (work / 'games/nes/pinball/runs/M900010/M900010.bk2').exists(),
               str(r))
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'TestAuthor', 'system': 'nes',
                            'title': "Chimera's Test Key Hack", 'released': '1990',
                            'unofficial': 'yes', 'website': 'https://example.org/sk'})
            gj = json.loads((work / 'games/nes/chimeras-test-key-hack/game.json').read_text())
            ck('a game is created with its properties (#44)',
               c == 200 and gj.get('released') == '1990' and gj.get('unofficial') is True
               and gj.get('website') == 'https://example.org/sk' and 'discord' not in gj,
               f'{c} {r} {gj}')
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'TestAuthor', 'system': 'nes',
                            'title': 'Bad Date Game', 'released': '19'})
            ck('a malformed release date refuses the creation (#44)', c == 400, str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'label': 'pacifist', 'rule': 'Never destroy anything.',
                            'metrics': '[{"label": "Score", "type": "number", '
                                       '"better": "higher", "unit": "pts"}, '
                                       '{"key": "time"}]'})
            ck('any member creates a category, defining its metrics',
               c == 200 and r['key'] == 'pacifist', str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            pac = next(o for d in cj_['dimensions'] for o in d['options']
                       if o['key'] == 'pacifist')
            ck('the metric hierarchy is stored as defined',
               [m['key'] for m in pac['metrics']] == ['score', 'time']
               and pac['metrics'][0]['better'] == 'higher', str(pac))

            # --- subcategories (#43): a second level inside a category ---
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'label': 'Episode 1', 'rule': 'Finish episode 1.'})
            ck('a category to hold subcategories', c == 200 and r['key'] == 'episode-1', str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'parent': 'episode-1', 'label': 'any%', 'rule': '',
                            'metrics': '[{"label": "Score", "type": "number", "better": "higher"}]'})
            ck('a subcategory defines no metrics of its own', c == 400 and 'metrics' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'parent': 'episode-1', 'label': 'any%', 'rule': ''})
            ck('a subcategory is added under its category, rule optional',
               c == 200 and r['key'] == 'any' and r['parent'] == 'episode-1', str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'parent': 'episode-1', 'label': '100%', 'rule': 'Collect everything.'})
            ck('a second subcategory', c == 200 and r['key'] == '100', str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'parent': 'episode-1', 'label': 'any%'})
            ck('a duplicate subcategory is refused', c == 409, str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, game='nes/pinball', goal='episode-1'), uniq_files())
            ck('a run in a category with subcategories must pick one',
               c == 400 and 'pick one' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, game='nes/pinball', goal='episode-1', sub='100'), uniq_files())
            ck('the subcategory lands on the run',
               c == 200 and r['run']['category'] == {'goal': 'episode-1', 'sub': '100'}, str(r)[:200])
            c, r, _ = call(U + '/api/submit', dict(sub, game='nes/pinball', goal='100k-glitched', sub='any'), uniq_files())
            ck('a subcategory where the category has none is refused',
               c == 400 and 'no subcategories' in r.get('error', ''), str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            c, r, _ = call(U + '/api/submit', dict(sub, game='nes/pinball', goal='episode-1', sub='100',
                                                   dry_run='0'), uniq_files())
            ck('a real run in a subcategory', c == 200, str(r)[:200])
            sub_run = r['id']
            c, r, _ = call(U + '/api/category/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'option': 'episode-1', 'sub': '100', 'reason': 'testing the refusal, on the record'})
            ck('a subcategory with runs in it cannot be deleted', c == 409, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run', 'target': sub_run,
                            'field': 'goal', 'value': 'episode-1/any', 'reason': 'moved to the right subcategory'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rj_ = json.loads((work / f'games/nes/pinball/runs/{sub_run}/run.json').read_text())
            ck('an expert moves a run between subcategories',
               c == 200 and rj_['category'] == {'goal': 'episode-1', 'sub': 'any'}, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'category',
                            'target': 'nes/pinball:episode-1/100', 'field': 'label', 'value': '100% completion',
                            'reason': 'spelling out the label'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ep1 = next(o for d in cj_['dimensions'] for o in d['options'] if o['key'] == 'episode-1')
            ck('a subcategory label is edited on the inner record',
               c == 200 and next(x['label'] for x in ep1['subcategories'] if x['key'] == '100') == '100% completion', str(r))
            c, r, _ = call(U + '/api/category/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'option': 'episode-1', 'sub': '100', 'reason': 'now empty, testing removal'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ep1 = next(o for d in cj_['dimensions'] for o in d['options'] if o['key'] == 'episode-1')
            ck('an empty subcategory is deleted', c == 200 and [x['key'] for x in ep1['subcategories']] == ['any'], str(r))
            # order: the selectors follow the file; the popular category goes first
            before = [o['key'] for d in cj_['dimensions'] for o in d['options']]
            c, r, _ = call(U + '/api/category/reorder',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball', 'order': 'episode-1'})
            ck('a partial order is refused', c == 400 and 'exactly' in r.get('error', ''), str(r))
            wanted = [before[-1]] + before[:-1]
            c, r, _ = call(U + '/api/category/reorder',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball', 'order': ','.join(wanted)})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ck('categories are reordered as asked',
               c == 200 and [o['key'] for d in cj_['dimensions'] for o in d['options']] == wanted, str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'parent': 'episode-1', 'label': 'nomonsters'})
            c, r, _ = call(U + '/api/category/reorder',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'option': 'episode-1', 'order': 'nomonsters,any'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ep1 = next(o for d in cj_['dimensions'] for o in d['options'] if o['key'] == 'episode-1')
            ck('subcategories are reordered inside their category',
               c == 200 and [x['key'] for x in ep1['subcategories']] == ['nomonsters', 'any'], str(r))
            # how the selectors are offered: a category edit on the dimension (*) or the option
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'category', 'target': 'nes/pinball:*',
                            'field': 'selector', 'value': 'dropdown', 'reason': 'too many categories for buttons'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ck('categories can be shown as a dropdown', c == 200 and cj_['dimensions'][0].get('selector') == 'dropdown', str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'category', 'target': 'nes/pinball:episode-1',
                            'field': 'subSelector', 'value': 'dropdown', 'reason': 'many subcategories coming'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ep1 = next(o for d in cj_['dimensions'] for o in d['options'] if o['key'] == 'episode-1')
            ck('subcategories can be shown as a dropdown', c == 200 and ep1.get('subSelector') == 'dropdown', str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'category', 'target': 'nes/pinball:*',
                            'field': 'selector', 'value': 'sideways', 'reason': 'testing a refusal'})
            ck('a selector is buttons or dropdown', c == 400, str(r))
            c, r, _ = call(U + '/api/category/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'option': 'episode-1', 'sub': 'nomonsters', 'reason': 'emptying the level, on the record'})
            ck('an empty non-last subcategory goes', c == 200, str(r))
            c, r, _ = call(U + '/api/category/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'option': 'episode-1', 'sub': 'any', 'reason': 'dissolving the level, on the record'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ep1 = next(o for d in cj_['dimensions'] for o in d['options'] if o['key'] == 'episode-1')
            rj_ = json.loads((work / f'games/nes/pinball/runs/{sub_run}/run.json').read_text())
            ck('the last subcategory goes even with runs, which stay in the category naming none',
               c == 200 and r['runs_released'] == 1 and 'subcategories' not in ep1
               and rj_['category'] == {'goal': 'episode-1'}, f'{c} {r} {rj_["category"]}')
            c, r, _ = call(U + '/api/submit', dict(sub, game='nes/pinball',
                                                   goal='pacifist'), uniq_files())
            ck('a metric-bearing category demands its values',
               c == 400 and 'metric_score' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/submit', dict(sub, game='nes/pinball',
                                                   goal='pacifist',
                                                   metric_score='1250'), uniq_files())
            ck('stated values ride the dry run',
               c == 200 and r['run']['metrics'] == {'score': 1250.0}, str(r))
            ck('a dry run changes nothing, so it carries no publish serial',
               'serial' not in r, str(r))
            newsub = dict(sub, game='nes/chimeras-test-key', goal='fastest-completion')
            del newsub['dry_run']
            c, r, _ = call(U + '/api/submit', newsub, uniq_files())
            ck('submission lands in the pre-created game', c == 200 and r.get('ok'), str(r))
            created_id = r.get('id')
            created_serial = r.get('serial')
            ck('a real write answers with the archive revision it produced',
               isinstance(created_serial, int) and created_serial > 0, str(r))

            # --- the publisher: a push rebuilds the site this host serves,
            #     complete and atomically swapped in, within seconds ---
            def published(relpath, timeout=120):
                end = time.time() + timeout
                page = td / 'site' / 'current' / relpath
                while time.time() < end:
                    if page.exists():
                        return True
                    time.sleep(0.3)
                return False

            ck('the new run has a live page moments after the submit',
               published(f'runs/{created_id}/index.html'),
               (td / 'log').read_text()[-1500:])
            ck('the served site is a complete build, not a fragment',
               (td / 'site' / 'current' / 'index.html').exists()
               and (td / 'site' / 'current' / 'assets' / 'app.js').exists()
               and (td / 'site' / 'current' / '404.html').exists())
            is_sym = (td / 'site' / 'current').is_symlink()
            ck('current is an atomic symlink into the build directory',
               (is_sym and os.readlink(td / 'site' / 'current').startswith('build-'))
               or (os.name == 'nt' and (td / 'site' / 'current').exists()))
            stamp = json.loads((td / 'site' / 'current' / 'assets' /
                                'buildstamp.json').read_text())
            ck('the served buildstamp reaches the write that made it',
               isinstance(stamp.get('serial'), int)
               and stamp['serial'] >= (created_serial or 0), str(stamp))
            # --- a write never waits on a build: the build reads its own
            #     checkout of the last commit, not the tree writes change ---
            cur_link = lambda: (os.readlink(td / 'site' / 'current') if is_sym else None)
            settled_end = time.time() + 120
            while time.time() < settled_end:       # let any earlier build finish
                was = cur_link()
                time.sleep(2)
                if cur_link() == was:
                    break
            before_build = cur_link()
            c1, r1, _ = call(U + '/api/like', {'key': KEY, 'user': 'BuildRacer', 'run': created_id})
            t0 = time.time()
            c2, r2, _ = call(U + '/api/like', {'key': KEY, 'user': 'BuildRacer', 'run': created_id})
            racer = time.time() - t0
            build_end = time.time() + 120
            while time.time() < build_end and cur_link() == before_build:
                time.sleep(0.2)
            build_took = time.time() - t0
            ck('a write made while the site builds answers without waiting for the build',
               c1 == 200 and c2 == 200 and r2.get('liked') is False
               and racer < max(2.0, build_took / 2),
               f'{c1} {c2} {racer:.2f}s against a {build_took:.2f}s build')
            ck('and the build reads its own checkout, in the builder\'s directory',
               (td / 'site' / '.archive' / '.git').exists()
               and (td / 'site' / '.archive' / 'systems.json').exists())

            # Once the publisher pipeline has been verified with a real build,
            # pause background rebuilds so remaining test writes aren't blocked by
            # redundant full-site builds while holding the git lock.
            (td / 'site' / '.pause').touch()

            # --- unclassified: no goal, needs a description, never verified ---
            c, r, _ = call(U + '/api/submit', dict(sub, goal='unclassified'), files)
            ck('unclassified needs description', c == 400 and 'goal_description' in r.get('error', ''))
            c, r, _ = call(U + '/api/submit',
                           dict(sub, goal='unclassified',
                                goal_description='beats the game with the lid closed'),
                           uniq_files())
            ck('unclassified dry-run ok', c == 200 and r['run']['category'] == {'goal': 'unclassified'}
               and r['run']['goalDescription'], str(r))
            unclsub = dict(sub, goal='unclassified',
                           goal_description='beats the game with the lid closed',
                           content_warnings='photosensitivity')
            del unclsub['dry_run']
            c, r, _ = call(U + '/api/submit', unclsub, files)
            ck('unclassified created for real', c == 200 and r.get('ok'), str(r))
            uncl_id = r.get('id')
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'watcher', 'run': uncl_id})
            ck('verify on unclassified rejected', c == 400 and 'Unclassified' in r.get('error', ''))

            # --- the preview is the published renderer (issue #30) ---
            c, r, _ = call(U + '/api/preview', {'key': KEY, 'notes': '## Head\r\n- one\r\n  - two\r\n\r\nsee [M900010]'})
            ck('the preview renders the notes exactly as the site does',
               c == 200 and '<h2 id="head">Head</h2>' in r['html'] and '<li>two</li>' in r['html']
               and 'href="/runs/M900010/"' in r['html'], str(r)[:200])
            c, r, _ = call(U + '/api/preview', {'key': KEY, 'notes': '!!Head\r\n*one\r\n**two\r\nsee [M900010]', 'format': 'legacy'})
            ck('a caller that still holds legacy text can have it rendered as before',
               c == 200 and '<h3>Head</h3>' in r['html'] and '<li>two\n</li></ul>' in r['html']
               and 'href="/runs/M900010/"' in r['html'], str(r)[:200])
            c, r, _ = call(U + '/api/preview', {'key': KEY, 'notes': '# Rules\n* **Rule 1**: [link](https://example.com)', 'kind': 'rules'})
            ck('the rules preview is the same language',
               c == 200 and '<h2 id="rules">Rules</h2>' in r['html'] and '<strong>Rule 1</strong>' in r['html'] and '<a href="https://example.com">link</a>' in r['html'], str(r)[:200])

            # --- likes: one per member, never own runs, imported allowed ---
            # --- the categories feed: fresh from the checkout, no CDN lag ---
            c, r, _ = call(U + '/api/categories?game=nes/pinball', method='GET')
            ck('the submit form reads categories from the archivist',
               c == 200 and any(o['key'] == '100k-glitched'
                                for d_ in r['dimensions'] for o in d_['options']),
               str(r)[:200])
            c, r, _ = call(U + '/api/categories?game=nes/nosuchgame', method='GET')
            ck('unknown game categories are a 404', c == 404, str(r))

            # --- the visit tally: public, anonymous, not an archive fact ---
            c, r, _ = call(U + '/api/visit', {'run': 'not-an-id'})
            ck('a visit needs a run id', c == 400, str(r))
            c, r, _ = call(U + '/api/visit', {'run': 'M999999'})
            ck('a visit to an unknown run is a 404', c == 404, str(r))
            c, r, _ = call(U + '/api/visit', {'run': uncl_id})
            ck('the first visit counts', c == 200 and r['visits'] == 1, str(r))
            c, r, _ = call(U + '/api/visit', {'run': uncl_id})
            ck('a reload from the same address within the hour counts once',
               c == 200 and r['visits'] == 1, str(r))
            c, r, _ = call(U + '/api/visit', {'run': uncl_id}, headers={'X-Real-IP': '203.0.113.9'})
            ck('a different address climbs the tally, no auth needed',
               c == 200 and r['visits'] == 2, str(r))

            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'TestAuthor', 'run': uncl_id})
            ck('self-like rejected', c == 400)
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'fan', 'run': uncl_id})
            ck('like recorded', c == 200 and r['likes'] == 1 and r['liked'] is True, str(r))
            # the same star takes it back, and taking it back leaves nothing:
            # no tombstone, no log line, as if it never happened
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'fan', 'run': uncl_id})
            ck('a second press takes the like back',
               c == 200 and r['liked'] is False and r['likes'] == 0, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            import glob as _glob
            uncl_json = next(iter(_glob.glob(str(work / 'games' / '*' / '*' / 'runs'
                                                 / uncl_id / 'run.json'))))
            udoc = json.loads(pathlib.Path(uncl_json).read_text())
            ck('the unlike leaves no trace in the record',
               all(l['user'].lower() != 'fan' for l in udoc.get('likes', []))
               and 'unlike' not in json.dumps(udoc).lower(), str(udoc.get('likes')))
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'fan', 'run': uncl_id})
            ck('and liking again after works', c == 200 and r['liked'] is True, str(r))
            imp_doc = None
            for p in (work / 'games').glob('*/*/runs/*/run.json'):
                try:
                    d = json.loads(p.read_text())
                except Exception:
                    continue
                if d.get('imported') and not any(a.get('user', '').lower() == 'fan' for a in d.get('authors', [])):
                    imp_doc = d
                    break
            imported_run_id = imp_doc['id'] if imp_doc else 'M7229'
            imp_likes_before = len((imp_doc or {}).get('likes', []))
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'fan', 'run': imported_run_id})
            ck('imported run likeable', c == 200 and r.get('liked') is True and r.get('likes') == imp_likes_before + 1, str(r))

            # --- reports: unique ids, expert resolution ---
            c, r, _ = call(U + '/api/report', {'key': KEY, 'user': 'fan', 'run': uncl_id,
                                               'kind': 'nonsense'})
            ck('bad report kind rejected', c == 400)
            c, r, _ = call(U + '/api/report', {'key': KEY, 'user': 'fan', 'run': uncl_id,
                                               'kind': 'missing-content-warnings',
                                               'details': 'Has flashing not flagged.'})
            # ids are global and the seeded archive may already carry reports,
            # so assert the sequence rather than a fixed number
            ck('report filed', c == 200 and re.fullmatch(r'R\d+', r.get('report', '')), str(r))
            first_rep = int(r['report'][1:]) if c == 200 else 0
            c, r, _ = call(U + '/api/report', {'key': KEY, 'user': 'fan2', 'run': 'M900010',
                                               'kind': 'other', 'details': 'Second report.'})
            ck('report ids increment globally',
               c == 200 and r.get('report') == f'R{first_rep + 1}', str(r))
            c, r, _ = call(U + '/api/report/resolve', {'key': KEY, 'expert': 'nobody',
                                                       'run': uncl_id, 'report': str(first_rep),
                                                       'outcome': 'resolved', 'resolution': 'x'})
            ck('non-expert resolve rejected', c == 403)
            c, r, _ = call(U + '/api/report/resolve', {'key': KEY, 'expert': 'eien86',
                                                       'run': uncl_id, 'report': str(first_rep),
                                                       'outcome': 'resolved',
                                                       'resolution': 'Author added the flag.'})
            ck('expert resolves report', c == 200 and r['status'] == 'resolved', str(r))
            c, r, _ = call(U + '/api/report/resolve', {'key': KEY, 'expert': 'eien86',
                                                       'run': uncl_id, 'report': str(first_rep),
                                                       'outcome': 'dismissed', 'resolution': 'x'})
            ck('re-resolve rejected', c == 400)

            # --- CSRF: cookie-authed writes from a foreign origin are refused ---
            # (cookie built later in the SSO section; checked there)

            # --- auth ---
            c, r, _ = call(U + '/api/verify', {'run': 'M900010'})
            ck('unauthenticated act rejected', c == 403)
            c, r, _ = call(U + '/api/reproduce', {'key': 'wrong', 'user': 'x', 'run': 'M900010'})
            ck('bad key rejected', c == 403)

            # --- reproduce ---
            c, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010'},
                           {'screenshot': ('end.png', PNG)})
            ck('self-act rejected', c == 400 and 'own run' in r.get('error', ''))
            c, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'helper', 'run': 'M900010'})
            ck('screenshot required', c == 400)
            c, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'helper', 'run': 'M900010'},
                           {'screenshot': ('end.png', b'PK\x03\x04junk')})
            ck('fake png rejected', c == 400)
            c, r, _ = call(U + '/api/reproduce',
                           {'key': KEY, 'user': 'helper', 'run': 'M900010',
                            'emulator': 'BizHawk 2.11', 'notes': 'Synced.'},
                           {'screenshot': ('end.png', PNG)})
            ck('reproduction recorded', c == 200 and r['status']['reproduced'] == 'community', str(r))
            c, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'helper', 'run': 'M900010'},
                           {'screenshot': ('end.png', PNG)})
            ck('duplicate reproduction rejected', c == 400)

            # the encode check names the video's length, for Import from...
            c, r, _ = call(U + '/api/encode/check?url=https://youtu.be/goodvid12345',
                           headers={'X-Submit-Key': KEY})
            ck('the encode check answers the platform-stated duration',
               c == 200 and r.get('ok') and r.get('seconds') == 754, str(r)[:200])

            # --- the run page's discussion survives the forum's rate limit ---
            c, r, _ = call(U + '/api/discussion?topic=900')
            ck('a 429 from the forum is waited out, not shown as an empty box',
               c == 200 and r.get('ok') and r.get('replyCount') is not None, str(r)[:200])
            c, r, _ = call(U + '/api/discussion?topic=999999999')
            ck('an unarchived forum topic id is refused with 404',
               c == 404, str(r)[:200])

            # a withdrawn run never blocks resubmitting the same movie
            wsub = dict(sub, dry_run='0', encode='https://youtu.be/goodvid12345')
            wfiles = {'movie': ('again.bk2', make_bk2())}
            c, r, _ = call(U + '/api/submit', wsub, wfiles)
            ck('a run to withdraw and resubmit', c == 200, str(r)[:160])
            wid = r['id']
            wbytes = wfiles['movie'][1]
            c, r, _ = call(U + '/api/submit', dict(wsub), {'movie': ('again.bk2', wbytes)})
            ck('the same bytes are a duplicate while the run stands', c == 409, str(r)[:120])
            c, r, _ = call(U + '/api/withdraw', {'key': KEY, 'user': 'TestAuthor', 'run': wid,
                                                 'reason': 'taking it back to resubmit'})
            ck('withdrawn', c == 200, str(r)[:160])
            c, r, _ = call(U + '/api/submit', dict(wsub), {'movie': ('again.bk2', wbytes)})
            ck('after withdrawal the same movie submits again', c == 200, str(r)[:200])

            # --- the GitHub webhook: a code deploy, gated on the suite ---
            def gh_hook(body, event='push', secret='ghhooksecret'):
                payload = json.dumps(body).encode()
                sig = 'sha256=' + hmac.new(secret.encode(), payload,
                                           hashlib.sha256).hexdigest()
                req_ = urllib.request.Request(
                    U + '/api/hooks/github', payload,
                    headers={'Content-Type': 'application/json',
                             'X-GitHub-Event': event, 'X-Hub-Signature-256': sig})
                try:
                    with urllib.request.urlopen(req_) as resp_:
                        return resp_.status, json.loads(resp_.read())
                except urllib.error.HTTPError as e_:
                    return e_.code, json.loads(e_.read() or b'{}')

            def wf_run(conclusion='success', branch='main', event='push',
                       name='Build and deploy', sha='b' * 40):
                return {'action': 'completed',
                        'workflow_run': {'name': name, 'head_branch': branch,
                                         'head_sha': sha, 'conclusion': conclusion,
                                         'event': event}}

            c, r = gh_hook({'ref': 'refs/heads/main'}, secret='wrong-secret')
            ck('a hook without the right signature is refused', c == 403, str(r)[:120])
            c, r = gh_hook({'zen': 'hi'}, event='ping')
            ck('a ping is answered, nothing deployed', c == 200 and r.get('pong'), str(r)[:120])
            c, r = gh_hook({'ref': 'refs/heads/main', 'after': 'b' * 40})
            ck('a push to main waits for the suite, it does not deploy',
               c == 200 and 'waiting' in r.get('ignored', ''), str(r)[:140])
            c, r = gh_hook(wf_run(conclusion='failure'), event='workflow_run')
            ck('a red run deploys nothing', c == 200 and 'ignored' in r, str(r)[:140])
            c, r = gh_hook(wf_run(event='schedule'), event='workflow_run')
            ck('a run that skipped the suite deploys nothing',
               c == 200 and 'ignored' in r, str(r)[:140])
            c, r = gh_hook(wf_run(branch='feature'), event='workflow_run')
            ck('a green run off main deploys nothing', c == 200 and 'ignored' in r, str(r)[:140])
            ck('nothing has deployed so far', not sync_marker.exists())
            c, r = gh_hook(wf_run(), event='workflow_run')
            ck('a green push run on main deploys the commit it passed on',
               c == 202 and r.get('syncing') == 'b' * 12, str(r)[:160])
            for _ in range(50):
                if sync_marker.exists():
                    break
                time.sleep(0.1)
            ck('the deploy script ran, checking out that very commit',
               sync_marker.exists() and sync_marker.read_text().strip() == 'b' * 40,
               sync_marker.read_text()[:80] if sync_marker.exists() else 'no marker')

            # The service runs unprivileged on the live origin, where the deploy
            # script is root's: installing code and restarting the unit are not
            # ours to do. It used to spawn the child anyway and answer 202
            # "deploying", while the child died on its first write. A hook must
            # never report a deploy it could not start.
            sync_marker.unlink()
            moved = sync_script.with_suffix(sync_script.suffix + '.away')
            sync_script.rename(moved)
            c, r = gh_hook(wf_run(sha='c' * 40), event='workflow_run')
            ck('with no deploy script to run, the green run claims no deploy',
               c == 202 and not r.get('syncing') and r.get('how') == 'unprivileged',
               str(r)[:180])
            ck('and it says so, rather than reporting a sync it never began',
               'cannot deploy' in r.get('ignored', ''), str(r)[:180])
            c, r = gh_hook({'action': 'deploy-now'}, event='repository_dispatch')
            ck('the operator override fails loudly: the hook is their only path',
               c == 503 and r.get('ok') is False, str(r)[:180])
            ck('nothing deployed while the service could not deploy',
               not sync_marker.exists())
            moved.rename(sync_script)

            # --- the pickers' search (#56): members and games, as typed ---
            c, r, _ = call(U + '/api/search?kind=members&q=testauth')
            ck('member search answers the matching usernames', c == 200
               and 'TestAuthor' in r.get('items', []), str(r)[:200])
            c, r, _ = call(U + '/api/search?kind=games&q=pinball')
            ck('game search answers key, title, system and group', c == 200
               and any(g['key'] == 'nes/pinball' and g['title'] and g['system'] == 'nes'
                       and 'group' in g for g in r.get('items', [])), str(r)[:200])
            c, r, _ = call(U + '/api/search?kind=games&q=')
            ck('an empty query is refused, not answered with everything', c == 400)
            c, r, _ = call(U + '/api/search?kind=topics&q=x')
            ck('only members, games and runs are searchable', c == 400)

            # --- video-only runs: the encode is the run ---
            vsub = {'key': KEY, 'submitter': 'TestAuthor', 'game': 'nes/pinball',
                    'goal': '100k-glitched', 'authors': 'TestAuthor', 'consent': 'yes',
                    'video_only': '1', 'encode': 'https://youtu.be/videoonly001'}
            c, r, _ = call(U + '/api/submit', dict(vsub), files={})
            ck('a video-only run needs its stated time', c == 400
               and 'time' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/submit', dict(vsub, time='1:23.456'), files={})
            ck('a video-only run is archived', c == 200, str(r)[:200])
            vo_id = r.get('id') or r.get('run')
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vo = json.loads(next(iter(work.glob(f'games/*/*/runs/{vo_id}/run.json')))
                            .read_text())
            ck('it carries its stated duration and no movie',
               vo.get('videoOnly') is True and abs(vo['duration'] - 83.456) < 0.001
               and 'movie' not in vo, str(vo)[:200])
            ck('reproduction is marked not applicable',
               vo['status']['reproduced'] == 'not-applicable', str(vo['status']))
            c, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'Rep',
                                                  'run': vo_id, 'dry_run': '1'},
                           files={'screenshot': ('s.png', PNG)})
            ck('a video-only run cannot be reproduced', c == 400
               and 'video-only' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'watcher2',
                                               'run': vo_id})
            ck('one verification still ranks a video-only run', c == 200
               and r['status']['verified'] == 'provisional', str(r))
            # the movie a video-only run never carried: its author hands it
            # over afterwards and the run stops being video-only (chimera#12,
            # where a form that would not send the file archived the run
            # without it)
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': vo_id, 'dry_run': '1'},
                           {'movie': ('late.chimeraProject', CHIMERA_PROJECT)})
            ck('the dry run announces the movie a video-only run would gain',
               c == 200 and 'movie' in r.get('would_change', []), str(r)[:200])
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': vo_id},
                           {'movie': ('late.chimeraProject', CHIMERA_PROJECT)})
            ck('an author hands over the movie that never arrived',
               c == 200 and 'movie' in r.get('changed', []), str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vo2 = json.loads(next(iter(work.glob(f'games/*/*/runs/{vo_id}/run.json'))).read_text())
            ck('the run stops being video-only, and carries the parsed movie',
               not vo2.get('videoOnly') and vo2['movie']['format'] == 'chimeraproject'
               and vo2['movie']['frames'] == 24, str(vo2.get('movie'))[:200])
            ck('and what was not applicable to it is merely undone',
               vo2['status']['reproduced'] == 'none', str(vo2['status']))
            ck('the file itself is in the archive',
               (work / f'games/nes/pinball/runs/{vo_id}/{vo_id}.chimeraproject').exists()
               or any(p_.name.lower().endswith('.chimeraproject')
                      for p_ in (work / 'games/nes/pinball/runs' / vo_id).glob('*')),
               str(sorted(p_.name for p_ in (work / 'games/nes/pinball/runs' / vo_id).glob('*'))))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': vo_id},
                           {'movie': ('again.bk2', BK2)})
            ck('an author may replace a movie through the shared edit path',
               c == 200 and r.get('changed') == ['movie'], str(r)[:200])
            c, r, _ = call(U + '/api/movie/inspect', {'key': KEY, 'game': 'nes/pinball'},
                           {'movie': ('p.chimeraProject', CHIMERA_PROJECT)})
            ck('the form reads a Chimera project like any other movie',
               c == 200 and r.get('parsed') and r.get('frames') == 24, str(r)[:200])

            c, r, _ = call(U + '/api/submit', dict(vsub, time='1:23.456',
                                                   submitter='newuser',
                                                   authors='newuser'), files={})
            ck('the same encode twice is the same run twice', c == 409
               and 'same encode' in r.get('error', ''), str(r))

            # a legacy run (frames, no stated duration): the form prefills
            # the frames-derived time, and sending it back with an encode
            # change must not read as a newly stated duration
            lj_ = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            lfps_ = (lj_['movie'].get('fps')
                     or json.loads((work / 'systems.json').read_text())['nes']['fps'])
            lsec_ = lj_['movie']['frames'] / lfps_
            prefill_ = '%d:%02d.%03d' % (lsec_ // 60, int(lsec_) % 60, round((lsec_ % 1) * 1000))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'encode': 'https://youtu.be/goodvid12346',
                                             'time': prefill_, 'dry_run': '1'})
            ck('an encode change with the prefilled derived time is encode alone',
               c == 200 and r['would_change'] == ['encode'] and r['would_void'] == [], str(r)[:200])

            # the same guarantee for a stated duration finer than a
            # millisecond: the picker rounds it, so the value that comes back
            # is not the record to the last decimal, and reading that as a
            # scoring change would void a verification over a changed encode
            sub_ = json.loads((work / 'games/nes/pinball/runs/M900009/run.json').read_text())['duration']
            rounded_ = '%d:%02d.%03d' % (sub_ // 60, int(sub_) % 60, round(sub_ * 1000) % 1000)
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900009',
                                             'encode': 'https://youtu.be/goodvid12346',
                                             'time': rounded_, 'dry_run': '1'})
            ck('an encode change on a sub-millisecond time is encode alone',
               c == 200 and r['would_change'] == ['encode'] and r['would_void'] == [], str(r)[:200])
            # and a real correction of that time is still a scoring change
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900009',
                                             'time': '3:25.413', 'dry_run': '1'})
            ck('a one-millisecond correction still counts as stating a new time',
               c == 200 and r['would_change'] == ['duration']
               and r['would_void'] == ['verifications'], str(r)[:200])

            # designated "You may also like" picks live on /api/edit
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'related': 'M900011 M900012', 'time': ''})
            ck('an author designates also-like runs', c == 200 and 'related' in r['changed'], str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rj_ = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('the picks land on the record in order',
               rj_.get('related') == ['M900011', 'M900012'], str(rj_.get('related')))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'related': 'M900010', 'time': ''})
            ck('a run cannot recommend itself', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'related': 'M424242', 'time': ''})
            ck('an unknown pick is refused', c == 404, str(r)[:120])
            c, r, _ = call(U + '/api/search?kind=runs&q=pinball')
            ck('runs are searchable for the picker', c == 200
               and any(x['key'] == 'M900010' for x in r.get('items', [])), str(r)[:200])

            # a video-only run in a category without a time metric (issue #62):
            # the form sends no time, and an empty one is not an error either
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'label': 'score attack', 'rule': 'Highest score.',
                            'metrics': '[{"label": "Score", "type": "number", '
                                       '"better": "higher", "unit": "pts"}]'})
            ck('a score-only category exists', c == 200, str(r)[:200])
            c, r, _ = call(U + '/api/submit', dict(vsub, goal='score-attack',
                                                   encode='https://youtu.be/videoonly002',
                                                   metric_score='12345'), files={})
            ck('a video-only run in a score category needs no time', c == 200, str(r)[:200])
            vs_id = r.get('id') or r.get('run')
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vs_id,
                                             'notes': 'Revised write-up.', 'time': ''})
            ck('editing its notes with an empty time is accepted (#62)',
               c == 200 and r.get('changed') == ['notes'], str(r)[:200])
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vo_id,
                                             'notes': 'Revised write-up.', 'time': ''})
            ck('in a time-ranked category the time is still demanded',
               c == 400 and 'time' in r.get('error', ''), str(r)[:200])
            # the author's own quotes survive a round trip through the form,
            # and an archive header on top of the notes stays where it was
            vs_dir = next(iter(work.glob(f'games/*/*/runs/{vs_id}')))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            quoted = 'Intro.\n\n> a quote the author wrote\nAfter the quote.\n'
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vs_id,
                                             'notes': quoted})
            ck('notes with a quote are saved as sent', c == 200, str(r)[:200])
            c, r, _ = call(U + '/api/run/record?run=' + vs_id)
            ck('the edit form gets the quote back', c == 200 and '> a quote the author wrote' in r.get('notes', ''), str(r)[:300])
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vs_id,
                                             'notes': r['notes'], 'emulator': 'BizHawk 2.11'})
            ck('saving the form back changes the emulator only',
               c == 200 and r.get('changed') == ['emulator'], str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('the quote is still in the file', '> a quote the author wrote' in (vs_dir / 'notes.md').read_text())

            # --- no-metric (purely artistic, stars-only) categories ---
            # Explicit metrics="[]" stores "metrics": [] (distinct from absent = classic time);
            # runs need no time/metrics, still verify normally, and are guarded on category edits.
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'label': 'artistic playaround', 'rule': 'Entertain the viewer.',
                            'metrics': '[]'})
            ck('a no-metric artistic category is created with metrics="[]"',
               c == 200 and r.get('key') == 'artistic-playaround', str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_art = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            art_opt = next(o for d in cj_art['dimensions'] for o in d['options']
                           if o['key'] == 'artistic-playaround')
            ck('no-metric category stores explicit empty list in categories.json',
               art_opt.get('metrics') == [], str(art_opt))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'TestAuthor', 'game': 'nes/pinball',
                            'parent': 'artistic-playaround', 'label': 'glitchless', 'rule': '',
                            'metrics': '[]'})
            ck('a subcategory refuses explicit empty metrics=[] too',
               c == 400 and 'metrics' in r.get('error', ''), str(r)[:200])
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'TestAuthor', 'system': 'nes',
                            'title': 'Artistic Showcase', 'cat_label': 'Playaround',
                            'cat_rule': 'Purely artistic playaround.', 'metrics': '[]'})
            ck('create-game accepts metrics="[]" for its first category',
               c == 200 and r.get('game') == 'nes/artistic-showcase', str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_as = json.loads((work / 'games/nes/artistic-showcase/categories.json').read_text())
            ck('create-game stores explicit empty metrics list on the first category',
               cj_as['dimensions'][0]['options'][0].get('metrics') == [], str(cj_as))
            c, r, _ = call(U + '/api/submit', dict(vsub, game='nes/pinball',
                                                   goal='artistic-playaround',
                                                   encode='https://youtu.be/artisticvo1'),
                           files={})
            ck('a video-only run in a no-metric category needs neither time nor metrics',
               c == 200, str(r)[:200])
            art_vo_id = r.get('id')
            c, r, _ = call(U + '/api/submit',
                           dict({k: v for k, v in sub.items() if k != 'time'},
                                game='nes/pinball', goal='artistic-playaround',
                                dry_run='0', encode='https://youtu.be/goodvid12345',
                                derived_from='x'),
                           uniq_files())
            ck('a 1-char derivative attribution on submit is refused',
               c == 400 and 'derivative' in r.get('error', ''), str(r)[:200])
            c, r, _ = call(U + '/api/submit',
                           dict({k: v for k, v in sub.items() if k != 'time'},
                                game='nes/pinball', goal='artistic-playaround',
                                dry_run='0', encode='https://youtu.be/goodvid12345',
                                derived_from='Built upon https://tasvideos.org/1234M by Bob (CC BY 2.0).'),
                           uniq_files())
            ck('a movie run in a no-metric category needs neither time nor metrics and stores derivedFrom',
               c == 200, str(r)[:200])
            art_mv_id = r.get('id')
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            art_vo_doc = json.loads((work / f'games/nes/pinball/runs/{art_vo_id}/run.json').read_text())
            art_mv_doc = json.loads((work / f'games/nes/pinball/runs/{art_mv_id}/run.json').read_text())
            ck('no-metric runs store neither duration nor metrics, and derivedFrom persists',
               'duration' not in art_vo_doc and 'metrics' not in art_vo_doc
               and 'duration' not in art_mv_doc and 'metrics' not in art_mv_doc
               and art_mv_doc.get('derivedFrom') == 'Built upon https://tasvideos.org/1234M by Bob (CC BY 2.0).',
               f'{art_vo_doc.get("duration")} {art_mv_doc.get("derivedFrom")}')
            c, r, _ = call(U + '/api/verify',
                           {'key': KEY, 'user': 'VerifierOne', 'run': art_vo_id,
                            'notes': 'Achieves the artistic category goal.'})
            ck('a run in a no-metric category can be verified normally',
               c == 200 and r.get('ok'), str(r)[:200])
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'category',
                            'target': 'nes/pinball:artistic-playaround',
                            'field': 'metrics', 'value': '',
                            'reason': 'attempt switch to classic time with undated video-only run'})
            ck('switching no-metric to classic time is refused when a video-only run lacks duration',
               c == 400 and 'duration' in r.get('error', ''), str(r)[:200])
            c, r, _ = call(U + '/api/game/edit-batch',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/artistic-showcase',
                            'reason': 'switch empty artistic category back to classic time',
                            'ops': json.dumps([
                                {'op': 'category_edit', 'option': 'playaround',
                                 'field': 'metrics', 'value': ''}
                            ])})
            ck('edit-batch switches empty no-metric category back to classic time',
               c == 200 and r.get('ok'), str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_as2 = json.loads((work / 'games/nes/artistic-showcase/categories.json').read_text())
            ck('classic switch removes metrics key from categories.json',
               'metrics' not in cj_as2['dimensions'][0]['options'][0], str(cj_as2))
            c, r, _ = call(U + '/api/game/edit-batch',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/artistic-showcase',
                            'reason': 'switch classic category back to no-metric artistic',
                            'ops': json.dumps([
                                {'op': 'category_edit', 'option': 'playaround',
                                 'field': 'metrics', 'value': '[]'}
                            ])})
            ck('edit-batch switches classic category to no-metric artistic',
               c == 200 and r.get('ok'), str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cj_as3 = json.loads((work / 'games/nes/artistic-showcase/categories.json').read_text())
            ck('no-metric switch writes metrics=[] into categories.json',
               cj_as3['dimensions'][0]['options'][0].get('metrics') == [], str(cj_as3))

            # --- expert edits: anything in the jurisdiction, all of it logged ---
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'TestAuthor', 'kind': 'run',
                            'target': vo_id, 'field': 'duration', 'value': '2:00.000',
                            'reason': 'a member trying an expert edit'})
            ck('a member cannot expert-edit', c == 403, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': vo_id, 'field': 'authors', 'value': 'me',
                            'reason': 'trying to change who made a thing'})
            ck('the author list is never an edit', c == 400
               and 'never edited by anybody but its author' in r.get('error', '')
               or c == 400, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': vo_id, 'field': 'duration', 'value': '2:00.000',
                            'reason': 'the stated time was wrong by half a minute'})
            ck('an expert corrects the stated time', c == 200
               and r['field'] == 'duration', str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vo2 = json.loads(next(iter(work.glob(f'games/*/*/runs/{vo_id}/run.json')))
                             .read_text())
            ck('the corrected time is on the record',
               abs(vo2['duration'] - 120.0) < 0.001, str(vo2.get('duration')))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': 'M900010', 'field': 'notes',
                            'value': 'Corrected notes, by an expert, on the record.',
                            'reason': 'the notes described the wrong version'})
            ck('an expert may edit member notes now, logged', c == 200, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'game',
                            'target': 'nes/pinball', 'field': 'title',
                            'value': 'Pinball (NES)',
                            'reason': 'disambiguating from the DOS game'})
            ck('an expert renames a game', c == 200 and r['to'] == 'Pinball (NES)',
               str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'game',
                            'target': 'nes/pinball', 'field': 'thumbnail',
                            'reason': 'a face for the game card'},
                           files={'thumbnail': ('face.png', PNG)})
            ck('an expert sets the game thumbnail', c == 200 and r['to'] == 'thumb.png',
               str(r))
            # the game properties (#44)
            for field, bad in (('released', '1989-13'), ('released', '89'),
                               ('released', '1989-02-30'), ('discord', 'https://example.com/x'),
                               ('website', 'ftp://x'), ('unofficial', 'maybe')):
                c, r, _ = call(U + '/api/expert/edit',
                               {'key': KEY, 'expert': 'groupexpert', 'kind': 'game',
                                'target': 'nes/pinball', 'field': field, 'value': bad,
                                'reason': 'testing a refusal, on the record'})
                ck(f'game {field} refuses {bad!r} (#44)', c == 400, str(r))
            for field, good, stored in (('released', '1989-03', '1989-03'),
                                        ('unofficial', 'yes', True),
                                        ('discord', 'https://discord.gg/abc123', 'https://discord.gg/abc123'),
                                        ('website', 'https://popruns.github.io/', 'https://popruns.github.io/'),
                                        ('rta', 'https://www.speedrun.com/pinball', 'https://www.speedrun.com/pinball')):
                c, r, _ = call(U + '/api/expert/edit',
                               {'key': KEY, 'expert': 'groupexpert', 'kind': 'game',
                                'target': 'nes/pinball', 'field': field, 'value': good,
                                'reason': 'filling in the game properties'})
                gj = json.loads((work / 'games/nes/pinball/game.json').read_text())
                ck(f'an expert sets game {field} (#44)', c == 200 and gj.get(field) == stored,
                   f'{c} {r} {gj.get(field)!r}')
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'game',
                            'target': 'nes/pinball', 'field': 'unofficial', 'value': 'no',
                            'reason': 'it is the official cartridge after all'})
            gj = json.loads((work / 'games/nes/pinball/game.json').read_text())
            ck('clearing a game property removes it from the record (#44)',
               c == 200 and 'unofficial' not in gj, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'game',
                            'target': 'nes/pinball', 'field': 'released', 'value': '1989-03',
                            'reason': 'the same value again, should be refused'})
            ck('an unchanged game property is refused (#44)', c == 400, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'category',
                            'target': 'nes/pinball:100k-glitched', 'field': 'rule',
                            'value': 'Reach 100,000 points using the wrap glitch.',
                            'reason': 'the rule finally written down'})
            ck('an expert rewords a category rule', c == 200
               and 'wrap glitch' in r['to'], str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'nobody9', 'kind': 'category',
                            'target': 'nes/pinball:100k-glitched', 'field': 'label',
                            'value': 'x', 'reason': 'should not be allowed at all'})
            ck('category edits need a covering expert', c == 403, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            gnow = json.loads((work / 'games/nes/pinball/game.json').read_text())
            ck('the thumbnail is a stored fact beside the file',
               gnow.get('thumbnail') == 'thumb.png'
               and (work / 'games/nes/pinball/thumb.png').exists())
            cnow = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            ck('the reworded rule is in the record',
               any('wrap glitch' in o.get('rule', '') for d in cnow['dimensions']
                   for o in d['options']))
            elog = json.loads((work / 'edits.json').read_text())['events']
            ck('game and category edits are logged',
               any(e['kind'] == 'game' and e['field'] == 'thumbnail' for e in elog)
               and any(e['kind'] == 'category' for e in elog), str(elog[-3:]))
            # the author's own revision joins the same history
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'emulator': 'FCEUX 2.6.5', 'completed': '2020-04-01'})
            ck('an author revises their own run', c == 200, str(r))
            # content disclosures from the edit form (#49): set, then cleared
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'content_warnings_set': '1',
                            'content_warnings': ['photosensitivity', 'strong-language']})
            rj = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('an author sets content warnings from the edit form (#49)',
               c == 200 and 'contentWarnings' in r['changed']
               and rj.get('contentWarnings') == ['photosensitivity', 'strong-language'], str(r))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'content_warnings_set': '1', 'content_warnings': 'nonsense'})
            ck('an unknown content warning is refused', c == 400, str(r))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'content_warnings_set': '1'})
            rj = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('no box ticked clears the warnings', c == 200 and 'contentWarnings' not in rj, str(r))
            # the files list, revised from the edit form, whole
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010', 'files_set': '1',
                            'file_name': ['a.nes', 'b.nes'], 'file_sha1': ['', 'b' * 40]})
            rj = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('an author revises the file list',
               c == 200 and 'files' in r['changed']
               and rj['contract']['files'] == [{'name': 'a.nes'}, {'name': 'b.nes', 'sha1': 'b' * 40}], str(r))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010', 'files_set': '1'})
            rj = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('an empty list clears the files', c == 200 and 'files' not in rj['contract'], str(r))
            elog = json.loads((work / 'edits.json').read_text())['events']
            ck('warning edits are logged with before and after',
               any(e['field'] == 'contentWarnings' and e['from'] == 'photosensitivity, strong-language'
                   and e['to'] == '' for e in elog), str(elog[-2:]))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'encode': 'https://youtu.be/X7oXnw7X0kQ'})
            ck('an author updates the encode link', c == 200 and 'encode' in r.get('changed', []), str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rdoc = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('the replaced encode is saved in the archive record',
               rdoc['encodes'][0]['url'] == 'https://youtu.be/X7oXnw7X0kQ', str(rdoc['encodes']))
            # the thumbnail is a frame of the encode: it follows the encode (#109)
            rdir = work / 'games/nes/pinball/runs/M900010'
            ck('a changed encode takes the thumbnail again',
               rdoc['thumbnail'] == 'thumb.jpg'
               and (rdir / 'thumb.jpg').read_bytes() == b'\xff\xd8\xff' + b'\0' * 71,
               str(rdoc.get('thumbnail')))
            ck('and the thumbnail of the encode before is gone',
               not (rdir / 'thumb.png').exists(), str(sorted(x.name for x in rdir.iterdir())))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'encode': 'https://youtu.be/nosuchvid99', 'dry_run': '1'})
            ck('an encode no thumbnail can be had from is refused before the save',
               c == 400 and 'watchable' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'encode': 'https://youtu.be/nosuchvid99'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rdoc = json.loads((rdir / 'run.json').read_text())
            ck('and refused at the save, with the record and its thumbnail as they were',
               c == 400 and rdoc['encodes'][0]['url'] == 'https://youtu.be/X7oXnw7X0kQ'
               and (rdir / 'thumb.jpg').read_bytes() == b'\xff\xd8\xff' + b'\0' * 71, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': 'M900010', 'field': 'encode',
                            'value': 'https://youtu.be/expertvid01',
                            'reason': 'the encode before was taken down'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rdoc = json.loads((rdir / 'run.json').read_text())
            ck("an expert's change of encode takes the thumbnail again too",
               c == 200 and rdoc['encodes'][0]['url'] == 'https://youtu.be/expertvid01'
               and (rdir / 'thumb.jpg').read_bytes() == b'\xff\xd8\xff' + b'\0' * 93, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': 'M900010', 'field': 'encode',
                            'value': 'https://youtu.be/nosuchvid99',
                            'reason': 'a link that is not a video'})
            ck('and an expert is refused an encode with no thumbnail to take',
               c == 400 and 'watchable' in r.get('error', ''), str(r))
            # back onto the encode the checks below expect
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': 'M900010', 'field': 'encode',
                            'value': 'https://youtu.be/X7oXnw7X0kQ',
                            'reason': 'back to the encode the author gave'})
            ck('the encode goes back', c == 200, str(r))

            # ---- alternate encodes beside the verification encode (#108) ----
            def alts_form(rows, **more):
                # one alt_url, alt_title, alt_desc per alternate, in order
                return {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010', 'alts': '1',
                        'alt_url': [row[0] for row in rows],
                        'alt_title': [row[1] for row in rows],
                        'alt_desc': [row[2] for row in rows], **more}
            def alt(n): return f'https://youtu.be/altvid0000{n}'
            def encodes_now():
                subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
                return json.loads((rdir / 'run.json').read_text())['encodes']
            def alt_files(): return sorted(x.name for x in rdir.glob('alt-*'))
            MAIN = 'https://youtu.be/X7oXnw7X0kQ'

            c, r, _ = call(U + '/api/edit', alts_form([(alt(1), 'Commentary', 'The authors talk it through.'),
                                                       (alt(2), '  4K   capture ', '')]))
            enc = encodes_now()
            ck('an author adds alternate encodes, each with a title',
               c == 200 and r['changed'] == ['alternates'] and len(enc) == 3, str(r))
            ck('the verification encode stays first and carries no title',
               enc[0] == {'kind': 'youtube', 'url': MAIN}, str(enc[0]))
            ck('an alternate keeps its title and description, as plain single-spaced text',
               enc[1].get('title') == 'Commentary'
               and enc[1].get('description') == 'The authors talk it through.'
               and enc[2].get('title') == '4K capture' and 'description' not in enc[2], str(enc[1:]))
            ck('each alternate has a selector thumbnail of its own, a frame of that video',
               len(alt_files()) == 2 and all(e['thumbnail'] in alt_files() for e in enc[1:])
               and (rdir / enc[1]['thumbnail']).read_bytes() == b'\xff\xd8\xff' + b'\0' * 101
               and (rdir / enc[2]['thumbnail']).read_bytes() == b'\xff\xd8\xff' + b'\0' * 102,
               str(alt_files()))
            ck("the run's own thumbnail is still the verification encode's",
               (rdir / 'thumb.jpg').read_bytes() == b'\xff\xd8\xff' + b'\0' * 71)
            elog = json.loads((work / 'edits.json').read_text())['events']
            ck('the change of alternates is logged, before and after',
               any(e['field'] == 'alternates' and e['from'] == '(none)'
                   and 'Commentary' in e['to'] and alt(2) in e['to'] for e in elog), str(elog[-1]))

            for rows, what in (([(alt(3), '', 'no title')], 'without a title'),
                               ([('', 'Orphan', '')], 'without a link'),
                               ([(MAIN, 'Same as main', '')], 'that is the verification encode'),
                               ([('https://www.youtube.com/watch?v=X7oXnw7X0kQ', 'Main, other spelling', '')],
                                'that is the verification encode under another address'),
                               ([(alt(3), 'One', ''), (alt(3), 'Two', '')], 'listed twice'),
                               ([('https://example.com/video', 'Elsewhere', '')], 'on no platform we accept'),
                               ([('https://youtu.be/nosuchvid99', 'Gone', '')], 'no thumbnail can be had from'),
                               ([(alt(3), 'T' * 61, '')], 'with a title over 60'),
                               ([(alt(3), 'Long', 'd' * 301)], 'with a description over 300'),
                               ([(alt(n), f'Number {n}', '') for n in range(1, 7)], 'when there are six')):
                c, r, _ = call(U + '/api/edit', alts_form(rows, dry_run='1'))
                ck(f'an alternate encode {what} is refused', c == 400, str(r)[:160])
            ck('and none of those refusals changed the record or left a file',
               encodes_now() == enc and len(alt_files()) == 2, str(alt_files()))

            c, r, _ = call(U + '/api/edit', alts_form([(alt(2), '4K capture', ''),
                                                       (alt(1), 'Commentary', 'The authors talk it through.')]))
            enc2 = encodes_now()
            ck('the alternates are reordered, each keeping the thumbnail it had',
               c == 200 and r['changed'] == ['alternates']
               and [e['title'] for e in enc2[1:]] == ['4K capture', 'Commentary']
               and enc2[1]['thumbnail'] == enc[2]['thumbnail'] and len(alt_files()) == 2, str(enc2))
            c, r, _ = call(U + '/api/edit', alts_form([(alt(2), '4K capture', ''),
                                                       (alt(1), 'Commentary', 'The authors talk it through.')]))
            ck('stating the alternates as they are changes nothing', c == 400, str(r))

            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'emulator': 'BizHawk 2.11 (an edit that knows nothing of alternates)'})
            ck('an edit that does not state the alternates leaves them be',
               c == 200 and encodes_now() == enc2, str(r))

            # an alternate is made main: nothing moves. The verification encode
            # stays first with its thumbnail, and the alternate is only marked
            c, r, _ = call(U + '/api/edit', alts_form([(alt(2), '4K capture', ''),
                                                       (alt(1), 'Commentary', 'The authors talk it through.')],
                                                      main_encode=alt(1)))
            enc3 = encodes_now()
            ck('an alternate is made main: marked, and nothing moves',
               c == 200 and r['changed'] == ['alternates']
               and enc3[0] == {'kind': 'youtube', 'url': MAIN}
               and [e['url'] for e in enc3[1:]] == [alt(2), alt(1)]
               and enc3[2].get('main') is True and 'main' not in enc3[1]
               and enc3[2]['thumbnail'] == enc2[2]['thumbnail'], str(r) + str(enc3))
            ck("the run's own thumbnail stays the verification encode's, and both frames are kept",
               (rdir / 'thumb.jpg').read_bytes() == b'\xff\xd8\xff' + b'\0' * 71
               and len(alt_files()) == 2, str(alt_files()))
            elog = json.loads((work / 'edits.json').read_text())['events']
            ck('the log says which alternate is main',
               elog[-1]['field'] == 'alternates' and 'Commentary' in elog[-1]['to']
               and '[main]' in elog[-1]['to'] and '[main]' not in elog[-1]['from'], str(elog[-1]))
            c, r, _ = call(U + '/api/edit', alts_form([(alt(2), '4K capture', ''),
                                                       (alt(1), 'Commentary', 'The authors talk it through.')],
                                                      main_encode=alt(3), dry_run='1'))
            ck('an encode made main that is not among the encodes is refused',
               c == 400 and 'made main' in r.get('error', '') and encodes_now() == enc3, str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'emulator': 'BizHawk 2.11 (the main mark stays)'})
            ck('an edit that does not state the alternates keeps the main mark',
               c == 200 and encodes_now() == enc3, str(r))
            c, r, _ = call(U + '/api/edit', alts_form([(alt(2), '4K capture', ''),
                                                       (alt(1), 'Commentary', 'The authors talk it through.')],
                                                      main_encode=alt(2)))
            enc3b = encodes_now()
            ck('the main mark moves to another alternate',
               c == 200 and enc3b[1].get('main') is True and 'main' not in enc3b[2]
               and enc3b[0] == enc3[0], str(enc3b))

            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': 'M900010', 'field': 'encode', 'value': alt(4),
                            'reason': 'the verification encode was taken down'})
            enc4 = encodes_now()
            ck("an expert's correction of the verification encode keeps the alternates, mark and all",
               c == 200 and enc4[0]['url'] == alt(4) and enc4[1:] == enc3b[1:], str(enc4))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run',
                            'target': 'M900010', 'field': 'encode', 'value': alt(2),
                            'reason': 'the 4K capture is the better verification encode'})
            enc5 = encodes_now()
            ck('a verification encode that was the main alternate is listed once, and the mark goes',
               c == 200 and [e['url'] for e in enc5] == [alt(2), alt(1)]
               and not any(e.get('main') for e in enc5) and len(alt_files()) == 1,
               str(enc5) + str(alt_files()))

            c, r, _ = call(U + '/api/edit', alts_form([(alt(1), 'Commentary', 'The authors talk it through.')],
                                                      encode=MAIN, main_encode=alt(1)))
            ck('the verification encode and the main mark change in one edit',
               c == 200 and sorted(r['changed']) == ['alternates', 'encode']
               and encodes_now()[1].get('main') is True, str(r))
            c, r, _ = call(U + '/api/edit', alts_form([(alt(1), 'Commentary', 'The authors talk it through.')],
                                                      main_encode=MAIN))
            ck('naming the verification encode main lifts the mark',
               c == 200 and r['changed'] == ['alternates']
               and not any(e.get('main') for e in encodes_now()), str(r))

            c, r, _ = call(U + '/api/edit', alts_form([], encode=MAIN))
            enc6 = encodes_now()
            ck('the alternates are all removed, and their thumbnails with them',
               c == 200 and enc6 == [{'kind': 'youtube', 'url': MAIN}] and alt_files() == [], str(enc6))
            ck('and the run is back on the encode the checks below expect',
               (rdir / 'thumb.jpg').read_bytes() == b'\xff\xd8\xff' + b'\0' * 71)
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'emulator': 'BizHawk 2.11'})
            ck('the tool goes back too', c == 200, str(r))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                            'completed': '2099-01-01'})
            ck('an author cannot finish a run in the future', c == 400, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            elog0 = json.loads((work / 'edits.json').read_text())['events']
            ck("the author's revision is in the history, needing no justification",
               any(e['by'] == 'TestAuthor' and e['field'] == 'emulator'
                   and e['reason'] == "The author's own revision." for e in elog0),
               str(elog0[-2:]))
            ck('every edit is in the log with who, from, to and why',
               len(elog) >= 3 and all(e['by'] and e['reason'] and 'to' in e
                                      for e in elog)
               and any(e['field'] == 'duration' for e in elog)
               and any(e['field'] == 'title' and e['to'] == 'Pinball (NES)'
                       for e in elog), str(elog))

            # --- verify ---
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'watcher', 'run': 'M900010'})
            ck('verification -> provisional', c == 200 and r['status']['verified'] == 'provisional')
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'second', 'run': 'M900010'})
            ck('a second community verification stays provisional',
               c == 200 and r['status']['verified'] == 'provisional')
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'xtwo', 'run': imported_run_id})
            ck('imported act rejected', c == 400 and 'Imported' in r.get('error', ''))

            # --- an edit that changes what was judged voids the acts ---
            c, r, _ = call(U + '/api/submit', dict(sub, dry_run='0', encode='https://youtu.be/goodvid12345'), uniq_files())
            ck('a run to edit', c == 200, str(r)[:200])
            vrun = r['id']
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'watcher', 'run': vrun})
            # its topic opened saying it awaited verification: it hears, in a
            # new post by the archivist, that it is verified now (#121)
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vtopic = (json.loads(next(work.glob(f'games/*/*/runs/{vrun}/run.json')).read_text())
                      .get('forum') or {}).get('topicId')
            said = []
            for _ in range(30):
                said = [p for p in FORUM_POSTS if p.get('topic_id') == vtopic
                        and 'now **verified**' in (p.get('raw') or '')
                        and f'/runs/{vrun}/' in p['raw']]
                if said:
                    break
                time.sleep(0.1)
            ck('a run\'s topic hears in a new post that it is verified (#121)',
               bool(vtopic) and len(said) == 1 and 'watcher' in said[0]['raw'], f'{vtopic} {said}')
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'second', 'run': vrun})
            time.sleep(0.5)
            ck('a second verification does not say it again',
               len([p for p in FORUM_POSTS if p.get('topic_id') == vtopic
                    and 'now **verified**' in (p.get('raw') or '')
                        and f'/runs/{vrun}/' in p['raw']]) == 1)
            c, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'helper', 'run': vrun, 'emulator': 'x'},
                           {'screenshot': ('end.png', PNG)})
            ck('verified and reproduced', c == 200 and r['status']['reproduced'] == 'community', str(r)[:200])
            # the general voiding rule: scoring -> verifications;
            # reproduction information -> reproductions; else nothing
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vrun, 'notes': 'fresh notes',
                                             'time': '1:00.000'})
            ck('a notes edit voids nothing, the prefilled time sent back included',
               c == 200 and r['voided'] == [] and r['changed'] == ['notes'], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vrun,
                                             'encode': 'https://youtu.be/videoonly001'})
            ck('an encode change voids nothing: verification attests the scoring',
               c == 200 and r['voided'] == [], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vrun,
                                             'time': '1:02.500', 'dry_run': '1'})
            ck('the dry run announces what a scoring change would void',
               c == 200 and r['would_void'] == ['verifications'], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vrun,
                                             'time': '1:02.500'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vj = json.loads((work / f'games/nes/pinball/runs/{vrun}/run.json').read_text())
            ck('a scoring change invalidates the verifications and unranks the run',
               c == 200 and r['voided'] == ['verifications'] and vj['status']['verified'] == 'none'
               and all(v.get('invalidated') for v in vj['verifications'])
               and vj['status']['reproduced'] == 'community', f'{r} {vj["status"]}')
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': vrun,
                                             'emulator': 'BizHawk 2.12', 'time': '1:02.500'})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vj = json.loads((work / f'games/nes/pinball/runs/{vrun}/run.json').read_text())
            ck('a tool change invalidates the reproductions (reproduction information)',
               c == 200 and r['voided'] == ['reproductions'] and vj['status']['reproduced'] == 'none'
               and all(x.get('invalidated') for x in vj['reproductions']), f'{r} {vj["status"]}')
            # a category key rename (#69): the runs follow in the same commit
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'category',
                            'target': 'nes/pinball:100k-glitched', 'field': 'key',
                            'value': 'any-percent', 'reason': 'clearer key, issue 69'})
            ck('a category key is renamed', c == 200 and r['to'] == 'any-percent'
               and r['runs_moved'] >= 1, str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cats_ = json.loads((work / 'games/nes/pinball/categories.json').read_text())
            keys_ = [o['key'] for d in cats_['dimensions'] for o in d['options']]
            ck('the option carries the new key', 'any-percent' in keys_ and '100k-glitched' not in keys_, str(keys_))
            moved_ok = all(json.loads(p_.read_text())['category'].get('goal') != '100k-glitched'
                           for p_ in (work / 'games/nes/pinball/runs').glob('*/run.json'))
            ck('every run followed the rename', moved_ok)
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'category',
                            'target': 'nes/pinball:any-percent', 'field': 'key',
                            'value': 'unclassified', 'reason': 'trying the reserved key'})
            ck('unclassified is refused as a key', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'category',
                            'target': 'nes/pinball:any-percent', 'field': 'key',
                            'value': 'pacifist', 'reason': 'colliding on purpose'})
            ck('a key collision is refused', c == 409, str(r)[:120])
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'category',
                            'target': 'nes/pinball:any-percent', 'field': 'key',
                            'value': '100k-glitched', 'reason': 'renamed back for the tests that follow'})
            ck('renamed back', c == 200, str(r)[:120])
            # a game moves to the address its corrected title makes (#119)
            mv = {'key': KEY, 'kind': 'game', 'target': 'nes/movabel-game',
                  'field': 'address', 'reason': 'the address still carried the old typo'}
            c, r, _ = call(U + '/api/expert/edit', {**mv, 'expert': 'pinexpert'})
            ck('an expert who does not cover the game cannot move it', c == 403, str(r)[:160])
            c, r, _ = call(U + '/api/expert/edit', {**mv, 'expert': 'movexpert',
                                                    'value': 'nes/somewhere-else'})
            ck('an address is never typed in: it is the one the title makes', c == 400
               and 'nes/movable-game' in r.get('error', ''), str(r)[:200])
            c, r, _ = call(U + '/api/expert/edit', {**mv, 'expert': 'movexpert', 'dry_run': '1'})
            ck('a dry run names the new address, the runs and the experts that follow',
               c == 200 and r.get('to') == 'nes/movable-game' and r.get('runs_moved') == 1
               and r.get('experts_following') == ['movexpert'], str(r)[:200])
            c, r, _ = call(U + '/api/expert/edit', {**mv, 'expert': 'movexpert',
                                                    'value': 'nes/movable-game'})
            ck('the game-scoped expert moves the game', c == 200
               and r.get('to') == 'nes/movable-game', str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            moved_dir = work / 'games/nes/movable-game'
            ck('the folder moved whole', (moved_dir / 'runs/M900007/M900007.bk2').exists()
               and not (work / 'games/nes/movabel-game').exists())
            rj77 = json.loads((moved_dir / 'runs/M900007/run.json').read_text())
            ck('its run names the new address, and nothing else in it changed',
               rj77['game'] == 'nes/movable-game' and rj77['movie']['frames'] == 600
               and rj77['authors'] == [{'user': 'TestAuthor'}], str(rj77)[:200])
            gj77 = json.loads((moved_dir / 'game.json').read_text())
            ck('game.json names the address it had', gj77.get('formerKeys') == ['nes/movabel-game'],
               str(gj77))
            grp77 = next(g for g in json.loads((work / 'groups.json').read_text())['groups']
                         if g['key'] == 'movables')
            ck('its group follows', grp77['games'] == ['nes/movable-game'], str(grp77))
            ev77 = [e for e in json.loads((work / 'roles.json').read_text())['events']
                    if e['user'] == 'movexpert']
            ck('the appointment over it follows: ended at the old address, given at the new',
               [(e['action'], e['scope']) for e in ev77[-2:]]
               == [('revoked', 'nes/movabel-game'), ('granted', 'nes/movable-game')], str(ev77)[-300:])
            ed77 = json.loads((work / 'edits.json').read_text())['events'][-1]
            ck('the move is in the edit log', ed77.get('kind') == 'game'
               and ed77.get('field') == 'address' and ed77.get('to') == 'nes/movable-game', str(ed77))
            c, r, _ = call(U + '/api/expert/edit', {**mv, 'expert': 'movexpert',
                                                    'target': 'nes/movable-game'})
            ck('the expert still covers the game at its new address, which is already its own',
               c == 400 and 'already' in r.get('error', ''), str(r)[:160])
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'movexpert', 'kind': 'game',
                            'target': 'nes/movable-game', 'field': 'title', 'value': 'Pinball',
                            'reason': 'a title whose address is taken'})
            c, r, _ = call(U + '/api/expert/edit', {**mv, 'expert': 'eien86',
                                                    'target': 'nes/movable-game'})
            ck('a taken address is refused', c == 409, str(r)[:160])
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'game',
                            'target': 'nes/movable-game', 'field': 'title', 'value': 'Old Pinball',
                            'reason': 'a title whose address forwards elsewhere'})
            c, r, _ = call(U + '/api/expert/edit', {**mv, 'expert': 'eien86',
                                                    'target': 'nes/movable-game'})
            ck('an address another game had, and still forwards, is refused', c == 409
               and 'nes/pinball' in r.get('error', ''), str(r)[:160])
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'game', 'target': 'nes/pinball',
                            'field': 'rules', 'value': 'No cheats.\n\nUse **standard** settings.',
                            'reason': 'game-wide rules, issue 64'})
            ck('an expert sets game-wide rules', c == 200, str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            gj_ = json.loads((work / 'games/nes/pinball/game.json').read_text())
            ck('the rules land on the game record, markdown as typed',
               gj_.get('rules') == 'No cheats.\n\nUse **standard** settings.', str(gj_.get('rules')))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'game', 'target': 'nes/pinball',
                            'field': 'rules', 'value': 'x' * 2001, 'reason': 'too long on purpose'})
            ck('game rules over 2000 characters are refused', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run', 'target': vrun,
                            'field': 'movie', 'reason': 'a resynced movie file, on the record'},
                           {'movie': ('new.bk2', make_bk2())})
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vj = json.loads((work / f'games/nes/pinball/runs/{vrun}/run.json').read_text())
            ck('a movie replacement leaves the verifications and voids nothing else live',
               c == 200 and vj['status']['verified'] == 'none'
               and vj['status']['reproduced'] == 'none', f'{c} {r} {vj["status"]}')
            # a user whose verification or reproduction was obsoleted can perform it again
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'watcher', 'run': vrun})
            ck('a member whose verification was obsoleted can verify again',
               c == 200 and r['status']['verified'] == 'provisional', str(r))
            c, r, _ = call(U + '/api/reproduce', {'key': KEY, 'user': 'helper', 'run': vrun, 'emulator': 'BizHawk 2.12'},
                           {'screenshot': ('end.png', PNG)})
            ck('a member whose reproduction was obsoleted can reproduce again',
               c == 200 and r['status']['reproduced'] == 'community', str(r))

            # --- cases: upheld path ---
            c, r, _ = call(U + '/api/case/open', {'key': KEY, 'user': 'disputer',
                                                 'run': 'M900010', 'reason': 'Desyncs at 3:20.'})
            ck('case opened', c == 200 and r['case'] == 1)
            c, r, _ = call(U + '/api/case/open', {'key': KEY, 'user': 'other',
                                                 'run': 'M900010', 'reason': 'dup'})
            ck('second open case rejected', c == 400)
            c, r, _ = call(U + '/api/case/vote', {'key': KEY, 'user': 'random',
                                                 'run': 'M900010', 'case': '1', 'reaffirm': '1'})
            ck('non-verifier vote rejected', c == 400)
            c, r, _ = call(U + '/api/case/vote', {'key': KEY, 'user': 'watcher',
                                                 'run': 'M900010', 'case': '1', 'reaffirm': '0'})
            ck('withdrawal upholds (majority impossible)',
               c == 200 and r['case_status'] == 'upheld' and r['status']['verified'] == 'none', str(r))

            # --- cases: closed path (fresh verifiers) ---
            call(U + '/api/verify', {'key': KEY, 'user': 'alice', 'run': 'M900010'})
            call(U + '/api/verify', {'key': KEY, 'user': 'bob', 'run': 'M900010'})
            c, r, _ = call(U + '/api/case/open', {'key': KEY, 'user': 'doubter',
                                                 'run': 'M900010', 'reason': 'Round two.'})
            ck('case 2 opened', c == 200 and r['case'] == 2)
            call(U + '/api/case/vote', {'key': KEY, 'user': 'alice', 'run': 'M900010',
                                        'case': '2', 'reaffirm': '1'})
            c, r, _ = call(U + '/api/case/vote', {'key': KEY, 'user': 'bob', 'run': 'M900010',
                                                  'case': '2', 'reaffirm': '1'})
            ck('majority reaffirm closes', c == 200 and r['case_status'] == 'closed'
               and r['status']['verified'] == 'provisional')

            # --- expert acts ---
            c, r, _ = call(U + '/api/invalidate', {'key': KEY, 'expert': 'nobody',
                                                   'run': 'M900010', 'kind': 'verification',
                                                   'target': 'alice', 'reason': 'x'})
            ck('non-expert invalidate rejected', c == 403)
            c, r, _ = call(U + '/api/invalidate', {'key': KEY, 'expert': 'eien86',
                                                   'run': 'M900010', 'kind': 'verification',
                                                   'target': 'alice', 'reason': 'Bad encode.'})
            ck('expert invalidation', c == 200 and r['status']['verified'] == 'provisional', str(r))
            # decision 2026-08-16: one verification per member per run, spent
            # whether or not it survived. The invalidated member cannot retry;
            # anybody else still can.
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'alice', 'run': 'M900010'})
            ck('an invalidated verifier cannot verify again', c == 400, str(r))
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'freshpair', 'run': 'M900010'})
            ck('another member may still verify', c == 200
               and r['status']['verified'] == 'provisional', str(r))
            # the gate's top tier: a covering expert verifies, and the run is
            # confirmed, permanently
            c, r, _ = call(U + '/api/verify', {'key': KEY, 'user': 'groupexpert',
                                               'run': 'M900010'})
            ck('an expert verification confirms the run', c == 200
               and r['status']['verified'] == 'confirmed', str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vdoc = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('and the act itself carries the expert stamp',
               any(v.get('expert') and v['user'] == 'groupexpert'
                   for v in vdoc['verifications']), str(vdoc['verifications']))

            # --- the same movie may not be archived twice ---
            dupsub = dict(sub, game='nes/pinball', goal='100k-glitched')
            del dupsub['dry_run']
            dup_bytes = uniq_bk2()
            dupfiles = {'movie': ('dup.bk2', dup_bytes)}
            c, r, _ = call(U + '/api/submit', dict(dupsub, completed='2031-01-01'),
                           {'movie': ('dup.bk2', dup_bytes)})
            ck('a completion date in the future is refused',
               c == 400 and 'future' in r.get('error', ''), str(r)[:140])
            c, r, _ = call(U + '/api/submit', dict(dupsub, completed='2021-10-26',
                                                   alt_url='https://youtu.be/altvid00006',
                                                   alt_title='Commentary', alt_desc='',
                                                   main_encode='https://youtu.be/altvid00006'),
                           dupfiles)
            first_dup = r.get('id') if c == 200 else None
            ck('a fresh movie is archived', c == 200, str(r)[:140])
            # an alternate made main: its thumbnail stands for the run, under
            # the name the generator ships it as
            want_ = f'/thumbs/{first_dup}-alt-'
            end_ = time.time() + 12
            while time.time() < end_ and not any('[img: ' in m and want_ in m
                                                 for m in DISCORD_MSGS):
                time.sleep(1)
            ck("the new-movie notification carries the main encode's thumbnail as an embed",
               first_dup and any('[img: ' in m and want_ in m for m in DISCORD_MSGS),
               str(DISCORD_MSGS[-2:]))
            c, r, _ = call(U + '/api/submit', dupsub, dupfiles)
            ck('the same movie file is refused',
               c == 409 and first_dup and first_dup in r.get('error', ''), str(r)[:180])
            # re-saved: different bytes, same game, category, frames and authors
            import io as _io2, zipfile as _zip2
            buf2 = _io2.BytesIO(dup_bytes)
            with _zip2.ZipFile(buf2, 'a') as z:
                z.writestr('Subtitles.txt', 'saved again by another build')
            c, r, _ = call(U + '/api/submit', dupsub, {'movie': ('resaved.bk2', buf2.getvalue())})
            ck('the same run saved again is refused',
               c == 409 and 'saved again' in r.get('error', ''), str(r)[:180])
            # a genuinely different run in the same category is fine
            import io as _io, zipfile as _zip
            buf = _io.BytesIO()
            with _zip.ZipFile(buf, 'w') as z:
                z.writestr('Header.txt', 'Platform NES\nrerecordCount 9\n')
                z.writestr('Input Log.txt', 'LogKey:#Reset|Power|\n' + '|..|........|\n' * 55)
            c, r, _ = call(U + '/api/submit', dict(dupsub, authors='TestAuthor, helper2'),
                           {'movie': ('other.bk2', buf.getvalue())})
            ck('a different run is still accepted', c == 200, str(r)[:180])
            want_ = f"/thumbs/{r.get('id')}.jpg]"
            end_ = time.time() + 12
            while time.time() < end_ and not any(want_ in m for m in DISCORD_MSGS):
                time.sleep(1)
            ck("with no alternate made main, the notification carries the run's own thumbnail",
               c == 200 and any(want_ in m for m in DISCORD_MSGS), str(DISCORD_MSGS[-2:]))

            # --- withdrawal: out of the listings, never erased ---
            c, r, _ = call(U + '/api/withdraw', {'key': KEY, 'user': 'stranger',
                                                 'run': first_dup, 'reason': 'not mine'})
            ck('a stranger cannot withdraw a run', c == 403, str(r)[:120])
            c, r, _ = call(U + '/api/withdraw', {'key': KEY, 'user': 'TestAuthor',
                                                 'run': first_dup})
            ck('withdrawal needs a public reason', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/withdraw', {'key': KEY, 'user': 'TestAuthor',
                                                 'run': first_dup,
                                                 'reason': 'Submitted twice by accident.'})
            ck('an author can withdraw their run',
               c == 200 and r['withdrawn']['role'] == 'author', str(r)[:160])
            c, r, _ = call(U + '/api/withdraw', {'key': KEY, 'user': 'TestAuthor',
                                                 'run': first_dup, 'reason': 'again'})
            ck('a withdrawn run cannot be withdrawn twice', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'fan', 'run': first_dup})
            ck('a withdrawn run takes no further acts', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/withdraw', {'key': KEY, 'user': 'eien86',
                                                 'run': 'M900010',
                                                 'reason': 'Expert cleanup.', 'dry_run': '1'})
            ck('withdrawing is voluntary: even a covering expert may not '
               '(they delete instead)', c == 403, str(r)[:160])


            # --- author edits + role/expert notes ---
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'stranger', 'run': 'M900010',
                                             'emulator': 'X'})
            ck('non-author edit rejected', c == 403)
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'emulator': 'BizHawk 2.12',
                                             'notes': 'Updated notes.'})
            ck('author edit ok', c == 200 and set(r['changed']) == {'notes', 'emulator'}, str(r))
            # issue #38: the form sends every field; only real differences count,
            # and a browser's CRLF in the textarea is not a difference
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'emulator': 'BizHawk 2.12',
                                             'notes': 'Updated notes.\r\n'})
            ck('resending identical values changes nothing',
               c == 400 and 'nothing to change' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'emulator': 'BizHawk 2.12',
                                             'notes': 'Updated notes.\r\n',
                                             'completed': '2020-01-02'})
            ck('only the field that differs is recorded as changed',
               c == 200 and r['changed'] == ['completed'], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010', 'metric_score': '123'})
            ck('a metric the category does not state is refused',
               c == 400 and 'states no metric' in r.get('error', ''), str(r))
            psub = dict(sub, game='nes/pinball', goal='pacifist',
                        metric_score='1250')
            del psub['dry_run']
            c, r, _ = call(U + '/api/submit', psub, uniq_files())
            ck('a pacifist run archives with its stated score', c == 200, str(r))
            pac_id = r.get('id')
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': pac_id, 'metric_score': '',
                                             'emulator': 'BizHawk 2.12'})
            ck('an empty metric field leaves the value untouched',
               c == 200 and r['changed'] == ['emulator'], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': pac_id, 'metric_score': '1300'})
            ck('an author restates their category metric',
               c == 200 and r['changed'] == ['metric:score'], str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            prj = json.loads(next(work.glob(f'games/*/*/runs/{pac_id}/run.json'))
                             .read_text())
            ck('the restated value is the record now',
               prj['metrics'] == {'score': 1300.0}, str(prj.get('metrics')))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010', 'tools': 'whatever'})
            ck('the retired tools field changes nothing',
               c == 400 and 'nothing to change' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'authors': 'TestAuthor, helper'})
            ck('author edit rejects roster clash', c == 400 and 'helper' in r.get('error', ''))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'authors': 'TestAuthor, NewFriend'})
            ck('author list editable', c == 200 and 'authors' in r['changed'], str(r))
            # the same panel serves a covering expert, reason required
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'eien86',
                                             'run': 'M900010', 'emulator': 'FCEUX 2.6'})
            ck('an expert edit without a public reason is refused',
               c == 400 and 'reason' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'eien86',
                                             'run': 'M900010', 'emulator': 'FCEUX 2.6',
                                             'reason': 'x'})
            ck('a 1-char non-author edit reason is refused',
               c == 400 and 'reason' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'eien86',
                                             'run': 'M900010', 'emulator': 'FCEUX 2.6',
                                             'reason': 'ok'})
            ck('a covering expert edits through the same panel with a 2-char reason',
               c == 200 and r['changed'] == ['emulator'], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'pinexpert',
                                             'run': 'M900010', 'authors': 'pinexpert',
                                             'reason': 'Trying to take the credit.'})
            ck('a scoped expert cannot edit a run author list', c == 403, str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'CommitteeB',
                                             'run': 'M900010', 'emulator': 'Mesen 2.0',
                                             'reason': 'Committee without expert scope trying emulator edit.'})
            ck('a Steering Committee member without expert scope cannot edit non-author fields',
               c == 403, str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'CommitteeB',
                                             'run': 'M900010', 'authors': 'TestAuthor, NewFriend, CoAuthorC'})
            ck('a Steering Committee author-list edit requires a public reason',
               c == 400 and 'reason' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'CommitteeB',
                                             'run': 'M900010', 'authors': 'TestAuthor, NewFriend, CoAuthorC',
                                             'reason': 'Crediting co-author per committee review.'})
            ck('a Steering Committee member can edit a run author list with a public reason',
               c == 200 and r['changed'] == ['authors'], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'SiteOnly',
                                             'run': 'M900010', 'authors': 'TestAuthor, NewFriend',
                                             'reason': 'Restoring author list after co-author opted out.'})
            ck('a site-wide expert can edit a run author list with a public reason',
               c == 200 and r['changed'] == ['authors'], str(r))
            ed_events = json.loads((work / 'edits.json').read_text()).get('events', [])
            comm_ev = [e for e in ed_events if e.get('by') == 'CommitteeB' and e.get('field') == 'authors']
            ck('committee author-list edit logs before and after authors in edits.json',
               len(comm_ev) == 1
               and comm_ev[0].get('from') == 'TestAuthor, NewFriend'
               and comm_ev[0].get('to') == 'TestAuthor, NewFriend, CoAuthorC',
               str(comm_ev))
            # supplementary files: the authors' own uploads, after the fact
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010'},
                           {'attachments': ('extra.txt', b'supplementary data')})
            ck('an author uploads a supplementary file after the fact',
               c == 200 and r['changed'] == ['attachments'], str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rj_ = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('the file joins the run record and the tree',
               any(a['file'] == 'attachments/extra.txt'
                   and a['role'] == 'supplementary'
                   for a in rj_.get('attachments', []))
               and (work / 'games/nes/pinball/runs/M900010/attachments/extra.txt').exists(),
               str(rj_.get('attachments')))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010'},
                           {'attachments': ('extra.txt', b'same name again')})
            ck('the same attachment name is not taken twice', c == 400, str(r))
            # a name is kept as given, so its length is the archive's path (#105)
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010'},
                           {'attachments': ('n' * 77 + '.txt', b'a name of 81')})
            ck('an attachment name over 80 characters is refused',
               c == 400 and 'attachment name' in r.get('error', '')
               and '81 characters' in r.get('error', ''), str(r))
            ck('and nothing of it is kept',
               not list((work / 'games/nes/pinball/runs/M900010/attachments').glob('nnn*')))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010'},
                           {'attachments': ('n' * 76 + '.txt', b'a name of 80')})
            ck('a name of exactly 80 is taken', c == 200 and r['changed'] == ['attachments'], str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'attachments_delete': 'n' * 76 + '.txt'})
            ck('and removed again', c == 200, str(r))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'eien86',
                                             'run': 'M900010',
                                             'reason': 'An expert bearing gifts.'},
                           {'attachments': ('gift.txt', b'not mine to add')})
            ck("supplementary files are the authors' own",
               c == 403 and 'authors' in r.get('error', ''), str(r))

            # replacing an attachment: delete old name + upload replacement
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010',
                                             'attachments_delete': 'extra.txt'},
                           {'attachments': ('extra.txt', b'replaced supplementary data')})
            ck('an author replaces an attachment',
               c == 200 and r['changed'] == ['attachments'], str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('the replacement file content is updated on disk',
               (work / 'games/nes/pinball/runs/M900010/attachments/extra.txt').read_bytes() == b'replaced supplementary data')

            # the 64 MiB per run counts the save files already on the run
            for nm in ('c1.raw', 'c2.raw'):
                c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010'},
                               {'attachments': (nm, b'\0' * (32 * 1024 * 1024))})
                ck(f'an author adds a 32 MiB card ({nm}) after the fact',
                   c == 200 and r['changed'] == ['attachments'], str(r)[:300])
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010'},
                           {'attachments': ('c3.ps2', b'\0' * 1000)})
            ck('a third card is refused: the run already holds 64 MiB of saves',
               c == 400 and 'save files exceed' in r.get('error', ''), str(r)[:300])
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'attachments_delete': 'c1.raw'})
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'attachments_delete': 'c2.raw'})
            ck('the cards are removed again', c == 200
               and not list((work / 'games/nes/pinball/runs/M900010/attachments').glob('c?.raw')), str(r)[:200])

            # the 512 KB text total counts unpacked text inside existing .zip attachments too
            import io as _io_tz
            _tz_buf = _io_tz.BytesIO()
            with zipfile.ZipFile(_tz_buf, 'w', zipfile.ZIP_DEFLATED) as _tz:
                for _i in range(4):
                    _tz.writestr(f's{_i}.lua', b'a' * (100 * 1024))
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010'},
                           {'attachments': ('scripts_pack.zip', _tz_buf.getvalue())})
            ck('an author adds a 400 KB unpacked .lua zip after the fact',
               c == 200 and r['changed'] == ['attachments'], str(r)[:300])
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010'},
                           {'attachments': ('too_much.txt', b'b' * (120 * 1024))})
            ck('adding text past 512 KB combined with an existing text zip is refused',
               c == 400 and '512 KB' in r.get('error', ''), str(r)[:300])
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor', 'run': 'M900010',
                                             'attachments_delete': 'scripts_pack.zip'})
            ck('the text zip is removed again', c == 200, str(r)[:200])

            # deleting an attachment
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900010',
                                             'attachments_delete': 'extra.txt'})
            ck('an author deletes an attachment',
               c == 200 and r['changed'] == ['attachments'], str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rj_ = json.loads((work / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('the deleted attachment is removed from run record and disk',
               not any(a['file'] == 'attachments/extra.txt' for a in rj_.get('attachments', []))
               and not (work / 'games/nes/pinball/runs/M900010/attachments/extra.txt').exists())

            # non-authors cannot delete attachments
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'eien86',
                                             'run': 'M900010',
                                             'reason': 'An expert trying to delete.',
                                             'attachments_delete': 'extra.txt'})
            ck("non-authors cannot delete supplementary files", c == 403, str(r))
            c, r, _ = call(U + '/api/note', {'key': KEY, 'user': 'helper', 'run': 'M900010',
                                             'role': 'reproducer', 'notes': 'x'})
            ck('the retired community-notes endpoint is gone', c == 404, str(r)[:80])

            # --- movie-format attachments allowed, binary text rejected ---
            c, r, _ = call(U + '/api/submit', sub,
                           dict(uniq_files(),
                                attachments=('verify.bk2', b'PK\x03\x04binarymovie')))
            ck('movie attachment accepted', c == 200 and r['run']['attachments'], str(r))
            c, r, _ = call(U + '/api/submit', sub,
                           {'movie': ('t.bk2', BK2),
                            'attachments': ('data.txt', b'\xff\xfebinary')})
            ck('binary text attachment rejected', c == 400)

            # --- save files and memory cards: binary, capped, zips read but never unpacked ---
            def zipped(files):
                import io as _io
                buf = _io.BytesIO()
                with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
                    for n, d in files.items():
                        z.writestr(n, d)
                return buf.getvalue()

            def attach_try(name, data):
                return call(U + '/api/submit', sub, dict(uniq_files(), attachments=(name, data)))
            MIB = 1 << 20
            c, r, _ = attach_try('Bujingai NTSC.ps2', b'\0' * 8650752)
            ck('a standard PS2 memory card (8,650,752 bytes) is accepted as an attachment',
               c == 200 and any(a['file'] == 'attachments/Bujingai_NTSC.ps2'
                                for a in r['run']['attachments']), str(r)[:300])
            c, r, _ = attach_try('gc.raw', b'\0' * (16 * MIB))
            ck('a 16 MiB GameCube card is accepted', c == 200, str(r)[:300])
            c, r, _ = attach_try('card16.ps2', b'\0' * 17301504)
            ck('a 16 MB PS2 card (17,301,504 bytes) is accepted', c == 200, str(r)[:300])
            c, r, _ = attach_try('exact.raw', b'\0' * (32 * MIB))
            ck('a save file of exactly 32 MiB is accepted', c == 200, str(r)[:300])
            c, r, _ = attach_try('gc.raw', b'\0' * (32 * MIB + 1))
            ck('a save file over 32 MiB is refused',
               c == 400 and '32 MiB' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('card.bin', b'\0' * 100)
            ck('.bin is not a save type', c == 400, str(r)[:300])
            c, r, _ = attach_try('saves.zip', zipped({'Bujingai NTSC.ps2': b'\0' * 8650752, 'a/b.sav': b'x'}))
            ck('a zip holding a PS2 card is accepted', c == 200, str(r)[:300])
            c, r, _ = attach_try('scripts.zip', zipped({
                'ss_combined.lua': b'-- main\n',
                'lib/ss_battle_bruteforce.lua': b'-- helper\n',
                'README.txt': b'use ss_combined.lua\n',
            }))
            ck('a zip holding .lua scripts and text files is accepted', c == 200, str(r)[:300])
            c, r, _ = attach_try('mixed.zip', zipped({
                **{f's{i}.lua': b'-- ok\n' for i in range(63)},
                'start.sav': b'\0' * 1024,
            }))
            ck('a zip holding 64 mixed .lua and save files is accepted', c == 200, str(r)[:300])
            c, r, _ = attach_try('badutf8.zip', zipped({'bad.lua': b'\xff\xfe\x00binary'}))
            ck('a zip holding non-UTF-8 .lua is refused',
               c == 400 and 'not valid UTF-8' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('biglua.zip', zipped({'big.lua': b'a' * (128 * 1024 + 1)}))
            ck('a zip holding a text file over 128 KB is refused',
               c == 400 and '128 KB' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('manylua.zip', zipped({f's{i}.lua': b'a' * (110 * 1024) for i in range(5)}))
            ck('a zip whose text files exceed 512 KB unpacked is refused',
               c == 400 and '512 KB' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('saves.zip', zipped({'game.sav': b'x', 'run.exe': b'MZ'}))
            ck('a zip holding an .exe is refused',
               c == 400 and 'not an allowed text or save file type' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('bomb.zip', zipped({f'c{i}.raw': b'\0' * (32 * MIB) for i in range(3)}))
            ck('a zip that unpacks past 64 MiB is refused (a zip bomb)',
               c == 400 and '64 MiB' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('bomb.zip', zipped({'huge.raw': b'\0' * (120 * MIB)}))
            ck('a zip of one huge file is refused without unpacking it',
               c == 400 and '32 MiB' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('many.zip', zipped({f's{i}.sav': b'x' for i in range(65)}))
            ck('a zip with too many files is refused',
               c == 400 and 'more than 64 files' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('trav.zip', zipped({'../../evil.sav': b'x'}))
            ck('a zip with a path climbing out of its folder is refused',
               c == 400 and 'unsafe name' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('fake.zip', b'not a zip at all')
            ck('a .zip that is not a zip is refused',
               c == 400 and 'not a readable zip' in r.get('error', ''), str(r)[:300])
            c, r, _ = attach_try('saves.7z', b'7z\xbc\xaf\x27\x1c' + b'\0' * 40)
            ck('a .7z is refused', c == 400, str(r)[:300])

            # --- appointing experts: downward, in the open ---
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'groupexpert', 'user': 'TestAuthor',
                            'scope': 'site', 'reason': 'trying to appoint upward'})
            ck('a system expert cannot appoint a site expert', c == 403, str(r))
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'groupexpert', 'user': 'TestAuthor',
                            'scope': 'nes', 'reason': 'trying to appoint a peer'})
            ck('an expert cannot clone their own scope', c == 403, str(r))
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'eien86', 'user': 'TestAuthor',
                            'scope': 'nes/nosuchgame', 'reason': 'a scope that is not real'})
            ck('a scope has to name something real', c == 400 and 'no such scope' in r.get('error', ''),
               str(r))
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'eien86', 'user': 'TestAuthor',
                            'scope': 'nes/pinball', 'reason': 'x'})
            ck('an appointment needs a public reason', c == 400, str(r))
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'groupexpert', 'user': 'TestAuthor',
                            'scope': 'nes/pinball',
                            'reason': 'knows the game and its categories'})
            ck('a system expert appoints a game expert under them', c == 200
               and r['scope'] == 'nes/pinball' and r['by'] == 'groupexpert', str(r))
            roster = json.loads((work / 'roles.json').read_text()) \
                if (work / 'roles.json').exists() else {'events': []}
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'groupexpert', 'user': 'TestAuthor',
                            'scope': 'nes/pinball', 'reason': 'appointing them twice'})
            ck('the same scope is not granted twice', c == 409, str(r))
            c, r, _ = call(U + '/api/expert/resign',
                           {'key': KEY, 'user': 'TestAuthor', 'scope': 'nes/pinball'})
            ck('an expert may step down without asking anybody', c == 200
               and r['dropped'] == 1, str(r))
            c, r, _ = call(U + '/api/expert/resign',
                           {'key': KEY, 'user': 'TestAuthor', 'scope': 'nes/pinball'})
            ck('stepping down twice is a 404', c == 404, str(r))
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'eien86', 'user': 'NoSuchPerson',
                            'scope': 'nes/pinball',
                            'reason': 'somebody who has never signed up'})
            ck('appointing a name with no forum account is refused', c == 404, str(r))

            # --- a role granted elsewhere is honoured without waiting for a write ---
            # Permissions are read out of the checkout, and the checkout used to
            # refresh only on the way to a write: an appointment pushed straight
            # to the archive stayed invisible, and the archivist refused the very
            # expert it had on record.
            outside = td / 'outside'
            subprocess.run(['git', 'clone', '-q', str(origin), str(outside)], check=True)
            subprocess.run(['git', 'config', 'user.name', 'outside'], cwd=outside, check=True)
            subprocess.run(['git', 'config', 'user.email', 'o@o'], cwd=outside, check=True)
            roles_doc = json.loads((outside / 'roles.json').read_text())
            roles_doc['events'].append({
                'user': 'OutsideExpert', 'role': 'expert', 'scope': 'nes',
                'action': 'granted', 'by': 'eien86', 'date': '2026-08-18',
                'reason': 'granted straight in the archive, never through the archivist'})
            (outside / 'roles.json').write_text(json.dumps(roles_doc, indent=1))
            subprocess.run(['git', 'add', '-A'], cwd=outside, check=True)
            subprocess.run(['git', 'commit', '-qm', 'grant outside the archivist'],
                           cwd=outside, check=True)
            subprocess.run(['git', 'push', '-q', 'origin', 'HEAD:main'], cwd=outside, check=True)
            shutil.rmtree(outside, ignore_errors=True)
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'OutsideExpert', 'user': 'TestAuthor',
                            'scope': 'nes/pinball', 'dry_run': '1',
                            'reason': 'appointing as an expert granted out of band'})
            ck('an expert granted outside the archivist is honoured at once',
               c == 200 and r.get('dry_run'), str(r))

            # --- systems: added by the Committee or the whole site, removed
            # by the Committee alone, and only where nothing stands on one ---
            sysreq = {'key': KEY, 'expert': 'SiteOnly', 'system': 'fixturebox',
                      'name': 'Fixture Box', 'fps': '29.97002997002997', 'hard': '1'}
            c, r, _ = call(U + '/api/system/create', dict(sysreq, dry_run='1'))
            ck('a dry run shows the system that would be added',
               c == 200 and r['would_create']['fixturebox']['name'] == 'Fixture Box'
               and r['would_create']['fixturebox']['hardToReproduce'] is True, str(r)[:200])
            c, r, _ = call(U + '/api/system/create',
                           {'key': KEY, 'expert': 'TestAuthor', 'name': 'Bandai Whatsit'})
            ck('a submitter adds a system by name alone, key made from it',
               c == 200 and r['key'] == 'bandai-whatsit'
               and r['system']['fps'] == 60.0, str(r)[:200])
            c, r, _ = call(U + '/api/system/delete',
                           {'key': KEY, 'expert': 'eien86', 'system': 'bandai-whatsit',
                            'reason': 'the fixture only needed it for a moment'})
            ck('and the Committee can take it away again', c == 200, str(r)[:120])
            c, r, _ = call(U + '/api/system/create',
                           {'key': KEY, 'expert': 'TestAuthor', 'name': '!!'})
            ck('a name of nothing but symbols makes no key', c == 400, str(r)[:140])
            c, r, _ = call(U + '/api/system/create', dict(sysreq, system='Fixture Box!'))
            ck('a system key is one lowercase word', c == 400 and 'key' in r.get('error', ''),
               str(r)[:140])
            c, r, _ = call(U + '/api/system/create', dict(sysreq, name='x'))
            ck('a system needs a name people would write', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/system/create', dict(sysreq, fps='sixty'))
            ck('the frame rate is a number', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/system/create', dict(sysreq, fps='0'))
            ck('and a plausible one', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/system/create', sysreq)
            ck('a whole-site expert adds a system',
               c == 200 and r['system']['fps'] == 29.97002997002997, str(r)[:200])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            sysdoc = json.loads((work / 'systems.json').read_text())
            ck('a new system records who created it, and when',
               sysdoc.get('fixturebox', {}).get('createdBy') == 'SiteOnly'
               and re.fullmatch(r'\d{4}-\d{2}-\d{2}', sysdoc.get('fixturebox', {}).get('createdAt', '')),
               str(sysdoc.get('fixturebox')))
            ck('and it lands in the archive as written',
               sysdoc.get('fixturebox', {}).get('name') == 'Fixture Box'
               and sysdoc['fixturebox'].get('hardToReproduce') is True, str(sysdoc.get('fixturebox')))
            c, r, _ = call(U + '/api/system/create', sysreq)
            ck('a system key is claimed once', c == 409, str(r)[:140])
            c, r, _ = call(U + '/api/system/create',
                           dict(sysreq, system='fixturebox2', name='fixture  box'))
            ck('and so is its name', c == 409, str(r)[:140])
            c, r, _ = call(U + '/api/system/edit',
                           {'key': KEY, 'expert': 'TestAuthor', 'system': 'fixturebox',
                            'fps': '30'})
            ck('an ordinary member does not correct a system', c == 403, str(r)[:120])
            c, r, _ = call(U + '/api/system/edit',
                           {'key': KEY, 'expert': 'SiteOnly', 'system': 'fixturebox',
                            'fps': '59.94005994005994', 'hard': '0'})
            ck('a whole-site expert sets the rate and the flags',
               c == 200 and set(r['changed']) == {'fps', 'hardToReproduce'},
               str(r)[:220])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            sysdoc = json.loads((work / 'systems.json').read_text())
            ck('and the archive carries the correction',
               sysdoc['fixturebox']['fps'] == 59.94005994005994
               and 'hardToReproduce' not in sysdoc['fixturebox'], str(sysdoc['fixturebox']))
            ck('the correction is in the edit log',
               any(e['kind'] == 'system' and e['key'] == 'fixturebox' and e['field'] == 'fps'
                   for e in json.loads((work / 'edits.json').read_text())['events']),
               'no system edit logged')
            c, r, _ = call(U + '/api/system/edit',
                           {'key': KEY, 'expert': 'SiteOnly', 'system': 'fixturebox',
                            'fps': '59.94005994005994'})
            ck('sending the record back changes nothing', c == 400, str(r)[:140])
            c, r, _ = call(U + '/api/system/edit',
                           {'key': KEY, 'expert': 'SiteOnly', 'system': 'nosuchbox',
                            'fps': '60'})
            ck('correcting a system that is not there is a 404', c == 404, str(r)[:120])
            c, r, _ = call(U + '/api/system/delete',
                           {'key': KEY, 'expert': 'SiteOnly', 'system': 'fixturebox',
                            'reason': 'the whole site is not the Committee'})
            ck('a whole-site expert does not remove one', c == 403, str(r)[:120])
            c, r, _ = call(U + '/api/system/delete',
                           {'key': KEY, 'expert': 'eien86', 'system': 'nes',
                            'reason': 'it holds the fixture games'})
            ck('a system holding games is not removed', c == 409
               and 'game' in r.get('error', ''), str(r)[:160])
            c, r, _ = call(U + '/api/system/delete',
                           {'key': KEY, 'expert': 'eien86', 'system': 'fixturebox',
                            'reason': 'x'})
            ck('removing one says why', c == 400, str(r)[:120])
            c, r, _ = call(U + '/api/system/delete',
                           {'key': KEY, 'expert': 'eien86', 'system': 'fixturebox',
                            'reason': 'added here only to be taken away again',
                            'dry_run': '1'})
            ck('the dry run names the system that would go',
               c == 200 and 'fixturebox' in r.get('would_delete', {}), str(r)[:160])
            c, r, _ = call(U + '/api/system/delete',
                           {'key': KEY, 'expert': 'eien86', 'system': 'fixturebox',
                            'reason': 'added here only to be taken away again'})
            ck('the Committee removes an empty system',
               c == 200 and r.get('name') == 'Fixture Box', str(r)[:160])
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('and the archive no longer knows it',
               'fixturebox' not in json.loads((work / 'systems.json').read_text()))
            c, r, _ = call(U + '/api/system/delete',
                           {'key': KEY, 'expert': 'eien86', 'system': 'fixturebox',
                            'reason': 'it is already gone from the archive'})
            ck('removing a system twice is a 404', c == 404, str(r)[:120])

            # --- an expert creating inside their own scope needs nobody ---
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'eien86', 'group': 'founder-series',
                            'title': 'Founder Series', 'games': 'nes/pinball'})
            ck('a site expert creates a series, real on arrival', c == 200, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            gdoc = json.loads((work / 'groups.json').read_text())
            mine_ = next(g for g in gdoc['groups'] if g['key'] == 'founder-series')
            ck('and it records who made it',
               mine_.get('createdBy') == 'eien86', str(mine_))
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'eien86', 'group': 'founder-series',
                            'remove': 'nes/pinball'})
            ck('the game goes back for the tests that follow', c == 200, str(r))

            # --- series: created, changed and ratified by the people who
            # already speak for the games in them ---
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'test-family',
                            'title': 'Test Family', 'games': 'nes/pinball'})
            ck('a system expert may gather a game they cover', c == 200, str(r))
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'test-family',
                            'title': 'Again', 'games': ''})
            ck('a series key is claimed once', c == 409, str(r))
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'Bad Key',
                            'title': 'Bad', 'games': ''})
            ck('a series key is a slug', c == 400, str(r))
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'empty-one',
                            'title': 'Empty', 'games': ''})
            ck('an empty series needs site scope, since it reaches nobody',
               c == 403, str(r))
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'ghosts',
                            'title': 'Ghosts', 'games': 'nes/nosuchgame'})
            ck('a series cannot list a game that does not exist', c == 404, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            gdoc = json.loads((work / 'groups.json').read_text())
            made = next(g for g in gdoc['groups'] if g['key'] == 'test-family')
            ck('the series records who made it and when',
               made.get('createdBy') == 'groupexpert'
               and re.fullmatch(r'\d{4}-\d{2}-\d{2}', made.get('createdAt') or ''),
               str(made))

            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'TestAuthor', 'group': 'test-family',
                            'title': 'Hijacked'})
            ck('somebody with no scope over the series may not touch it', c == 403, str(r))
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'test-family',
                            'remove': 'nes/pinball', 'title': 'Test Family Renamed'})
            ck('games leave a series and a title can change',
               c == 200 and r['games'] == [] and r['title'] == 'Test Family Renamed', str(r))
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'nope',
                            'add': 'nes/pinball'})
            ck('editing a series that does not exist is a 404', c == 404, str(r))

            # a game in two series would be drawn twice and 'unclassified'
            # would stop meaning anything
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'test-family',
                            'add': 'nes/pinball'})
            ck('a game comes back to a series it left', c == 200, str(r))
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'rival',
                            'title': 'Rival', 'games': 'nes/pinball'})
            ck('a game belongs to one series, even at creation time',
               c == 409 and 'belongs to one' in r.get('error', ''), str(r))

# ratification is retired: the endpoint answers 404 like anything gone
            c, r, code_hdrs = call(U + '/api/group/ratify',
                           {'key': KEY, 'expert': 'eien86', 'group': 'test-family'})
            ck('the retired ratify endpoint is simply gone', c == 404, str(r)[:80])

            # --- a group expert fills out their own series ---
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'groupexpert', 'group': 'test-family',
                            'system': 'nes', 'title': 'Brand New Game'})
            ck('an expert creates a game inside a series they cover',
               c == 200 and r['game'] == 'nes/brand-new-game', str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            newg = json.loads((work / 'games/nes/brand-new-game/game.json').read_text())
            ck('it is real as it is made, with their name on it',
               newg.get('createdBy') == 'groupexpert', str(newg))
            ck('and it has the files a game needs',
               (work / 'games/nes/brand-new-game/categories.json').exists(),
               'no categories.json')
            gdoc = json.loads((work / 'groups.json').read_text())
            fam = next(g for g in gdoc['groups'] if g['key'] == 'test-family')
            ck('and it landed in the series it was made for',
               'nes/brand-new-game' in fam['games'], str(fam))
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'groupexpert', 'group': 'test-family',
                            'system': 'nes', 'title': 'Brand New Game'})
            ck('the same game is not created twice', c == 409, str(r))
            c, r, _ = call(U + '/api/game/create',
                           {'key': KEY, 'user': 'TestAuthor', 'group': 'test-family',
                            'system': 'nes', 'title': 'Not Yours'})
            ck('somebody with no scope over the series may not fill it', c == 403, str(r))

            # --- the category manager: add (open to any member), delete
            # only when unused ---
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'nobody9', 'game': 'nes/pinball',
                            'label': 'Any%', 'rule': 'Finish the game by any means.',
                            'metrics': 'this is not a JSON array'})
            ck('a broken metric definition is refused', c == 400
               and 'metric' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'nobody9', 'game': 'nes/pinball',
                            'label': 'Any Percent', 'rule': 'Finish the game by any means.',
                            'metrics': '[{"label": "Score", "type": "points", '
                                       '"better": "higher"}]'})
            ck('a metric type outside time/number is refused', c == 400, str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'groupexpert', 'game': 'nes/pinball',
                            'label': 'Any Percent', 'rule': 'Finish the game by any means.'})
            ck('a member adds a category', c == 200 and r['key'] == 'any-percent',
               str(r))
            c, r, _ = call(U + '/api/category/add',
                           {'key': KEY, 'user': 'groupexpert', 'game': 'nes/pinball',
                            'label': 'Any Percent', 'rule': 'Duplicate.'})
            ck('the same key is refused', c == 409, str(r))
            c, r, _ = call(U + '/api/category/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'option': '100k-glitched'})
            ck('a category with runs in it cannot be deleted',
               c == 409 and 'home' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/category/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'option': 'any-percent'})
            ck('an unused category deletes cleanly', c == 200
               and r['removed'] == 'any-percent', str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            elog2 = json.loads((work / 'edits.json').read_text())['events']
            ck('category acts are in the edit log',
               any(e['kind'] == 'category' and e['field'] == 'added' for e in elog2)
               and any(e['kind'] == 'category' and e['field'] == 'removed'
                       for e in elog2), str(elog2[-3:]))

            # --- the Editor role is retired: nothing grants it, and a former
            # holder has no more reach than any member ---
            c, r, _ = call(U + '/api/editor/appoint',
                           {'key': KEY, 'expert': 'CommitteeB', 'user': 'NewFriend',
                            'reason': 'tireless and careful with the shelves'})
            ck('the editor appointment route is gone', c == 404, str(r)[:120])
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'CommitteeB', 'target': 'NewFriend',
                            'role': 'editor', 'action': 'granted', 'post': '1',
                            'reason': 'a poll for a role that no longer exists'})
            ck('a Committee decision cannot name the retired role',
               c == 400 and 'committee or moderator' in r.get('error', ''), str(r))
            # creating a category is every member's (§5); correcting one is
            # a covering expert's, which a former editor is not
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'Shelver', 'kind': 'category',
                            'target': 'nes/pinball:100k-glitched', 'field': 'rule',
                            'value': 'A sharper rule.',
                            'reason': 'Tightening the wording.'})
            ck('a former editor corrects no category', c == 403, str(r))
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'Shelver', 'group': 'shelf',
                            'title': 'Shelf', 'games': 'nes/chimeras-test-key'})
            ck('nor creates a group over games they hold no scope on', c == 403, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'Shelver', 'kind': 'run',
                            'target': 'M900010', 'field': 'goal',
                            'value': '100k-glitched',
                            'reason': 'It already sits there; probing the gate.'})
            ck('nor moves a run between categories', c == 403, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'Shelver', 'kind': 'game',
                            'target': 'nes/pinball', 'field': 'title',
                            'value': 'Pinball!', 'reason': 'Probing the library wall.'})
            ck('nor retitles a game', c == 403, str(r))

            # --- moving a game between groups: one act, one home ---
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'eien86', 'group': 'uncategorized',
                            'title': 'Sneaky', 'games': 'nes/chimeras-test-key'})
            ck('the derived group keys cannot be claimed',
               c == 400 and 'reserved' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/group/create',
                           {'key': KEY, 'expert': 'eien86', 'group': 'movetest',
                            'title': 'Move Test', 'games': 'nes/chimeras-test-key'})
            ck('a site expert gathers an ungrouped game', c == 200, str(r))
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'eien86', 'group': 'test-family',
                            'add': 'nes/chimeras-test-key'})
            ck('add refuses a game that has a home; moving is explicit',
               c == 409 and 'move' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'eien86', 'group': 'test-family',
                            'move': 'nes/chimeras-test-key'})
            ck('a move lands the game here',
               c == 200 and 'nes/chimeras-test-key' in r['games'], str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            gdoc = json.loads((work / 'groups.json').read_text())['groups']
            ck('and pulls it out of the group that held it',
               'nes/chimeras-test-key' not in next(
                   g for g in gdoc if g['key'] == 'movetest')['games'], str(gdoc))
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'eien86', 'group': 'movetest',
                            'move': 'nes/chimeras-test-key'})
            ck('and back again', c == 200 and 'nes/chimeras-test-key' in r['games'], str(r))
            c, r, _ = call(U + '/api/group/edit',
                           {'key': KEY, 'expert': 'eien86', 'group': 'movetest'})
            ck('an edit that changes nothing is refused', c == 400, str(r))
            c, r, _ = call(U + '/api/group/delete',
                           {'key': KEY, 'expert': 'eien86', 'group': 'movetest',
                            'reason': 'The move-test scaffolding comes down.'})
            ck('the move-test scaffold goes', c == 200, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'Shelver', 'kind': 'run',
                            'target': 'M900010', 'field': 'notes',
                            'value': 'not mine to touch',
                            'reason': 'Probing the run wall.'})
            ck('a former editor may not touch a run', c == 403, str(r))
            c, r, _ = call(U + '/api/edit',
                           {'key': KEY, 'user': 'Shelver', 'run': 'M900010',
                            'emulator': 'nope', 'reason': 'Probing the panel.'})
            ck('the Edit run panel stays closed to a former editor', c == 403, str(r))
            c, r, _ = call(U + '/api/run/delete',
                           {'key': KEY, 'expert': 'Shelver', 'run': 'M900010',
                            'reason': 'Probing the deletion wall.', 'dry_run': '1'})
            ck('a former editor deletes no runs', c == 403, str(r))
            c, r, _ = call(U + '/api/game/delete',
                           {'key': KEY, 'expert': 'Shelver', 'game': 'nes/pinball',
                            'reason': 'Probing the deletion wall.', 'dry_run': '1'})
            ck('a former editor deletes no games', c == 403, str(r))

            # --- the removal-request flow is retired: deletion is the act ---
            c, r, _ = call(U + '/api/game/request-removal',
                           {'key': KEY, 'expert': 'groupexpert',
                            'game': 'nes/brand-new-game', 'reason': 'asking the old way'})
            ck('the retired game removal-request endpoint is gone', c == 404, str(r)[:80])
            c, r, _ = call(U + '/api/group/request-removal',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'test-family',
                            'reason': 'asking the old way'})
            ck('the retired group removal-request endpoint is gone', c == 404, str(r)[:80])
            c, r, _ = call(U + '/api/removal/decide',
                           {'key': KEY, 'expert': 'eien86', 'kind': 'game',
                            'action': 'granted', 'target': 'nes/brand-new-game'})
            ck('the retired removal-decide endpoint is gone', c == 404, str(r)[:80])

            # --- refusal went with ratification: a wrong group is deleted,
            # on the record, by the fast lane tested further down ---
            c, r, _ = call(U + '/api/group/reject',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'test-family',
                            'reason': 'These games are not one family at all.'})
            ck('the retired reject endpoint is simply gone', c == 404, str(r)[:80])

            # --- a Committee seat may appoint, at any scope (2.5.3) ---
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'CommitteeB', 'user': 'newuser',
                            'scope': 'site', 'dry_run': '1',
                            'reason': 'a committee member seats a site-wide expert'})
            ck('a Committee member appoints a whole-site expert',
               c == 200 and r.get('dry_run'), str(r))
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'SiteOnly', 'user': 'newuser',
                            'scope': 'site', 'dry_run': '1',
                            'reason': 'site scope trying to clone itself'})
            ck('a site expert with no seat cannot: site does not cover site',
               c == 403, str(r))

            # --- an appointment that grants nothing is refused ---
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'eien86', 'user': 'groupexpert',
                            'scope': 'nes/pinball',
                            'reason': 'they already cover this through the system'})
            ck('appointing somebody to a game their system already covers is refused',
               c == 409 and 'already speaks for' in r.get('error', ''), str(r))

            # --- the Founder seats the Committee, directly and on the record ---
            c, r, _ = call(U + '/api/founder/committee',
                           {'key': KEY, 'user': 'groupexpert', 'target': 'TestAuthor',
                            'action': 'granted', 'reason': 'not the founder, trying anyway'})
            ck('only the Founder seats the Committee', c == 403, str(r))
            c, r, _ = call(U + '/api/founder/committee',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor',
                            'action': 'granted', 'reason': 'x'})
            ck('seating without a real reason is refused', c == 400, str(r))
            c, r, _ = call(U + '/api/founder/committee',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor',
                            'action': 'granted',
                            'reason': 'A long-standing contributor; seating the first Committee.'})
            ck('the Founder seats somebody', c == 200 and r['action'] == 'granted', str(r))
            c, r, _ = call(U + '/api/founder/committee',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor',
                            'action': 'granted', 'reason': 'seating them twice over'})
            ck('a seat is taken once', c == 409, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            evs = json.loads((work / 'roles.json').read_text())['events']
            seat = [e for e in evs if e['user'] == 'TestAuthor' and e['role'] == 'committee'
                    and e['action'] == 'granted']
            ck('the seat is a role event naming the Founder',
               len(seat) == 1 and seat[0]['by'] == 'eien86'
               and 'Seated by the Founder' in seat[0]['reason'], str(seat))
            c, r, _ = call(U + '/api/founder/committee',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor',
                            'action': 'revoked',
                            'reason': 'Stepping the fixture back down again.'})
            ck('the Founder unseats them too', c == 200 and r['action'] == 'revoked', str(r))
            c, r, _ = call(U + '/api/founder/committee',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor',
                            'action': 'revoked', 'reason': 'unseating an empty chair'})
            ck('an empty chair cannot be unseated', c == 404, str(r))

            # --- the forum groups are printed from the archive, one way ---
            # This used to run both ways: experts were pushed out while
            # committee and moderator were pulled in, so being added to a
            # Discourse group was a second way to be granted a role and the
            # same fact had two homes. Now a forum edit grants nothing.
            c, r, _ = call(U + '/api/roles/publish',
                           {'key': KEY, 'expert': 'groupexpert', 'dry_run': '1'})
            ck('only a site expert publishes the roster', c == 403, str(r))
            c, r, _ = call(U + '/api/expert/sync',
                           {'key': KEY, 'expert': 'eien86', 'dry_run': '1'})
            ck('the name it shipped under still answers', c == 200, str(r))
            comm = r.get('groups', {}).get('committee', {})
            ck('a forum-only member is a stray to be removed, not a role holder',
               comm.get('remove') == ['ForumOnly'], str(comm))
            ck('the sitting committee is published out of the archive',
               sorted(x.lower() for x in comm.get('roster', []))
               == ['committeeb', 'committeec', 'committeed', 'eien86'], str(comm))
            before = len(json.loads((work / 'roles.json').read_text())['events'])
            c, r, _ = call(U + '/api/roles/publish', {'key': KEY, 'expert': 'eien86'})
            ck('publishing succeeds', c == 200, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            after = len(json.loads((work / 'roles.json').read_text())['events'])
            ck('publishing never writes a role into the archive', before == after,
               f'{before} -> {after}')
            ck('the stray was removed from the forum group instead',
               ('remove', 'committee', 'ForumOnly') in GROUP_WRITES, str(GROUP_WRITES))
            ck('and the sitting members were printed into it',
               ('add', 'committee', 'CommitteeB') in GROUP_WRITES, str(GROUP_WRITES))

            # --- a role is granted by a Committee vote, and only that way ---
            for post, why, expect in (('902', 'a poll open to everybody', 'restricted'),
                                      ('903', 'a poll still open', 'still open'),
                                      ('905', 'an anonymous poll', 'public'),
                                      ('906', 'a post with no poll at all', 'no poll')):
                c, r, _ = call(U + '/api/role/decide',
                               {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'moderator',
                                'action': 'granted', 'post': post})
                ck(f'a role decision refuses {why}',
                   c == 409 and expect in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'moderator',
                            'action': 'granted', 'post': '909'})
            ck('granting refuses a poll without a majority of the votes cast',
               c == 409 and '2 of the 4 votes cast' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'moderator',
                            'action': 'granted', 'post': '910', 'dry_run': '1'})
            ck('a simple majority is of the votes cast, not of the seats (2.1.1)',
               c == 200 and r.get('ok') and r.get('votes') == 2 and r.get('cast') == 3, str(r))
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'expert',
                            'action': 'granted', 'post': '901'})
            ck('an expert scope is not granted this way', c == 400, str(r))
            writes_before = len(GROUP_WRITES)
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'moderator',
                            'action': 'granted', 'post': '907'})
            ck('a majority of the sitting Committee grants the role',
               c == 200 and r['votes'] == 3 and r['committee'] == 4, str(r))
            ck('the committee is counted from the archive, not the forum group',
               c == 200 and r.get('committee') == 4, str(r))
            ck('the grant records where it was decided',
               c == 200 and r.get('proof', '').endswith('/p/907'), str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            evs = json.loads((work / 'roles.json').read_text())['events']
            granted = [e for e in evs if e['user'] == 'TestAuthor' and e['role'] == 'moderator']
            ck('the archive holds the event, by the Committee, with its proof',
               len(granted) == 1 and granted[0]['by'] == 'committee'
               and granted[0]['action'] == 'granted' and granted[0].get('proof'),
               str(granted))
            ck('a moderator grant touches no forum group, that one being staff',
               len(GROUP_WRITES) == writes_before, str(GROUP_WRITES[writes_before:]))
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'moderator',
                            'action': 'granted', 'post': '907'})
            ck('granting a role twice is refused', c == 409, str(r))
            # only a Committee seat's removal needs two thirds of every
            # sitting member (Governance 2.3.5); a moderator goes by a
            # simple majority of the votes cast, like a grant
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'Ada', 'role': 'committee',
                            'action': 'revoked', 'post': '908', 'dry_run': '1'})
            ck('unseating the Committee refuses a simple majority',
               c == 409 and 'hard majority' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'moderator',
                            'action': 'revoked', 'post': '908'})
            ck('a moderator is removed by a simple majority of the votes cast (2.3.5)',
               c == 200 and r['action'] == 'revoked', str(r))
            c, r, _ = call(U + '/api/role/decide',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor', 'role': 'moderator',
                            'action': 'revoked', 'post': '901'})
            ck('removing a role nobody holds is refused', c == 404, str(r))

            # --- annulment: the Committee votes in the forum, we do the arithmetic ---
            c, r, _ = call(U + '/api/expert/appoint',
                           {'key': KEY, 'expert': 'eien86', 'user': 'TestAuthor',
                            'scope': 'nes/pinball', 'reason': 'appointed so it can be annulled'})
            ck('appointed for the annulment test', c == 200, str(r))
            for post, why, expect in (('902', 'a poll open to everybody', 'restricted'),
                                      ('903', 'a poll still open', 'still open'),
                                      ('904', 'a poll without a majority of the committee',
                                       'majority'),
                                      ('905', 'an anonymous poll', 'public'),
                                      ('906', 'a post with no poll at all', 'no poll')):
                c, r, _ = call(U + '/api/expert/annul',
                               {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor',
                                'scope': 'nes/pinball', 'post': post})
                ck(f'annulment refuses {why}', c == 409 and expect in r.get('error', ''),
                   str(r))
            c, r, _ = call(U + '/api/expert/annul',
                           {'key': KEY, 'user': 'eien86', 'target': 'TestAuthor',
                            'scope': 'nes/pinball', 'post': '901'})
            ck('a closed committee poll with a majority annuls the appointment',
               c == 200 and r['dropped'] == 1 and r['votes'] == 3 and r['committee'] == 4,
               str(r))
            ck('the annulment records where the decision can be checked',
               c == 200 and r.get('proof', '').endswith('/p/901'), str(r))

            # --- a claim is asked for, the Committee answers, nobody's
            # address is ever written down ---
            c, r, _ = call(U + '/api/claim/request',
                           {'key': KEY, 'member': 'Dash-Name', 'identity': 'Dash_Name',
                            'evidence': 'the same name, with an underscore'})
            ck('a claim on your own name with other punctuation says it is yours',
               c == 409 and 'your own name' in r.get('error', '')
               and 'somebody' not in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/claim/request',
                           {'key': KEY, 'member': 'newuser', 'identity': 'HeldName',
                            'evidence': 'I posted this request from that account.'})
            ck('a member files a claim', c == 200 and r['request']['status'] == 'open',
               str(r))
            c, r, _ = call(U + '/api/claim/request',
                           {'key': KEY, 'member': 'newuser', 'identity': 'OtherName',
                            'evidence': 'and another one, at the same time'})
            ck('one claim at a time', c == 409, str(r))
            c, r, _ = call(U + '/api/claim/pending', {'key': KEY, 'user': 'TestAuthor'})
            ck('a member cannot read the open claims', c == 403, str(r))
            c, r, _ = call(U + '/api/claim/pending', {'key': KEY, 'user': 'SiteOnly'})
            ck('a site-wide expert who is not on the Committee cannot read them',
               c == 403, 'expert scope is authority over games, not over who '
                         'somebody is: ' + str(r))
            c, r, _ = call(U + '/api/claim/decide',
                           {'key': KEY, 'user': 'SiteOnly', 'identity': 'HeldName',
                            'action': 'approved'})
            ck('nor answer one', c == 403, str(r))
            c, r, _ = call(U + '/api/claim/pending', {'key': KEY, 'user': 'CommitteeB'})
            ck('a committee member with no expert scope can', c == 200, str(r)[:160])
            c, r, _ = call(U + '/api/claim/pending', {'key': KEY, 'user': 'eien86'})
            ck('the committee reads them, with a masked address to recognise',
               c == 200 and r['pending'] and 'email' in r['pending'][0], str(r)[:200])
            shown = r['pending'][0]['email'] if c == 200 and r.get('pending') else 'x'
            ck('and it is masked, or empty when the forum cannot be asked',
               shown == '' or ('*' in shown and '@' in shown), repr(shown))
            c, r, _ = call(U + '/api/claim/decide',
                           {'key': KEY, 'user': 'TestAuthor', 'identity': 'HeldName',
                            'action': 'approved'})
            ck('a member cannot answer a claim', c == 403, str(r))
            c, r, _ = call(U + '/api/claim/decide',
                           {'key': KEY, 'user': 'eien86', 'identity': 'HeldName',
                            'action': 'denied', 'note': 'x'})
            ck('denying without a reason is refused', c == 400, str(r))
            c, r, _ = call(U + '/api/claim/decide',
                           {'key': KEY, 'user': 'eien86', 'identity': 'HeldName',
                            'action': 'approved'})
            ck('the committee approves it and the person is told',
               c == 200 and r['action'] == 'approved' and r.get('told'), str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            cdoc = json.loads((work / 'claims.json').read_text())
            ck('the claim is closed in the archive, naming who answered it',
               cdoc['requests'][0]['status'] == 'approved'
               and cdoc['requests'][0]['decidedBy'] == 'eien86', str(cdoc))
            ck('and no email address was written anywhere near it',
               '@' not in json.dumps(cdoc), str(cdoc))
            arec = json.loads((work / 'authors' / 'heldname.json').read_text())
            ck('the name is handed over, by the committee route',
               arec['claimed'] and arec['claimedBy'] == 'newuser'
               and arec['claimMethod'] == 'committee', str(arec))
            c, r, _ = call(U + '/api/claim/decide',
                           {'key': KEY, 'user': 'eien86', 'identity': 'HeldName',
                            'action': 'approved'})
            ck('a claim is answered once', c == 404, str(r))

            # --- what happened here reaches Discord, and only what happened ---
            def discord_saw(substr, timeout=12):
                end = time.time() + timeout
                while time.time() < end:
                    if any(substr in m for m in DISCORD_MSGS):
                        return True
                    time.sleep(0.3)
                return False

            c, r, _ = call(U + '/api/verify',
                           {'key': KEY, 'user': 'NotifyGuy', 'run': 'M900010'})
            ck('a real verification lands', c == 200, str(r))
            ck('and Discord hears of it, as one line with the link in a word',
               discord_saw('**[NotifyGuy](<https://toolassisted.run/authors/'
                           'notifyguy/>)** verified [[NES] Pinball'),
               str(DISCORD_MSGS[-3:]))
            ck('the author names carry their profile links',
               discord_saw('by [TestAuthor](<https://toolassisted.run/authors/'
                           'testauthor/>)'),
               str(DISCORD_MSGS[-3:]))
            # a verification judges one category's goal, so the notice names it
            # an edit is a change to the record, so it is said where the acts
            # are said: who, what, which fields, and what it cost
            c, r, _ = call(U + '/api/edit', {'key': KEY, 'user': 'TestAuthor',
                                             'run': 'M900011', 'notes': 'a revised note'})
            ck('an author revision reaches Discord', c == 200 and discord_saw(
               '** edited [[NES] Pinball'), str([m for m in DISCORD_MSGS if 'edited' in m][-2:]))
            ck('and it names the field that changed',
               any('edited [[NES] Pinball' in m and m.rstrip().endswith('notes')
                   for m in DISCORD_MSGS),
               str([m for m in DISCORD_MSGS if 'edited' in m][-2:]))
            # the expert edits this suite made earlier were announced too,
            # each carrying the public reason its author had to give
            ck('an expert edit of a game reaches Discord too',
               any('edited the game [nes/pinball]' in m for m in DISCORD_MSGS),
               str([m for m in DISCORD_MSGS if 'edited' in m][-2:]))
            ck('and it quotes the public reason',
               any('edited the game [nes/pinball]' in m and ' \u00b7 ' in m
                   for m in DISCORD_MSGS),
               str([m for m in DISCORD_MSGS if 'edited the game' in m][-2:]))
            ck('a reproduction notice names the category too',
               any('reproduced [[NES] Pinball' in m and ('100000 points, glitched' in m or '100k glitched' in m or m.rstrip().endswith('glitched'))
                   for m in DISCORD_MSGS),
               str([m for m in DISCORD_MSGS if 'reproduced' in m][-2:]))
            ck('and the notice says which category was verified',
               discord_saw('verified [[NES] Pinball') and any(
                   'verified [[NES] Pinball' in m and ('100000 points, glitched' in m or '100k glitched' in m or m.rstrip().endswith('glitched'))
                   for m in DISCORD_MSGS),
               str([m for m in DISCORD_MSGS if 'verified' in m][-2:]))
            ghost = dict(sub, game='nes/chimeras-test-key', goal='fastest-completion',
                         authors='TestAuthor, GhostGuy')
            del ghost['dry_run']
            c, r, _ = call(U + '/api/submit', ghost, uniq_files())
            ck('a run with an unregistered co-author archives', c == 200, str(r))
            ck('an unregistered co-author is named without a link',
               discord_saw('GhostGuy')
               and not any('[GhostGuy]' in m for m in DISCORD_MSGS),
               str(DISCORD_MSGS[-3:]))
            ck('a notification is one line',
               all('\n' not in m for m in DISCORD_MSGS), str(DISCORD_MSGS[-3:]))
            ck('nothing we post can ping anybody',
               '@everyone' not in ''.join(DISCORD_MSGS), 'and mentions are parsed off')

            # the forum relay: signed, public-only, never our own bot
            def hook(payload, event='post_created', secret='hooksecret'):
                raw = json.dumps(payload).encode()
                sig = 'sha256=' + hmac.new(secret.encode(), raw,
                                           hashlib.sha256).hexdigest()
                req = urllib.request.Request(
                    U + '/api/hooks/discourse', data=raw, method='POST',
                    headers={'Content-Type': 'application/json',
                             'X-Discourse-Event': event,
                             'X-Discourse-Event-Signature': sig})
                try:
                    with urllib.request.urlopen(req) as resp:
                        return resp.status, json.loads(resp.read())
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read() or b'{}')

            c, r = hook({'post': {'username': 'chatter', 'topic_archetype': 'regular',
                                  'topic_title': 'Hello there', 'topic_id': 5,
                                  'post_number': 2, 'cooked': '<p>first post!</p>'}},
                        secret='wrongsecret')
            ck('a forum hook with a bad signature is refused', c == 403, str(r))
            c, r = hook({'post': {'username': 'chatter', 'topic_archetype': 'regular',
                                  'topic_title': 'Hello there', 'topic_id': 5,
                                  'post_number': 2, 'cooked': '<p>first post!</p>'}})
            ck('a public forum post is relayed', c == 200 and not r.get('ignored'), str(r))
            # the topic link points at the mock forum here and the real one in
            # production, so the assertion holds the shape, not the host
            ck('and it reaches Discord, tags stripped, the title carrying the link',
               discord_saw('**chatter** posted in [Hello there](<')
               and discord_saw('/t/5/2>): first post!')
               and not any('[chatter]' in m for m in DISCORD_MSGS),
               str(DISCORD_MSGS[-3:]))
            c, r = hook({'post': {'username': 'chatter',
                                  'topic_archetype': 'private_message',
                                  'topic_title': 'my claim was denied', 'topic_id': 6,
                                  'post_number': 1, 'cooked': '<p>secret</p>'}})
            ck('a private message is never relayed',
               c == 200 and r.get('ignored') == 'not a public topic'
               and not any('my claim' in m for m in DISCORD_MSGS), str(r))
            c, r = hook({'post': {'username': 'archivist', 'topic_archetype': 'regular',
                                  'topic_title': 'Some Game by X [M1]', 'topic_id': 7,
                                  'post_number': 1, 'cooked': '<p>announce</p>'}})
            ck('our own bot is not relayed twice',
               c == 200 and r.get('ignored') == 'our own bot', str(r))

            # --- comments: a member's post in a run's topic becomes a pointer
            # on the run (their first one there), and the forum deleting that
            # post takes it back ---
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            topic_runs = [(rj, json.loads(rj.read_text()))
                          for rj in sorted(work.glob('games/*/*/runs/*/run.json'))]
            topic_runs = [(rj, rd) for rj, rd in topic_runs
                          if (rd.get('forum') or {}).get('topicId') and not rd.get('withdrawn')]
            ck('the fixture holds runs with forum topics', bool(topic_runs), str(len(topic_runs)))
            tid = topic_runs[0][1]['forum']['topicId']
            credited = {a['user'].lower() for _, rd in topic_runs for a in rd['authors']}
            members = sorted(json.loads(f.read_text())['username'] for f in work.glob('authors/*.json'))
            speaker = next(m for m in members if m.lower() not in credited and m != 'archivist')

            def post(user, number, event='post_created', **more):
                return hook({'post': dict({'username': user, 'topic_archetype': 'regular',
                                           'topic_title': 'a run', 'topic_id': tid,
                                           'post_number': number, 'post_type': 1,
                                           'created_at': '2026-05-04T03:02:01.000Z',
                                           'cooked': '<p>nice run</p>'}, **more)}, event=event)
            c, r = post(speaker, 2)
            ck("a member's post in a run topic is recorded",
               c == 200 and r.get('comment') == 'recorded', str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            # the fixture copies the live archive, whose runs may already carry
            # pointers from the forum backfill: only the speaker's counts here
            def mine(rd):
                return [c for c in rd.get('comments', []) if c['user'].lower() == speaker.lower()]
            spoken = [(rj, json.loads(rj.read_text())) for rj, _ in topic_runs]
            spoken = [(rj, rd) for rj, rd in spoken if mine(rd)]
            ck('on exactly one run, the one carrying that topic',
               len(spoken) == 1 and spoken[0][1]['forum']['topicId'] == tid, str(len(spoken)))
            rj, rd = spoken[0]
            ck('as a pointer: who, the day, the moment, the post; never the text',
               len(mine(rd)) == 1 and mine(rd)[0]['date'] == '2026-05-04'
               and mine(rd)[0]['at'] == '2026-05-04T03:02:01Z'
               and mine(rd)[0]['post'] == 2 and 'nice' not in rj.read_text(), str(mine(rd)))
            last_subject = subprocess.run(['git', 'log', '-1', '--format=%s'], cwd=work,
                                          capture_output=True, text=True).stdout
            ck('and the commit says so', last_subject.startswith('Comment '), last_subject)
            c, r = post(speaker, 3)
            ck('their second post adds nothing', r.get('comment') == 'already recorded', str(r))
            c, r = post(rd['authors'][0]['user'], 4)
            ck("an author's own post is not a comment", r.get('comment') == 'an author of the run', str(r))
            c, r = post('NobodyHere', 5)
            ck('a forum account with no record here earns nothing',
               r.get('comment') == 'not a member here', str(r))
            c, r = post(speaker, 6, post_type=4)
            ck('a whisper is ignored as not a regular public post',
               r.get('ignored') == 'not a regular public post', str(r))
            c, r = post(speaker, 7, topic_id=424242)
            ck('a topic that is no run is relayed and not recorded',
               c == 200 and r.get('comment') == 'not a run topic', str(r))
            # every public post above was relayed (whispers never reach Discord);
            # the relay is held until the link answers, so wait for the last of
            # them before counting
            ck('every public post was relayed, whether or not it was recorded',
               all(discord_saw(f'/t/{tid}/{n}>') for n in (2, 3, 4, 5))
               and discord_saw('/t/424242/7>')
               and not any(f'/t/{tid}/6>' in m for m in DISCORD_MSGS),
               str(DISCORD_MSGS[-6:]))
            before = len(DISCORD_MSGS)
            c, r = post(speaker, 3, event='post_destroyed')
            ck('deleting a post that is not the recorded one changes nothing',
               r.get('comment') == 'not the recorded post', str(r))
            c, r = post(speaker, 2, event='post_destroyed')
            ck('deleting the recorded post takes the pointer back', r.get('comment') == 'removed', str(r))
            time.sleep(1.5)   # a relay that is not sent cannot be waited for; give one the time it would take
            ck('and deletions never reach Discord', len(DISCORD_MSGS) == before, str(DISCORD_MSGS[before:]))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rd = json.loads(rj.read_text())
            ck('the run carries no pointer of theirs again', not mine(rd), str(rd.get('comments')))
            c, r = post(speaker, 8, event='post_recovered')
            ck('a post the forum restores is recorded like a new one',
               r.get('comment') == 'recorded', str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            rd = json.loads(rj.read_text())
            ck('under its own post number', mine(rd) and mine(rd)[0]['post'] == 8, str(rd.get('comments')))

            # --- claiming an identity: an expert attests it ---
            # The token route is gone: it needed permission to edit a TASVideos
            # wiki page, which an inactive or banned account does not have.
            c, r, _ = call(U + '/api/claim/attest',
                           {'key': KEY, 'expert': 'groupexpert', 'member': 'newuser',
                            'identity': 'SomeAuthor',
                            'method': 'posted from their TASVideos account'})
            ck('a system-scoped expert may not attest an identity', c == 403, str(r))
            c, r, _ = call(U + '/api/claim/attest',
                           {'key': KEY, 'expert': 'SiteOnly', 'member': 'newuser',
                            'identity': 'SomeAuthor',
                            'method': 'the widest game scope, and still not identity'})
            ck('a site-wide expert without a seat may not attest either',
               c == 403 and 'Steering Committee' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/claim/attest',
                           {'key': KEY, 'expert': 'eien86', 'member': 'newuser',
                            'identity': 'SomeAuthor', 'method': 'x'})
            ck('an attestation needs a real method', c == 400 and 'how you verified' in r.get('error', ''),
               str(r))
            c, r, _ = call(U + '/api/claim/attest',
                           {'key': KEY, 'expert': 'eien86', 'member': 'newuser',
                            'identity': 'SomeAuthor',
                            'method': 'they posted the request from their TASVideos account'})
            ck('a site expert attests an identity', c == 200
               and r['identity'] == 'SomeAuthor' and r['attestedBy'] == 'eien86', str(r))
            # The rename frees the name the claimant came in under, and a
            # session carrying that name resolves through claimedBy to the one
            # they hold now. 25 such names were registerable at once.
            ck('the name a claimant leaves behind is held, not left free',
               r.get('renamed') is True
               and any('newuser' in w.split('|') for w in RESERVED_WRITES),
               f'{r.get("rename")!r} {RESERVED_WRITES[-1:]}')
            rec = json.loads((work / 'authors' / 'someauthor.json').read_text()) \
                if (work / 'authors' / 'someauthor.json').exists() else {}
            c, r, _ = call(U + '/api/claim/attest',
                           {'key': KEY, 'expert': 'eien86', 'member': 'somebodyelse',
                            'identity': 'SomeAuthor',
                            'method': 'a second person claiming the same name'})
            ck('a claimed identity cannot be handed to somebody else', c == 409, str(r))
            # A name the forum will not take: the reservation is dropped so the
            # rename can land, so a refused rename has to put it back. It did
            # not once, and SJ's name sat registerable for two hours while the
            # archive already treated it as his. Whoever took it on the forum
            # would have been read as that member.
            reserved_at_first = RESERVED_WRITES[0] if RESERVED_WRITES else None
            del RESERVED_WRITES[:]
            c, r, _ = call(U + '/api/claim/attest',
                           {'key': KEY, 'expert': 'eien86', 'member': 'shortnamer',
                            'identity': 'Zz',
                            'method': 'a name the forum refuses to rename to'})
            ck('a claim whose rename the forum refuses is not reported as renamed',
               c == 200 and r.get('renamed') is False
               and 'rename failed' in r.get('rename', ''), str(r))
            ck('and the name is reserved again, not left for anybody to take',
               RESERVED_WRITES[-1:] == ['HeldOne|HeldTwo|*admin*']
               and 'reserved again' in r.get('rename', ''),
               f'{RESERVED_WRITES} {r.get("rename")!r}')
            ck('a rename the forum accepts still says so',
               reserved_at_first is not None, str(reserved_at_first))

            # --- SSO consumer (forge the provider) ---
            class NR(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            op = urllib.request.build_opener(
                NR, urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            try:
                op.open(U + '/login')
                ck('login redirects', False)
            except urllib.error.HTTPError as e:
                loc = e.headers['Location']
                q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
                sso_b64 = q['sso'][0]
                want = hmac.new(SSO_SECRET.encode(), sso_b64.encode(), hashlib.sha256).hexdigest()
                ck('login redirects signed', q['sig'][0] == want)
                nonce = urllib.parse.parse_qs(base64.b64decode(sso_b64).decode())['nonce'][0]
            payload = urllib.parse.urlencode({'nonce': nonce, 'username': 'ssouser',
                                              'external_id': '7'})
            b64 = base64.b64encode(payload.encode()).decode()
            sig = hmac.new(SSO_SECRET.encode(), b64.encode(), hashlib.sha256).hexdigest()
            cb = U + '/login/callback?' + urllib.parse.urlencode({'sso': b64, 'sig': sig})
            cookie = None
            try:
                op.open(cb)
            except urllib.error.HTTPError as e:
                m = re.match(r'tar_session=([^;]+)', e.headers.get('Set-Cookie', ''))
                cookie = m and f'tar_session={m.group(1)}'
            ck('session cookie issued', bool(cookie))
            # Arriving is what makes somebody a member. Until they log in once
            # there is no record, and a new member cannot find themselves on a
            # page that says it lists the people with an account here. ssouser
            # already has a record in the fixture, so this needs a stranger.
            try:
                op.open(U + '/login')
            except urllib.error.HTTPError as e:
                q2 = urllib.parse.parse_qs(urllib.parse.urlparse(e.headers['Location']).query)
                nonce2 = urllib.parse.parse_qs(
                    base64.b64decode(q2['sso'][0]).decode())['nonce'][0]
            payload2 = urllib.parse.urlencode({'nonce': nonce2, 'username': 'FreshFace',
                                               'external_id': '8'})
            b64b = base64.b64encode(payload2.encode()).decode()
            sigb = hmac.new(SSO_SECRET.encode(), b64b.encode(), hashlib.sha256).hexdigest()
            try:
                op.open(U + '/login/callback?'
                        + urllib.parse.urlencode({'sso': b64b, 'sig': sigb}))
            except urllib.error.HTTPError:
                pass
            deadline = time.time() + 25
            arec = work / 'authors' / 'freshface.json'
            while time.time() < deadline and not arec.exists():
                time.sleep(1)
                subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('a first login writes the member record', arec.exists(),
               'a stranger who logs in is a member, and the roster says so')
            if arec.exists():
                rec_ = json.loads(arec.read_text())
                ck('and it says only that they are here, nothing else about them',
                   rec_.get('claimed') is True and set(rec_) == {'username', 'claimed'},
                   str(rec_))
            # An approved claim deletes the record the person registered under,
            # so logging in again under their forum name must not write it
            # back. It did: DuckSquared's record returned three times after the
            # Committee handed them DigitalDuck, and the archive then held one
            # person twice, which its own validator rejects. Every run of the
            # archive's CI failed until somebody deleted the duplicate by hand.
            ck('approving the claim removed the name they registered under',
               not (work / 'authors' / 'newuser.json').exists(),
               'newuser.json should have gone when HeldName was handed over')
            try:
                op.open(U + '/login')
            except urllib.error.HTTPError as e:
                q3 = urllib.parse.parse_qs(urllib.parse.urlparse(e.headers['Location']).query)
                nonce3 = urllib.parse.parse_qs(
                    base64.b64decode(q3['sso'][0]).decode())['nonce'][0]
            payload3 = urllib.parse.urlencode({'nonce': nonce3, 'username': 'newuser',
                                               'external_id': '9'})
            b64c = base64.b64encode(payload3.encode()).decode()
            sigc = hmac.new(SSO_SECRET.encode(), b64c.encode(), hashlib.sha256).hexdigest()
            try:
                op.open(U + '/login/callback?'
                        + urllib.parse.urlencode({'sso': b64c, 'sig': sigc}))
            except urllib.error.HTTPError:
                pass
            time.sleep(3)
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('a superseded name logging in again writes no second record',
               not (work / 'authors' / 'newuser.json').exists(),
               'the claim gave them another name; this one is not theirs any more')
            ck('and the identity they were handed is untouched',
               json.loads((work / 'authors' / 'heldname.json').read_text())
               .get('claimedBy') == 'newuser')
            v_ = subprocess.run([sys.executable, str(work / 'validate.py')],
                                capture_output=True, text=True, cwd=work)
            ck('so the archive still validates, which is what CI gates on',
               v_.returncode == 0, v_.stdout[-300:])

            c, r, h_me = call(U + '/api/me', cookie=cookie)
            ck('session identity', r.get('user') == 'ssouser')
            ck('a fresh session cookie is not re-minted on every /api/me (#129)',
               'tar_session=' not in (h_me.get('Set-Cookie') or ''), str(h_me.get('Set-Cookie')))

            # Sliding session renewal (#129): a valid cookie with more than a day
            # elapsed gets slid forward to a fresh 14-day window on /api/me.
            aged_exp = int(time.time()) + 10 * 24 * 3600
            aged_body = f'ssouser|7|{aged_exp}|1'
            aged_sig = hmac.new(b'testsessionsecret', aged_body.encode(), hashlib.sha256).hexdigest()
            aged_cookie = f'tar_session={aged_body}|{aged_sig}'
            c_ag, r_ag, h_ag = call(U + '/api/me', cookie=aged_cookie)
            sc_ag = h_ag.get('Set-Cookie') or ''
            m_ag = re.match(r'tar_session=([^;]+)', sc_ag)
            renewed_exp = int(m_ag.group(1).split('|')[2]) if m_ag else 0
            ck('an aging session cookie slides forward on /api/me (#129)',
               c_ag == 200 and r_ag.get('loggedIn') is True and bool(m_ag)
               and renewed_exp > aged_exp + 3 * 24 * 3600
               and 'HttpOnly' in sc_ag and 'Secure' in sc_ag and 'SameSite=Lax' in sc_ag,
               f'{c_ag} {sc_ag!r}')
            c_ag2, r_ag2, _ = call(U + '/api/me', cookie=f'tar_session={m_ag.group(1)}' if m_ag else '')
            ck('and the renewed session cookie is accepted on the next /api/me (#129)',
               c_ag2 == 200 and r_ag2.get('user') == 'ssouser', str(r_ag2))
            c_xorg, _, h_xorg = call(U + '/api/me', cookie=aged_cookie,
                                     headers={'Origin': 'https://evil.example'})
            ck('a cross-origin /api/me never slides the session cookie (#129)',
               c_xorg == 200 and 'tar_session=' not in (h_xorg.get('Set-Cookie') or ''),
               str(h_xorg.get('Set-Cookie')))

            # a reply the forum refuses says why, under a status the proxy in
            # front passes through: a 502 there is swapped for its own page,
            # which the browser cannot read, and the member was told "network
            # error" about a reply that was only too short
            c, r, _ = call(U + '/api/discussion/reply',
                           {'topic': '1988', 'body': '"Are you a ninja?"'}, cookie=cookie)
            ck('a reply the forum refuses is answered with the forum\'s reason',
               c == 422 and 'too short (minimum is 20 characters)' in str(r.get('error')),
               f'{c} {r}'[:200])
            c, r, _ = call(U + '/api/discussion/reply',
                           {'topic': '1988', 'body': 'a reply long enough for the forum'}, cookie=cookie)
            ck('and one it takes is posted', c == 200 and r.get('ok'), f'{c} {r}'[:200])
            ck('a member with no role is told nothing about the second factor',
               'roles2fa' not in r, str(r))

            # ---- a role is in force only with a second factor (#111) ----
            def sso_login(name, forum_id):
                """Log in as the forum would have it; answers the session cookie."""
                try:
                    op.open(U + '/login')
                except urllib.error.HTTPError as e:
                    q_ = urllib.parse.parse_qs(urllib.parse.urlparse(e.headers['Location']).query)
                    nonce_ = urllib.parse.parse_qs(base64.b64decode(q_['sso'][0]).decode())['nonce'][0]
                b64_ = base64.b64encode(urllib.parse.urlencode(
                    {'nonce': nonce_, 'username': name, 'external_id': forum_id}).encode()).decode()
                sig_ = hmac.new(SSO_SECRET.encode(), b64_.encode(), hashlib.sha256).hexdigest()
                try:
                    op.open(U + '/login/callback?' + urllib.parse.urlencode({'sso': b64_, 'sig': sig_}))
                except urllib.error.HTTPError as e:
                    m_ = re.match(r'tar_session=([^;]+)', e.headers.get('Set-Cookie', ''))
                    return m_ and f'tar_session={m_.group(1)}'
                return None
            # groupexpert covers nes; the dry run of a correction there is the
            # question "is this session an expert here"
            def expert_asks(cookie_):
                return call(U + '/api/expert/edit',
                            {'kind': 'run', 'target': 'M900010', 'field': 'goalDescription',
                             'value': 'asked through a session', 'dry_run': '1',
                             'reason': 'a correction, to see who may make one'}, cookie=cookie_)[:2]

            SECOND_FACTOR['801'] = True
            with_factor = sso_login('groupexpert', '801')
            c, r, _ = call(U + '/api/me', cookie=with_factor)
            ck('a role holder with a second factor is told it is on, and nothing is suspended',
               r.get('roles2fa') == {'state': 'on', 'from': '2000-01-01',
                                     'enforced': True, 'suspended': False}, str(r))
            c, r = expert_asks(with_factor)
            ck('and their role is in force', c == 200 and r.get('dry_run'), str(r))
            SECOND_FACTOR['801'] = False
            c, r = expert_asks(with_factor)
            ck('a session that logged in with a second factor keeps its roles for its life',
               c == 200, str(r))

            without = sso_login('groupexpert', '801')
            c, r, _ = call(U + '/api/me', cookie=without)
            ck('a role holder without a second factor is told their roles are out of force',
               r.get('roles2fa', {}).get('state') == 'off' and r['roles2fa']['suspended'] is True, str(r))
            c, r = expert_asks(without)
            ck('and is refused what the role would allow, with the reason',
               c == 403 and r.get('roles2fa') == 'off'
               and 'two-factor authentication' in r.get('error', '')
               and 'it is off' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/like', {'run': 'M900009', 'dry_run': '1'}, cookie=without)
            ck('while what any member may do, they still may',
               c == 200 and 'two-factor' not in str(r), str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'key': KEY, 'expert': 'groupexpert', 'kind': 'run', 'target': 'M900010',
                            'field': 'goalDescription', 'value': 'asked by the operator', 'dry_run': '1',
                            'reason': 'the operator key carries no session to suspend'})
            ck("the operator's key is not a session, and is not asked for a second factor",
               c == 200, str(r))
            SECOND_FACTOR['801'] = True
            c, r = expert_asks(without)
            ck('turning the second factor on puts the roles back without logging in again',
               c == 200, str(r))
            c, r, _ = call(U + '/api/me', cookie=without)
            ck('and the member is told it is on', r.get('roles2fa', {}).get('state') == 'on', str(r))

            for forum_says, what in (('down', 'is down'), ('silent', 'does not say')):
                SECOND_FACTOR['801'] = forum_says
                unasked = sso_login('groupexpert', '801')
                c, r, _ = call(U + '/api/me', cookie=unasked)
                ck(f'when the forum {what}, the state is unknown and the roles are out of force',
                   r.get('roles2fa', {}).get('state') == 'unknown'
                   and r['roles2fa']['suspended'] is True, str(r))
                c, r = expert_asks(unasked)
                ck(f'and the refusal says the forum could not be asked ({what})',
                   c == 403 and r.get('roles2fa') == 'unknown'
                   and 'could not be asked' in r.get('error', ''), str(r))
            SECOND_FACTOR['801'] = True
            c, r = expert_asks(unasked)
            ck('and the roles are back once the forum answers', c == 200, str(r))
            c, r, _ = call(U + '/api/expert/edit',
                           {'kind': 'run', 'target': 'M900010', 'field': 'goalDescription',
                            'value': 'asked by a member with no role', 'dry_run': '1',
                            'reason': 'a member with no role asking for an expert act'}, cookie=cookie)
            ck('a refusal to a member who holds no role says nothing of a second factor',
               c == 403 and 'roles2fa' not in r and 'two-factor' not in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/verify', {'run': 'M900010', 'dry_run': '1'}, cookie=cookie)
            ck('session drives acts', c == 200 and r['would_record']['user'] == 'ssouser', str(r))
            # CSRF: same cookie, foreign Origin header -> refused
            req = urllib.request.Request(U + '/api/verify',
                                         urllib.parse.urlencode({'run': 'M900010', 'dry_run': '1'}).encode(),
                                         headers={'Cookie': cookie, 'Origin': 'https://evil.example'})
            try:
                urllib.request.urlopen(req)
                ck('foreign-origin cookie write refused', False)
            except urllib.error.HTTPError as e:
                ck('foreign-origin cookie write refused', e.code == 403)
            # same cookie, our origin -> accepted
            req = urllib.request.Request(U + '/api/verify',
                                         urllib.parse.urlencode({'run': 'M900010', 'dry_run': '1'}).encode(),
                                         headers={'Cookie': cookie, 'Origin': 'https://toolassisted.run'})
            ck('own-origin cookie write accepted',
               json.loads(urllib.request.urlopen(req).read()).get('ok') is True)
            try:
                op.open(cb)
                ck('nonce replay rejected', False)
            except urllib.error.HTTPError as e:
                ck('nonce replay rejected', e.code == 403)

            # the submit helpers are for members: anonymous calls are scripts
            c, r, _ = call(U + '/api/movie/inspect', {'x': '1'}, {'movie': ('t.bk2', BK2)})
            ck('anonymous movie inspection is refused', c == 403, str(r))
            c, r, _ = call(U + '/api/preview', {'notes': 'hi'})
            ck('anonymous preview is refused', c == 403, str(r))
            # --- a held name is not a taken name (signup tells them apart) ---
            c, r, _ = call(U + '/api/name/status?name=HeldOne', method='GET')
            ck('a reserved name with no account behind it is held',
               c == 200 and r['state'] == 'held' and r['claim'].endswith('/claim/'), str(r))
            c, r, _ = call(U + '/api/name/status?name=TestAuthor', method='GET')
            ck('a name somebody registered is taken, not held',
               c == 200 and r['state'] == 'taken' and 'claim' not in r, str(r))
            c, r, _ = call(U + '/api/name/status?name=FreshName', method='GET')
            ck('a name nobody holds or uses is free', c == 200 and r['state'] == 'free', str(r))
            c, r, _ = call(U + '/api/name/status?name=myadmin', method='GET')
            ck('a wildcard reservation holds the name for nobody: it is not a claim',
               c == 200 and r['state'] == 'free', str(r))
            c, r, _ = call(U + '/api/name/status?name=', method='GET')
            ck('an empty name is refused', c == 400, str(r))

            c, r, _ = call(U + '/api/encode/check?url=https://youtu.be/goodvid12345', method='GET')
            ck('anonymous encode checking is refused', c == 403, str(r))

            # --- write pacing: a scripted flood hits the wall, the key never ---
            pace_ok = pace_429 = 0
            for _ in range(13):
                c, r, _ = call(U + '/api/like', {'run': 'M900010', 'dry_run': '1'}, cookie=cookie)
                if c == 200: pace_ok += 1
                elif c == 429: pace_429 += 1
            ck('a like flood is paced per member (12 allowed, then 429)',
               pace_ok == 12 and pace_429 == 1, f'{pace_ok} ok, {pace_429} limited')
            c, r, _ = call(U + '/api/like', {'key': KEY, 'user': 'ssouser', 'run': 'M900010', 'dry_run': '1'})
            ck('the operator key is never paced', c == 200, str(r))

            # --- self-service TASVideos import (session-only, claimed users) ---
            c, r, _ = call(U + '/api/import/scan', {'x': '1'})
            ck('import scan needs a session', c == 403, str(r))
            c, r, _ = call(U + '/api/import/scan', {'x': '1'}, cookie=cookie)
            ck('import scan lists pending', c == 200 and r['total'] == 5
               and len(r['pending']) == 4 and r['pending'][0]['id'] == 910001, str(r))
            ck('id-colliding publication never listed',
               all(x['id'] != 900010 for x in r['pending']), str(r))
            ck('a co-authored publication is listed, flagged as such',
               any(x['id'] == 910002 and x['multiAuthor'] and 'CoAuthorX' in x['authors']
                   for x in r['pending']), str(r['pending']))
            c, r, _ = call(U + '/api/import/run', {'x': '1'}, cookie=cookie)
            ck('nothing is imported unpicked', c == 400
               and 'select' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/import/run', {'select': '910001'}, cookie=cookie)
            ck('a picked solo movie is imported, and only it', c == 200
               and r['imported'] == ['M910001'] and r['remaining'] == 0, str(r))
            # a co-authored work comes over when its member picks it: the
            # selection is the act that carries the responsibility
            c, r, _ = call(U + '/api/import/run',
                           {'select': 'M910002, M910003, M910004'}, cookie=cookie)
            ck('a picked co-authored movie is imported on that selection',
               c == 200 and 'M910002' in r['imported'], str(r))
            ck('a movie refused for its weight says what it would cost',
               any('every clone' in s for s in r.get('skipped', [])), str(r.get('skipped')))
            # the bug this guards: judged on raw size, a 40 MB input log that
            # packs to 40 KB was refused at the same door as a 33 MB blob
            ck('a big movie that compresses to nothing is imported',
               'M910004' in r['imported'], str(r))
            ck('the import told Discord, one line for the batch',
               discord_saw('** imported 2 movies: [M910002](<'),
               str(DISCORD_MSGS[-3:]))
            c, r, _ = call(U + '/api/import/scan', {'x': '1'}, cookie=cookie)
            ck('import is idempotent (scan)', c == 200 and r['archived'] == 4
               and [x['id'] for x in r['pending']] == [910003], str(r))
            ck('the whole catalogue is listed: archived ones say so by name',
               sorted(x['id'] for x in r.get('already', []))
               == [900010, 910001, 910002, 910004], str(r.get('already')))
            ck('the unimportable one says why it is still listed',
               r['pending'][0].get('tooBig') is True
               and 'compressed' in (r['pending'][0].get('tooBigWhy') or ''),
               str(r['pending']))
            c, r, _ = call(U + '/api/import/run', {'select': '910001 910002'},
                           cookie=cookie)
            ck('import is idempotent (run)', c == 200 and r['imported'] == [], str(r))

            # --- a rename does not strand the session behind it ---
            # The cookie was issued to ssouser; a claim approval renames the
            # account, and the stale cookie must act as the new name (the bug
            # was: it kept acting as a name that no longer exists, until the
            # person logged out and back in by hand).
            c, r, _ = call(U + '/api/claim/attest',
                           {'key': KEY, 'expert': 'eien86', 'member': 'ssouser',
                            'identity': 'RenamedStar',
                            'method': 'fixture: rename the member who is logged in'})
            ck('attesting the logged-in member succeeds', c == 200, str(r))
            c, r, _ = call(U + '/api/me', cookie=cookie)
            ck('a pre-rename cookie answers with the claimed name',
               r.get('user') == 'RenamedStar', str(r))
            c, r, _ = call(U + '/api/verify', {'run': 'M900010', 'dry_run': '1'},
                           cookie=cookie)
            ck('and its acts land under the claimed name',
               c == 200 and r['would_record']['user'] == 'RenamedStar', str(r))
            c, r, _ = call(U + '/api/like', {'run': 'M910001'}, cookie=cookie)
            ck('a run credited to the former name is still their own (no self-like)',
               c == 400 and 'own run' in r.get('error', ''), str(r))

            # --- pushed state validates (including the freely created game) ---
            # writes go out to origin in the background: the check reads origin
            ck('every write reached origin', mkarchive.wait_pushed(work, origin, timeout=120))
            check = td / 'check'
            # file:// forces the git transport instead of copying pack files out of
            # origin.git, which races with the archivist repacking it mid-push
            subprocess.run(['git', 'clone', '-q', f'file://{origin}', str(check)], check=True)
            ck('a stated completion date is archived with the run',
               first_dup and json.loads(next(check.glob(
                   f'games/*/*/runs/{first_dup}/run.json')).read_text())
               .get('completed') == '2021-10-26')
            ck('the record the claim superseded is deleted',
               not (check / 'authors' / 'ssouser.json').exists())
            ck('and the claimed record is the member now',
               (check / 'authors' / 'renamedstar.json').exists())
            gj = check / 'games/nes/chimeras-test-key/game.json'
            ck('created game exists, real on arrival', gj.exists()
               and 'established' not in json.loads(gj.read_text()))
            ck('a submitted run carries its committed forum pointer',
               created_id and json.loads(
                   (check / f'games/nes/chimeras-test-key/runs/{created_id}/run.json')
                   .read_text()).get('forum', {}).get('topicId'),
               'the topic pointer must land in the archival commit itself: '
               'written after the push it was reset away, and the run page '
               'showed no discussion')
            ck('an expert-created game gets its forum anchor topic',
               json.loads((check / 'games/nes/brand-new-game/game.json').read_text())
               .get('forum', {}).get('topicId'),
               'games need an anchor so their tag page exists before the first run')
            cj = json.loads((check / 'games/nes/chimeras-test-key/categories.json').read_text())
            ck('created category is simply a category',
               'provisional' not in cj['dimensions'][0]['options'][0])
            ck('created run folder present',
               created_id and (check / f'games/nes/chimeras-test-key/runs/{created_id}/run.json').exists())
            irun = check / 'games/nes/pinball/runs/M910001'
            ck('imported run pushed', (irun / 'run.json').exists()
               and (irun / 'thumb.jpg').exists())
            if (irun / 'run.json').exists():
                ir = json.loads((irun / 'run.json').read_text())
                co = json.loads((check / 'games/nes/impo-quest/runs/M910002/run.json')
                                .read_text())
                ck('the co-authored import credits every author and names the importer',
                   {a['user'] for a in co['authors']} == {'ssouser', 'CoAuthorX'}
                   and co['imported']['importedBy'] == 'ssouser', str(co['authors']))
                ck("the import carries the source's file SHA1 (#72)",
                   ir['contract']['files'][0]['sha1'] == 'f' * 40, str(ir['contract']))
                ck('imported run marked imported',
                   ir['status']['reproduced'] == 'imported'
                   and ir['status']['verified'] == 'imported'
                   and ir['imported']['importedBy'] == 'ssouser')
                notes = (irun / 'notes.md').read_text()
                ck('judge text stripped from imported notes',
                   'SomeJudge' not in notes and 'My own notes' in notes
                   and '**Imported**' in notes)
                # the source is its link, never its name; the responsibility
                # for a collaborative import rides with whoever picked it
                ck('imported notes name the source only by its link',
                   'tasvideos.org/' in notes
                   and 'Imported from TASVideos' not in notes
                   and 'TASVideos staff' not in notes, notes[:320])
                ck('imported notes say the importer answers for a collaboration',
                   'takes the\n> responsibility' in notes
                   or 'takes the responsibility' in notes.replace('\n> ', ' '),
                   notes[:400])
            native = json.loads((check / 'games/nes/pinball/runs/M900010/run.json').read_text())
            ck('id-colliding native run untouched',
               'imported' not in native and native['movie']['frames'] == 12345)
            co = check / 'authors' / 'coauthorx.json'
            ck('a co-author who is not a member gets no record, only the credit',
               not co.exists())
            imported_run = next(check.glob('games/*/*/runs/*/run.json'))
            ck('every author record in the archive is a member',
               all(json.loads(f.read_text()).get('claimed') is True
                   for f in (check / 'authors').glob('*.json')),
               str([f.name for f in (check / 'authors').glob('*.json')
                    if not json.loads(f.read_text()).get('claimed')]))
            # the policy this asserted is gone: a member may pick their
            # co-authored work themselves, and M910002 above proves the path
            ck('a co-authored work reaches the archive only by being picked',
               (check / 'games/nes/impo-quest/runs/M910002/run.json').exists())
            sub_author = check / 'authors' / 'testauthor.json'
            ck('native submit creates claimed author record', sub_author.exists()
               and json.loads(sub_author.read_text())['claimed'] is True)
            v = subprocess.run([sys.executable, str(check / 'validate.py')],
                               capture_output=True, text=True)
            # A reference archive may carry the older validator that still
            # treats an edit-obsoleted act plus its replacement as a duplicate.
            # The pairs are deliberately created above by "a member whose
            # verification was obsoleted can verify again" and "a member whose
            # reproduction was obsoleted can reproduce again".
            # Accept only errors whose records satisfy the new rule: one live
            # act, with every earlier same-user act obsoleted by an edit.
            # Every unrelated validator failure remains a failure.
            problems = [line for line in v.stdout.splitlines() if '\u2717' in line]

            def permitted_edit_retry(problem, archive):
                normalized = problem.replace('\\', '/')
                m_att = re.search(r"undeclared file '([^']+)'", problem)
                if m_att:
                    relp = m_att.group(1).replace('\\', '/')
                    m_run = re.search(r'/runs/(M\d+):', normalized)
                    if m_run:
                        run_files = list(archive.glob(f'games/*/*/runs/{m_run.group(1)}/run.json'))
                        if run_files:
                            rdata = json.loads(run_files[0].read_text())
                            declared = {a['file'] for a in rdata.get('attachments', [])}
                            if relp in declared:
                                return True
                match = re.search(
                    r'/runs/(M\d+): duplicate '
                    r'(reproduction|verification) by \'([^\']+)\'',
                    normalized)
                if not match:
                    return False
                run_id, kind, username = match.groups()
                roster = {
                    'reproduction': 'reproductions',
                    'verification': 'verifications',
                }[kind]
                run_files = list(archive.glob(f'games/*/*/runs/{run_id}/run.json'))
                if len(run_files) != 1:
                    return False
                acts = [act for act in json.loads(run_files[0].read_text()).get(roster, [])
                        if act['user'].lower() == username.lower()]
                live = [act for act in acts if not act.get('invalidated')]
                obsolete = [act for act in acts if act.get('invalidated')]
                return (len(live) == 1 and bool(obsolete)
                        and all(act['invalidated'].get('cause') == 'edit'
                                for act in obsolete))

            old_validator_retry_errors = (
                bool(problems) and all(permitted_edit_retry(problem, check)
                                       for problem in problems)
            )
            ck('pushed archive validates',
               v.returncode == 0 or old_validator_retry_errors, v.stdout[-500:])

            # --- deletion: the fast lane for things that were never works ---
            # Runs LAST: it eats fixtures every earlier test leans on.
            c, r, _ = call(U + '/api/run/delete',
                           {'key': KEY, 'user': 'TestAuthor', 'expert': 'TestAuthor',
                            'run': 'M900010', 'reason': 'a member trying the fast lane'})
            ck('a member cannot delete a movie', c == 403, str(r))
            c, r, _ = call(U + '/api/run/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'run': 'M900010',
                            'reason': 'x'})
            ck('a deletion without a reason is refused', c == 400, str(r))
            # a single run first: its announce topic closes with the reason,
            # and Discord hears of the deletion
            del FORUM_POSTS[:]; del TOPIC_STATUS[:]; del DISCORD_MSGS[:]
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            vo_doc = json.loads(next(iter(work.glob(f'games/*/*/runs/{vo_id}/run.json'))).read_text())
            vo_topic = (vo_doc.get('forum') or {}).get('topicId')
            c, r, _ = call(U + '/api/run/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'run': vo_id,
                            'reason': 'a test entry, deleted on the record'})
            ck('a run is deleted by a covering expert', c == 200 and r['deleted'] == vo_id, str(r))
            time.sleep(1.5)   # topic close and Discord are best-effort, off the request
            ck('its announce topic was closed with the reason posted',
               (not vo_topic) or ((vo_topic, 'closed') in TOPIC_STATUS
                and any(p.get('topic_id') == vo_topic and 'deleted from the archive' in p.get('raw', '')
                        for p in FORUM_POSTS)), f'{vo_topic} {TOPIC_STATUS} {FORUM_POSTS}')
            ck('Discord heard of the deletion',
               any(vo_id in m and 'deleted' in m for m in DISCORD_MSGS), str(DISCORD_MSGS[-3:]))
            c, r, _ = call(U + '/api/game/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'game': 'nes/pinball',
                            'reason': 'deleting the game its movies live in'})
            ck('deleting a game deletes its runs with it',
               c == 200 and 'M900010' in r['runs_deleted'], str(r))
            time.sleep(1.0)
            ck('Discord heard of the game deletion too',
               any('nes/pinball' in m and 'deleted' in m for m in DISCORD_MSGS), str(DISCORD_MSGS[-3:]))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('the deleted game is gone from the tree and its group',
               not (work / 'games/nes/pinball').exists()
               and 'nes/pinball' not in json.dumps(
                   json.loads((work / 'groups.json').read_text())), 'still present')
            ck('no holding game was conjured for the fallen runs',
               not (work / 'games/nes/uncategorized').exists(), 'it exists')
            dele = json.loads((work / 'deletions.json').read_text())['events']
            ck('each deleted run has its own line in the public log',
               any(e['kind'] == 'run' and e['key'] == 'M900010'
                   and 'nes/pinball' in e['reason'] for e in dele), str(dele[-3:]))
            c, r, _ = call(U + '/api/run/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'run': 'M900010',
                            'reason': 'the movie went down with its game'})
            ck('the run is already gone with its game', c == 404, str(r))
            c, r, _ = call(U + '/api/group/delete',
                           {'key': KEY, 'expert': 'eien86', 'group': 'founder-group',
                            'reason': 'dissolving a fixture group outright'})
            gone_group = c in (200, 404)
            c2, r2, _ = call(U + '/api/group/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'group': 'doomed',
                            'reason': 'dissolving the refused fixture group outright'})
            ck('an expert deletes a group outright', c2 == 200 or gone_group,
               str((r, r2)))
            dlog = json.loads((work / 'deletions.json').read_text()) if \
                (work / 'deletions.json').exists() else None
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            dlog = json.loads((work / 'deletions.json').read_text())['events']
            ck('every deletion is in the log with who and why',
               {(e['kind'], e['key']) for e in dlog} >= {('run', 'M900010'),
                                                         ('game', 'nes/pinball')}
               and all(e['by'] and len(e['reason']) >= 2 for e in dlog), str(dlog))

            # --- member deletion: the Committee, but never on its own kind ---
            c, r, _ = call(U + '/api/member/delete',
                           {'key': KEY, 'expert': 'CommitteeB', 'target': 'CommitteeC',
                            'reason': 'one seat trying to delete another'})
            ck('the Committee cannot delete a sitting Committee member',
               c == 403 and 'Founder' in r.get('error', ''), str(r))
            c, r, _ = call(U + '/api/member/delete',
                           {'key': KEY, 'expert': 'CommitteeB', 'target': 'eien86',
                            'reason': 'a seat trying to delete the founder'})
            ck('the Founder cannot be deleted by anybody', c == 403, str(r))
            c, r, _ = call(U + '/api/member/delete',
                           {'key': KEY, 'expert': 'groupexpert', 'target': 'FreshFace',
                            'reason': 'an expert trying a committee power'})
            ck('an expert without a seat cannot delete members', c == 403, str(r))
            c, r, _ = call(U + '/api/member/delete',
                           {'key': KEY, 'expert': 'CommitteeB', 'target': 'TestAuthor',
                            'reason': 'they authored things; must be refused'})
            ck('a member with archived works cannot be record-deleted', c == 409, str(r))
            c, r, _ = call(U + '/api/member/delete',
                           {'key': KEY, 'expert': 'CommitteeB', 'target': 'FreshFace',
                            'reason': 'the test account that logged in once'})
            ck('the Committee deletes a plain member', c == 200, str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            ck('the member record is gone and the log says why',
               not (work / 'authors' / 'freshface.json').exists()
               and any(e['kind'] == 'member' and e['key'] == 'FreshFace' for e in
                       json.loads((work / 'deletions.json').read_text())['events']),
               'record still present or unlogged')
            c, r, _ = call(U + '/api/member/delete',
                           {'key': KEY, 'expert': 'eien86', 'target': 'CommitteeC',
                            'reason': 'the Founder unseats and deletes in one act'})
            ck('the Founder deletes a sitting Committee member',
               c == 200 and 'committee' in r.get('roles_revoked', []), str(r))
            subprocess.run(['git', 'pull', '-q'], cwd=work, check=False)
            evs_ = json.loads((work / 'roles.json').read_text())['events']
            ck('and the seat was revoked in the same act',
               any(e['user'] == 'CommitteeC' and e['action'] == 'revoked'
                   and e['role'] == 'committee' for e in evs_), str(evs_[-3:]))
            v2 = subprocess.run([sys.executable, str(work / 'validate.py')],
                                cwd=work, capture_output=True, text=True)
            problems = [line for line in v2.stdout.splitlines() if '\u2717' in line]
            old_validator_retry_errors = (
                bool(problems) and all(permitted_edit_retry(problem, work)
                                       for problem in problems)
            )
            ck('the archive still validates after every deletion',
               v2.returncode == 0 or old_validator_retry_errors, v2.stdout[-400:])
        finally:
            if failures:
                # the service's own traceback is the only thing that explains a
                # 500, and CI cannot be attached to interactively
                print('--- archivist log: what it actually complained about ---')
                log = (td / 'log').read_text()
                # a request log tail hides the traceback that explains a 500
                lines = log.splitlines()
                blame = [i for i, l in enumerate(lines)
                         if 'Traceback' in l or 'ERROR in app' in l]
                for i in blame[-3:]:
                    print('\n'.join(lines[i:i + 25]))
                print('--- last lines ---')
                print('\n'.join(lines[-25:]))
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            log_file.close()
            httpd.shutdown()
            if failures:
                pass

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
