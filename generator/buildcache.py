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
from collections import OrderedDict
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import jinja2

_CUR_LOCK = threading.Lock()

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# Process-resident caches (persist across builds inside generator/worker.py).
_RAW_BLOBS: OrderedDict[str, bytes] = OrderedDict()
_RAW_TEXT: OrderedDict[str, str] = OrderedDict()
_RAW_BYTES_TOTAL = 0
_OID_TO_CHASH: dict[str, str] = {}
_ARRIVALS_STATE: dict = {'head': None, 'arrivals': None}
_SERIAL_STATE: dict = {'head': None, 'serial': None}
_NOTES_CACHE: OrderedDict[str, dict] = OrderedDict()
_WALL_CACHE: dict[str, tuple[str, str]] = {}   # wall_key -> (filename, sha1_12)
_PAGE_MANIFEST: dict = {'build': None, 'global': None, 'pages': {}}
_LOADED_CACHE_DIR: str | None = None
_BUILDS_SINCE_GC = 0

_JINJA_ENV = None
_JINJA_CODE_FP = None
_TPL_CACHE: dict[str, object] = {}

_MAX_BLOB_BYTES = 256 * 1024          # skip caching monolithic edits.json / huge blobs
_MAX_RAM_BYTES = 96 * 1024 * 1024     # 96 MB LRU byte ceiling across _RAW_BLOBS + _RAW_TEXT
_MAX_RAM_BLOBS = 64000                # LRU entry ceiling (never clear()-thrashes at 4k runs)
_MAX_NOTES_CACHE = 32000              # LRU ceiling for rendered notes HTML
_GC_EVERY_N_BUILDS = 20               # run disk cache GC periodically on warm workers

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
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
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
        clean_arr = {k: v for k, v in arr['arrivals'].items()
                     if isinstance(k, str) and isinstance(v, str)}
        _ARRIVALS_STATE['head'] = arr.get('head') if isinstance(arr.get('head'), str) else None
        _ARRIVALS_STATE['arrivals'] = clean_arr

    nc = _load_json_file(cache_dir / 'notes_html.json')
    if isinstance(nc, dict) and nc.get('code_fp') == _CUR['code_fp'] and isinstance(nc.get('entries'), dict):
        _NOTES_CACHE.clear()
        for k, v in nc['entries'].items():
            if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get('h'), str):
                _NOTES_CACHE[k] = v

    pm = _load_json_file(cache_dir / 'page_manifest.json')
    if isinstance(pm, dict) and isinstance(pm.get('pages'), dict):
        clean_pages = {k: v for k, v in pm['pages'].items()
                       if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get('fp'), str)}
        _PAGE_MANIFEST = {
            'build': pm.get('build') if isinstance(pm.get('build'), str) else None,
            'global': pm.get('global') if isinstance(pm.get('global'), str) else None,
            'pages': clean_pages,
        }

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
    global _RAW_BYTES_TOTAL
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
        'used_media': set(),
        'used_cardthumbs': set(),
        'used_walls': set(),
        'used_notes': set(),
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
            # Sweep superseded OIDs from RAM caches immediately so repeated
            # edits (e.g. edits.json, notes.md) never accumulate in worker.py.
            active_oids = set(oids.values())
            for dead in [k for k in _RAW_BLOBS if k not in active_oids]:
                _RAW_BYTES_TOTAL -= len(_RAW_BLOBS.pop(dead, b''))
            for dead in [k for k in _RAW_TEXT if k not in active_oids]:
                _RAW_BYTES_TOTAL -= len(_RAW_TEXT.pop(dead, ''))
            _RAW_BYTES_TOTAL = max(0, _RAW_BYTES_TOTAL)
            dead_hashes = [k for k in _OID_TO_CHASH if k not in active_oids]
            if dead_hashes:
                for dead in dead_hashes:
                    _OID_TO_CHASH.pop(dead, None)
                _CUR['dirty_hashes'] = True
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


def _evict_ram_lru():
    global _RAW_BYTES_TOTAL
    while (_RAW_BYTES_TOTAL > _MAX_RAM_BYTES
           or (len(_RAW_BLOBS) + len(_RAW_TEXT)) > _MAX_RAM_BLOBS):
        if _RAW_BLOBS and (len(_RAW_BLOBS) >= len(_RAW_TEXT)):
            _, old = _RAW_BLOBS.popitem(last=False)
            _RAW_BYTES_TOTAL = max(0, _RAW_BYTES_TOTAL - len(old))
        elif _RAW_TEXT:
            _, old = _RAW_TEXT.popitem(last=False)
            _RAW_BYTES_TOTAL = max(0, _RAW_BYTES_TOTAL - len(old))
        else:
            break


def read_json(path: pathlib.Path, rel: str | None = None):
    """Read and parse a JSON file, hitting bounded LRU RAM cache on clean git trees."""
    global _RAW_BYTES_TOTAL
    oid = blob_oid(path, rel)
    if oid is not None:
        raw = _RAW_BLOBS.get(oid)
        if raw is not None:
            _RAW_BLOBS.move_to_end(oid)
            return json.loads(raw)
        raw = path.read_bytes()
        if len(raw) <= _MAX_BLOB_BYTES:
            _RAW_BLOBS[oid] = raw
            _RAW_BYTES_TOTAL += len(raw)
            _evict_ram_lru()
        return json.loads(raw)
    return json.loads(path.read_bytes())


def read_text(path: pathlib.Path, rel: str | None = None) -> str:
    """Read UTF-8 text (errors='replace'), hitting bounded LRU RAM cache on clean git trees."""
    global _RAW_BYTES_TOTAL
    oid = blob_oid(path, rel)
    if oid is not None:
        txt = _RAW_TEXT.get(oid)
        if txt is not None:
            _RAW_TEXT.move_to_end(oid)
            return txt
        txt = path.read_text(encoding='utf-8', errors='replace')
        if len(txt) <= _MAX_BLOB_BYTES:
            _RAW_TEXT[oid] = txt
            _RAW_BYTES_TOTAL += len(txt)
            _evict_ram_lru()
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
                    ['git', 'log', '--first-parent', '--no-renames', '--diff-filter=A',
                     '--name-only', '--format=C %cI', '--reverse', f'{prev_head}..{sha}', '--', 'games'],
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
            ['git', 'log', '--first-parent', '--no-renames', '--diff-filter=A',
             '--name-only', '--format=C %cI', '--reverse', '--', 'games'],
            cwd=archive_dir, capture_output=True, text=True, timeout=300)
        if res.returncode:
            return dict(prev_map) if isinstance(prev_map, dict) else out
    except Exception:
        return dict(prev_map) if isinstance(prev_map, dict) else out
    stamp = None
    for line in res.stdout.splitlines():
        if line.startswith('C '):
            stamp = line[2:].strip()
        elif stamp and line.endswith('/run.json'):
            out.setdefault(line.rsplit('/', 2)[-2], stamp)
    if not out and isinstance(prev_map, dict) and prev_map:
        return dict(prev_map)
    if sha:
        _ARRIVALS_STATE['head'] = sha
        _ARRIVALS_STATE['arrivals'] = dict(out)
        _CUR['dirty_arrivals'] = True
    return out


def has_clean_blob(rel_posix: str) -> bool:
    """True when clean_sha is active and rel_posix is a git-tracked file."""
    return bool(_CUR['oids']) and rel_posix in _CUR['oids']


_MEDIA_PROFILES = {
    'thumb': ('opt1-t', (800, 450), 78, 24 * 1024),
    'shot':  ('opt1-s', (1280, 1280), 80, 32 * 1024),
}


def _optimize_jpeg_bytes(src: pathlib.Path, max_dim: tuple[int, int], quality: int, min_bytes: int) -> bytes | None:
    """Deterministically optimize an oversized JPEG while preserving exact filename/extension.

    Returns optimized JPEG bytes ONLY when strictly smaller than the original,
    or None to fall back to verbatim copy (synthetic test fixtures & small files).
    """
    try:
        orig_size = src.stat().st_size
        if orig_size <= min_bytes:
            return None
        from PIL import Image
        with Image.open(src) as im:
            im.load()
            if im.size[0] > max_dim[0] or im.size[1] > max_dim[1]:
                im.thumbnail(max_dim, Image.Resampling.LANCZOS)
            if im.mode != 'RGB':
                im = im.convert('RGB')
            buf = io.BytesIO()
            im.save(buf, format='JPEG', quality=quality, optimize=True, progressive=True)
            out_bytes = buf.getvalue()
        return out_bytes if (out_bytes and len(out_bytes) < orig_size) else None
    except Exception:
        return None


def try_link_media(src: pathlib.Path, dst: pathlib.Path, rel_in_arch: str | None = None,
                   profile: str | None = None) -> tuple[bool, str | None]:
    """Fast-path hardlink of a cached (optionally optimized) media asset.

    Returns (linked, cache_name). On a cache hit, links in O(1) without decoding.
    """
    dst_str = str(dst)
    dst_parent = os.path.dirname(dst_str)
    if dst_parent not in _CUR['made_dirs']:
        os.makedirs(dst_parent, exist_ok=True)
        _CUR['made_dirs'].add(dst_parent)
    media_dir_str = _CUR['media_dir_str']
    oid = _CUR['oids'].get(rel_in_arch) if (rel_in_arch and _CUR['oids']) else blob_oid(src, rel_in_arch)
    if not (media_dir_str and oid):
        return False, None
    ext = os.path.splitext(dst_str)[1].lower()
    prefix = _MEDIA_PROFILES[profile][0] + '-' if profile in _MEDIA_PROFILES else ''
    cache_name = f'{prefix}{oid}{ext}'
    _CUR['used_media'].add(cache_name)
    cached_str = f'{media_dir_str}/{cache_name}'
    try:
        os.link(cached_str, dst_str)
        _CUR['stats']['linked_media'] += 1
        return True, cache_name
    except FileExistsError:
        try:
            os.unlink(dst_str)
            os.link(cached_str, dst_str)
            _CUR['stats']['linked_media'] += 1
            return True, cache_name
        except OSError:
            return False, cache_name
    except (FileNotFoundError, OSError):
        return False, cache_name


def write_optimized_media(src: pathlib.Path, dst: pathlib.Path, cache_name: str | None = None,
                          profile: str | None = None):
    """Ship a media asset (optimizing oversized JPEGs deterministically when a
    profile is given), persisting it into SITE_CACHE_DIR/media/<cache_name>
    so subsequent builds hardlink it in O(1)."""
    dst_str = str(dst)
    dst_parent = os.path.dirname(dst_str)
    with _CUR_LOCK:
        need_dir = dst_parent not in _CUR['made_dirs']
        if need_dir:
            _CUR['made_dirs'].add(dst_parent)
        media_dir_str = _CUR['media_dir_str']
    if need_dir:
        os.makedirs(dst_parent, exist_ok=True)
    ext = os.path.splitext(dst_str)[1].lower()
    opt_bytes = None
    if profile in _MEDIA_PROFILES and ext in ('.jpg', '.jpeg'):
        _, max_dim, quality, min_bytes = _MEDIA_PROFILES[profile]
        opt_bytes = _optimize_jpeg_bytes(src, max_dim, quality, min_bytes)

    if media_dir_str and cache_name:
        with _CUR_LOCK:
            _CUR['used_media'].add(cache_name)
        os.makedirs(media_dir_str, exist_ok=True)
        cached_str = f'{media_dir_str}/{cache_name}'
        tmp = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix='.m-', suffix=ext, dir=media_dir_str)
            tmp = tmp_name
            if opt_bytes is not None:
                with os.fdopen(fd, 'wb') as fh:
                    fh.write(opt_bytes)
            else:
                os.close(fd)
                shutil.copy2(str(src), tmp_name)
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, cached_str)
            tmp = None
            try:
                os.link(cached_str, dst_str)
            except FileExistsError:
                os.unlink(dst_str)
                os.link(cached_str, dst_str)
            with _CUR_LOCK:
                _CUR['stats']['linked_media'] += 1
            return
        except OSError:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    if opt_bytes is not None:
        dst.write_bytes(opt_bytes)
    else:
        shutil.copy2(str(src), dst_str)
    with _CUR_LOCK:
        _CUR['stats']['copied_media'] += 1


def link_or_copy_media(src: pathlib.Path, dst: pathlib.Path, rel_in_arch: str | None = None,
                       profile: str | None = None):
    """Ship an immutable media asset (thumb/shot) into OUT via hardlink from
    SITE_CACHE_DIR/media/ when possible, never linking into BUILD_TREE."""
    linked, cache_name = try_link_media(src, dst, rel_in_arch, profile=profile)
    if linked:
        return
    write_optimized_media(src, dst, cache_name=cache_name, profile=profile)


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
    _CUR['used_cardthumbs'].add(f'{oid}.webp')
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
    _CUR['used_walls'].add(fname)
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
        _CUR['used_walls'].add(fname)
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
    if not isinstance(entry, dict) or not isinstance(entry.get('h'), str):
        if entry is not None:
            _NOTES_CACHE.pop(cache_key, None)
            _CUR['dirty_notes'] = True
        return None
    try:
        rs = entry.get('rs', ())
        for rid, expected in rs:
            if run_sig_fn(rid) != expected:
                return None
        for uname, expected in entry.get('us', ()):
            if user_sig_fn(uname) != expected:
                return None
    except (TypeError, ValueError):
        _NOTES_CACHE.pop(cache_key, None)
        _CUR['dirty_notes'] = True
        return None
    _NOTES_CACHE.move_to_end(cache_key)
    _CUR['used_notes'].add(cache_key)
    _CUR['stats']['notes_hits'] += 1
    return entry['h'], [rid for rid, _ in rs]


def notes_cache_put(cache_key: str, html_str: str, run_sigs: list, user_sigs: list):
    while len(_NOTES_CACHE) >= _MAX_NOTES_CACHE:
        _NOTES_CACHE.popitem(last=False)
    _NOTES_CACHE[cache_key] = {'h': html_str, 'rs': run_sigs, 'us': user_sigs}
    _CUR['used_notes'].add(cache_key)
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
    if not isinstance(prev_entry, dict) or prev_entry.get('fp') != page_fp:
        return False
    deps = prev_entry.get('deps')
    if deps:
        if run_sig_fn is None:
            return False
        try:
            for rid, sig in deps:
                if run_sig_fn(rid) != sig:
                    return False
        except (TypeError, ValueError):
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


def _gc_disk_caches(cache_dir: pathlib.Path):
    """Reclaim unreferenced files in SITE_CACHE_DIR/{media,cardthumbs,walls}
    whose link count is 1 (proving neither current nor predecessor build
    hardlinks them), plus orphaned temp dotfiles older than 1 hour."""
    now = time.time()
    for sub, used in (
        ('media', _CUR.get('used_media') or set()),
        ('cardthumbs', _CUR.get('used_cardthumbs') or set()),
        ('walls', _CUR.get('used_walls') or set()),
    ):
        d = cache_dir / sub
        if not d.is_dir():
            continue
        for ent in os.scandir(d):
            if not ent.is_file(follow_symlinks=False):
                continue
            name = ent.name
            try:
                st = ent.stat(follow_symlinks=False)
            except OSError:
                continue
            if name.startswith('.'):
                if now - st.st_mtime > 3600:
                    try:
                        os.unlink(ent.path)
                    except OSError:
                        pass
                continue
            # Only delete unreferenced cache files when st_nlink == 1 (zero live
            # builds hardlink this inode) and clean_sha tracked the full build.
            if name not in used and st.st_nlink == 1 and (now - st.st_mtime > 300):
                try:
                    os.unlink(ent.path)
                except OSError:
                    pass
    # Keep _WALL_CACHE in sync with surviving files on disk.
    walls_dir = cache_dir / 'walls'
    if walls_dir.is_dir():
        for wkey in list(_WALL_CACHE):
            fname, _ = _WALL_CACHE[wkey]
            if not (walls_dir / fname).is_file():
                _WALL_CACHE.pop(wkey, None)
    # Sweep orphaned top-level temp dotfiles in SITE_CACHE_DIR.
    for ent in os.scandir(cache_dir):
        if ent.name.startswith('.') and ent.is_file(follow_symlinks=False):
            try:
                if now - ent.stat(follow_symlinks=False).st_mtime > 3600:
                    os.unlink(ent.path)
            except OSError:
                pass


def finish_build(out_dir: pathlib.Path):
    """Persist updated caches, run periodic disk/RAM GC, and write page manifest."""
    global _PAGE_MANIFEST, _BUILDS_SINCE_GC
    cache_dir = _CUR['cache_dir']
    if _CUR['global_fp'] is not None:
        _PAGE_MANIFEST = {
            'build': out_dir.name,
            'global': _CUR['global_fp'],
            'pages': _CUR['new_pages'],
        }
    if cache_dir is None:
        return
    # Prune stale notes_html entries when a clean build finishes and dead keys exceed 20%.
    used_notes = _CUR.get('used_notes') or set()
    if _CUR['clean_sha'] and used_notes:
        stale_notes = [k for k in _NOTES_CACHE if k not in used_notes]
        if len(stale_notes) > max(64, len(used_notes) // 5):
            for k in stale_notes:
                _NOTES_CACHE.pop(k, None)
            _CUR['dirty_notes'] = True
    if _CUR['dirty_arrivals'] and _ARRIVALS_STATE.get('head'):
        _atomic_write_json(cache_dir / 'arrivals.json', _ARRIVALS_STATE)
    if _CUR['dirty_hashes']:
        _atomic_write_json(cache_dir / 'media_hashes.json', _OID_TO_CHASH)
    if _CUR['dirty_notes']:
        _atomic_write_json(cache_dir / 'notes_html.json', {
            'code_fp': _CUR['code_fp'],
            'entries': dict(_NOTES_CACHE),
        })
    if _CUR['global_fp'] is not None:
        _atomic_write_json(cache_dir / 'page_manifest.json', _PAGE_MANIFEST)
    # Periodic disk cache GC on clean builds (and on first build of a worker).
    if _CUR['clean_sha'] and (_CUR.get('used_media') or _CUR.get('used_walls')):
        _BUILDS_SINCE_GC += 1
        if _BUILDS_SINCE_GC == 1 or _BUILDS_SINCE_GC % _GC_EVERY_N_BUILDS == 0:
            try:
                _gc_disk_caches(cache_dir)
                import fast_blurhash
                active_chashes = set(_OID_TO_CHASH.values())
                if active_chashes:
                    fast_blurhash.prune_disk_cache(active_chashes)
                    fast_blurhash.save_disk_cache()
            except Exception:
                pass
