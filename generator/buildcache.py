"""Cross-build caching and incremental hardlink reuse for the site generator.

Strictly optional and stored outside the built site directory (SITE_CACHE_DIR):
- Standalone `python3 generator/build.py <archive> <out>` works with zero cache
  state and produces byte-identical output.
- On the live host (and inside the persistent warm worker), `SITE_CACHE_DIR`
  and `SITE_PREV_BUILD` let unchanged media, wall JPEGs, git arrival stamps,
  rendered notes, and unchanged HTML pages be reused with exact input
  fingerprints, dropping rebuilds from ~21s to under a second while staying
  100% byte-identical to a fresh cold build.
"""
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import jinja2

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# Process-resident caches (persist across builds inside generator/worker.py).
_RAW_BLOBS: dict[str, bytes] = {}
_RAW_TEXT: dict[str, str] = {}
_OID_TO_CHASH: dict[str, str] = {}
_ARRIVALS_STATE: dict = {'head': None, 'arrivals': None}
_SERIAL_STATE: dict = {'head': None, 'serial': None}
_NOTES_CACHE: dict[str, dict] = {}
_WALL_CACHE: dict[str, tuple[str, str]] = {}   # wall_key -> (filename, sha1_12)
_PAGE_MANIFEST: dict = {'build': None, 'global': None, 'pages': {}}
_LOADED_CACHE_DIR: str | None = None

_JINJA_ENV = None
_JINJA_CODE_FP = None
_TPL_CACHE: dict[str, object] = {}

_MAX_RAM_BLOBS = 12000
_MAX_NOTES_CACHE = 4000

# Per-build session state (reset on every init_build()).
_CUR = {
    'archive': None,
    'archive_str': '',
    'out': None,
    'cache_dir': None,
    'prev_build': None,
    'clean_sha': None,
    'oids': {},          # rel_posix_path -> git blob oid (only on clean trees)
    'code_fp': '',
    'global_fp': None,
    'can_reuse': False,
    'new_pages': {},
    'dirty_arrivals': False,
    'dirty_hashes': False,
    'dirty_notes': False,
    'stats': {'reused': 0, 'rendered': 0, 'linked_media': 0, 'copied_media': 0,
              'wall_hits': 0, 'wall_misses': 0, 'notes_hits': 0, 'notes_misses': 0,
              'webp_hits': 0, 'webp_misses': 0},
}


def _atomic_write_json(path: pathlib.Path, obj):
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        blob = json.dumps(obj, separators=(',', ':'), ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
        tmp = pathlib.Path(tmp_name)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(blob)
        os.replace(tmp, path)
        tmp = None
    except OSError:
        pass
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _load_json_file(path: pathlib.Path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _compute_code_fp() -> str:
    """Fast fingerprint of generator code, templates, and notes/provider modules."""
    h = hashlib.sha1()
    roots = (
        REPO_ROOT / 'generator',
        REPO_ROOT / 'archivist' / 'wikitext',
    )
    singles = (
        REPO_ROOT / 'archivist' / 'markup.py',
        REPO_ROOT / 'archivist' / 'notes_upgrade.py',
        REPO_ROOT / 'archivist' / 'providers.py',
    )
    entries = []
    for root in roots:
        if not root.is_dir():
            continue
        for p in root.rglob('*'):
            if p.suffix in ('.py', '.html', '.json') and '__pycache__' not in p.parts:
                try:
                    st = p.stat()
                    entries.append((p.relative_to(REPO_ROOT).as_posix(), st.st_size, st.st_mtime_ns))
                except OSError:
                    pass
    for p in singles:
        if p.is_file():
            try:
                st = p.stat()
                entries.append((p.relative_to(REPO_ROOT).as_posix(), st.st_size, st.st_mtime_ns))
            except OSError:
                pass
    entries.sort()
    for rel, sz, mt in entries:
        h.update(f'{rel}\0{sz}\0{mt}\n'.encode())
    return h.hexdigest()[:16]


def _load_disk_caches(cache_dir: pathlib.Path):
    global _LOADED_CACHE_DIR, _PAGE_MANIFEST
    cstr = str(cache_dir)
    if _LOADED_CACHE_DIR == cstr:
        return
    _LOADED_CACHE_DIR = cstr
    cache_dir.mkdir(parents=True, exist_ok=True)

    mh = _load_json_file(cache_dir / 'media_hashes.json')
    if isinstance(mh, dict):
        _OID_TO_CHASH.update({k: v for k, v in mh.items() if isinstance(k, str) and isinstance(v, str)})

    arr = _load_json_file(cache_dir / 'arrivals.json')
    if isinstance(arr, dict) and isinstance(arr.get('arrivals'), dict):
        _ARRIVALS_STATE['head'] = arr.get('head')
        _ARRIVALS_STATE['arrivals'] = arr['arrivals']

    nc = _load_json_file(cache_dir / 'notes_html.json')
    if isinstance(nc, dict) and nc.get('code_fp') == _CUR['code_fp'] and isinstance(nc.get('entries'), dict):
        _NOTES_CACHE.clear()
        _NOTES_CACHE.update(nc['entries'])

    pm = _load_json_file(cache_dir / 'page_manifest.json')
    if isinstance(pm, dict) and isinstance(pm.get('pages'), dict):
        _PAGE_MANIFEST = pm

    walls_dir = cache_dir / 'walls'
    if walls_dir.is_dir():
        for wf in walls_dir.glob('*.jpg'):
            stem = wf.stem
            if '-' in stem:
                wkey, v = stem.rsplit('-', 1)
                if len(v) == 12:
                    _WALL_CACHE[wkey] = (wf.name, v)


def init_build(archive_dir: pathlib.Path, out_dir: pathlib.Path):
    """Initialize per-build cache state from environment variables."""
    cache_env = os.environ.get('SITE_CACHE_DIR', '').strip()
    prev_env = os.environ.get('SITE_PREV_BUILD', '').strip()
    clean_sha = os.environ.get('SITE_CLEAN_TREE_SHA', '').strip() or None

    cache_dir = pathlib.Path(cache_env) if cache_env else None
    prev_build = pathlib.Path(prev_env) if prev_env and pathlib.Path(prev_env).is_dir() else None

    code_fp = _compute_code_fp()
    _CUR.update({
        'archive': archive_dir,
        'archive_str': str(archive_dir).rstrip('/') + '/',
        'out': out_dir,
        'out_str': str(out_dir),
        'cache_dir': cache_dir,
        'media_dir_str': str(cache_dir / 'media') if cache_dir else '',
        'cardthumbs_dir_str': str(cache_dir / 'cardthumbs') if cache_dir else '',
        'prev_build': prev_build,
        'prev_str': str(prev_build) if prev_build else '',
        'clean_sha': clean_sha,
        'oids': {},
        'code_fp': code_fp,
        'global_fp': None,
        'can_reuse': False,
        'new_pages': {},
        'made_dirs': set(),
        'dirty_arrivals': False,
        'dirty_hashes': False,
        'dirty_notes': False,
        'stats': {'reused': 0, 'rendered': 0, 'linked_media': 0, 'copied_media': 0,
                  'wall_hits': 0, 'wall_misses': 0, 'notes_hits': 0, 'notes_misses': 0,
                  'webp_hits': 0, 'webp_misses': 0},
    })

    if cache_dir is not None:
        _load_disk_caches(cache_dir)

    # Populate git blob OIDs only when the caller guarantees a clean checkout
    # at clean_sha (sitebuild.py's detached BUILD_TREE). Uncommitted changes in
    # local dev or test temp dirs never set SITE_CLEAN_TREE_SHA.
    if clean_sha:
        try:
            r = subprocess.run(['git', '-C', str(archive_dir), 'ls-tree', '-r', clean_sha],
                               capture_output=True, text=True, check=True, timeout=60)
            oids = {}
            for line in r.stdout.splitlines():
                meta, path = line.split('\t', 1)
                oids[path] = meta.split()[2]
            _CUR['oids'] = oids
        except Exception:
            _CUR['oids'] = {}
            _CUR['clean_sha'] = None


def code_fp() -> str:
    return _CUR['code_fp']


def clean_sha() -> str | None:
    return _CUR['clean_sha']


def stats() -> dict:
    return dict(_CUR['stats'])


def archive_serial_fast(archive_dir: pathlib.Path) -> int:
    """Fast git commit count using process-resident serial state when HEAD advances by 1."""
    sha = _CUR['clean_sha']
    if sha and _SERIAL_STATE['head'] == sha and _SERIAL_STATE['serial'] is not None:
        return _SERIAL_STATE['serial']
    if sha and _SERIAL_STATE['head'] and _SERIAL_STATE['serial'] is not None:
        try:
            p = subprocess.run(['git', '-C', str(archive_dir), 'rev-parse', f'{sha}^'],
                               capture_output=True, text=True, check=True, timeout=15)
            if p.stdout.strip() == _SERIAL_STATE['head']:
                _SERIAL_STATE['head'] = sha
                _SERIAL_STATE['serial'] += 1
                return _SERIAL_STATE['serial']
        except Exception:
            pass
    try:
        n = int(subprocess.run(['git', 'rev-list', '--count', 'HEAD'],
                               cwd=archive_dir, capture_output=True, text=True,
                               check=True, timeout=60).stdout)
        if sha:
            _SERIAL_STATE['head'] = sha
            _SERIAL_STATE['serial'] = n
        return n
    except Exception:
        return 0


def rel_in_archive(path: pathlib.Path) -> str | None:
    s = str(path)
    prefix = _CUR['archive_str']
    if prefix and s.startswith(prefix):
        return s[len(prefix):]
    return None


def blob_oid(path: pathlib.Path, rel: str | None = None) -> str | None:
    if not _CUR['oids']:
        return None
    if rel is None:
        rel = rel_in_archive(path)
    return _CUR['oids'].get(rel) if rel else None


def read_json(path: pathlib.Path, rel: str | None = None):
    """Read and parse a JSON file, hitting RAM raw-bytes cache on clean git trees."""
    oid = blob_oid(path, rel)
    if oid is not None:
        raw = _RAW_BLOBS.get(oid)
        if raw is None:
            raw = path.read_bytes()
            if len(_RAW_BLOBS) > _MAX_RAM_BLOBS:
                _RAW_BLOBS.clear()
            _RAW_BLOBS[oid] = raw
        return json.loads(raw)
    return json.loads(path.read_bytes())


def read_text(path: pathlib.Path, rel: str | None = None) -> str:
    """Read UTF-8 text (errors='replace'), hitting RAM text cache on clean git trees."""
    oid = blob_oid(path, rel)
    if oid is not None:
        txt = _RAW_TEXT.get(oid)
        if txt is None:
            txt = path.read_text(encoding='utf-8', errors='replace')
            if len(_RAW_TEXT) > _MAX_RAM_BLOBS:
                _RAW_TEXT.clear()
            _RAW_TEXT[oid] = txt
        return txt
    return path.read_text(encoding='utf-8', errors='replace')


def chash_for_path(path: pathlib.Path) -> tuple[str | None, str | None]:
    """Return (blob_oid, cached_chash) for an image file when available."""
    oid = blob_oid(path)
    if not oid:
        return None, None
    return oid, _OID_TO_CHASH.get(oid)


def remember_chash(oid: str | None, chash: str | None):
    if oid and chash and _OID_TO_CHASH.get(oid) != chash:
        _OID_TO_CHASH[oid] = chash
        _CUR['dirty_hashes'] = True


def get_arrivals(archive_dir: pathlib.Path) -> dict[str, str]:
    """Incremental git arrival timestamps for runs, falling back to full git log."""
    sha = _CUR['clean_sha']
    if not sha:
        try:
            r = subprocess.run(['git', '-C', str(archive_dir), 'rev-parse', 'HEAD'],
                               capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                sha = r.stdout.strip() or None
        except Exception:
            sha = None

    prev_head = _ARRIVALS_STATE.get('head')
    prev_map = _ARRIVALS_STATE.get('arrivals')

    if sha and prev_head == sha and isinstance(prev_map, dict):
        return dict(prev_map)

    if sha and prev_head and isinstance(prev_map, dict):
        try:
            anc = subprocess.run(['git', '-C', str(archive_dir), 'merge-base', '--is-ancestor', prev_head, sha],
                                 capture_output=True, text=True, timeout=15)
            if anc.returncode == 0:
                res = subprocess.run(
                    ['git', 'log', '--diff-filter=A', '--name-only', '--format=C %cI',
                     '--reverse', f'{prev_head}..{sha}', '--', 'games'],
                    cwd=archive_dir, capture_output=True, text=True, timeout=60)
                if res.returncode == 0:
                    merged = dict(prev_map)
                    stamp = None
                    for line in res.stdout.splitlines():
                        if line.startswith('C '):
                            stamp = line[2:].strip()
                        elif stamp and line.endswith('/run.json'):
                            merged.setdefault(line.rsplit('/', 2)[-2], stamp)
                    _ARRIVALS_STATE['head'] = sha
                    _ARRIVALS_STATE['arrivals'] = merged
                    _CUR['dirty_arrivals'] = True
                    return dict(merged)
        except Exception:
            pass

    out = {}
    try:
        res = subprocess.run(
            ['git', 'log', '--diff-filter=A', '--name-only', '--format=C %cI',
             '--reverse', '--', 'games'],
            cwd=archive_dir, capture_output=True, text=True, timeout=120)
        if res.returncode:
            return out
    except Exception:
        return out
    stamp = None
    for line in res.stdout.splitlines():
        if line.startswith('C '):
            stamp = line[2:].strip()
        elif stamp and line.endswith('/run.json'):
            out.setdefault(line.rsplit('/', 2)[-2], stamp)
    if sha:
        _ARRIVALS_STATE['head'] = sha
        _ARRIVALS_STATE['arrivals'] = dict(out)
        _CUR['dirty_arrivals'] = True
    return out


def has_clean_blob(rel_posix: str) -> bool:
    """True when clean_sha is active and rel_posix is a git-tracked file."""
    return bool(_CUR['oids']) and rel_posix in _CUR['oids']


def link_or_copy_media(src: pathlib.Path, dst: pathlib.Path, rel_in_arch: str | None = None):
    """Ship an immutable media asset (thumb/shot) into OUT via hardlink from
    SITE_CACHE_DIR/media/<oid><ext> when possible, never linking into BUILD_TREE."""
    dst_str = str(dst)
    dst_parent = os.path.dirname(dst_str)
    if dst_parent not in _CUR['made_dirs']:
        os.makedirs(dst_parent, exist_ok=True)
        _CUR['made_dirs'].add(dst_parent)
    media_dir_str = _CUR['media_dir_str']
    oid = _CUR['oids'].get(rel_in_arch) if (rel_in_arch and _CUR['oids']) else blob_oid(src, rel_in_arch)
    if media_dir_str and oid:
        ext = os.path.splitext(dst_str)[1].lower()
        cached_str = f'{media_dir_str}/{oid}{ext}'
        try:
            os.link(cached_str, dst_str)
            _CUR['stats']['linked_media'] += 1
            return
        except FileExistsError:
            os.unlink(dst_str)
            os.link(cached_str, dst_str)
            _CUR['stats']['linked_media'] += 1
            return
        except FileNotFoundError:
            if media_dir_str not in _CUR['made_dirs']:
                os.makedirs(media_dir_str, exist_ok=True)
                _CUR['made_dirs'].add(media_dir_str)
            tmp = None
            try:
                fd, tmp_name = tempfile.mkstemp(prefix='.m-', suffix=ext, dir=media_dir_str)
                os.close(fd)
                tmp = tmp_name
                shutil.copy2(str(src), tmp_name)
                os.chmod(tmp_name, 0o644)
                os.replace(tmp_name, cached_str)
                tmp = None
                os.link(cached_str, dst_str)
                _CUR['stats']['linked_media'] += 1
                return
            except OSError:
                if tmp is not None:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
        except OSError:
            pass
    shutil.copy2(str(src), dst_str)
    _CUR['stats']['copied_media'] += 1


def try_link_card_webp(src: pathlib.Path, dst: pathlib.Path, rel_in_arch: str | None = None) -> tuple[bool, str | None]:
    """Fast-path hardlink of a cached 480x270 card WebP thumbnail.

    Returns (linked, cache_key). On a cache hit, dst is linked in O(1) without
    decoding the image; on a miss, returns (False, cache_key) so the caller can
    encode misses in parallel.
    """
    ct_dir = _CUR.get('cardthumbs_dir_str') or ''
    if not ct_dir:
        return False, None
    oid = _CUR['oids'].get(rel_in_arch) if (rel_in_arch and _CUR['oids']) else blob_oid(src, rel_in_arch)
    if not oid:
        return False, None
    cached_str = f'{ct_dir}/{oid}.webp'
    dst_str = str(dst)
    try:
        os.link(cached_str, dst_str)
        _CUR['stats']['webp_hits'] += 1
        return True, oid
    except FileExistsError:
        try:
            os.unlink(dst_str)
            os.link(cached_str, dst_str)
            _CUR['stats']['webp_hits'] += 1
            return True, oid
        except OSError:
            return False, oid
    except FileNotFoundError:
        return False, oid
    except OSError:
        return False, oid


def write_card_webp(src: pathlib.Path, dst: pathlib.Path, cache_key: str | None = None) -> bool:
    """Encode a deterministic 480x270 WebP card thumbnail (never upscaling tiny
    images), persisting it into SITE_CACHE_DIR/cardthumbs/<cache_key>.webp when
    available so subsequent builds reuse it via hardlink."""
    try:
        from PIL import Image
    except ImportError:
        return False
    try:
        with Image.open(src) as im:
            im.load()
            if im.mode not in ('RGB', 'RGBA'):
                im = im.convert('RGB')
            im.thumbnail((480, 270), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format='WEBP', quality=80, method=4)
            webp_bytes = buf.getvalue()
    except Exception:
        return False
    if not webp_bytes:
        return False
    ct_dir = _CUR.get('cardthumbs_dir_str') or ''
    dst_str = str(dst)
    if ct_dir and cache_key:
        os.makedirs(ct_dir, exist_ok=True)
        cached_str = f'{ct_dir}/{cache_key}.webp'
        tmp = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix='.cw-', suffix='.webp', dir=ct_dir)
            tmp = tmp_name
            with os.fdopen(fd, 'wb') as fh:
                fh.write(webp_bytes)
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, cached_str)
            tmp = None
            try:
                os.link(cached_str, dst_str)
            except FileExistsError:
                os.unlink(dst_str)
                os.link(cached_str, dst_str)
            return True
        except OSError:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    try:
        dst.write_bytes(webp_bytes)
        return True
    except OSError:
        return False


def record_webp_misses(n: int):
    _CUR['stats']['webp_misses'] += n


def wall_cache_get(wall_key: str, dst: pathlib.Path) -> str | None:
    """If wall_key is cached, link/copy into dst and return its 12-char sha1 stamp."""
    cache_dir = _CUR['cache_dir']
    if cache_dir is None:
        return None
    entry = _WALL_CACHE.get(wall_key)
    if not entry:
        return None
    fname, v = entry
    cached = cache_dir / 'walls' / fname
    if not cached.is_file():
        _WALL_CACHE.pop(wall_key, None)
        return None
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists():
            dst.unlink()
        os.link(cached, dst)
    except OSError:
        shutil.copy2(cached, dst)
    _CUR['stats']['wall_hits'] += 1
    return v


def wall_cache_put(wall_key: str, dst: pathlib.Path, jpg_bytes: bytes) -> str:
    """Write wall JPEG to dst and cache it under SITE_CACHE_DIR/walls/."""
    v = hashlib.sha1(jpg_bytes).hexdigest()[:12]
    dst.parent.mkdir(parents=True, exist_ok=True)
    cache_dir = _CUR['cache_dir']
    if cache_dir is not None:
        walls_dir = cache_dir / 'walls'
        walls_dir.mkdir(parents=True, exist_ok=True)
        fname = f'{wall_key}-{v}.jpg'
        cached = walls_dir / fname
        if not cached.is_file():
            tmp = None
            try:
                fd, tmp_name = tempfile.mkstemp(prefix='.w-', suffix='.jpg', dir=str(walls_dir))
                tmp = pathlib.Path(tmp_name)
                with os.fdopen(fd, 'wb') as fh:
                    fh.write(jpg_bytes)
                os.chmod(tmp, 0o644)
                os.replace(tmp, cached)
                tmp = None
            except OSError:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
                cached = None
        if cached is not None and cached.is_file():
            _WALL_CACHE[wall_key] = (fname, v)
            try:
                if dst.exists():
                    dst.unlink()
                os.link(cached, dst)
                _CUR['stats']['wall_misses'] += 1
                return v
            except OSError:
                pass
    dst.write_bytes(jpg_bytes)
    _CUR['stats']['wall_misses'] += 1
    return v


def notes_cache_get(cache_key: str, run_sig_fn, user_sig_fn):
    """Return (html, run_ids) if every recorded run/user ref still matches, else None."""
    entry = _NOTES_CACHE.get(cache_key)
    if not entry:
        return None
    rs = entry.get('rs', ())
    for rid, expected in rs:
        if run_sig_fn(rid) != expected:
            return None
    for uname, expected in entry.get('us', ()):
        if user_sig_fn(uname) != expected:
            return None
    _CUR['stats']['notes_hits'] += 1
    return entry['h'], [rid for rid, _ in rs]


def notes_cache_put(cache_key: str, html_str: str, run_sigs: list, user_sigs: list):
    if len(_NOTES_CACHE) > _MAX_NOTES_CACHE:
        _NOTES_CACHE.clear()
    _NOTES_CACHE[cache_key] = {'h': html_str, 'rs': run_sigs, 'us': user_sigs}
    _CUR['dirty_notes'] = True
    _CUR['stats']['notes_misses'] += 1


def get_jinja_env(templates_dir: pathlib.Path, globals_map: dict, filters_map: dict):
    """Return a cached Jinja2 Environment (auto_reload=False) with fresh build globals."""
    global _JINJA_ENV, _JINJA_CODE_FP
    cfp = _CUR['code_fp']
    if _JINJA_ENV is None or _JINJA_CODE_FP != cfp:
        _JINJA_ENV = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(templates_dir)),
            autoescape=True,
            auto_reload=False,
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=True,
            undefined=jinja2.StrictUndefined,
        )
        _TPL_CACHE.clear()
        _JINJA_CODE_FP = cfp
    _JINJA_ENV.globals.update(globals_map)
    _JINJA_ENV.filters.update(filters_map)
    # Imported macro templates (_cards.html, _game_cards.html, _game_rows.html,
    # etc.) cache a default Module bound to the globals active on first import.
    # Resetting _module forces each macro module to rebind to this build's
    # model/render closures while keeping compiled template bytecode intact.
    if _JINJA_ENV.cache:
        for tmpl in _JINJA_ENV.cache.values():
            tmpl._module = None
    for tmpl in _TPL_CACHE.values():
        tmpl._module = None
    return _JINJA_ENV


def get_template(env, name: str):
    t = _TPL_CACHE.get(name)
    if t is None:
        t = env.get_template(name)
        _TPL_CACHE[name] = t
    return t


def start_page_reuse(global_fp: str):
    """Enable per-page hardlink reuse when PREV_BUILD matches the manifest's build & global chrome."""
    _CUR['global_fp'] = global_fp
    prev = _CUR['prev_build']
    _CUR['can_reuse'] = bool(
        prev is not None
        and _PAGE_MANIFEST.get('build') == prev.name
        and _PAGE_MANIFEST.get('global') == global_fp
        and isinstance(_PAGE_MANIFEST.get('pages'), dict)
    )


def can_reuse_pages() -> bool:
    return _CUR['can_reuse']


def fp_hash(obj) -> str:
    """Stable compact SHA-1 fingerprint of JSON-serializable page inputs."""
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return hashlib.sha1(raw).hexdigest()[:20]


def try_reuse_page(rel_out: str, page_fp: str, run_sig_fn=None) -> bool:
    """Hardlink rel_out from PREV_BUILD if its fingerprint and tracked run refs match."""
    if not _CUR['can_reuse']:
        return False
    prev_entry = _PAGE_MANIFEST['pages'].get(rel_out)
    if not prev_entry or prev_entry.get('fp') != page_fp:
        return False
    deps = prev_entry.get('deps')
    if deps:
        if run_sig_fn is None:
            return False
        for rid, sig in deps:
            if run_sig_fn(rid) != sig:
                return False
    src = f"{_CUR['prev_str']}/{rel_out}"
    dst = f"{_CUR['out_str']}/{rel_out}"
    parent = os.path.dirname(dst)
    if parent not in _CUR['made_dirs']:
        os.makedirs(parent, exist_ok=True)
        _CUR['made_dirs'].add(parent)
    try:
        os.link(src, dst)
    except FileExistsError:
        try:
            os.unlink(dst)
            os.link(src, dst)
        except OSError:
            return False
    except OSError:
        return False
    _CUR['new_pages'][rel_out] = prev_entry
    _CUR['stats']['reused'] += 1
    return True


def record_page(rel_out: str, page_fp: str, deps=None):
    entry = {'fp': page_fp}
    if deps:
        entry['deps'] = deps
    _CUR['new_pages'][rel_out] = entry
    _CUR['stats']['rendered'] += 1


def finish_build(out_dir: pathlib.Path):
    """Persist updated caches and the new page manifest atomically to SITE_CACHE_DIR."""
    global _PAGE_MANIFEST
    cache_dir = _CUR['cache_dir']
    if _CUR['global_fp'] is not None:
        _PAGE_MANIFEST = {
            'build': out_dir.name,
            'global': _CUR['global_fp'],
            'pages': _CUR['new_pages'],
        }
    if cache_dir is None:
        return
    if _CUR['dirty_arrivals'] and _ARRIVALS_STATE.get('head'):
        _atomic_write_json(cache_dir / 'arrivals.json', _ARRIVALS_STATE)
    if _CUR['dirty_hashes']:
        _atomic_write_json(cache_dir / 'media_hashes.json', _OID_TO_CHASH)
    if _CUR['dirty_notes']:
        _atomic_write_json(cache_dir / 'notes_html.json', {
            'code_fp': _CUR['code_fp'],
            'entries': _NOTES_CACHE,
        })
    if _CUR['global_fp'] is not None:
        _atomic_write_json(cache_dir / 'page_manifest.json', _PAGE_MANIFEST)
