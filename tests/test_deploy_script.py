#!/usr/bin/env python3
"""The VPS deploy script, as far as it runs without being root on the host.

tar-site-sync is root, on the live origin, and the service it deploys is not.
It pulled the archive checkout itself, so a file a direct push had changed
came back root's: the service could read systems.json and never write it, and
for three days adding a system answered with a crash. Nothing tested the
script, and CI skipped every suite for a push that touched only infra/.

The script cannot be run here (it is all absolute paths, systemctl and nginx),
but the two functions that decide who touches the archive can: they are taken
out of the real file and run under bash with stand-ins for runuser and getent,
so what is tested is the text that ships, not a copy of it.

Needs bash; skips without it.

Usage: tests/test_deploy_script.py
"""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
VPS = REPO / 'infra' / 'vps'
SCRIPT = VPS / 'tar-site-sync'

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))
    if not cond:
        failures.append(name)


def shell_function(text, name):
    """One function out of the script, from its name to its closing brace."""
    found = re.search(rf'^{re.escape(name)}\(\) \{{\n.*?^\}}\n', text, re.M | re.S)
    return found.group(0) if found else None


def somebody_else():
    """A user of this machine who is neither root nor whoever runs the test."""
    import pwd
    me = os.getuid()
    for entry in pwd.getpwall():
        if entry.pw_uid not in (0, me):
            return entry.pw_name
    return None


def main():
    bash = shutil.which('bash')
    if os.name == 'nt' or not bash:
        print('SKIP no bash here: the deploy script is not exercised')
        print('--- 0 failures')
        return
    text = SCRIPT.read_text(encoding='utf-8')
    code = [l for l in text.splitlines() if not l.lstrip().startswith('#')]

    # ---------- every script on the host at least parses ----------
    for script in sorted(VPS.iterdir()):
        if not script.is_file():
            continue
        head = script.read_bytes()[:64]
        if not (head.startswith(b'#!') and b'bash' in head.splitlines()[0]):
            continue
        parsed = subprocess.run([bash, '-n', str(script)], capture_output=True, text=True)
        ck(f'{script.name} parses', parsed.returncode == 0, parsed.stderr[-300:])

    # ---------- nothing reaches the archive checkout as root ----------
    # The rule the incident broke. A bare `git` in the checkout is root's git,
    # and what it writes is root's.
    # git as a command, which the `.git` of a path is not
    git_command = r'(?<![\w./-])git\s'
    reaching = [l for l in code if re.search(git_command, l)
                and ('$archive' in l or '/opt/archivist/archive' in l)]
    ck('the script still pulls the archive (or this suite guards nothing)',
       len(reaching) >= 5, str(len(reaching)))
    bare = [l.strip() for l in reaching
            if len(re.findall(r'as_archive_owner git\s', l)) != len(re.findall(git_command, l))]
    ck('every git command in the archive checkout runs as its owner', not bare, str(bare))
    ck('and nothing changes into the checkout to run one there',
       not [l for l in code if re.search(r'\bcd\s+("?\$archive|/opt/archivist/archive)', l)])
    ck('the checkout is named in one place',
       sum('/opt/archivist/archive' in l for l in code) == 1,
       str([l for l in code if '/opt/archivist/archive' in l]))
    last = [l for l in code if l.strip()][-1]
    ck('a checkout the service cannot write fails the deploy, as a bad vhost does',
       last.startswith('exit ') and 'archive_failed' in last and 'nginx_failed' in last
       and 'health_failed' in last, last)
    ck('deploy serializes concurrent invocations with flock',
       any('flock' in l for l in code))
    ck('deploy verifies /api/health after restarting archivist',
       any('/api/health' in l for l in code))
    ck('nginx -t stderr is captured before rollback',
       any('nginx_err=$(nginx -t 2>&1)' in l for l in code))
    ck('deploy accepts an optional validated 40-hex commit SHA and refuses silent downgrades',
       any('[0-9a-f]{40}' in l for l in code)
       and any('merge-base --is-ancestor "$target_sha"' in l for l in code)
       and any('git reset -q --hard "$target_sha"' in l for l in code))
    ck('deploy configures website_deploy_key core.sshCommand when missing',
       any('website_deploy_key' in l and 'core.sshCommand' in l for l in code)
       or ('website_deploy_key' in text and 'core.sshCommand' in text))
    ck('deploy installs cleanup and recovery trap for interrupted stops',
       any('trap cleanup_on_exit EXIT' in l for l in code)
       and any('restore_archivist_code' in l for l in code))
    ck('deploy aborts before stopping archivist when pip dependencies fail',
       any('aborting deploy before stopping archivist' in l for l in code))
    ck('deploy cleans up stale deleted top-level .py files, package dirs, and stale git locks while stopped',
       any('for installed_py in /opt/archivist/*.py' in l for l in code)
       and any('for installed_pkg in /opt/archivist/*/' in l for l in code)
       and any('.git/index.lock' in l for l in code))
    ck('deploy snapshots installed packages and resets website checkout on rollback',
       any('git -C "$website" reset -q --hard "$code_before"' in l for l in code)
       and any('cp -a "/opt/archivist/$pkg_name" "$code_backup/$pkg_name"' in l for l in code))
    ck('deploy re-execs itself on self-update after closing flock fd',
       any('exec 9>&-' in l for l in code)
       and any('TAR_SYNC_REEXEC=1' in l for l in code))
    ck('deploy uses --no-cache-dir on pip3 install and refreshes apt before python3-pip',
       any('--no-cache-dir' in l for l in code)
       and any('apt-get update' in l for l in code))

    # ---------- CI workflow longevity and untested-code gates ----------
    wf = (REPO / '.github' / 'workflows' / 'deploy.yml').read_text(encoding='utf-8')
    ck('CI pins Python 3.12 via actions/setup-python',
       'actions/setup-python@' in wf and "python-version: '3.12'" in wf)
    ck('CI runs Node 24 and locked npm ci for layout tests',
       "node-version: '24'" in wf and 'npm ci --prefix website/tests/layout-deps' in wf)
    ck('CI advances pages-green tag only on tested main runs and resolves it on content deploys',
       'refs/tags/pages-green' in wf and 'mark-green:' in wf)
    ck('CI passes exact tested SHA to sync-vps, gates deploys to main, cleans up sync_key, and fails when VPS_SYNC_KEY is missing',
       'sync ${TARGET_SHA}' in wf and 'VPS_SYNC_KEY secret is missing' in wf
       and wf.count("github.ref == 'refs/heads/main'") >= 2
       and "trap 'rm -f sync_key known_hosts' EXIT" in wf
       and r'tools/golden_diff\.py' in wf
       and 'test_derivation.py archive' in wf)
    ck('CI fans out tests into parallel jobs with pip cache and gates deploy jobs on all of them',
       all(f'{j}:' in wf for j in ('test-unit', 'test-output', 'test-generator',
                                   'test-incremental', 'test-archivist-sec', 'test-archivist'))
       and "cache: 'pip'" in wf
       and wf.count('needs: [scope, test-unit, test-output, test-generator, test-incremental, test-archivist-sec, test-archivist]') == 3)
    ck('CI enforces built site size budget and reports failures to ops webhook',
       'size_mb' in wf and 'OPS_DISCORD_WEBHOOK_URL' in wf)
    ck('Dependabot keeps pinned GitHub Actions SHAs and layout deps fresh',
       (REPO / '.github' / 'dependabot.yml').is_file()
       and (REPO / 'tests' / 'layout-deps' / 'package-lock.json').is_file())

    # ---------- the generator's packages: hash-locked, installed, and checked ----------
    pip_lines = [l for l in code if re.search(r'\bpip3 install\b', l)]
    ck('the generator\'s packages are installed by the deploy', bool(pip_lines), str(pip_lines))
    ck('and a failed install is never silenced',
       not [l for l in pip_lines if '2>/dev/null' in l or '|| true' in l], str(pip_lines))
    ck('and packages are installed with --require-hashes from requirements-lock.txt',
       any('--require-hashes' in l and 'req_lock' in l for l in pip_lines), str(pip_lines))
    ck('pip itself is installed when the host has none',
       any('python3-pip' in l and 'apt-get install' in l for l in code))
    ck('and the generator\'s imports are checked as the service user, failing the deploy',
       any(l.strip().startswith('if ! as_archive_owner /usr/bin/python3 -c')
           and 'mdit_py_plugins' in l and 'waitress' in l
           for l in code) and 'deps_failed' in last, last)

    # ---------- backup, monitor, nginx, and systemd hardening ----------
    realip = (VPS / 'cloudflare-realip').read_text(encoding='utf-8')
    ck('cloudflare-realip validates CIDRs and rolls back on nginx -t failure',
       'set -euo pipefail' in realip and 'V4_RE=' in realip and 'V6_RE=' in realip
       and 'rolled back' in realip)
    backup = (VPS / 'ship-site-backups').read_text(encoding='utf-8')
    ck('ship-site-backups verifies bundles and tarballs and never silences tar with || true',
       'bundle verify' in backup and 'tar -tzf' in backup
       and '2>/dev/null || true' not in backup)
    ck('ship-site-backups uses flock, safe.directory, staged live-state, rclone timeouts, and ops alerts',
       'flock -n 9' in backup
       and 'safe.directory=/opt/archivist/archive' in backup
       and 'LIVE_ROOT=' in backup
       and 'pack.windowMemory=128m' in backup
       and 'timeout 1800 rclone copy' in backup
       and 'OPS_DISCORD_WEBHOOK_URL' in backup)
    disc_bak = (VPS / 'ship-discourse-backups').read_text(encoding='utf-8')
    ck('ship-discourse-backups uses flock, local dump check, rclone timeouts, and ops alerts',
       'flock -n 9' in disc_bak and 'discoursecrypt:' in disc_bak
       and 'timeout 1800 rclone copy' in disc_bak and 'OPS_DISCORD_WEBHOOK_URL' in disc_bak)
    monitor = (VPS / 'tar-health-monitor').read_text(encoding='utf-8')
    ck('tar-health-monitor checks disk, LE certs, AOP CA, archivist, Discourse, backups, and Pages drift',
       'cloudflare-aop.pem' in monitor and '/api/health' in monitor
       and '/srv/status' in monitor and 'sitecrypt:' in monitor
       and 'discoursecrypt:' in monitor and 'github-pages' in monitor
       and 'OPS_DISCORD_WEBHOOK_URL' in monitor)
    unit = (VPS / 'archivist.service').read_text(encoding='utf-8')
    ck('archivist.service enforces memory ceilings, OOM bias, TimeoutStopSec, capabilities, syscall filter, and ProtectSystem=strict',
       'MemoryHigh=1200M' in unit and 'MemoryMax=1800M' in unit
       and 'OOMScoreAdjust=200' in unit and 'TimeoutStopSec=90' in unit
       and 'ProtectSystem=strict' in unit and '/opt/archivist/state' in unit
       and 'CapabilityBoundingSet=' in unit and 'SystemCallFilter=@system-service' in unit)
    nginx_site = (REPO / 'infra' / 'nginx' / 'toolassisted.conf').read_text(encoding='utf-8')
    nginx_forum = (REPO / 'infra' / 'nginx' / 'forum.conf').read_text(encoding='utf-8')
    ck('both nginx vhosts serve ACME webroot on both ports 80 and 443',
       nginx_site.count('location ^~ /.well-known/acme-challenge/') == 2
       and nginx_site.count('root /var/www/certbot;') == 2
       and nginx_forum.count('location ^~ /.well-known/acme-challenge/') == 2
       and nginx_forum.count('root /var/www/certbot;') == 2)
    ck('forum.conf omits ipv6only=on footgun and disables buffering on /message-bus/',
       'ipv6only=on' not in nginx_forum
       and 'location /message-bus/' in nginx_forum
       and 'proxy_buffering off;' in nginx_forum)
    restore_doc = (VPS / 'RESTORE.md').read_text(encoding='utf-8')
    ck('RESTORE.md covers HTTP 526 Pages failover, topics_id_seq bump, failback, and AOP break-glass',
       'HTTP 526' in restore_doc and 'topics_id_seq' in restore_doc
       and 'Failback' in restore_doc and 'Break-Glass' in restore_doc)

    # ---------- a deploy cuts off no request it need not (issue 117) ----------
    joined = '\n'.join(code)
    early = re.search(
        r'if \[ "\$code_before" = "\$code_after" \] && \[ "\$last_synced" = "\$code_after" \] && systemctl is-active --quiet archivist; then'
        r'(.*?)\n^fi$', joined, re.S | re.M)
    ck('a run that brings no new code leaves the running service alone',
       bool(early) and re.search(r'^\s*exit\b', early.group(1), re.M)
       and 'systemctl' not in early.group(1).replace('systemctl is-active', ''),
       early.group(1) if early else 'no early exit')
    ck('nothing restarts the service outright', 'systemctl restart archivist' not in joined)
    stop_at = joined.find('systemctl stop archivist')
    start_at = joined.find('systemctl start archivist')
    cp_at = joined.find('cp archivist/*.py /opt/archivist/')
    resets = [m.start() for m in re.finditer(r'as_archive_owner git -C "\$archive" (reset|clean|fetch)', joined)]
    ck('archivist code and archive checkout are updated only between stop and start',
       stop_at > 0 and start_at > stop_at and stop_at < cp_at < start_at and resets
       and all(stop_at < r < start_at for r in resets), f'{stop_at} {cp_at} {resets} {start_at}')
    arch = (REPO / 'archivist' / 'archivist.py').read_text(encoding='utf-8')
    ck('the archivist drains the write in flight on a stop before it exits',
       'signal.signal(signal.SIGTERM, _drain_and_exit)' in arch
       and re.search(r'def _drain_and_exit\(.*?lock\.acquire\(timeout=.*?os\._exit\(0\)', arch, re.S))

    as_owner = shell_function(text, 'as_archive_owner')
    strays = shell_function(text, 'archive_strays')
    ck('the two functions that decide who touches the archive are there to test',
       bool(as_owner) and bool(strays))
    if not (as_owner and strays):
        print('---', len(failures), 'failures')
        sys.exit(1)

    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)
        stubs = td / 'bin'
        stubs.mkdir()
        # runuser, without the privilege: says how it was called, then runs
        # what it was given, so the command's own environment can be read
        (stubs / 'runuser').write_text(
            '#!/bin/bash\n'
            f'printf "%s\\n" "$@" > {td}/runuser.args\n'
            'while [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done\n'
            'shift\nexec "$@"\n')
        (stubs / 'getent').write_text(
            '#!/bin/bash\n'
            'if [ "$2" = archivist ]; then\n'
            '  echo "archivist:x:997:997::/var/lib/archivist:/usr/sbin/nologin"\n'
            'else\n  exit 2\nfi\n')
        for stub in stubs.iterdir():
            stub.chmod(0o755)

        def run(body, **env):
            called = td / 'runuser.args'
            if called.exists():
                called.unlink()
            # bash reads ~/.bashrc when its stdin is a socket, as a test
            # runner's can be: nothing of the kind, so stderr is the script's
            done = subprocess.run(
                [bash, '--norc', '--noprofile', '-c',
                 'set -euo pipefail\n' + as_owner + strays + body],
                capture_output=True, text=True, cwd=str(td), stdin=subprocess.DEVNULL,
                env=dict({'PATH': f'{stubs}:/usr/bin:/bin', 'HOME': '/root'}, **env))
            args = called.read_text().splitlines() if called.exists() else None
            return done, args

        # ---------- as the owner, when the owner is not root ----------
        done, args = run('archive_owner=archivist\n'
                         'as_archive_owner sh -c \'echo "home=$HOME"; echo "said=$1"\' _ "two words"\n')
        ck('a checkout that is not root\'s has its git run through runuser',
           args is not None and args[:3] == ['-u', 'archivist', '--'], str(args))
        ck('and the command arrives whole, arguments and all',
           'said=two words' in done.stdout, done.stdout + done.stderr)
        ck('with the owner\'s home, not root\'s, for git to read its configuration from',
           'home=/var/lib/archivist' in done.stdout, done.stdout + done.stderr)
        done, args = run('archive_owner=ghost\nas_archive_owner sh -c \'echo "home=$HOME"\'\n'
                         'echo "carried on"\n')
        ck('an owner with no account entry does not stop the deploy',
           done.returncode == 0 and 'carried on' in done.stdout, done.stdout + done.stderr)
        ck('and git is still kept out of root\'s home',
           'home=/nonexistent' in done.stdout, done.stdout + done.stderr)
        done, args = run('archive_owner=archivist\n'
                         'as_archive_owner sh -c "exit 7" || echo "rc=$?"\n')
        ck('a git that fails as the owner is a failure the script can see',
           'rc=7' in done.stdout, done.stdout + done.stderr)

        # ---------- as root, where the checkout is root's ----------
        done, args = run('archive_owner=root\nas_archive_owner echo "ran directly"\n'
                         'as_archive_owner sh -c "exit 3" || echo "rc=$?"\n')
        ck('a checkout that is root\'s is root\'s to pull, as it always was',
           args is None and 'ran directly' in done.stdout, f'{args} {done.stdout}{done.stderr}')
        ck('and its failures are seen the same way', 'rc=3' in done.stdout, done.stdout)

        # ---------- what the checkout holds that is not its owner's ----------
        import pwd
        me = pwd.getpwuid(os.getuid()).pw_name
        checkout = td / 'archive'
        (checkout / 'games' / 'wii' / 'some-game').mkdir(parents=True)
        (checkout / '.git').mkdir()
        for name in ('systems.json', 'games/wii/some-game/categories.json', '.git/index'):
            (checkout / name).write_text('{}\n')
        entries = sum(1 for _ in checkout.rglob('*')) + 1          # and the folder itself

        done, _ = run(f'archive={checkout}\narchive_owner={me}\n'
                      'archive_failed=0\narchive_strays || archive_failed=1\n'
                      'echo "failed=$archive_failed"\n')
        ck('a checkout that is all its owner\'s is reported as nothing at all',
           done.stdout.strip() == 'failed=0' and not done.stderr.strip(),
           done.stdout + done.stderr)

        other = somebody_else()
        ck('this machine has a second account to stand in for the service',
           other is not None)
        if other:
            done, _ = run(f'archive={checkout}\narchive_owner={other}\n'
                          'archive_failed=0\narchive_strays || archive_failed=1\n'
                          'echo "failed=$archive_failed"\n')
            ck('entries that are somebody else\'s fail the deploy without stopping it',
               done.returncode == 0 and done.stdout.strip() == 'failed=1',
               done.stdout + done.stderr)
            ck('and are counted', f'archive: {entries} entries' in done.stderr, done.stderr)
            ck('and named, so the operator sees which',
               'systems.json' in done.stderr and 'categories.json' in done.stderr, done.stderr)
            ck('and the line that puts it right is given, for that owner and that checkout',
               f'sudo chown -R {other}: {checkout}' in done.stderr, done.stderr)
            ck('on stderr, where a deploy log shows it as an error',
               'failed=1' == done.stdout.strip(), done.stdout)

            # a checkout with far more strays than anybody wants listed
            for i in range(40):
                (checkout / f'stray-{i:02d}.json').write_text('{}\n')
            done, _ = run(f'archive={checkout}\narchive_owner={other}\n'
                          'archive_strays || echo "failed"\n')
            listed = [l for l in done.stderr.splitlines() if l.startswith('  /')]
            ck('a long list is cut at ten and the rest is counted',
               len(listed) == 10 and f'and {entries + 40 - 10} more' in done.stderr,
               done.stderr[-400:])

        done, _ = run(f'archive={checkout}\narchive_owner=root\n'
                      'archive_strays && echo "nothing to say"\n')
        ck('a host whose checkout is root\'s has no strays to speak of',
           'nothing to say' in done.stdout and not done.stderr.strip(),
           done.stdout + done.stderr)
        done, _ = run(f'archive={td}/no-such-checkout\narchive_owner={me}\n'
                      'archive_strays && echo "nothing to say"\n')
        ck('a host with no archive checkout has none either',
           'nothing to say' in done.stdout, done.stdout + done.stderr)

    # ---------- functional test of tar-health-monitor ISO-8601 & 503 parsing ----------
    import datetime as _dt
    import http.server as _hs
    import json as _json
    import threading as _th
    import urllib.request as _ur

    hm_py = monitor.split("<<'PY'\n", 1)[1].split('\ncheck_disk()', 1)[0]
    hm_ns = {'__name__': 'tar_health_monitor_mod'}
    orig_argv = sys.argv[:]
    try:
        sys.argv = ['tar-health-monitor', '1', '0']
        exec(compile(hm_py, str(VPS / 'tar-health-monitor'), 'exec'), hm_ns)   # noqa: S102 — test harness
    finally:
        sys.argv = orig_argv

    state = {'status': 200, 'body': {'ok': True, 'serial': 10, 'sync': {}}}

    class _HealthHandler(_hs.BaseHTTPRequestHandler):
        def do_GET(self):
            payload = _json.dumps(state['body']).encode('utf-8')
            self.send_response(state['status'])
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    hsrv = _hs.ThreadingHTTPServer(('127.0.0.1', 0), _HealthHandler)
    hport = hsrv.server_address[1]
    _th.Thread(target=hsrv.serve_forever, daemon=True).start()
    orig_urlopen = _ur.urlopen

    def _redirect_urlopen(req, *a, **kw):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        if '127.0.0.1:8100' in url:
            req = _ur.Request(url.replace('127.0.0.1:8100', f'127.0.0.1:{hport}'),
                              headers=dict(req.header_items()) if hasattr(req, 'header_items') else {})
        return orig_urlopen(req, *a, **kw)

    try:
        hm_ns['urllib'].request.urlopen = _redirect_urlopen
        now_utc = _dt.datetime.now(_dt.timezone.utc)
        # 1. Recent ISO-8601 unpushed_since (5m ago) -> OK, must not raise ValueError
        hm_ns['notes'].clear()
        hm_ns['alerts'].clear()
        state['status'] = 200
        state['body'] = {
            'ok': True, 'serial': 11,
            'sync': {'unpushed_since': (now_utc - _dt.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')},
        }
        hm_ns['check_archivist']()
        ck('tar-health-monitor parses recent ISO-8601 unpushed_since without crashing',
           not hm_ns['alerts'] and any('healthy' in r for r in hm_ns['notes']),
           str(hm_ns['alerts'] or hm_ns['notes']))

        # 2. Stale ISO-8601 unpushed_since (2h ago) -> FAIL with minutes reported
        hm_ns['notes'].clear()
        hm_ns['alerts'].clear()
        state['body'] = {
            'ok': True, 'serial': 12,
            'sync': {'unpushed_since': (now_utc - _dt.timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%SZ')},
        }
        hm_ns['check_archivist']()
        ck('tar-health-monitor flags stale ISO-8601 unpushed_since (>30m)',
           len(hm_ns['alerts']) == 1 and 'unpushed archive commits' in hm_ns['alerts'][0],
           str(hm_ns['alerts']))

        # 3. HTTP 503 with JSON degraded reasons -> FAIL includes degraded details
        hm_ns['notes'].clear()
        hm_ns['alerts'].clear()
        state['status'] = 503
        state['body'] = {'ok': False, 'degraded': ['sitebuild thread dead']}
        hm_ns['check_archivist']()
        ck('tar-health-monitor surfaces degraded details from HTTP 503 /api/health',
           len(hm_ns['alerts']) == 1 and '503' in hm_ns['alerts'][0]
           and 'sitebuild thread dead' in hm_ns['alerts'][0],
           str(hm_ns['alerts']))
    finally:
        hm_ns['urllib'].request.urlopen = orig_urlopen
        hsrv.shutdown()

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
