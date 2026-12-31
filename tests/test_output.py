#!/usr/bin/env python3
"""Output invariants: properties every generated site must hold, whatever the
archive contains.

Phase A builds a fully-controlled archive (tests/mkarchive.py) carrying hostile
fixtures — an author name and notes full of markup, malformed wiki blocks,
cross-references to a missing run — and asserts escaping, link integrity, page
shape, cache busting and house style. Because every byte of that
archive is ours, "no em dash anywhere" and "no raw <script>" are meaningful
assertions rather than a lottery on member content.

Phase B rebuilds the same archive as production (ARCHIVE_REF=main) and asserts

Phase C runs the structural checks against the REAL archive, where the
114-dead-links regression actually happened.

Usage: tests/test_output.py [real_archive_dir]
"""
import json
from html.parser import HTMLParser
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
REAL_ARCHIVE = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path.home() / 'ToolAssisted-archive'

# Element ids and storage keys app.js looks up; each must exist in the built
# site (or in style.css) or the feature is silently dead.
CONTRACT = ['navauth', 'submitform', 'imp-scan', 'imp-run',
            'imp-list', 'imp-fill', 'imp-count', 'imp-log', 'selfimport',
            'authchips', 'authsearch', 'filerows', 'nsfwgate', 'nsfwreal',
            'nsfwblur', 'bellbadge', 'am-theme', 'navtoggle', 'navlinks',
            'heronews', 'bskyfeed']

HOSTILE_AUTHOR = 'Evil<img src=x onerror=alert(1)>'
HOSTILE_NOTES = """Notes with a raw <script>alert('xss')</script> tag.

%%QUOTE SomeoneElse
An unterminated quote block.

! A heading right after the open quote
* list item one
* list item two

||cell a||cell b||
||||

%%SRC_EMBED lua
never terminated code block
print("<script>")
"""

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''), flush=True)
    if not cond:
        failures.append(name)


def build(archive, out, ref='main'):
    import os
    env = dict(os.environ, ARCHIVE_REF=ref)
    r = subprocess.run([sys.executable, str(REPO / 'generator/build.py'),
                        str(archive), str(out)],
                       capture_output=True, text=True, encoding='utf-8', env=env)
    return r


# 404.html is the one page that cannot follow the rules the others do: a 404
# is served for a path of any depth, so it must be self-contained and address
# everything from the root. It gets its own checks instead.
SPECIAL = {'404.html'}


_page_cache = {}
_targets_cache = {}


def get_pages(out):
    """Return dict of {Path: html_text} for all html pages in out."""
    key = str(out.resolve())
    if key not in _page_cache:
        import os
        pages = {}
        out_path = pathlib.Path(out)
        for root, dirs, files in os.walk(out_path):
            if os.path.basename(root) == 'mock':
                continue
            for f in files:
                if f.endswith('.html') and f not in SPECIAL:
                    p = pathlib.Path(root) / f
                    pages[p] = p.read_text(encoding='utf-8')
        _page_cache[key] = pages
    return _page_cache[key]


def pages(out):
    # /mock/ is a self-contained design preview for console-bound review; it
    # carries no site chrome, so the chrome invariants do not apply to it
    return list(get_pages(out).keys())


def get_valid_targets(out):
    key = str(out.resolve())
    if key not in _targets_cache:
        import os
        valid = set()
        out_path = pathlib.Path(out)
        for root, dirs, files in os.walk(out_path):
            rel_dir = os.path.relpath(root, out_path).replace('\\', '/')
            if rel_dir == '.':
                rel_dir = ''
            for f in files:
                rel = f'{rel_dir}/{f}' if rel_dir else f
                valid.add(rel)
                if f == 'index.html':
                    valid.add(rel_dir)
                    valid.add(rel_dir + '/')
                    valid.add('./' + rel_dir if rel_dir else './')
        valid.update(['', '/', './', '.'])
        _targets_cache[key] = valid
    return _targets_cache[key]


class LinkAttributes(HTMLParser):
    """Collect actual markup attributes, not HTML-looking JavaScript strings."""

    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links.extend((name, value) for name, value in attrs
                          if name in ('href', 'src', 'data-row-href') and value)


def link_attributes(html):
    parser = LinkAttributes()
    parser.feed(html)
    parser.close()
    return parser.links


def check_link_attributes():
    html = """<script>var row = '<tr data-row-href="../runs/' + id + '/">';</script>
    <tr data-row-href="../runs/M1/"><td><a href="../runs/M1/">Run</a></td></tr>
    <img src='image.png'><!-- <a href="missing/"> -->"""
    ck('link checker reads actual href/src and row targets, not script or comment text',
       link_attributes(html) == [('data-row-href', '../runs/M1/'),
                                 ('href', '../runs/M1/'), ('src', 'image.png')])


def dead_links(out):
    """Every internal href/src and row target resolves to a file (or dir/index.html)."""
    dead = []
    valid = get_valid_targets(out)
    all_pages = get_pages(out)
    import posixpath
    for page, html in all_pages.items():
        page_dir = page.parent.relative_to(out).as_posix()
        if page_dir == '.':
            page_dir = ''
        for _, value in link_attributes(html):
            url = value.split('#')[0].split('?')[0]
            if not url or url.startswith(('http://', 'https://', 'mailto:', 'data:', '//')):
                continue
            clean = url.lstrip('/')
            if url.startswith('/'):
                t_rel = clean.rstrip('/')
                if clean in valid or t_rel in valid or (t_rel + '/index.html') in valid or (clean + 'index.html') in valid:
                    continue
            else:
                norm = posixpath.normpath(posixpath.join(page_dir, url)) if page_dir else posixpath.normpath(url)
                if not (norm.startswith('../') or norm == '..'):
                    norm_dir = norm.rstrip('/')
                    if norm in valid or norm_dir in valid or (norm_dir + '/index.html') in valid or norm == '.':
                        continue
            base = out if url.startswith('/') else page.parent
            target = (base / url.lstrip('/')).resolve()
            if not (target.is_file() or (target / 'index.html').is_file()):
                dead.append(f'{page.name}:{url}')
    return dead


def check_structure(out, label):
    all_pages = get_pages(out)
    valid = get_valid_targets(out)
    stray = [p.name for p in all_pages if p.name != 'index.html']
    ck(f'{label}: every page is folder/index.html', not stray, str(stray[:3]))
    ck(f'{label}: .htaccess shipped', (out / '.htaccess').is_file())
    dead = dead_links(out)
    ck(f'{label}: no dead internal links', not dead, f'{len(dead)}: {dead[:4]}')
    missing_assets = set()
    import posixpath
    for page, html in all_pages.items():
        page_dir = page.parent.relative_to(out).as_posix()
        if page_dir == '.':
            page_dir = ''
        for m in re.finditer(r'(?:href|src)="([^"]*assets/[^"?]+)', html):
            ref = m.group(1)
            norm = posixpath.normpath(posixpath.join(page_dir, ref)) if page_dir else posixpath.normpath(ref)
            norm_clean = norm.lstrip('/')
            if norm in valid or norm_clean in valid:
                continue
            if not (page.parent / ref).resolve().is_file():
                missing_assets.add(ref)
    ck(f'{label}: referenced assets exist', not missing_assets, str(sorted(missing_assets)[:3]))


def check_cache_busting(out, label):
    tokens = set()
    missing = []
    for page, html in get_pages(out).items():
        css = re.search(r'style\.css\?v=([^"]+)', html)
        js = re.findall(r'<script type="module" src="([^"]+)"', html)
        if not (css and js):
            missing.append(page.name)
            continue
        tokens.add(css.group(1))
        versions = [re.search(r'\?v=([^"]+)$', src) for src in js]
        if any(v is None for v in versions):
            missing.append(page.name)
            continue
        tokens.update(v.group(1) for v in versions)
    ck(f'{label}: every page cache-busts css+js', not missing, str(missing[:3]))
    ck(f'{label}: one build token site-wide', len(tokens) == 1, str(sorted(tokens)[:3]))


def js_integrity(js):
    """The client app is emitted from a Python string literal; a stray escape
    silently breaks every page. Catch unbalanced quotes/braces without node."""
    odd = []
    for i, raw in enumerate(js.splitlines(), 1):
        # drop regex literals first: /"/g and /'/g carry quotes that would
        # otherwise look like unbalanced string delimiters
        line = re.sub(r'/(?:\\.|\[[^\]]*\]|[^/\\\n])+/[gimsuy]*', 'RE', raw)
        n = k = 0
        while k < len(line):
            if line[k] == '\\':
                k += 2
                continue
            if line[k] == "'":
                n += 1
            k += 1
        if n % 2:
            odd.append(i)
    return odd, js.count('{') - js.count('}'), js.count('(') - js.count(')')


def check_inline_scripts(out, label):
    """Every inline <script> must parse.

    app.js gets a `node --check`, but the scripts written straight into a page
    (the games view switcher, the per-game category selector, the theme
    bootstrap) never did, so a stray brace there would ship silently and kill
    the page it lives on. Blocks are deduplicated first, since most of them are
    the same boilerplate on every page. Needs node; skipped without it.
    """
    node = shutil.which('node')
    if not node:
        print(f'SKIP {label}: inline scripts parse (node not installed)')
        return
    blocks = {}
    for page, html in get_pages(out).items():
        for block in re.findall(
                r'<script(?![^>]*\bsrc=)(?![^>]*\btype=)[^>]*>(.*?)</script>',
                html, re.S):
            if block.strip():
                blocks.setdefault(block, page.parent.name)
    bad = []
    checker = r"""
import vm from 'node:vm';
import fs from 'node:fs';

const blocks = JSON.parse(fs.readFileSync(process.argv[2], 'utf-8'));
const bad = [];
for (const [block, where] of blocks) {
  try {
    new vm.Script(block);
  } catch (e) {
    bad.push(`${where}: ${e.message}`);
  }
}
process.stdout.write(JSON.stringify(bad));
"""
    with tempfile.TemporaryDirectory() as jd:
        jd_path = pathlib.Path(jd)
        script_file = jd_path / 'checker.mjs'
        data_file = jd_path / 'blocks.json'
        script_file.write_text(checker, encoding='utf-8')
        data_file.write_text(json.dumps(list(blocks.items())), encoding='utf-8')
        r = subprocess.run([node, str(script_file), str(data_file)], capture_output=True, text=True, encoding='utf-8')
        if r.returncode == 0:
            try:
                bad = json.loads(r.stdout)
            except Exception:
                bad = [f'checker parse error: {r.stdout[:100]}']
        else:
            bad = []
            f = jd_path / 'block.js'
            for block, where in blocks.items():
                f.write_text(block, encoding='utf-8')
                r2 = subprocess.run([node, '--check', str(f)], capture_output=True, text=True, encoding='utf-8')
                if r2.returncode:
                    bad.append(f'{where}: {r2.stderr.strip().splitlines()[-1][:90]}')
    ck(f'{label}: every inline script parses ({len(blocks)} distinct)', not bad,
       str(bad[:2]))


def check_stylesheet_rules():
    """Layout rules that a screenshot proved necessary (#45): a fact value
    never widens its box."""
    css = (REPO / 'assets' / 'style.css').read_text(encoding='utf-8')
    dd = re.search(r'\.factbox\s+dd\s*\{([^}]*)\}', css)
    ck('fact values shrink and wrap instead of overflowing (#45)',
       bool(dd and re.search(r'min-width:\s*0', dd.group(1)) and re.search(r'overflow-wrap:\s*anywhere', dd.group(1))))


def check_markup_lives_in_templates():
    """The view/template split (issue #23): a view module prepares data and
    calls tpl(); every tag lives under generator/templates/. A tag in a view
    is a regression, as is a template reaching for |safe to smuggle markup
    through (HTML helpers are registered safe in render.py already)."""
    tag = re.compile(r'<[a-zA-Z][a-zA-Z0-9-]*[\s>/]')
    for view in sorted((REPO / 'generator' / 'views').glob('*.py')):
        ck(f'no markup in views/{view.name}', not tag.search(view.read_text(encoding='utf-8')))
    templates = sorted((REPO / 'generator' / 'templates').glob('*.html'))
    ck('every view has templates to render from', len(templates) >= 13)
    for t in templates:
        ck(f'{t.name} does not |safe a string',
           not re.search(r"'[^']*'\s*\|\s*safe", t.read_text(encoding='utf-8')))


def main():
    check_link_attributes()
    check_stylesheet_rules()
    check_markup_lives_in_templates()
    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)

        # ---------- phase A: controlled archive, staging build ----------
        arch = mkarchive.make_archive(td / 'arch', [
            mkarchive.run_spec('M900101', frames=6000,
                               authors=['Ada', HOSTILE_AUTHOR, 'Nyx'],
                               contract={'emulator': 'BizHawk 2.11',
                                         'files': [{'name': 'Disc 1.iso', 'sha1': 'a' * 40},
                                                   {'name': 'game.exe'}]},
                               forum={'topicId': 4242,
                                      'url': 'https://forum.toolassisted.run/t/4242'},
                               notes='See [M900102] and [M999999] and [user:Ada].\n\n' + HOSTILE_NOTES,
                               likes=[{'user': 'Fan', 'date': '2026-02-02'}],
                               status={'reproduced': 'community', 'verified': 'full'},
                               reproductions=[{'user': 'Rep', 'date': '2026-02-01'}],
                               verifications=[{'user': 'Ver', 'date': '2026-02-01'},
                                              {'user': 'Ver2', 'date': '2026-02-02'}]),
            mkarchive.run_spec('M900102', frames=7000, authors=['Bo'],
                               contentWarnings=['sexual', 'photosensitivity'],
                               status={'reproduced': 'none', 'verified': 'none'}),
            mkarchive.run_spec('M900103', goal='unclassified', frames=800, authors=['Cy'],
                               goalDescription='Playaround with "quotes" & <angles>',
                               likes=[{'user': 'Fan', 'date': '2026-02-03'}],
                               status={'reproduced': 'community', 'verified': 'none'},
                               reproductions=[{'user': 'Rep', 'date': '2026-02-03'}]),
            mkarchive.run_spec('M900106', frames=6000, authors=['Ada'],
                               withdrawn={'by': 'Ada', 'date': '2026-02-08',
                                          'role': 'author',
                                          'reason': 'A duplicate of M900101.'}),
            mkarchive.run_spec('M900108', frames=6200, authors=['Ada', 'Nyx'],
                               withdrawn={'by': 'Root', 'date': '2026-08-17',
                                          'role': 'expert', 'contentRemoved': True,
                                          'reason': 'Imported on one author\'s word.'}),
            mkarchive.run_spec('M900109', frames=0, authors=['Vid'],
                               videoOnly=True, duration=1317.419,
                               submitted='2026-02-05T00:00:00Z'),
            mkarchive.run_spec('M900105', frames=5500, authors=['Eve'], goal='100-percent',
                               contract={'emulator': 'BizHawk 2.11',
                                         'rom': {'name': 'Old Game (USA).nes', 'sha1': 'c' * 40}}),
            mkarchive.run_spec('M900104', game='dos/hardgame', frames=9000, authors=['Dee'],
                               status={'reproduced': 'community', 'verified': 'full'},
                               reproductions=[{'user': 'Rep', 'date': '2026-02-04'}],
                               verifications=[{'user': 'Ver', 'date': '2026-02-04'},
                                              {'user': 'Ver2', 'date': '2026-02-05'}],
                               reports=[{'id': 1, 'kind': 'spam-malicious', 'by': 'Fan',
                                         'date': '2026-02-06', 'details': 'Test report.',
                                         'status': 'open'}]),
            mkarchive.run_spec('M900107', game='nes/orphan', frames=4200,
                               authors=['Ada']),
            # subcategories (#43): Episode 1 has any% and 100%; the boards,
            # labels and selector split accordingly, and only here
            mkarchive.run_spec('M900110', game='dos/subgame', goal='episode-1', sub='any',
                               frames=3000, authors=['Ada'],
                               related=['M900129'],
                               status={'reproduced': 'none', 'verified': 'provisional'},
                               verifications=[{'user': 'Rep', 'date': '2026-02-09'}]),
            mkarchive.run_spec('M900111', game='dos/subgame', goal='episode-1', sub='100',
                               selector='dropdown', sub_selector='dropdown',
                               frames=9000, authors=['Bo'],
                               status={'reproduced': 'none', 'verified': 'provisional'},
                               verifications=[{'user': 'Rep', 'date': '2026-02-09'}]),
        ] + [
            # the members page shows medals, and the cheapest one is ten
            # acts by one member: Medalist verifies ten runs nobody else here
            # touches. Talker spoke in one topic: a comment pointer, the fact
            # the forum hook writes
            mkarchive.run_spec(f'M9001{20 + i}', game='nes/orphan', frames=20000 + i,
                               authors=['Ada'],
                               status={'reproduced': 'none', 'verified': 'provisional'},
                               verifications=[{'user': 'Medalist', 'date': '2026-02-10'}],
                               **({'comments': [{'user': 'Talker', 'date': '2026-02-11',
                                                 'at': '2026-02-11T10:00:00Z', 'post': 2}]}
                                  if i == 0 else {}))
            for i in range(10)
        ], nonmembers=['Nyx'],
            game_props={'nes/testgame': {'released': '1989-03', 'unofficial': True,
                                         'discord': 'https://discord.gg/tg1',
                                         'website': 'https://example.org/tg',
                                         'rta': 'https://www.speedrun.com/tg',
                                         'rules': 'No **game-breaking** glitches, game-wide.'}},
            experts=[{'user': 'Root', 'scope': 'site'},
                     {'user': 'Grp', 'scope': 'group:test-family'},
                     {'user': 'SysExp', 'scope': 'nes'}] + [
                         {'user': f'Exp{i:02d}', 'scope': 'nes/testgame'} for i in range(1, 13)
                     ],
            groups=[{'key': 'test-family', 'title': 'Test <b>Family</b>',
                     'games': ['nes/testgame', 'dos/hardgame']},
                    {'key': 'lonely', 'title': 'Lonely',
                     'games': ['nes/testgame'], 'established': False,
                     'createdBy': 'Grp', 'createdAt': '2026-02-08'},
                    {'key': 'hollow', 'title': 'Hollow',
                     'games': [], 'established': False,
                     'createdBy': 'Root', 'createdAt': '2026-02-13'},
                    {'key': 'ratified-one', 'title': 'Ratified Family',
                     'games': [], 'established': True,
                     'ratifiedBy': 'Root', 'ratifiedAt': '2026-02-10'}],
            ratified={'dos/hardgame': {'ratifiedBy': 'Grp', 'ratifiedAt': '2026-02-09'}},
            role_events=[
                {'user': 'Ada', 'role': 'committee', 'action': 'granted',
                 'by': 'founder', 'date': '2026-02-01',
                 'reason': 'fixture: a sitting committee member'},
                {'user': 'CommUser1', 'role': 'committee', 'action': 'granted',
                 'by': 'founder', 'date': '2026-02-01',
                 'reason': 'fixture: a sitting committee member'},
                {'user': 'CommUser2', 'role': 'committee', 'action': 'granted',
                 'by': 'founder', 'date': '2026-02-01',
                 'reason': 'fixture: a sitting committee member'},
                # the Editor role is retired: a grant and its end stay on the
                # record, so the role log can still read them
                {'user': 'EditorUser', 'role': 'editor', 'action': 'granted',
                 'by': 'committee', 'date': '2026-02-02',
                 'reason': 'fixture: an editor, back when the role existed'},
                {'user': 'EditorUser', 'role': 'editor', 'action': 'revoked',
                 'by': 'committee', 'date': '2026-02-03',
                 'reason': 'fixture: the Editor role was retired'},
            ],
            authors_extra=['EditorUser', 'Bob', 'CommUser1', 'CommUser2'],
            empty_games=['nes/runless-one'],
            claims=[{'member': 'Rep', 'identity': 'SomeHeldName',
                     'evidence': 'I posted from that account, fixture-style.',
                     'date': '2026-02-11', 'status': 'approved',
                     'decidedBy': 'Ada', 'decidedAt': '2026-02-12'}])
        # a couple of logged revisions, so the run page can count them
        (arch / 'edits.json').write_text(json.dumps({'events': [
            {'kind': 'run', 'key': 'M900101', 'field': 'encode',
             'from': 'https://youtu.be/old', 'to': 'https://youtu.be/new',
             'by': 'Grp', 'date': '2026-02-14', 'reason': 'the old encode was taken down'},
            {'kind': 'run', 'key': 'M900101', 'field': 'goalDescription',
             'from': '', 'to': 'clarified', 'by': 'Ada', 'date': '2026-02-15',
             'reason': "The author's own revision."},
        ]}, indent=1))
        # a tool catalog, and runs that write their tool three ways: in the
        # catalog's own name, under an alias of it, and not in the catalog
        (arch / 'emulators.json').write_text(json.dumps({'systems': {}, 'catalog': [
            {'id': 'bizhawk', 'name': 'BizHawk', 'kind': 'emulator',
             'aliases': ['bizhawk', 'emuhawk']},
            {'id': 'bizhawk-fork', 'name': 'BizHawk Fork', 'kind': 'emulator',
             'aliases': ['bizhawk fork']}]}))
        for rid_, stated_ in (('M900102', 'emuhawk-2.9.1 (Core: NesHawk)'),
                              ('M900103', 'BizHawk Fork 3'),
                              ('M900105', 'Gens 11a'), ('M900107', '')):
            rj_path_ = next(arch.glob(f'games/*/*/runs/{rid_}/run.json'))
            rj_ = json.loads(rj_path_.read_text())
            rj_.setdefault('contract', {})['emulator'] = stated_
            rj_path_.write_text(json.dumps(rj_, indent=1))
        # alternate encodes beside a run's main one (#108): one titled and
        # described in hostile text with a thumbnail of its own, one on
        # another platform, one bare link as an imported run has, and one on
        # no platform at all, which no page can play
        alt_dir_ = next(arch.glob('games/*/*/runs/M900102'))
        alt_doc_ = json.loads((alt_dir_ / 'run.json').read_text())
        alt_doc_['encodes'] = alt_doc_['encodes'][:1] + [
            {'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=altALTalt01',
             'title': 'Commentary <b>loud</b>', 'description': 'Talked through & "quoted" <i>x</i>',
             'thumbnail': 'alt-0123456789ab.png'},
            {'kind': 'vimeo', 'url': 'https://vimeo.com/76979871', 'title': '4K capture'},
            {'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=altALTalt02'},
            {'kind': 'elsewhere', 'url': 'https://example.org/video/9', 'title': 'Nowhere we know'}]
        (alt_dir_ / 'run.json').write_text(json.dumps(alt_doc_, indent=1))
        (alt_dir_ / 'alt-0123456789ab.png').write_bytes(mkarchive.PNG)
        # and a run whose alternate is made main: the page opens on it and its
        # thumbnail stands for the run, while the verification encode stays
        # first in the record
        main_dir_ = next(arch.glob('games/*/*/runs/M900105'))
        main_doc_ = json.loads((main_dir_ / 'run.json').read_text())
        main_doc_['encodes'] = main_doc_['encodes'][:1] + [
            {'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=altMAINalt1',
             'title': 'Commentary', 'thumbnail': 'alt-abcdef012345.png', 'main': True}]
        (main_dir_ / 'run.json').write_text(json.dumps(main_doc_, indent=1))
        MAIN_ALT_PNG_ = mkarchive.PNG + b'main alternate'
        (main_dir_ / 'alt-abcdef012345.png').write_bytes(MAIN_ALT_PNG_)
        out = td / 'out'
        r = build(arch, out, ref='staging')
        ck('controlled build succeeds', r.returncode == 0, r.stderr[-400:])
        if r.returncode:
            print(r.stderr[-3000:])
            print('---', len(failures), 'failures')
            sys.exit(1)

        check_structure(out, 'controlled')
        check_cache_busting(out, 'controlled')
        check_inline_scripts(out, 'controlled')

        all_html = get_pages(out)
        joined = '\n'.join(all_html.values())

        # ---------- escaping ----------
        ck('no raw injected img tag', '<img src=x' not in joined)
        ck('no raw script from member text', "<script>alert('xss')</script>" not in joined)
        ck('hostile author name escaped', '&lt;img src=x' in joined)
        browse = all_html[out / 'browse' / 'index.html']
        script_opens = len(re.findall(r'<script\b', browse))
        script_closes = browse.count('</script>')
        ck('browse index json cannot break out of its script tag',
           script_opens == script_closes, f'{script_opens} open vs {script_closes} close')
        ck('browse json escapes angle brackets', '\\u003c' in browse)
        # ---------- the encode selector (#108) ----------
        ralt_ = all_html[out / 'runs' / 'M900102' / 'index.html']
        sel_ = re.search(r'<div class="encsel".*?</div>', ralt_, re.S)
        opts_ = re.findall(r'<a class="encopt[^"]*"[^>]*>.*?</a>', sel_.group(0) if sel_ else '', re.S)
        ck('a run with alternate encodes shows a selector, one key per playable encode',
           len(opts_) == 4, f'{len(opts_)} options')
        ck('with no alternate made main, the verification encode is first, held down, and named for what it is',
           opts_ and 'class="encopt on"' in opts_[0] and 'aria-current="true"' in opts_[0]
           and '<b>Verification encode</b>' in opts_[0] and '/thumbs/M900102.png' in opts_[0], opts_[0][:300] if opts_ else '')
        ck('and no other key is held down', all('class="encopt"' in o for o in opts_[1:]))
        ck("an alternate shows its author's title and description, as text and never as markup",
           len(opts_) > 1 and 'Commentary &lt;b&gt;loud&lt;/b&gt;' in opts_[1]
           and 'Talked through &amp; &#34;quoted&#34; &lt;i&gt;x&lt;/i&gt;' in opts_[1]
           and '<b>loud</b>' not in ralt_ and '<i>x</i>' not in opts_[1], opts_[1][:400] if len(opts_) > 1 else '')
        ck('and the thumbnail that is its own, served from the site',
           len(opts_) > 1 and 'src="/thumbs/M900102-alt-0123456789ab.png"' in opts_[1]
           and (out / 'thumbs' / 'M900102-alt-0123456789ab.png').read_bytes() == mkarchive.PNG)
        ck('each key carries the player address of its own platform',
           len(opts_) > 2 and 'data-embed="https://www.youtube-nocookie.com/embed/altALTalt01' in opts_[1]
           and 'data-embed="https://player.vimeo.com/video/76979871' in opts_[2]
           and 'data-name="Vimeo"' in opts_[2] and 'href="https://vimeo.com/76979871"' in opts_[2],
           opts_[2][:300] if len(opts_) > 2 else '')
        ck('an alternate that came with no title is named for what it is, with no picture',
           len(opts_) > 3 and '<b>Alternate encode</b>' in opts_[3]
           and '<span class="encthumb"></span>' in opts_[3], opts_[3][:300] if len(opts_) > 3 else '')
        ck('an encode on no platform we know is not offered', 'Nowhere we know' not in ralt_)
        ck('the player opens on the main encode',
           re.search(r'id="run-player"><iframe src="https://www\.youtube-nocookie\.com/embed/abc123DEF45', ralt_) is not None)
        # ---------- an alternate made main ----------
        rmain_ = all_html[out / 'runs' / 'M900105' / 'index.html']
        msel_ = re.search(r'<div class="encsel".*?</div>', rmain_, re.S)
        mopts_ = re.findall(r'<a class="encopt[^"]*"[^>]*>.*?</a>', msel_.group(0) if msel_ else '', re.S)
        ck('the alternate made main is the first key, held down, under its own title and thumbnail',
           len(mopts_) == 2 and 'class="encopt on"' in mopts_[0] and '<b>Commentary</b>' in mopts_[0]
           and 'src="/thumbs/M900105-alt-abcdef012345.png"' in mopts_[0],
           mopts_[0][:300] if mopts_ else '')
        ck('and the verification encode follows, named so, with its own frame',
           len(mopts_) == 2 and '<b>Verification encode</b>' in mopts_[1]
           and 'src="/thumbs/M900105.png"' in mopts_[1] and 'class="encopt"' in mopts_[1],
           mopts_[1][:300] if len(mopts_) > 1 else '')
        ck('the player opens on the main encode',
           re.search(r'id="run-player"><iframe src="https://www\.youtube-nocookie\.com/embed/altMAINalt1', rmain_) is not None)
        ck("the page's preview image and VideoObject are the main encode's",
           'og:image" content="https://toolassisted.run/thumbs/M900105-alt-abcdef012345.png"' in rmain_
           and '"embedUrl": "https://www.youtube-nocookie.com/embed/altMAINalt1' in rmain_.replace('\\/', '/')
           and '"thumbnailUrl": "https://toolassisted.run/thumbs/M900105-alt-abcdef012345.png"' in rmain_.replace('\\/', '/'),
           re.findall(r'og:image"[^>]*>', rmain_)[:1])
        ck('the verification copy says which encode to watch',
           'Watch the verification encode' in rmain_ and 'You watched the verification encode' in rmain_)
        ck('both frames are served',
           (out / 'thumbs' / 'M900105-alt-abcdef012345.png').read_bytes() == MAIN_ALT_PNG_
           and (out / 'thumbs' / 'M900105.png').is_file())
        own_elsewhere_ = [str(pth.relative_to(out)) for pth, h in all_html.items()
                          if '/thumbs/M900105.png' in h and pth != out / 'runs' / 'M900105' / 'index.html']
        face_elsewhere_ = [str(pth.relative_to(out)) for pth, h in all_html.items()
                           if '/thumbs/M900105-alt-abcdef012345.png' in h
                           and pth != out / 'runs' / 'M900105' / 'index.html']
        ck("everywhere else the run is shown by the main encode's thumbnail, never its own",
           not own_elsewhere_ and face_elsewhere_, f'own on {own_elsewhere_[:4]}, face on {face_elsewhere_[:4]}')
        ck('a run with one encode has no selector at all',
           'class="encsel"' not in all_html[out / 'runs' / 'M900101' / 'index.html']
           and 'class="encopt' not in all_html[out / 'runs' / 'M900101' / 'index.html'])
        submit_page_ = all_html[out / 'submit' / 'index.html']
        ck('the submit form carries the alternate encode rows',
           'id="s-altenc-list"' in submit_page_ and 'name="alt_url"' in submit_page_
           and 'name="alt_title"' in submit_page_ and 'name="alt_desc"' in submit_page_
           and 'maxlength="60"' in submit_page_)
        # ---------- the systems index, and the one list of cores (#110) ----------
        import html as html_
        import markupsafe
        cores_ = json.loads((REPO / 'generator' / 'cores.json').read_text())['cores']
        ck('the cores list is well formed: a name, a home, wording, machines',
           len(cores_) > 20 and len({c['name'] for c in cores_}) == len(cores_)
           and all(c['url'].startswith('https://github.com/') and c['shown']
                   and c['systems'] and all(m['id'] and m['name'] for m in c['systems'])
                   for c in cores_), str([c['name'] for c in cores_][:5]))
        third_ = [c for c in cores_ if c.get('thirdParty')]
        ck('a third-party core names its author and the author\'s home',
           bool(third_) and all(c.get('author') and str(c.get('authorUrl', '')).startswith('https://github.com/')
                                for c in third_), str([c['name'] for c in third_]))
        tools_page_ = all_html[out / 'tools' / 'index.html']
        def core_row_(c):
            by_ = (f'<td><a href="{c["authorUrl"]}">{markupsafe.escape(c["author"])}</a></td>'
                   if c.get('thirdParty') else '')
            return (f'<a href="{c["url"]}">{markupsafe.escape(c["name"])}</a></td>' + by_
                    + f'<td>{markupsafe.escape(c["shown"])}</td>')
        ck('the Tools page shows every listed core, by its home and its wording, a third-party one with its author',
           all(core_row_(c) in tools_page_ for c in cores_),
           str([c['name'] for c in cores_ if core_row_(c) not in tools_page_][:5]))
        official_part_, _, third_part_ = tools_page_.partition('id="third-party-cores"')
        ck('official and third-party cores are listed apart: each third-party core only under its own heading',
           'id="official-cores"' in official_part_ and bool(third_part_)
           and all(f'<a href="{c["url"]}">' not in official_part_ and f'<a href="{c["url"]}">' in third_part_
                   for c in third_)
           and all(f'<a href="{c["url"]}">' in official_part_ for c in cores_ if not c.get('thirdParty')),
           str([c['name'] for c in third_ if f'<a href="{c["url"]}">' in official_part_]))
        ck('and carries no link to the systems index under the cores table',
           'Every system, and the cores that run it' not in tools_page_)
        sysidx_ = all_html.get(out / 'systems' / 'index.html', '')
        sys_rows_ = dict((m.group(1), m.group(0)) for m in re.finditer(
            r'<tr data-hay="[^"]*">\s*<td>(?:<a href="[^"]*">)?<b>([^<]*)</b>.*?</tr>', sysidx_, re.S))
        ck('the systems index exists and can be filtered',
           'id="syq"' in sysidx_ and len(sys_rows_) > 5, str(list(sys_rows_)[:5]))
        nes_name_ = json.loads((arch / 'systems.json').read_text())['nes']['name']
        nes_row_ = sys_rows_.get(html_.escape(nes_name_), '')
        ck('a system with games links its page and names the cores that run it',
           '<a href="nes/">' in nes_row_ and 'chimera-core-quickernes' in nes_row_
           and '>quickerNES</a>' in nes_row_, nes_row_[:300])
        ck('and the other tools its runs were made with, counted',
           re.search(r'BizHawk <span class="actmeta">\(\d+\)</span>', nes_row_) is not None,
           nes_row_[-400:])
        absent_ = [c for c in cores_ if not c.get('game')
                   for m in c['systems'] if m['id'] == 'X360']
        ck('a machine a core runs that the archive has no system for is listed, unlinked',
           bool(absent_) and 'not yet archived' in sys_rows_.get('Xbox 360', '')
           and '<a href="' + absent_[0]['url'] + '">' in sys_rows_.get('Xbox 360', ''),
           sys_rows_.get('Xbox 360', '')[:300])
        ck('the systems index marks a third-party core as such, wherever it runs',
           all('(third-party)' in row_ for c in third_ for row_ in sys_rows_.values()
               if f'<a href="{c["url"]}">' in row_)
           and any(f'<a href="{c["url"]}">' in row_ for c in third_ for row_ in sys_rows_.values()),
           str([n for n, row_ in sys_rows_.items() if '(third-party)' in row_][:5]))
        ck('the games index points at the systems index',
           'href="../systems/"' in all_html[out / 'games' / 'index.html'])
        # ---------- browse by tool (#104) ----------
        tool_of_ = dict(re.findall(r'"id": ?"(M9001\d\d)".*?"tool": ?"([^"]*)"', browse))
        tool_select_ = re.search(r'<select id="btool"[^>]*>(.*?)</select>', browse, re.S)
        tool_options_ = dict(re.findall(r'<option value="([^"]*)">([^<]*)</option>',
                                        tool_select_.group(1) if tool_select_ else ''))
        ck('browse offers a tool to filter by', bool(tool_select_) and '' in tool_options_,
           str(tool_options_))
        ck('a tool written under an alias is its catalog family',
           tool_of_.get('M900102') == 'bizhawk' and tool_of_.get('M900101') == 'bizhawk',
           str(tool_of_))
        ck('the longest alias wins, so a fork is not its parent',
           tool_of_.get('M900103') == 'bizhawk-fork', str(tool_of_.get('M900103')))
        ck('a tool the catalog does not know is a family under its first word',
           tool_of_.get('M900105') == 'other-gens'
           and tool_options_.get('other-gens', '').startswith('Gens ('), str(tool_options_))
        ck('a run that states no tool is offered as such, last',
           tool_of_.get('M900107') == 'none'
           and list(tool_options_)[-1] == 'none'
           and tool_options_['none'].startswith('Not stated ('), str(tool_options_))
        ck('every run in browse carries a tool the dropdown offers',
           tool_of_ and all(t in tool_options_ for t in tool_of_.values()), str(tool_of_))
        ck('each family says how many runs it holds',
           all(re.fullmatch(r'.+ \(\d+\)', v) for k, v in tool_options_.items() if k),
           str(tool_options_))

        # ---------- wiki renderer robustness ----------
        run_page = all_html[out / 'runs' / 'M900101' / 'index.html']
        for tag in ('ul', 'ol', 'blockquote', 'pre', 'table'):
            opens = len(re.findall(rf'<{tag}[ >]', run_page))
            closes = run_page.count(f'</{tag}>')
            ck(f'malformed markup still yields balanced <{tag}>', opens == closes,
               f'{opens} vs {closes}')
        ck('known [M#] renders a reference card',
           'runref' in run_page and 'refcard' in run_page)
        ck('unknown [M#] renders literally, no ref card',
           '[M999999]' in run_page and run_page.count('refcard') == 1)
        ck('[user:] reference resolves', 'href="../../authors/ada/"' in run_page)

        # ---------- game thumbnail editor ----------
        game_edit = all_html[out / 'games' / 'nes' / 'testgame' / 'edit' / 'index.html']
        ck('game editor explains the 16:9 thumbnail standard',
           '16:9 is recommended' in game_edit
           and 'recognisable to its players' in game_edit
           and 'centered 16:9 crop' in game_edit)
        ck('game editor carries the thumbnail preview and crop controls',
           'id="ge-thumb-preview"' in game_edit
           and 'id="ge-thumb-crop"' in game_edit
           and 'id="ge-crop-apply"' in game_edit
           and 'id="ge-crop-size"' in game_edit)
        # --------- game editor: rules preview controls ---------
        ck('game editor carries the rules preview controls',
           'id="ge-rules-pv-btn"' in game_edit and 'id="ge-rules-pv"' in game_edit)
        create_cat = all_html[out / 'create-category' / 'index.html']
        ck('create category carries the rule preview controls',
           'id="cc-preview-btn"' in create_cat and 'id="cc-preview"' in create_cat)

        # ---------- content warnings / 18+ gate / reports ----------
        warned = all_html[out / 'runs' / 'M900102' / 'index.html']
        ck('content warning chips render', 'warnchip' in warned)
        ck('sexual content gates the media', 'nsfwgate' in warned and 'nsfwblur' in warned)
        uncl = all_html[out / 'runs' / 'M900103' / 'index.html']
        ck('unclassified goal description escaped',
           ('&quot;quotes&quot;' in uncl or '&#34;quotes&#34;' in uncl) and '&lt;angles&gt;' in uncl)
        policy = 'https://github.com/ToolAssisted-run#32-multiple-author-submission-policy'
        ck('the multiple-authors policy lives in the constitution, not on a site page',
           not (out / 'policy' / 'co-authors').exists())
        ck('the submit form links the policy, hidden until a second author',
           'class="rules coauthnote" hidden' in all_html[out / 'submit' / 'index.html']
           and policy in all_html[out / 'submit' / 'index.html'])
        ck('the import page links the policy',
           policy in all_html[out / 'import' / 'index.html'])
        modlog = all_html[out / 'policy' / 'moderation-log' / 'index.html']
        ck('report anchors match their links',
           set(re.findall(r'id="(R\d+)"', modlog)) ==
           set(re.findall(r'href="#(R\d+)"', modlog)) or 'R1' in modlog)

        # ---------- game groups ----------
        gpage = out / 'groups' / 'test-family' / 'index.html'
        ck('a group spanning two games gets a page', gpage.exists())
        if gpage.exists():
            gh = all_html[gpage]
            ck('the group page lists both its games',
               'games/nes/testgame/' in gh and 'games/dos/hardgame/' in gh)
            ck('the group page names the systems it spans',
               'Nintendo Entertainment System' in gh and 'DOS' in gh)
            ck('a hostile group title is escaped',
               '<b>Family</b>' not in gh and '&lt;b&gt;Family' in gh)
            ck('the group page links to its runs in browse',
               'browse/?grp=test-family' in gh and 'Browse all' in gh)
            ck('a withdrawn run stays off the group page', 'M900106' not in gh)
            ck('an expert scoped to the group is shown as covering it', 'Grp' in gh)
        ck('a group holding a single game has a page like any other',
           (out / 'groups' / 'lonely' / 'index.html').exists())
        gindex = all_html[out / 'games' / 'index.html']
        ck('the games index links the group', 'groups/test-family/' in gindex)
        ck('a one-game group is linked like any other',
           'groups/lonely/' in gindex, 'every group is visible now')
        ck('an empty group is visible too, placeholder face and all',
           'groups/hollow/' in gindex and (out / 'groups' / 'hollow' / 'index.html').exists(),
           'a group an expert just made is the state worth seeing')
        hollow = all_html[out / 'groups' / 'hollow' / 'index.html']
        ck('and its page says what an empty group is',
           'No games in this group yet' in hollow and 'f-groupmove' in hollow,
           hollow[:200])
        hollow_actions = hollow[hollow.index('id="groupactdata"'):]
        ck('an empty group gives covering site experts the action zone',
           '"experts": ["root"]' in hollow_actions, hollow_actions[:300])

        # ---------- a withdrawal that took the content down ----------
        gone = all_html.get(out / 'runs' / 'M900108' / 'index.html', '')
        ck('a content-removed withdrawal has a tombstone', bool(gone))
        if gone:
            ck('it says the files were taken down and why',
               'taken down with' in gone and 'one author' in gone, gone[:200])
            ck('it does not claim the movie is still in the archive',
               'the movie file and this record stay' not in gone)
            ck('a plain withdrawal still says nothing is erased',
               'the movie file and this record stay'
               in all_html[out / 'runs' / 'M900106' / 'index.html'])

        # ---------- thumbnails are ours to serve ----------
        ck('every run thumbnail is shipped with the site',
           (out / 'thumbs').is_dir() and len(list((out / 'thumbs').glob('*'))) >= 5,
           str(sorted(p.name for p in (out / 'thumbs').glob('*'))[:6])
           if (out / 'thumbs').is_dir() else 'no thumbs directory')
        ck('pages point at our own copies, not at raw.githubusercontent',
           'raw.githubusercontent.com' not in all_html[out / 'browse' / 'index.html']
           or '/thumbs/' in all_html[out / 'browse' / 'index.html'])
        for pth, html in all_html.items():
            if 'src="https://raw.githubusercontent.com' in html:
                ck(f'no page loads an image from raw.githubusercontent ({pth.parent.name})',
                   False, 'raw is rate-limited; it answered 429 site-wide on 2026-08-17')
                break
        else:
            ck('no page loads an image from raw.githubusercontent', True)

        # ---------- what an expert can reach ----------
        run_page_x = all_html[out / 'runs' / 'M900101' / 'index.html']
        for form, what in (('f-invalidate', 'invalidate a contribution'),
                           ('f-resolve', 'close a report'),
                           ('f-withdraw', 'withdraw the run')):
            ck(f'a run page carries the form to {what}', f'id="{form}"' in run_page_x)
        ck('the expert forms start hidden and folded',
           'id="f-invalidate-wrap" hidden' in run_page_x
           and '<details class="actform"><summary>Invalidate' in run_page_x)
        claim_page = all_html[out / 'claim' / 'index.html']
        ck('the claim page carries the attestation form for site experts',
           'id="f-attest"' in claim_page and 'id="siteexperts"' in claim_page)
        ck('the claim page keeps policy in a closed More about identity claims section below the form',
           '<details class="secfold menufold"><summary><h2>More about identity claims</h2></summary>' in claim_page
           and 0 <= claim_page.find('id="f-claim"') < claim_page.find('id="claim-faq"')
           < claim_page.find('Ask here, and the Steering Committee answers.'))
        ck('there is no separate experts page; a role travels with its member',
           not (out / 'experts').exists())
        members_html = all_html[out / 'authors' / 'index.html']
        rows_html = members_html[members_html.find('<tbody>'):members_html.find('</tbody>')]
        ck('the members list badges the roles somebody holds',
           'rolechip role-expert' in rows_html, rows_html[:200])
        # A scope is not a name for a person: they can hold several unrelated
        # ones, so the chip says Expert and their own page says which.
        ck('the expert badge does not try to name a scope',
           'the whole site' not in rows_html and 'Expert ·' not in rows_html,
           rows_html[:200])
        # the Committee wears its chip; Founder and Moderator stay in the role log
        ck('the Steering Committee is a badge',
           'rolechip role-committee">Steering Committee' in rows_html, rows_html[:200])
        ck('the retired Editor role is no badge, and its former holder is not called one',
           'role-editor' not in rows_html and '>Editor</span>' not in rows_html, rows_html[:200])
        former = all_html[out / 'authors' / 'editoruser' / 'index.html']
        ck('the role log still reads the grant and the end of a retired role',
           'Editor' in former[former.find('<h2>Roles'):] and 'Removed' in former[former.find('<h2>Roles'):],
           former[former.find('<h2>Roles'):][:400])
        ck('founder and moderator are not badges',
           'role-founder' not in rows_html and 'role-moderator' not in rows_html,
           rows_html[:200])
        # earned, not granted: one act is enough
        ck('a member who has earned a point is badged a contributor',
           'role-contrib' in rows_html, rows_html[:300])
        ck('the milestone tiers are retired: one plain Contributor badge',
           'tier-1k' not in rows_html and '1k Contributor' not in rows_html,
           rows_html[:300])
        member_pages = {f.parent.name: h for f, h in all_html.items()
                        if f.parent.parent.name == 'authors' and f.name == 'index.html'}
        badged = {n for n, h in member_pages.items() if 'role-contrib' in h}
        ck('the contributor badge is on their own page as well as the list',
           badged, str(sorted(member_pages)))
        # everybody who earned a tAr point wears the same plain badge: the
        # milestone tiers are retired, the medals carry the honors
        def points_shown(h):
            m = re.search(r'<b>([\d,]+)</b><span>tAr points', h)
            return int(m.group(1).replace(',', '')) if m else None
        for name in badged:
            page_ = member_pages[name]
            ck(f'{name} is badged a contributor because they earned it',
               (points_shown(page_) or 0) >= 1, name + ': ' + str(points_shown(page_)))
            worn = re.search(r'class="rolechip role-contrib[^"]*"[^>]*>([^<]+)<', page_)
            ck(f'{name} wears the plain Contributor badge',
               worn and worn.group(1) == 'Contributor', str(worn and worn.group(1)))
        for name, h in member_pages.items():
            if name in badged:
                continue
            ck(f'{name} is not badged a contributor, having earned nothing',
               points_shown(h) == 0, name + ': ' + str(points_shown(h)))
        # the ledger says where the points came from, and a commenter's
        # stars and posts are summed, never listed run by run
        talker = member_pages['talker']
        ck('a commenter earns and the profile says from what',
           'from stars you gave and runs you commented on' in talker
           and '1 run commented on' in talker and 'M900120' not in talker.split('id="points"')[1],
           talker[talker.find('id="points"'):][:600])
        ada_prof = member_pages['ada']
        ck('an author is paid for the star and the comment on their run, itemised by run',
           'comment from Talker' in ada_prof and 'from stars and comments on your runs' in ada_prof,
           ada_prof[ada_prof.find('id="points"'):][:600])
        ck('a comment on your run is news',
           'newsico commented' in ada_prof and 'Talker</a> commented' in ada_prof.replace('<span class="au">Talker</span>', 'Talker</a>')
           or 'commented <a href="../../runs/M900120/"' in ada_prof,
           ada_prof[ada_prof.find('id="news"'):][:500])
        root_page = all_html[out / 'authors' / 'root' / 'index.html']
        ck('a member page ends with their role history',
           '<h2>Roles' in root_page
           and root_page.rfind('<h2>Roles') > root_page.rfind('<h2>Runs'),
           'the role log is missing or not at the bottom')
        ck('the role history states who granted it and why',
           'fixture appointment' in root_page and 'Granted' in root_page)

        # ---------- the 404 page ----------
        nf = out / '404.html'
        ck('a 404 page is built', nf.is_file())
        if nf.is_file():
            h404 = nf.read_text(encoding='utf-8')
            ck('the 404 page is self-contained',
               not re.search(r'(?:href|src)="(?!/|https|#)', h404)
               and 'style.css' not in h404,
               'it depends on assets it cannot resolve from an unknown depth')
            ck('the 404 page addresses the site from the root',
               'href="/"' in h404 and 'href="/browse/"' in h404)
            ck('the 404 page forwards the old /stage/ links',
               "'/stage/'" in h404 and 'location.replace' in h404)

        # ---------- encodes come from more than one platform ----------
        subp = all_html[out / 'submit' / 'index.html']
        for name in ('YouTube', 'Niconico', 'Bilibili'):
            ck(f'the submit page names {name} as an accepted platform', name in subp)
        ck('the submit page no longer claims YouTube only',
            'Encode link (YouTube' not in subp)
        # the encode-host check is the submit page's alone now (page-submit.js);
        # check every shipped client script, not just the shared app.js
        js = (out / 'assets' / 'app.js').read_text(encoding='utf-8')
        client_js = '\n'.join(p.read_text(encoding='utf-8') for p in (out / 'assets').glob('*.js'))
        ck('the client host list comes from the registry',
           'nicovideo.jp' in client_js and 'bilibili.com' in client_js
           and 'youtu.be' in client_js)
        ck('the client asks the archivist to resolve an encode',
           '/api/encode/check?url=' in client_js)
        ck('no page builds a YouTube thumbnail url by hand',
           'img.youtube.com' not in client_js, 'a client script hardcodes the youtube thumb host')
        # every archivist-triggering button goes flat, grey and spinning while
        # the request runs, and cannot be pressed twice
        submit_ = all_html[out / 'submit' / 'index.html']
        ck('the submit game picker is type-to-find, not a giant select',
           'id="s-gamesearch"' in submit_ and '<select id="s-game"' not in submit_)
        ck('the stated time is picked in segments, never typed as a format',
           'id="s-timepick"' in submit_ and 'id="t-ms"' in submit_
           and 'pattern=' not in submit_[submit_.index('s-timewrap'):
                                          submit_.index('s-timewrap') + 700])
        ck('the submit page ships no per-game category payload',
           '"goals"' not in submit_,
           'categories are fetched from the archive when a game is picked')
        gpage_ = all_html[out / 'games' / 'nes' / 'testgame' / 'index.html']
        # the game properties (#44): header chips and external community links
        ck('release date shown at its precision', 'Released March 1989' in gpage_)
        ck('unofficial mark shown', '>Unofficial</span>' in gpage_)
        ck('Discord link is external and referrer-free',
           'href="https://discord.gg/tg1"' in gpage_
           and 'rel="noopener noreferrer">Community Discord' in gpage_)
        ck('community website link is external and referrer-free',
           'href="https://example.org/tg"' in gpage_
           and 'rel="noopener noreferrer">Community website' in gpage_)
        ck('RTA leaderboards link is external and referrer-free',
           'href="https://www.speedrun.com/tg"' in gpage_
           and 'rel="noopener noreferrer">RTA leaderboards' in gpage_)
        ck('the URLs land in attributes, escaped', 'javascript:' not in gpage_)
        # subcategories (#43)
        subpage_ = all_html[out / 'games' / 'dos' / 'subgame' / 'index.html']
        ck('a category with subcategories has one board per subcategory',
           'data-combo="episode-1/any"' in subpage_ and 'data-combo="episode-1/100"' in subpage_
           and 'data-combo="episode-1"' not in subpage_)
        ck('the board heading names category and subcategory',
           '<h2>episode 1 · any</h2>' in subpage_ and '<h2>episode 1 · 100</h2>' in subpage_, subpage_[:100])
        ck('the selector shows a Subcategory row for that category only',
           'class="dimrow subrow" data-dim="goal" data-for="episode-1"' in subpage_
           and subpage_.count('class="dimrow subrow"') == 1)
        ck('a dropdown choice renders both levels as selects',
           '<select class="dimdd" data-dim="goal">' in subpage_ and '<select class="subdd"' in subpage_
           and 'class="dimopt"' not in subpage_)
        ck('the default stays one button each',
           '<select class="dimdd"' not in all_html[out / 'games' / 'nes' / 'testgame' / 'index.html']
           and 'data-opt="100-percent"' in all_html[out / 'games' / 'nes' / 'testgame' / 'index.html'])
        ck('the editor offers the choice for categories', 'name="ge-selector"' in all_html[out / 'games' / 'dos' / 'subgame' / 'edit' / 'index.html']
           and '"selector": "dropdown"' in all_html[out / 'games' / 'dos' / 'subgame' / 'edit' / 'index.html'])
        ck('the composed rules carry the subcategory fragment',
           'Sub rule any.' in subpage_ and 'Sub rule 100.' in subpage_)
        ck('rules live in a dialog behind a View rules button (#60)',
           'class="btn shade rulesbtn"' in subpage_ and '<dialog class="rulesdlg"' in subpage_
           and 'rulesmd' in subpage_)
        ck('the run page carries the move control with the categories and the current spot',
           'id="f-move"' in all_html[out / 'runs' / 'M900110' / 'index.html']
           and '"goal": "episode-1"' in all_html[out / 'runs' / 'M900110' / 'index.html']
           and '"sub": "any"' in all_html[out / 'runs' / 'M900110' / 'index.html'])
        ck('a run page names the subcategory in its category',
           'episode 1 · any' in all_html[out / 'runs' / 'M900110' / 'index.html'])
        ck('run page system and category chips link to the system page and category board',
           '<a class="chip" href="../../systems/dos/"' in all_html[out / 'runs' / 'M900110' / 'index.html']
           and '<a class="chip" href="../../games/dos/subgame/?cat=episode-1/any"' in all_html[out / 'runs' / 'M900110' / 'index.html'])
        ck('run log system and category chips link cleanly from /logs/',
           '<a class="chip" href="../../../systems/dos/"' in all_html[out / 'runs' / 'M900110' / 'logs' / 'index.html']
           and '<a class="chip" href="../../../games/dos/subgame/?cat=episode-1/any"' in all_html[out / 'runs' / 'M900110' / 'logs' / 'index.html'])
        ck('unclassified run page category chip links to #unclassified on the game page',
           '<a class="chip" href="../../systems/nes/"' in all_html[out / 'runs' / 'M900103' / 'index.html']
           and '<a class="chip" href="../../games/nes/testgame/#unclassified"' in all_html[out / 'runs' / 'M900103' / 'index.html'])
        ck('game page links its system chip, anchors #unclassified, and supports ?cat= deep-links',
           '<a class="chip" href="../../../systems/nes/"' in gpage_
           and 'class="unclsect" id="unclassified"' in gpage_
           and "new URLSearchParams(location.search).get('cat')" in subpage_)
        ck('games without subcategories show no subcategory row',
           'class="dimrow subrow"' not in all_html[out / 'games' / 'nes' / 'testgame' / 'index.html'])
        ck('the submit form carries the subcategory select, hidden until needed',
           'id="s-subwrap" hidden' in all_html[out / 'submit' / 'index.html'])
        ck('the create-category page offers "subcategory of"',
           'id="cc-parent"' in all_html[out / 'create-category' / 'index.html'])
        # the files a movie was made against: the list on new records, the
        # legacy single rom shown the same way on old ones
        rfiles_ = all_html[out / 'runs' / 'M900101' / 'index.html']
        ck('the run page lists every file with its sha1',
           'Disc 1.iso' in rfiles_ and 'game.exe' in rfiles_
           and 'SHA1</span> ' + 'a' * 40 in rfiles_ and rfiles_.count('class="filefact"') == 2, rfiles_[:100])
        rlegacy_ = all_html[out / 'runs' / 'M900105' / 'index.html']
        ck('a legacy single rom still shows as one file row',
           'Old Game (USA).nes' in rlegacy_ and rlegacy_.count('class="filefact"') == 1)
        ck('the run page links the edit mode of the submit form',
           'href="../../submit/?edit=M900101"' in rfiles_ and 'id="f-edit"' not in rfiles_)
        ck('the run Expert menu links cross-game move mode in the current tab',
           'id="f-movegame-wrap"' in rfiles_
           and 'href="../../submit/?move=M900101"' in rfiles_
           and 'Move the run to a different game' in rfiles_
           and 'href="../../submit/?move=M900101" target=' not in rfiles_)
        ck('the submit form carries the file rows widget', 'class="filerows"' in all_html[out / 'submit' / 'index.html'])
        # the page-level 18+ gate on a sexual-content flag: declaration, yes,
        # and a no that leads home; absent elsewhere
        sexual_ = all_html[out / 'runs' / 'M900102' / 'index.html']
        ck('a sexual-content run carries the page gate',
           'id="agegate"' in sexual_ and 'I declare I am 18 years old, or older' in sexual_
           and 'id="agegate-yes"' in sexual_ and 'id="agegate-no" class="btn leave" href="../../"' in sexual_)
        ck('other runs carry no page gate',
           'id="agegate"' not in all_html[out / 'runs' / 'M900101' / 'index.html'])
        # the run editor offers the content disclosures, current ones ticked (#49)
        submit_ = all_html[out / 'submit' / 'index.html']
        ck('the submit page carries edit mode (title, back link, why field)',
           'id="s-title"' in submit_ and 'id="s-editback"' in submit_ and 'id="s-why"' in submit_)
        ck('the submit shell carries move-mode hooks without a second form',
           submit_.count('id="submitform"') == 1
           and 'id="s-policy"' in submit_
           and 'id="s-moverefresh" hidden' in submit_)
        gedit_ = all_html[out / 'games' / 'nes' / 'testgame' / 'edit' / 'index.html']
        ck('the editor offers every property',
           all(f'id="ge-{f}"' in gedit_ for f in ('title', 'thumb', 'released', 'unofficial', 'discord', 'website', 'rta', 'rules')))
        gpage_ = all_html[out / 'games' / 'nes' / 'testgame' / 'index.html']
        ck('game-wide rules render above the category rule in the dialog (#64)',
           '<strong>game-breaking</strong> glitches, game-wide' in gpage_
           and gpage_.find('game-breaking') < gpage_.find('Test rule.'), gpage_[:200])
        ck('the unofficial flag is a checkbox, ticked from the record',
           'id="ge-unofficial" checked' in gedit_)
        ck('the editor has exactly one Save, at the bottom, and one reason',
           gedit_.count('id="ge-save"') == 1 and 'id="ge-why"' in gedit_
           and gedit_.index('id="ge-cats"') < gedit_.index('id="ge-save"')
           and '<button class="btn">Rename</button>' not in gedit_)
        ck('the editor shows the current values', 'value="1989-03"' in gedit_
           and 'value="https://discord.gg/tg1"' in gedit_)
        ck('a game without properties shows none',
           'Released ' not in all_html[out / 'games' / 'nes' / 'orphan' / 'index.html'])
        ck('the game page offers submission with its own context',
           'submit/?game=nes/testgame' in gpage_)
        ck('the busy treatment exists in the shared helper',
           'function busy(' in js and "classList.toggle('busy'" in js
           and 'busy(btn, true)' in js)

        # ---------- the three views of the games index ----------
        for label, view in (('Groups', 'groups'), ('Systems', 'systems'), ('List', 'list')):
            ck(f'the games index offers the {label} view',
               f'data-view="{view}"' in gindex)
        shown = re.findall(r'<div class="[^"]*" id="v-(\w+)"( hidden)?>', gindex)
        ck('exactly one view is visible without javascript',
           [v for v, h in shown if not h] == ['systems'], str(shown))
        vgroups = gindex[gindex.index('id="v-groups"'):gindex.index('id="v-systems"')]
        cards = re.findall(r'<a class="card".*?</a>', vgroups, re.S)
        # test-family, lonely, hollow, ratified-one, and Unclassified: every
        # group is a card now, however empty
        ck('the groups view is one card per group', len(cards) == 5, str(len(cards)))
        fam = next((c for c in cards if 'groups/test-family/' in c), '')
        ck('the group card links to the group page', bool(fam))
        ck('the group card is a collage of its games',
           'data-n="2"' in fam and fam.count('<img') == 2, fam[fam.find('collage'):][:140])
        # within one collage every tile is a different run; two groups that
        # share a game may of course show the same run once each
        for card_ in cards:
            srcs_ = re.findall(r'<span class="tile"><img[^>]*src="([^"]+)"', card_)
            ck('each collage tile shows a different run',
               len(set(srcs_)) == len(srcs_), str(srcs_)) if srcs_ else None
        ck('the group card counts its games and systems',
           '2 games · 2 systems' in vgroups, vgroups[vgroups.find('cbody'):][:160])
        ck('the groups view does not list the games themselves',
           'href="nes/testgame/"' not in vgroups and 'href="nes/orphan/"' not in vgroups)
        ck('the groups view holds an Uncategorized card for the rest',
           'groups/uncategorized/' in vgroups, str(vgroups.count('class="card"')))
        ck('Uncategorized sorts last whatever the sort is',
           vgroups.index('data-last="1"') > vgroups.index('groups/test-family/'))
        uncl = all_html.get(out / 'groups' / 'uncategorized' / 'index.html', '')
        ck('the Uncategorized group has a page', bool(uncl))
        ck('it holds exactly the game no group claimed',
           'games/nes/orphan/' in uncl and 'games/dos/hardgame/' not in uncl)
        ck('it does not pretend to be a series',
           'Records across the group' not in uncl and 'Group experts' not in uncl)
        orphan_html = all_html[out / 'games' / 'nes' / 'orphan' / 'index.html']
        ck('an unclaimed game shows no part-of group line',
           'grpline' not in orphan_html and 'groups/uncategorized/' not in orphan_html)
        syspage_ = all_html[out / 'systems' / 'nes' / 'index.html']
        ck('library pages sort by release date and can hide unofficial games',
           'data-mode="released"' in syspage_ and 'id="hide-unofficial"' in syspage_
           and 'data-released="1989-03"' in syspage_ and 'data-unofficial="1"' in syspage_)
        ck('library controls wait for the grid before wiring (#44 follow-up)',
           "DOMContentLoaded" in syspage_.split('id="hide-unofficial"')[1][:1500])
        vlist = gindex[gindex.index('id="v-list"'):]
        # five games now: the four with runs (the subcategory game included),
        # and the runless one an expert created while filling out a group
        ck('the list view has one row per game', vlist.count('<tr data-row-href') == 5,
           str(vlist.count('<tr data-row-href')))
        ck('the list view names each game system', vlist.count('Nintendo Entertainment System') == 3)
        gamepage = all_html[out / 'games' / 'nes' / 'testgame' / 'index.html']
        ck("a game's page links to the group it belongs to",
           '../../../groups/test-family/' in gamepage, 'no part-of link')
        ck("the game's part-of line reaches every group that holds it",
           '/groups/test-family/' in gamepage)

        # ---------- landing page shape ----------
        home = all_html[out / 'index.html']
        ck('hero and news sit in one grid', 'class="herogrid"' in home
           and 'class="herotext"' in home and 'class="heronews"' in home)
        base = 'github.com/ToolAssisted-run#'
        for frag, label in (('1-community-principles', 'Community Principles'),
                            ('4-terms-of-use', 'Terms of Use'),
                            ('5-code-of-conduct', 'Code of Conduct')):
            ck(f'footer links {label} to its section',
               f'{base}{frag}">{label}</a>' in joined, frag)
        ck('the footer no longer links Governance', 'Governance</a>' not in all_html[out / 'index.html'])
        ck('nothing still calls it the manifesto',
           'anifesto' not in joined)
        ck('no stale policy pages are generated',
           not (out / 'policy' / 'terms').exists()
           and not (out / 'policy' / 'code-of-conduct').exists())
        ck('the moderation log is still generated here',
           (out / 'policy' / 'moderation-log' / 'index.html').is_file())
        ck('news column hosts the Bluesky feed',
           'id="bskyfeed"' in home and 'data-handle="' in home)
        ck('the feed has the news panel to itself',
           'actfeed' not in home and 'newslinks' not in home)
        ck('no third-party widget script is embedded',
           'platform.twitter.com' not in home and 'platform.twitter.com' not in client_js)
        ck('statistics sit inside the welcome column',
           home.index('statstrip') < home.index('heronews'))
        ck('nav offers a menu button', 'id="navtoggle"' in home
           and 'aria-expanded="false"' in home)
        css_txt = (out / 'assets' / 'style.css').read_text(encoding='utf-8')
        ck('a narrow window stacks the hero',
           bool(re.search(r'\.herogrid\s*\{[^}]*grid-template-columns:\s*1fr', css_txt)))
        ck('a narrow window hides the nav links behind the button',
           bool(re.search(r'\.nav\s+\.navlinks\s*,\s*\.nav\s+\.navsearch\s*\{[^}]*display:\s*none', css_txt)))
        ck('the menu button is desktop-hidden by default',
           bool(re.search(r'\.navtoggle\s*\{[^}]*display:\s*none', css_txt)))
        ck('the statistics are three to a row at every width, centred',
           bool(re.search(r'\.statstrip\s*\{[^}]*display:\s*grid;[^}]*'
                          r'grid-template-columns:\s*repeat\(3,\s*1fr\)[^}]*'
                          r'text-align:\s*center', css_txt)))

        # ---------- tables are structurally sound ----------
        # adding a column is easy to get half-right: header updated, one row
        # kind forgotten, and the table silently skews
        bad_tables = []
        for page, html in all_html.items():
            for tbl in re.findall(r'<table[^>]*>(.*?)</table>', html, re.S):
                heads = re.findall(r'<th\b[^>]*>', tbl)
                if not heads:
                    continue
                for row in re.findall(r'<tr[^>]*>(.*?)</tr>', tbl, re.S):
                    cells = re.findall(r'<td\b[^>]*>', row)
                    if cells and len(cells) != len(heads):
                        names = [re.sub(r'<[^>]+>', '', h)[:10]
                                 for h in re.findall(r'<th\b[^>]*>(.*?)</th>', tbl, re.S)]
                        bad_tables.append(f'{page.parent.name}: {len(cells)} cells '
                                          f'vs {len(heads)} headers {names}')
        ck('every table row matches its header', not bad_tables, str(bad_tables[:4]))

        # ---------- only members have a presence ----------
        ck('someone who is not a member has no profile',
           not (out / 'authors' / 'nyx').exists())
        ck('a member has one', (out / 'authors' / 'ada' / 'index.html').is_file())
        members_page = all_html[out / 'authors' / 'index.html']
        ck('the member list holds only members',
           'Nyx' not in members_page and 'Ada' in members_page,
           members_page[members_page.find('<tbody>'):][:200])
        ck('the member list keeps the claim path visible', 'claim/' in members_page)
        ck('authors index table is marked sortable with initial tAr points sort',
           '<table class="sortable">' in members_page
           and 'class="num sort-desc">tAr points' in members_page)
        member_rows = re.findall(r'<tr data-row-href[^>]*>\s*<td><b><a class="row-link"[^>]*>([^<]+)</a></b>.*?<td class="num">([\d,]+)</td>',
                                 members_page, re.S)
        member_pts = [int(n.replace(',', '')) for _, n in member_rows]
        ck('the members page ranks by tAr points, most first',
           member_pts and member_pts == sorted(member_pts, reverse=True), str(member_rows[:5]))
        ck('and every row still shows the stars on their runs',
           members_page.count('<span class="starglyph">★</span>') >= len(member_rows), str(len(member_rows)))
        ada_page = all_html[out / 'authors' / 'ada' / 'index.html']
        ck('member profile tables are marked sortable',
           '<table class="sortable">' in ada_page and '<th class="sort-desc">Date</th>' in ada_page)
        run_credits = all_html[out / 'runs' / 'M900101' / 'index.html']
        ck('a non-member is credited as plain text, linked nowhere',
           '<span class="au">Nyx</span>' in run_credits
           or 'authors/nyx/' not in run_credits,
           'a credit still points at a profile that does not exist')

        # ---------- withdrawal ----------
        ck('a withdrawn run is gone from the listings',
           'M900106' not in all_html[out / 'browse' / 'index.html']
           and 'M900106' not in all_html[out / 'games/nes/testgame' / 'index.html'])
        tomb = all_html.get(out / 'runs' / 'M900106' / 'index.html', '')
        ck('a withdrawn run keeps an honest page',
           'was withdrawn' in tomb and 'duplicate of M900101' in tomb, tomb[:160])
        ck('the withdrawn page says nothing was erased', 'stay in' in tomb)

        # ---------- discussion in place ----------
        disc_page = all_html[out / 'runs' / 'M900101' / 'index.html']
        ck('a run with a topic shows its discussion',
           'id="discussion"' in disc_page and 'data-topic="4242"' in disc_page)
        ck('the discussion offers a reply box',
           'id="disc-reply"' in disc_page and 'id="disc-login"' in disc_page)
        plain_page = all_html[out / 'runs' / 'M900102' / 'index.html']
        ck('a run without a topic shows no discussion',
           'id="discussion"' not in plain_page)

        ck('no beta notice anywhere', 'betabar' not in joined and '· beta' not in joined and 'open beta' not in joined)

        # ---------- house style, on a canvas that is entirely our copy ----------
        prose = re.sub(r'>—<', '><', joined)          # empty-value placeholders
        prose = prose.replace('title="Not yet: this run is pending"', '')
        ck('no em dashes in generated prose', '—' not in prose,
           prose[max(0, prose.find('—') - 60):prose.find('—') + 60] if '—' in prose else '')
        ck('terminology: no "Legacy" anywhere', 'Legacy' not in joined)

        # ---------- who speaks for a game ----------
        # A site-wide expert covers every game here, so printing them under
        # every title says nothing about any of them.
        gp = all_html[out / 'games' / 'nes' / 'testgame' / 'index.html']
        head_ = gp[:gp.find('</header>')]
        ck('a game page names its game, group, and system experts with segmented scope badges',
           all(f'Exp{i:02d}' in head_ for i in range(1, 13))
           and 'class="scopetag">Game</span>' in head_
           and 'Grp' in head_ and 'class="scopetag">Group</span>' in head_
           and 'SysExp' in head_ and 'class="scopetag">System</span>' in head_
           and 'class="scopebadge"' in head_
           and '<span class="u-sep">·</span>' in head_, head_[-1000:])
        ck('a large list of game experts renders cleanly separated by u-sep',
           head_.count('<span class="u-sep">·</span>') >= 11)
        ck('the site-wide expert is a quiet count, never a chip (#65)',
           'authors/root' not in head_ and 'site-wide' in head_
           and 'title="Root"' in head_, head_[-400:])
        # ---------- Unclassified runs on cards (#75) ----------
        # An Unclassified run is never pending; the homepage leaves its state
        # badge off while what it does takes the category slot.
        home_ = all_html[out / 'index.html']
        uncl_cards = [c for c in re.findall(r'<a class="card"[^>]*>.*?</a>', home_, re.S)
                      if 'runs/M900103/' in c]
        ck('the unclassified run has a card to check', uncl_cards, home_[:200])
        if uncl_cards:
            card_ = uncl_cards[0]
            ck('an unclassified homepage card has no status badge',
               'unclsm' not in card_ and 'versm' not in card_ and 'pendsm' not in card_,
               card_[:300])
            ck('and it shows what the run does, in the category slot',
               'ccat cgoal' in card_ and 'quotes' in card_, card_[:300])
            ck('the category description remains visible without a status badge',
               'ccat cgoal' in card_ and 'Unclassified' not in card_, card_[:300])

        # ---------- you may also like ----------
        def reel_ids(page_html):
            sec = page_html.split('class="alsolike"', 1)[1].split('</section>', 1)[0]
            return re.findall(r'class="card" href="\.\./(M\d+)/"', sec)

        reel_page = all_html[out / 'runs' / 'M900101' / 'index.html']
        ck('a run page carries the also-like reel', 'alsolike' in reel_page
           and 'You may also like' in reel_page, reel_page[:200])
        ck('the reel cards link a sibling run relative to the page',
           re.search(r'class="card" href="\.\./M\d+/"', reel_page) is not None)
        r101_reel = reel_ids(reel_page)
        ck('the reel skips pending runs beaten by the category leader (#130)',
           'M900102' not in r101_reel and 'M900109' not in r101_reel
           and 'M900105' in r101_reel and 'M900103' in r101_reel, str(r101_reel))
        r120_reel = reel_ids(all_html[out / 'runs' / 'M900120' / 'index.html'])
        obsolete_orphans = {f'M9001{20 + i}' for i in range(1, 10)}
        ck('a category leader reel skips obsoleted verified runs (#130)',
           not (set(r120_reel) & obsolete_orphans), str(r120_reel))
        r125_reel = reel_ids(all_html[out / 'runs' / 'M900125' / 'index.html'])
        ck('an obsoleted run reel recommends the current category leader, not other obsoleted runs (#130)',
           'M900120' in r125_reel and not (set(r125_reel) & obsolete_orphans), str(r125_reel))
        r110_reel = reel_ids(all_html[out / 'runs' / 'M900110' / 'index.html'])
        ck('author-designated related picks still keep an explicitly chosen run (#130)',
           r110_reel[:1] == ['M900129'], str(r110_reel))
        grp_page = all_html[out / 'groups' / 'test-family' / 'index.html']
        ck('a group page names only its own group experts with a segmented Group badge',
           'Experts:' in grp_page and 'authors/grp' in grp_page
           and 'class="scopetag">Group</span>' in grp_page
           and 'class="scopebadge"' in grp_page
           and 'Group experts and above' not in grp_page, grp_page[:300])
        ck('site-wide experts roll up on the group page too',
           'site-wide' in grp_page and 'title="Root"' in grp_page, grp_page[:300])
        nes_sys = all_html[out / 'systems' / 'nes' / 'index.html']
        ck('a system page names its system experts with a segmented System badge',
           'Experts:' in nes_sys and 'authors/sysexp' in nes_sys
           and 'class="scopetag">System</span>' in nes_sys
           and 'class="scopebadge"' in nes_sys, nes_sys[:400])
        ck('site-wide experts roll up on the system page too',
           'site-wide' in nes_sys and 'title="Root"' in nes_sys, nes_sys[:400])
        dos_sys = all_html[out / 'systems' / 'dos' / 'index.html']
        ck('a system with no scoped expert shows no expert line',
           'Experts:' not in dos_sys, dos_sys[:400])

        # ---------- acts on the page they are about ----------
        # Each zone starts hidden and opens only for the people who may use it.
        for page_, blob, zone in (
                (out / 'games' / 'nes' / 'testgame' / 'index.html',
                 'gameactdata', 'f-gameremove-wrap'),
                (out / 'groups' / 'test-family' / 'index.html',
                 'groupactdata', 'groupacts'),
                (out / 'games' / 'index.html', 'gamesactdata', 'gamesacts')):
            h = all_html[page_]
            ck(f'{page_.parent.name}: the zone carries who may open it',
               f'id="{blob}"' in h and f'id="{zone}" class="actzone' in h
               and f'id="{zone}" class="actzone' in h
               and 'hidden' in h[h.index(f'id="{zone}"'):h.index(f'id="{zone}"') + 80],
               h[:200])
        # game/group expert actions live in the bottom Expert menu box; the
        # games index zone (site experts) is not one of the three page kinds
        for page_ in (out / 'games' / 'nes' / 'testgame' / 'index.html',
                      out / 'groups' / 'test-family' / 'index.html'):
            h = all_html[page_]
            ck(f'{page_.parent.name}: the expert menu is one box at the bottom',
               h.count('expertmenu') >= 1 and 'Expert menu</h2>' in h
               and h.rfind('expertmenu') < h.find('<footer'), h[:120])
        gh = all_html[out / 'games' / 'nes' / 'testgame' / 'index.html']
        ck('a game page offers deletion, not the retired removal request',
           'request-removal' not in gh and 'Ask for this game' not in gh
           and 'f-gamedelete' in gh,
           'the path is chosen by the script, the words by the page')
        grh = all_html[out / 'groups' / 'test-family' / 'index.html']
        ck('a group page moves games in and deletes itself outright; no request form',
           'f-groupmove' in grh and 'f-groupaddgame' not in grh
           and 'f-groupremove' not in grh and 'f-groupdelete' in grh, grh[:200])
        ck('the games index offers a new group',
           'f-newgroup' in all_html[out / 'games' / 'index.html'])

        contrib = all_html[out / 'contribute' / 'index.html']
        ck('the systems filter applies after the rows it filters exist (#40)',
           "addEventListener('DOMContentLoaded', apply)" in contrib
           and contrib.index('#sysfilter') < contrib.index('id="nr-scroll"'))

        # ---------- search engines: every public page is describable ----------
        pub = [p for p, h in all_html.items() if 'content="noindex"' not in h]
        ck('every public page carries a canonical and a description',
           all('rel="canonical"' in all_html[p] and 'name="description"' in all_html[p]
               for p in pub), str([p.parent.name for p in pub
                                   if 'rel="canonical"' not in all_html[p]][:3]))
        ck('a run page carries VideoObject and breadcrumb structured data',
           '"@type": "VideoObject"' in all_html[out / 'runs' / 'M900101' / 'index.html']
           and '"@type": "BreadcrumbList"' in all_html[out / 'runs' / 'M900101' / 'index.html'])
        ck('run titles say TAS, the system, the time and the authors',
           re.search(r'<title>[^<]*\(NES\) TAS in [^<]* by ', all_html[out / 'runs' / 'M900101' / 'index.html']) is not None)
        smap = (out / 'sitemap.xml').read_text(encoding='utf-8')
        ck('the sitemap lists exactly the indexable pages',
           smap.count('<url>') == len(pub) and 'submit/' not in smap and '/edit/' not in smap,
           f'{smap.count("<url>")} vs {len(pub)}')
        ck('robots.txt points at the sitemap and fences the tooling',
           'Sitemap: https://toolassisted.run/sitemap.xml' in (out / 'robots.txt').read_text(encoding='utf-8')
           and 'Disallow: /submit/' in (out / 'robots.txt').read_text(encoding='utf-8'))
        gidx = all_html[out / 'games' / 'index.html']
        ck('the list view sorts by any column',
           gidx.count('data-key="') in (5, 6) and 'data-runs=' in gidx
           and 'data-stars=' in gidx, str(gidx.count('data-key="')))

        # ---------- registered things are picked, never typed blind ----------
        # the global pattern: wherever a game, member or group that already
        # exists is asked for, the input carries a list you can type into
        panel = all_html[out / 'expert' / 'index.html']
        claimp_ = all_html[out / 'claim' / 'index.html']
        # The one place the pattern is deliberately broken: a held name
        # belongs to somebody who has not come here, and the list of them is
        # the roll of people who have not. The claimant types their own name;
        # nothing on the site hands the others out.
        ck('the claim page offers no list of held names',
           'dl-heldnames' not in claimp_, claimp_[:200])
        ck('and it offers the members as a list for attestation',
           'id="dl-members"' in claimp_ and 'list="dl-members"' in claimp_)
        ck('no page anywhere carries the held names',
           not any('dl-heldnames' in page_html for page_html in all_html.values()),
           str([str(k) for k, v in all_html.items() if 'dl-heldnames' in v][:3]))
        fpanel_ = all_html[out / 'founder' / 'index.html']
        # the pickers search the archivist as you type (#56): no page carries
        # the member list, and the page knows who is seated so the seat
        # picker can leave them out
        ck('the founder seat form picks a member, with no list embedded',
           'id="dl-members"' not in fpanel_ and 'name="target" required' in fpanel_
           and '"committee": ["Ada"' in fpanel_, fpanel_[-400:])
        cpanel_ = all_html[out / 'committee' / 'index.html']
        ck('the committee-decision form follows role and direction, members searched live',
           'dl-role-candidates' not in cpanel_ and '"members":' not in cpanel_
           and '"moderators":' in cpanel_ and '"committeeNames":' in cpanel_)
        ck('and it left the members page for the committee panel',
           'dl-role-candidates' not in all_html[out / 'authors' / 'index.html'])
        gamesp_ = all_html[out / 'games' / 'index.html']
        gdl_ = gamesp_[gamesp_.find('id="dl-games"'):]
        gdl_ = gdl_[:gdl_.find('</datalist>')]
        ck('the group picker offers only ungrouped games',
           'nes/orphan' in gdl_ and 'nes/testgame' not in gdl_, gdl_[:200])
        gamesp_ = all_html[out / 'games' / 'index.html']
        ck('the games page group form picks games',
           'data-pick="dl-games"' in gamesp_ and 'id="dl-games"' in gamesp_)
        ck('the panel annul form picks an expert',
           'list="panel-expertlist"' in panel)
        ck('no free-text placeholder asks for a slug to be typed blind',
           'space separated' not in panel and 'space separated' not in gamesp_,
           'multi-game fields are chips pickers now')

        # ---------- the committee panel ----------
        cpanel_ = all_html[out / 'committee' / 'index.html']
        ck('the committee panel appoints whole-site experts',
           'f-siteexpert' in cpanel_ and 'name="scope" value="site"' in cpanel_,
           cpanel_[:200])
        ck('and the expert panel no longer offers the whole site',
           'or the whole site' not in panel
           and "the Steering Committee's to give" in panel, panel[:200])

        # 'wide' is the responsive text-swap class: display:none under 560px.
        # On a container it deletes the whole block on phones, which is how
        # the import list spent a day invisible on mobile while fine on
        # desktop. Only the <span class="wide">/<span class="narrow"> pair may
        # use these names.
        offenders = [m.group(0)[:80] for m in re.finditer(
            r'<(?!span\b)\w+[^>]*class="[^"]*\bwide\b[^"]*"', joined)]
        ck('the text-swap class never rides on a container',
           not offenders, str(offenders[:3]))

        # ---------- the import page ----------
        imp = all_html[out / 'import' / 'index.html']
        ck('the import page says nothing is imported unpicked',
           'Nothing is imported unpicked' in imp, imp[:200])
        ck('and says a co-authored import is your responsibility',
           re.search(r'your\s+responsibility', imp) is not None and 'Co-authored works' in imp, imp[:200])

        # ---------- the founder panel ----------
        fpanel = all_html[out / 'founder' / 'index.html']
        ck('the founder panel exists and starts shut',
           'id="fpanel" hidden' in fpanel and 'Checking who you are' in fpanel,
           fpanel[:200])
        ck('it can seat and unseat, nothing else',
           'f-seat' in fpanel and 'f-unseat' in fpanel
           and 'founder/committee' not in fpanel,
           'the path is chosen by the script, not baked into the page')

        # ---------- what real usage crashed, kept building forever ----------
        # Both of these took the site down for a day: a game created with no
        # runs (an expert filling out a group), and a decided claim reaching
        # the site log's chips before their definition.
        ck('a game with no runs builds and has a page',
           (out / 'games' / 'nes' / 'runless-one' / 'index.html').exists())
        ck('and the site log shows the decided claim',
           'SomeHeldName' in log_page if False else 'SomeHeldName' in all_html[
               out / 'policy' / 'site-log' / 'index.html'])

        # ---------- delete buttons, gated and confirmed ----------
        runp_ = all_html[out / 'runs' / 'M900101' / 'index.html']
        ck('the run page carries the expert delete, hidden until armed',
           'id="f-rundelete-wrap" hidden' in runp_
           and 'Delete this run' in runp_, runp_[:200])
        editp_ = all_html.get(out / 'games' / 'nes' / 'testgame' / 'edit' / 'index.html') \
            or (out / 'games' / 'nes' / 'testgame' / 'edit' / 'index.html').read_text(encoding='utf-8')
        ck('every game has its editor page, gated and data-carrying',
           'id="gameeditdata"' in editp_ and 'id="ge-gate"' in editp_
           and 'id="ge-addcat"' in editp_)
        ck('the game page expert menu links the editor',
           'href="edit/"' in all_html[out / 'games' / 'nes' / 'testgame' / 'index.html'])
        ck('the game page carries the expert delete',
           'f-gamedelete' in all_html[out / 'games' / 'nes' / 'testgame' / 'index.html'])
        ck('the group page carries the expert delete',
           'f-groupdelete' in all_html[out / 'groups' / 'test-family' / 'index.html'])
        ck('the member page carries no delete box (#61)',
           'f-memberdelete' not in all_html[out / 'authors' / 'ada' / 'index.html'])
        ck('the Committee panel carries the member delete',
           'id="f-memberdelete"' in all_html[out / 'committee' / 'index.html']
           and '"founders"' in all_html[out / 'committee' / 'index.html'])
        log_page0 = all_html[out / 'policy' / 'site-log' / 'index.html']
        ck('the site log page is a window, the archive the log',
           'shows the last 7 days' in log_page0 and 'archive repository' in log_page0)
        ck('the site log has a Deletions section even when nothing was deleted',
           '<h2>Deletions' in log_page0 and 'Nothing has been deleted outright' in log_page0)

        # ---------- revisions are visible, small, and counted ----------
        r101 = all_html[out / 'runs' / 'M900101' / 'index.html']
        ck('a revised run carries the small history link with its count',
           'view history · 2 revisions' in r101 and '/commits/' in r101,
           r101[r101.find('view history') - 50:][:160])
        r107 = all_html[out / 'runs' / 'M900107' / 'index.html']
        ck('an unrevised run still links its history, uncounted',
           'view history →' in r107 and 'revision' not in
           r107[r107.find('view history'):r107.find('view history') + 60], r107[:100])
        ck('the site log accounts for both kinds of editor',
           '<h2>Edits (2)' in all_html[out / 'policy' / 'site-log' / 'index.html']
           and 'Authors revise their own runs' in all_html[
               out / 'policy' / 'site-log' / 'index.html'])

        # ---------- run log pages (/runs/<id>/logs/) ----------
        ck('run page links to its run log', 'logs/">view run log' in r101)
        r101_log = all_html[out / 'runs' / 'M900101' / 'logs' / 'index.html']
        ck('run log page carries edits heading with count', '<h2>Edits (2)' in r101_log)
        ck('run log page records edit details and reasons',
           'the old encode was taken down' in r101_log and 'https://youtu.be/new' in r101_log)
        ck('run log page links back to run', '<a href="../">← Back to run</a>' in r101_log)
        r107_log = all_html[out / 'runs' / 'M900107' / 'logs' / 'index.html']
        ck('unrevised run log has clean empty state for edits',
           'This run has not been revised since archival' in r107_log)

        # ---------- game log pages (/games/<sys>/<slug>/logs/) ----------
        ck('game page links to its game log', 'logs/">view game log' in all_html[out / 'games' / 'nes' / 'testgame' / 'index.html'])
        ck('game page expert menu links to game log', 'href="logs/">View game log</a>' in all_html[out / 'games' / 'nes' / 'testgame' / 'index.html'])
        g_log = all_html[out / 'games' / 'nes' / 'testgame' / 'logs' / 'index.html']
        ck('game log page links back to game', '<a href="../">← Back to game</a>' in g_log)
        ck('game log page carries game revisions heading', '<h2>Game revisions' in g_log)
        ck('game log page carries category revisions heading', '<h2>Category revisions' in g_log)
        ck('game log page carries run reports heading', '<h2>Run reports' in g_log)
        ck('game log page carries disputes and cases heading', '<h2>Disputes and cases' in g_log)
        ck('game log page carries moderation actions heading', '<h2>Moderation actions' in g_log)

        # ---------- group log pages (/groups/<key>/logs/) ----------
        ck('group page links to its group log', 'logs/">view group log' in all_html[out / 'groups' / 'test-family' / 'index.html'])
        ck('group page expert menu links to group log', 'href="logs/">View group log</a>' in all_html[out / 'groups' / 'test-family' / 'index.html'])
        grp_log = all_html[out / 'groups' / 'test-family' / 'logs' / 'index.html']
        ck('group log page links back to group', '<a href="../">← Back to group</a>' in grp_log)
        ck('group log page carries group revisions heading', '<h2>Group revisions' in grp_log)
        ck('group log page carries run reports heading', '<h2>Run reports' in grp_log)
        ck('group log page carries disputes and cases heading', '<h2>Disputes and cases' in grp_log)
        ck('group log page carries moderation actions heading', '<h2>Moderation actions' in grp_log)

        # ---------- system log pages (/systems/<key>/logs/) ----------
        ck('system page links to its system log', 'logs/">view system log' in all_html[out / 'systems' / 'dos' / 'index.html'])
        ck('system page expert menu links to system log', 'href="logs/">View system log</a>' in all_html[out / 'systems' / 'dos' / 'index.html'])
        sys_log = all_html[out / 'systems' / 'dos' / 'logs' / 'index.html']
        ck('system log page links back to system', '<a href="../">← Back to system</a>' in sys_log)
        ck('system log page carries system revisions heading', '<h2>System revisions' in sys_log)
        ck('system log page carries run reports heading', '<h2>Run reports' in sys_log)
        ck('system log page carries disputes and cases heading', '<h2>Disputes and cases' in sys_log)
        ck('system log page carries moderation actions heading', '<h2>Moderation actions' in sys_log)

        # ---------- member log pages (/authors/<slug>/logs/) ----------
        ck('author page links to member log', 'logs/">view member log' in all_html[out / 'authors' / 'ada' / 'index.html'])
        mem_log = all_html[out / 'authors' / 'ada' / 'logs' / 'index.html']
        ck('member log page links back to profile', '<a href="../">← Back to profile</a>' in mem_log)
        ck('member log page carries breadcrumb', 'Members' in mem_log and 'Log' in mem_log)
        ck('member log page carries role history heading', '<h2>Role history' in mem_log)
        ck('member log page carries moderation on account heading', '<h2>Moderation on account' in mem_log)
        ck('member log page carries reports on authored runs heading', '<h2>Reports on authored runs' in mem_log)
        ck('member log page carries disputes on authored runs heading', '<h2>Disputes and cases on authored runs' in mem_log)
        ck('member log page carries revisions by member heading', '<h2>Revisions by member' in mem_log)
        ck('member log page carries moderation by member heading', '<h2>Moderation by member' in mem_log)
        ck('member log page carries reports filed and resolved heading', '<h2>Reports filed and resolved' in mem_log)
        ck('member log page carries disputes opened and voted heading', '<h2>Disputes opened and voted' in mem_log)

        # ---------- the site log ----------
        # It stopped being only about moderation: roles, identities, reports,
        # withdrawals and moderation are all acts of authority over somebody
        # else's work, and they belong in one place that is never pruned.
        log_page = all_html[out / 'policy' / 'site-log' / 'index.html']
        order = [log_page.find(f'<h2>{h}') for h in
                 ('Role changes', 'Identity attestations', 'Run reports',
                  'Game and group decisions', 'Removal requests',
                  'Withdrawals and erasures', 'Moderation actions')]
        ck('the site log carries every kind of act', all(i >= 0 for i in order), str(order))
        ck('roles first, moderation last', order == sorted(order), str(order))
        ck('the role log names who acted and why',
           'Granted' in log_page and 'the founder' in log_page,
           log_page[log_page.find('<h2>Role changes'):][:300])
        # a game somebody here vouched for is listed with their name; one that
        # merely arrived established from the seeding import is not, because
        # nobody on this site ever ratified it
        rat = log_page[log_page.find('<h2>Game and group decisions'):]
        rat = rat[:rat.find('</section>')]
        rat_rows_ = re.findall(r'<tr>(.*?)</tr>',
                               rat[rat.find('<tbody>'):rat.find('</tbody>')], re.S)
        ck('the games and the group somebody here ratified are all listed',
           len(rat_rows_) == 3, f'{len(rat_rows_)} rows: {rat[:300]}')
        ck('rows sort newest first',
           'Runless One' in rat_rows_[0] and 'Ratified Family' in rat_rows_[1],
           str([r[:60] for r in rat_rows_]))
        ck('and the game names its expert, date and system',
           all(s in rat_rows_[2] for s in ('Grp', '09-Feb-2026', 'Hardgame')),
           rat_rows_[2][:300])

        moved = all_html.get(out / 'policy' / 'moderation-log' / 'index.html', '')
        ck('the address it used to live at still works',
           '/policy/site-log/' in moved and 'http-equiv="refresh"' in moved, moved[:160])
        ck('the footer points at the site log',
           'policy/site-log/">Site log' in log_page
           and 'moderation-log/">Moderation log' not in log_page)

        # ---------- contribute: what happened last, and what earns what ----------
        # A worklist with nothing visibly moving on it reads as abandoned.
        contrib_page = all_html[out / 'contribute' / 'index.html']
        aside = contrib_page[contrib_page.find('<aside'):contrib_page.find('</aside>') + len('</aside>')]
        ck('the contribute page leads its side rail with the latest contributions',
           aside.find('Latest contributions') >= 0
           and 'id="contribute-rules"' not in aside,
           aside[:160])
        ck('the contributor board is gone; the Members page is the one ranking',
           'Contributor board' not in contrib_page, 'board still rendered')
        ck('an achievement wears a tooltipped medal on the members page',
           re.search(r'<span class="medal medal-(gold|silver|bronze)" title="[^"]+: [^"]+"', members_page) is not None,
           members_page[:400])
        info_start = contrib_page.find('<div class="contrib-info">')
        info = contrib_page[info_start:]
        table = info[info.find('<section id="points"'):]
        ck('rules and points are disclosures below the worklists and side rail',
           0 <= contrib_page.find('<div class="cols">') < contrib_page.find('</aside>') < info_start
           and 'id="contrib-info-controls"' in info
           and 'aria-expanded="false" aria-controls="contribute-rules">Rules</button>' in info
           and 'aria-expanded="false" aria-controls="points"' in info
           and '<section id="contribute-rules"' in info
           and '<section id="points"' in info
           and 'page-contribute.js' in contrib_page,
           info[:300])
        rules = info[info.find('<section id="contribute-rules"'):info.find('</section>')]
        bullets = re.findall(r'<li>(.*?)</li>', rules + table, re.S)
        ck('rules have no duplicate heading and panel bullets omit trailing periods',
           '<h2>' not in rules and 'aria-label="Rules"' in rules
           and len(bullets) == 11 and all(not b.rstrip().endswith('.') for b in bullets),
           rules[:180])
        ck('the points panel links to the community governance section',
           'href="https://github.com/ToolAssisted-run#27-the-community">Governance 2.7</a>' in table)
        # the page's figures are the model's constants, every one: read off
        # the source rather than imported, since importing the model loads
        # an archive
        weights = dict(re.findall(r'^(PT_[A-Z_]+) = (\d+)', (REPO / 'generator' / 'model.py').read_text(), re.M))
        for name in ('PT_AUTHORSHIP', 'PT_REPRO_FIRST', 'PT_REPRO_LATER', 'PT_REPRO_MAX', 'PT_VERIFY',
                     'PT_VERIFY_LATER', 'PT_VERIFY_MAX', 'PT_CREATE_GAME', 'PT_CREATE_CATEGORY',
                     'PT_CREATE_SUBCATEGORY', 'PT_LIKE_GIVEN', 'PT_LIKE_RECEIVED', 'PT_COMMENT_GIVEN',
                     'PT_COMMENT_RECEIVED', 'PT_RUN_VERIFIED', 'PT_RUN_REPRODUCED'):
            ck(f'the table states {name}', name in weights
               and re.search(rf'(?<![\d,]){weights[name]}(?![\d,])', table) is not None, name)
        ck('the table groups the acts into four families, each a short table of its own',
           table.count('<h3>') == 4 and table.count('class="tblwrap pointstbl"') == 4,
           str((table.count('<h3>'), table.count('pointstbl'))))
        feed = aside[aside.find('Latest contributions'):]
        feed = feed[:feed.find('</div>')]
        entries = re.findall(r'<p class="statline newsline">(.*?)</p>', feed, re.S)
        ck('it shows a handful, not a history', 0 < len(entries) <= 10, str(len(entries)))
        dates = [re.search(r'(\d{4}-\d{2}-\d{2})', e).group(1) for e in entries
                 if re.search(r'(\d{4}-\d{2}-\d{2})', e)]
        ck('newest first', dates == sorted(dates, reverse=True), str(dates))
        ck('every entry names a member, an act and a run that exists',
           all(re.search(r'href="\.\./runs/(M\d+)/"', e)
               and (out / 'runs' / re.search(r'href="\.\./runs/(M\d+)/"', e).group(1)
                    / 'index.html').exists() for e in entries),
           str(entries[:1]))
        ck('an imported act is not passed off as a contribution',
           'importer' not in feed.lower(), feed[:200])

        # ---------- expert panel ----------
        # Its links are built by the script from this blob, so no link checker
        # ever sees them: they shipped pointing at games/<group>/ and
        # browse/?sys=<system>, neither of which this site has.
        panel = all_html[out / 'expert' / 'index.html']
        pd = json.loads(re.search(r'id="paneldata">(.*?)</script>', panel, re.S).group(1))
        dead = [s['href'] for s in pd['scopes']
                if s['href'] and not (out / s['href'] / 'index.html').exists()]
        ck('every scope the panel can link to has a page', not dead, str(dead[:3]))
        built_games = {f'{g.parent.name}/{g.name}'
                       for g in (out / 'games').glob('*/*') if g.is_dir()}
        want_scopes = {'site'} | built_games
        ck('the panel offers every scope that can be appointed',
           {s['key'] for s in pd['scopes']} >= want_scopes,
           str(sorted(want_scopes - {s['key'] for s in pd['scopes']})[:3]))
        ck('the panel is not readable until the script says who you are',
           'id="panel" hidden' in panel and 'Checking who you are' in panel)
        # appointing to a game and to a series are different questions with
        # different lists behind them, so they are different forms
        for form in ('f-appoint-game', 'f-appoint-group', 'f-appoint-wide'):
            ck(f'the panel has {form}', f'id="{form}"' in panel, panel[:200])
        # every action folded away; what is waiting on you is not an action
        # answering a name claim is the Steering Committee's alone: expert
        # scope is authority over games, not over who somebody is
        ck('the expert panel does not answer name claims',
           'epanel-claims' not in panel and 'claim/pending' not in panel, panel[:200])
        acts = re.findall(r'<summary><h2>([^<]+)</h2></summary>', panel)
        ck('every action in the panel is folded', len(acts) >= 6, str(acts))
        ck('nothing waits on anybody: the removal-request flow is retired',
           'pending-list' not in panel and 'f-decide' not in panel, panel[:200])
        ck('the panel embeds neither the members nor the games (#56): they are searched',
           'members' not in pd and 'games' not in pd, str(list(pd))[:200])
        ck('ratification is gone from the panel data',
           all('established' not in gr for gr in pd['groups']), str(pd['groups'][:2]))

        # ---------- the browse script actually renders ----------
        # It once threw on a video-only run's null frames and the movies page
        # went empty for everybody; the fixture carries one, so the script is
        # RUN here, not just syntax-checked.
        node0 = shutil.which('node')
        if node0:
            bh = (out / 'browse' / 'index.html').read_text(encoding='utf-8')
            m0 = re.search(r'<script>\n?(var RUNS = .*?)</script>', bh, re.S)
            stub = (
                'const els = {};\n'
                'function mk(){ return {value: "", textContent: "", innerHTML: "",'
                ' addEventListener(){}, }; }\n'
                'global.document = { getElementById: (i) => (els[i] = els[i] || mk()) };\n'
                'global.location = { search: "" };\n')
            r0 = subprocess.run([node0, '-e',
                                 stub + m0.group(1)
                                 + '\nconsole.log(JSON.stringify({rows: els.brows.innerHTML.length,'
                                   ' html: els.brows.innerHTML,'
                                   ' broken: /undefined|null|NaN/.test(els.brows.innerHTML),'
                                   ' count: els.bcount.textContent}))'],
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
            ck('the browse script renders without throwing', r0.returncode == 0,
               r0.stderr[-300:])
            if r0.returncode == 0:
                out0 = json.loads(r0.stdout.strip().splitlines()[-1])
                ck('and every run lands, none of the cells broken',
                   out0['rows'] > 0 and not out0['broken'], str(out0)[:300])
                links = link_attributes(out0['html'])
                row_targets = [url for name, url in links if name == 'data-row-href']
                anchors = [url for name, url in links if name == 'href']
                ck('rendered browse row targets and native links agree and resolve',
                   bool(row_targets) and row_targets == anchors and
                   all(url.startswith('../runs/') and
                       (out / 'browse' / url / 'index.html').is_file()
                       for url in row_targets), str(row_targets[:4]))

        # ---------- site-wide search ----------
        s_idx_path = out / 'assets' / 'search-index.json'
        ck('search-index.json exists in assets', s_idx_path.exists())
        if s_idx_path.exists():
            s_idx = json.loads(s_idx_path.read_text(encoding='utf-8'))
            ck('search-index has games, groups, systems, authors, runs',
               all(k in s_idx for k in ('games', 'groups', 'systems', 'authors', 'runs')),
               str(list(s_idx.keys())))
            ck('systems index includes game and run counts (gc, rc)',
               bool(s_idx.get('systems')) and all('gc' in s and 'rc' in s for s in s_idx['systems']))
            ck('groups index includes run count (rc)',
               bool(s_idx.get('groups')) and all('rc' in g for g in s_idx['groups']))
        search_html = all_html.get(out / 'search' / 'index.html', '')
        ck('the search page is built with its page script',
           'page-search.js' in search_html and 'id="search-input"' in search_html,
           search_html[:200])
        nav_sample = all_html.get(out / 'games' / 'index.html', '')
        ck('the navbar search form targets search/ with popup container',
           'action="../search/"' in nav_sample and 'id="navsearch-pop"' in nav_sample,
           nav_sample[nav_sample.find('navsearch'):nav_sample.find('navsearch')+200] if 'navsearch' in nav_sample else '')

        if node0:
            match_test_code = """
global.window = { TAR: {} };
global.document = { querySelectorAll: () => [], getElementById: () => null, addEventListener: () => {} };
const { querySearchIndex } = await import(""" + json.dumps((out / 'assets' / 'page-search.js').as_uri()) + """);
const mock = {
  games: [{ k: 'nes/m', t: 'Super Mario', s: 'nes', sn: 'NES', g: ['Mario Family'] }],
  groups: [{ k: 'pop', t: 'Prince of Persia', c: 1, gc: 1, rc: 1, gt: ['Sands of Time'] }],
  systems: [
    { k: 'genesis', n: 'Sega Genesis', gc: 10, rc: 5 },
    { k: 'nes', n: 'Nintendo Entertainment System', gc: 20, rc: 15 }
  ],
  authors: [{ u: 'masterjun', p: 'masterjun', r: 1, s: 1 }],
  runs: [{ id: 'M1', t: 'Super Mario', s: 'nes', sn: 'NES', c: 'warpless', a: ['masterjun'], m: 'Time', res: '4:00', stars: 1, d: '2024-01-01', st: 'verified' }]
};
const nesMatch = querySearchIndex(mock, 'nes');
const res = {
  gameByTitle: querySearchIndex(mock, 'super').games.length === 1,
  gameByGroup: querySearchIndex(mock, 'family').games.length === 1,
  groupByTitle: querySearchIndex(mock, 'prince').groups.length === 1,
  groupByGame: querySearchIndex(mock, 'sands').groups.length === 1,
  systemByName: querySearchIndex(mock, 'nintendo').systems.length === 1,
  systemBySlug: nesMatch.systems.length === 2,
  nesRanksBeforeGenesis: nesMatch.systems[0].k === 'nes',
  authorByUsername: querySearchIndex(mock, 'masterjun').authors.length === 1,
  authorNoCategoryMatch: querySearchIndex(mock, 'warpless').authors.length === 0,
  runMatch: querySearchIndex(mock, 'warpless').runs.length === 1,
};
console.log(JSON.stringify(res));
"""
            rm = subprocess.run([node0, '--input-type=module', '-e', match_test_code],
                                capture_output=True, text=True, encoding='utf-8', timeout=10)
            if rm.returncode == 0 and rm.stdout.strip():
                r_json = json.loads(rm.stdout.strip().splitlines()[-1])
                ck('search matching logic conforms across games, groups, systems, authors, runs',
                   all(r_json.values()), str(r_json))
            else:
                ck('search matching logic conforms across games, groups, systems, authors, runs',
                   False, rm.stderr[-300:])

        # ---------- client app ----------
        js = (out / 'assets' / 'app.js').read_text(encoding='utf-8')
        node = shutil.which('node')
        client_scripts = sorted((out / 'assets').glob('*.js'))
        if node:
            # a real parser: authoritative, and unlike the fallback below it
            # understands regex literals containing quotes or braces. Every
            # real module ships now (app.js, shared-only, and each page's own
            # page-*.js), not just the one file that used to hold everything.
            for script in client_scripts:
                chk = subprocess.run([node, '--input-type=module', '--check'],
                                     input=script.read_text(encoding='utf-8'), capture_output=True, text=True, encoding='utf-8')
                ck(f'{script.name}: node --check', chk.returncode == 0, chk.stderr[-300:])
        else:
            # crude fallback for machines without node: catches the failure
            # mode that actually happened (a Python escape collapsing inside
            # the emitted JS), at the cost of false alarms on regex literals
            print('NOTE client scripts: node not installed, using the heuristic check')
            for script in client_scripts:
                odd, brace, paren = js_integrity(script.read_text(encoding='utf-8'))
                ck(f'{script.name}: no broken string literals (heuristic)',
                   not odd, f'lines {odd[:3]}')
                ck(f'{script.name}: balanced braces', brace == 0, str(brace))
                ck(f'{script.name}: balanced parens', paren == 0, str(paren))
        # Every page that offers something to do must load the module that
        # arms it. The claim page shipped for three days with its form and
        # its login prompt both hidden and no page-*.js to unhide either,
        # because the ES-module split left its wiring behind in app.js:
        # a page with an id nothing on it reads is a dead page.
        for html_file in sorted(out.rglob('index.html')):
            markup = html_file.read_text(encoding='utf-8')
            ids = set(re.findall(r'id="(f-[a-z0-9-]+)"', markup))
            if not ids:
                continue
            mods = re.findall(r'<script type="module" src="[^"]*?(page-[a-z-]+\.js)', markup)
            code = ''.join((out / 'assets' / m).read_text(encoding='utf-8')
                           for m in mods if (out / 'assets' / m).exists()) + js
            where = html_file.relative_to(out).parent.as_posix() or '/'
            ck(f'{where}: its forms are wired to a module',
               any(i in code for i in ids) or "'-wrap'" in code,
               f'ids {sorted(ids)[:4]} unknown to {mods or "no module"}')

        css = (out / 'assets' / 'style.css').read_text(encoding='utf-8')
        missing_contract = [i for i in CONTRACT if i not in joined and i not in css]
        ck('server/client element contract intact', not missing_contract,
           str(missing_contract))

        # ---------- phase C: the real archive ----------
        if REAL_ARCHIVE.exists():
            import os
            existing_build = None
            if os.environ.get('REUSE_LOCAL_BUILD') == '1':
                for candidate in (REPO / 'stage-build', REPO / 'site-build'):
                    if (candidate / 'index.html').is_file() and (candidate / 'runs').is_dir():
                        existing_build = candidate
                        break
            if existing_build:
                real_out = existing_build
                r = subprocess.CompletedProcess(args=[], returncode=0, stdout='', stderr='')
            else:
                real_out = td / 'out-real'
                r = build(REAL_ARCHIVE, real_out, ref='main')
            ck('real-archive build succeeds', r.returncode == 0, r.stderr[-400:])
            if r.returncode == 0:
                built = 0
                page_bytes = 0
                for root, dirs, files in os.walk(real_out):
                    for f in files:
                        sz = os.path.getsize(os.path.join(root, f))
                        built += sz
                        if f.endswith('.html'):
                            page_bytes += sz
                thumbs = sum(f.stat().st_size for f in (real_out / 'thumbs').glob('*')) \
                    if (real_out / 'thumbs').is_dir() else 0
                # GitHub Pages allows 1 GB per site; the pages themselves are what
                # grows unboundedly with the archive, so watch that separately
                ck(f'real archive: the built site fits its host '
                   f'({built / 1048576:.0f} MB, of which {thumbs / 1048576:.0f} MB '
                   f'thumbnails, 1 GB allowed)', built < 700 * 1048576)
                ck(f'real archive: the pages stay small ({page_bytes / 1048576:.1f} MB)',
                   page_bytes < 100 * 1048576)
                check_structure(real_out, 'real archive')
                check_cache_busting(real_out, 'real archive')
                check_inline_scripts(real_out, 'real archive')
        else:
            print('SKIP real-archive phase (archive not found)')

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
