#!/usr/bin/env python3
"""toolAssisted.run static site generator — the Controller.

Reads the archive (a checkout of ToolAssisted-run/archive) and emits the
site. Facts in, pages out: rankings, records, verification states and
tAr points are derived from the stored facts (rosters), never stored.

Architecture (see ARCHITECTURE.md):
  config.py    deployment constants (Model and View both read it)
  model.py     the archive loaded + every derivation        (Model)
  render.py    tpl() + the HTML helpers templates call    (View glue)
  assets/      app.js + style.css, real files               (View)
  templates/   the markup, Jinja2, one file per page       (View)
  views/*.py   one page family per module, data prep only (View)
  build.py     scaffolding and build order                  (Controller)

Usage: build.py [archive_dir] [out_dir]
"""
import datetime
import gzip
import json
import os
import pathlib
import re as _re
import shutil

import buildcache
from config import ARCHIVE, ARCHIVE_SERIAL, OUT, REPO_ROOT, SITE_COMMIT
import providers  # noqa: E402  (config put archivist/ on the path)
from render import init_page_reuse, ship_thumbnails

# ---------------- output scaffolding ----------------
# ---------------- build ----------------
if OUT.exists(): shutil.rmtree(OUT)
(OUT / 'assets').mkdir(parents=True)
ship_thumbnails()          # before any page is written: the pages point at them
init_page_reuse()          # arm incremental hardlinking for unchanged pages
for asset in (pathlib.Path(__file__).resolve().parent / 'assets').glob('*'):
    shutil.copy2(asset, OUT / 'assets' / asset.name)
# Frontend modules (assets/app.js, assets/page-*.js) live with the website
# source rather than the generator scaffolding; shipped further down,
# alongside the provider-name substitution they may need.
# ship the HTTPS-redirect .htaccess with every deploy (site lives at the root).
# Apache reads it; GitHub Pages ignores it and does HTTPS and HSTS itself. The
# one thing Pages cannot do is a rewrite, so the /stage/ links that predate the
# root launch are forwarded by the 404 page below instead.
_htaccess = pathlib.Path(__file__).resolve().parent.parent / '.htaccess'
if _htaccess.exists():
    shutil.copy2(_htaccess, OUT / '.htaccess')
# design mocks ride along at /mock/ so a console-bound reviewer can look at
# them on the live site; the page is self-contained, noindexed, and exempt
# from the site-chrome output invariants
_mock = pathlib.Path(__file__).resolve().parent.parent / 'mockups' / 'index.html'
if _mock.exists():
    (OUT / 'mock').mkdir(exist_ok=True)
    shutil.copy2(_mock, OUT / 'mock' / 'index.html')
# GitHub Pages reads the custom domain from the repository settings, but a
# CNAME in the upload is what keeps it from ever being dropped by a deploy.
(OUT / 'CNAME').write_text('toolassisted.run\n', encoding='utf-8')
# the freshness beacon: Pages serves every page with max-age=600, so a
# browser can show a 10-minute-old leaderboard while the site is long since
# rebuilt. Each page knows the build it came from (window.TAR.v); the client
# fetches this tiny file uncached and offers a refresh when they differ.
(OUT / 'assets' / 'buildstamp.json').write_text(json.dumps(
    {'v': SITE_COMMIT or 'dev',
     'serial': ARCHIVE_SERIAL,
     'built': datetime.datetime.now(datetime.timezone.utc)
              .strftime('%Y-%m-%dT%H:%M:%SZ')}), encoding='utf-8')
(OUT / 'runs').mkdir()
(OUT / 'authors').mkdir()
(OUT / 'policy').mkdir()



# ---------------- the pages, in build order ----------------
import views.run_pages  # noqa: F401,E402  (renders its pages on import)
import views.game_pages  # noqa: F401,E402  (renders its pages on import)
import views.member_pages  # noqa: F401,E402  (renders its pages on import)
import views.browse  # noqa: F401,E402  (renders its pages on import)
import views.search  # noqa: F401,E402  (renders its pages on import)
import views.games_index  # noqa: F401,E402  (renders its pages on import)
import views.members_index  # noqa: F401,E402  (renders its pages on import)
import views.panels  # noqa: F401,E402  (renders its pages on import)
import views.contribute  # noqa: F401,E402  (renders its pages on import)
import views.submit  # noqa: F401,E402  (renders its pages on import)
import views.create_pages  # noqa: F401,E402  (renders its pages on import)
import views.tools  # noqa: F401,E402  (renders its pages on import)
import views.claim_import  # noqa: F401,E402  (renders its pages on import)
import views.home  # noqa: F401,E402  (renders its pages on import)
import views.sitelog  # noqa: F401,E402  (renders its pages on import)

# ---------------- shared assets ----------------
# ---- shared client scripts ----
# The client scripts are real files (assets/app.js, assets/page-*.js): the
# frontend lives apart from the backend and meets it only through the
# archivist's JSON API and the JSON blobs embedded in pages. Shipped
# verbatim, except the accepted-platform substitutions (from the providers
# module), which land wherever ENCODE_HOSTS/ENCODE_NAMES actually appear
# (today, only the submit page's encode-link check).
_LOCAL_IMPORT_RE = _re.compile(r"""(from\s+['"])(\./[^'"?]+\.js)(['"])""")
_ASSET_VER = SITE_COMMIT or 'dev'

def _ship_script(name):
    src = (
        (REPO_ROOT / 'assets' / name).read_text(encoding='utf-8')
        .replace('ENCODE_HOSTS', '|'.join(providers.ALL_HOSTS))
        .replace('ENCODE_NAMES', ' · '.join(providers.names()))
    )
    # Stamp relative ES module imports with ?v=<SITE_COMMIT> so immutable
    # edge/browser caching can never serve a stale imported shared module.
    src = _LOCAL_IMPORT_RE.sub(rf'\1\2?v={_ASSET_VER}\3', src)
    (OUT / 'assets' / name).write_text(src, encoding='utf-8')


for _script in (REPO_ROOT / 'assets').glob('*.js'):
    _ship_script(_script.name)

# ---- stylesheets ----
# Every real CSS file in assets/ is shipped verbatim, including page-specific
# rules such as the floating run video frame.
for _css in sorted((REPO_ROOT / 'assets').glob('*.css')):
    (OUT / 'assets' / _css.name).write_text(_css.read_text(encoding='utf-8'),
                                            encoding='utf-8')

# ---- data assets ----
for _json in sorted((REPO_ROOT / 'assets').glob('*.json')):
    (OUT / 'assets' / _json.name).write_text(_json.read_text(encoding='utf-8'),
                                            encoding='utf-8')
if (ARCHIVE / 'emulators.json').exists():
    (OUT / 'assets' / 'emulators.json').write_text((ARCHIVE / 'emulators.json').read_text(encoding='utf-8'),
                                                   encoding='utf-8')

_st = buildcache.stats()
print(f'built -> {OUT} (pages: {_st["reused"]} reused, {_st["rendered"]} rendered; '
      f'media: {_st["linked_media"]} linked, {_st["copied_media"]} copied; '
      f'webp: {_st["webp_hits"]} cached, {_st["webp_misses"]} built; '
      f'walls: {_st["wall_hits"]} cached, {_st["wall_misses"]} built)')

# ---------------- search engines: sitemap and robots ----------------
# Every public content page, with the day it last changed; tooling pages
# (submit, panels, editors, mocks) carry noindex and stay out of the map.
# Automatically switches to a <sitemapindex> + chunked /sitemaps/sitemap-N.xml
# well below the 50,000-URL protocol cap as the archive grows over years.
from render import INDEXED_PAGES
SITE = 'https://toolassisted.run'
_skip = _re.compile(r'^(submit|claim|import|expert|founder|committee|create-game|'
                    r'create-category|mock)/|/edit/$')
_entries = sorted(p for p in INDEXED_PAGES if not _skip.search(p))
_today = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
_SITEMAP_MAX_URLS = max(1, int(os.environ.get('SITEMAP_MAX_URLS', '25000')))
_sitemap_files = [OUT / 'sitemap.xml']
if len(_entries) <= _SITEMAP_MAX_URLS:
    (OUT / 'sitemap.xml').write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + ''.join(f'<url><loc>{SITE}/{_e}</loc><lastmod>{_today}</lastmod></url>\n' for _e in _entries)
        + '</urlset>\n', encoding='utf-8')
else:
    _sm_dir = OUT / 'sitemaps'
    _sm_dir.mkdir(exist_ok=True)
    _idx_rows = []
    for _i in range(0, len(_entries), _SITEMAP_MAX_URLS):
        _part = (_i // _SITEMAP_MAX_URLS) + 1
        _chunk = _entries[_i:_i + _SITEMAP_MAX_URLS]
        _sf = _sm_dir / f'sitemap-{_part}.xml'
        _sf.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + ''.join(f'<url><loc>{SITE}/{_e}</loc><lastmod>{_today}</lastmod></url>\n' for _e in _chunk)
            + '</urlset>\n', encoding='utf-8')
        _sitemap_files.append(_sf)
        _idx_rows.append(
            f'<sitemap><loc>{SITE}/sitemaps/sitemap-{_part}.xml</loc>'
            f'<lastmod>{_today}</lastmod></sitemap>\n')
    (OUT / 'sitemap.xml').write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + ''.join(_idx_rows)
        + '</sitemapindex>\n', encoding='utf-8')
(OUT / 'robots.txt').write_text(
    'User-agent: *\nAllow: /\n'
    + ''.join(f'Disallow: /{_d}/\n' for _d in ('submit', 'claim', 'import', 'expert', 'founder',
                                                 'committee', 'create-game', 'create-category', 'mock'))
    + 'Disallow: /games/*/edit/\n'
    + f'Sitemap: {SITE}/sitemap.xml\n', encoding='utf-8')
print(f'sitemap: {len(_entries)} urls' + (f' ({len(_sitemap_files) - 1} chunks)' if len(_sitemap_files) > 1 else ''))

# Precompress text assets at level 9 (mtime=0 for byte-deterministic builds)
# so nginx's `gzip_static on` serves them at zero per-request CPU cost.
_GZ_EXTS = {'.css', '.js', '.json', '.svg', '.xml'}
for _p in list((OUT / 'assets').iterdir()) + _sitemap_files:
    if not _p.is_file() or _p.name == 'buildstamp.json':
        continue
    if _p.suffix not in _GZ_EXTS:
        continue
    _raw = _p.read_bytes()
    if len(_raw) >= 256:
        (_p.with_name(_p.name + '.gz')).write_bytes(
            gzip.compress(_raw, compresslevel=9, mtime=0))

from fast_blurhash import save_disk_cache
save_disk_cache()
buildcache.finish_build(OUT)
