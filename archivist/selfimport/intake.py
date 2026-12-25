import datetime
import hashlib
import json
import pathlib
import re
import zipfile
import providers
from .catalog import (SYSTEM_NAMES, EXACT_FPS, START_TYPES, HARD_SYSTEMS,
                      _pub_cache, slugify, disclaimer, strip_judge_text, _zip_movie_sizes,
                      pubs_for, archived_sources)
from settings import MOVIE_RAW_MAX, movie_ext_of, movie_oversize, movie_refusal

def scan(dumps, archive, username):
    """What the backup holds for this author vs what the archive already has."""
    mine = pubs_for(dumps, username)
    existing = archived_sources(archive)
    pending = []
    for p in sorted(mine, key=lambda p: p['id']):
        if p['id'] in existing:
            continue
        sizes = _zip_movie_sizes(dumps, p['id'])
        oversize = movie_oversize(*sizes) if sizes else None
        authors = list(p.get('authors') or [])
        for extra in (p.get('additionalAuthors') or '').split(','):
            if extra.strip() and extra.strip() not in authors:
                authors.append(extra.strip())
        pending.append({
            'id': p['id'], 'title': p.get('title') or f'M{p["id"]}',
            'system': p.get('systemCode') or '?',
            'goal': p.get('goal') or p.get('branch') or 'baseline',
            'obsolete': bool(p.get('obsoletedById')),
            'movieMissing': sizes is None,
            # says so up front, instead of leaving a publication that can never
            # be imported sitting in the list with no explanation
            'tooBig': bool(oversize),
            'tooBigWhy': oversize,
            'authors': authors,
            'multiAuthor': len(authors) > 1})
    # the already-archived ones are listed too: the page shows the member's
    # whole catalogue, and a movie that silently never appears reads as lost
    already = []
    for p in sorted(mine, key=lambda p: p['id']):
        if p['id'] in existing:
            already.append({'id': p['id'],
                            'title': p.get('title') or f'M{p["id"]}'})
    backup_date = datetime.date.fromtimestamp(
        (dumps / 'metadata' / 'publications.json').stat().st_mtime).isoformat()
    return {'total': len(mine), 'archived': len(mine) - len(pending),
            'pending': pending, 'already': already, 'backupDate': backup_date}


def _thumbnail(dumps, pid, encodes, thumb_base):
    """Local backup thumbnail first, then the encode's own platform.

    Older TASVideos publications are not all on YouTube (plenty live on the
    Internet Archive), so the fallback goes through the same platform registry
    the rest of the site uses instead of assuming one of them.
    """
    local = dumps / 'thumbnails' / f'M{pid}.jpg'
    if local.is_file():
        data = local.read_bytes()
        if data.startswith(b'\xff\xd8\xff') and len(data) <= 256 * 1024:
            return 'thumb.jpg', data
    for e in encodes:
        pv = providers.resolve(e.get('url', ''))
        if not pv:
            continue
        data, ext = providers.thumbnail(pv['kind'], pv['id'], 256 * 1024)
        if data:
            return 'thumb' + ext, data
    return None, None


def _import_system(archive, p, rid, flags):
    """Create an unknown system with the source's frame rate and reproduction flag."""
    sys_slug = slugify(p['systemCode'])
    systems_file = archive / 'systems.json'
    systems = json.loads(systems_file.read_text()) if systems_file.exists() else {}
    if sys_slug not in systems:
        fps = EXACT_FPS.get(sys_slug)
        if fps is None:
            fps = float(p.get('systemFrameRate') or 60)
            flags.append(f'{rid}: system {sys_slug!r} fps {fps} taken from the backup; refine')
        systems[sys_slug] = {'name': SYSTEM_NAMES.get(p['systemCode'], p['systemCode']),
                             'fps': fps,
                             **({'hardToReproduce': True} if sys_slug in HARD_SYSTEMS else {})}
        systems_file.write_text(json.dumps(systems, indent=1) + '\n')
    return sys_slug, systems


def _import_game(archive, sys_slug, p, sub):
    """Ensure the imported game and its goal category exist in the checkout."""
    gname = sub.get('gameName') or re.sub(r'^\S+ ', '', p['title']).split(' by ')[0]
    gslug = slugify(gname)
    gdir = archive / 'games' / sys_slug / gslug
    goal = p.get('goal') or p.get('branch') or 'baseline'
    okey = slugify(goal)
    if goal == 'baseline':
        label, rule = 'fastest completion', 'Complete the game as fast as possible.'
    else:
        label = goal
        rule = (f'Imported as "{goal}" from the source it was published at; '
                f'rules to be formalized by the game\'s experts.')
    if (gdir / 'game.json').exists():
        cats = json.loads((gdir / 'categories.json').read_text())
    else:
        gdir.mkdir(parents=True, exist_ok=True)
        (gdir / 'game.json').write_text(json.dumps(
            {'title': gname, 'system': sys_slug,
             'tasvideosGameId': p.get('gameId')}, indent=1) + '\n')
        cats = {'dimensions': [{'key': 'goal', 'name': 'Category', 'options': []}]}
    goal_dim = next((d for d in cats['dimensions'] if d['key'] == 'goal'), None)
    if goal_dim is None:
        goal_dim = {'key': 'goal', 'name': 'Category', 'options': []}
        cats['dimensions'].append(goal_dim)
    if okey not in {o['key'] for o in goal_dim['options']}:
        goal_dim['options'].append({'key': okey, 'label': label, 'rule': rule})
    (gdir / 'categories.json').write_text(json.dumps(cats, indent=1) + '\n')
    return gdir, gslug, okey


def _import_notes(dumps, p, rid, flags):
    """Keep only author-written submission notes and flag uncertain boundaries."""
    sub_id = p.get('submissionId')
    if isinstance(sub_id, int) and not isinstance(sub_id, bool):
        notes_file = dumps / 'submission-notes' / f'S{sub_id}.txt'
        if notes_file.exists():
            clean, nflags = strip_judge_text(notes_file.read_text(errors='replace'))
            flags += [f'{rid}: {f}' for f in nflags]
            return disclaimer(p['id']) + '\n' + clean
    flags.append(f'{rid}: no submission notes in the backup')
    return disclaimer(p['id'])


def _import_files(sub, notes_md):
    """Build the cartridge file contract using version metadata or notes SHA1."""
    rom_name = sub.get('romName') or sub.get('gameVersion') or ''
    sha1 = ''
    version_row = _pub_cache.get('versions', {}).get(str(sub.get('gameVersionId') or ''))
    if version_row and version_row.get('sha1'):
        sha1 = version_row['sha1'].lower()
    if not sha1:
        m = re.search(r'SHA-?1:?\s*\*?\s*([0-9a-fA-F]{40})', notes_md)
        if m:
            sha1 = m.group(1).lower()
    files = []
    if rom_name:
        files.append({'name': rom_name, **({'sha1': sha1} if sha1 else {})})
    return files


def _import_run(p, sub, rid, sys_slug, gslug, okey, authors, systems,
                ext, movie_sha1, thumb_name, files, encodes, username, today):
    """Assemble the imported run record without writing it to disk."""
    start = START_TYPES.get(sub.get('movieStartType'), 'power-on')
    return {
        'id': rid, 'game': f'{sys_slug}/{gslug}', 'category': {'goal': okey},
        'authors': [{'user': a} for a in authors],
        'tools': [],
        'movie': {'file': f'{rid}.{ext}', 'format': ext, 'sha1': movie_sha1,
                  'frames': p.get('frames') or 0,
                  **({'fps': float(p['systemFrameRate'])}
                     if p.get('systemFrameRate') and abs(
                         float(p['systemFrameRate'])
                         - systems[sys_slug]['fps']) > 0.01 else {}),
                  'rerecords': p.get('rerecordCount'),
                  'start': start},
        'thumbnail': thumb_name,
        'contract': {'emulator': p.get('emulatorVersion') or sub.get('emulatorVersion') or '',
                     **({'files': files} if files else {})},
        'status': {'reproduced': 'imported', 'verified': 'imported'},
        'imported': {'source': f'https://tasvideos.org/{p["id"]}M',
                     'importedBy': username, 'importedAt': today},
        'encodes': encodes,
        'submitted': p.get('createTimestamp') or '',
        'attachments': [],
    }


def _read_backup_movie(zip_path, rid):
    """Read one movie entry from a backup zip with strict size and name bounds."""
    try:
        with zipfile.ZipFile(zip_path) as z:
            entries = [i for i in z.infolist()
                       if not i.is_dir() and not i.filename.startswith('__MACOSX/')]
            if not entries:
                return None, None, f'{rid}: movie zip is empty'
            info = entries[0]
            ext = movie_ext_of(info.filename)
            if not ext:
                return None, None, f'{rid}: movie zip entry has no valid extension'
            if info.file_size > MOVIE_RAW_MAX:
                return None, None, f'{rid}: movie unpacks past {MOVIE_RAW_MAX >> 20} MiB; ask on the forum to have it archived'
            with z.open(info) as f:
                movie_bytes = f.read(MOVIE_RAW_MAX + 1)
            if len(movie_bytes) > MOVIE_RAW_MAX:
                return None, None, f'{rid}: movie unpacks past {MOVIE_RAW_MAX >> 20} MiB; ask on the forum to have it archived'
            return movie_bytes, ext, None
    except (zipfile.BadZipFile, ValueError, OSError, EOFError):
        return None, None, f'{rid}: movie zip is damaged or unreadable'


def prepare_one(dumps, p, sub, thumb_base, allow_multi=False):
    """Validate zip, resolves encodes and fetches thumbnail WITHOUT holding gitstore.lock.

    Returns (ok, prepared_dict_or_reason, flags).
    """
    pid = p.get('id')
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False, 'invalid publication id', []
    rid = f'M{pid}'
    flags = []

    all_authors = list(p.get('authors') or [])
    for extra in (p.get('additionalAuthors') or '').split(','):
        if extra.strip() and extra.strip() not in all_authors:
            all_authors.append(extra.strip())
    if len(all_authors) > 1 and not allow_multi:
        return (False, f'{rid}: {len(all_authors)} authors ({", ".join(all_authors)}); '
                       f'a collaborative work is only imported when you select it '
                       f'yourself, taking the responsibility for it', flags)

    zips = sorted((dumps / 'movies').glob(f'M{pid}-*.zip'))
    if not zips:
        return False, f'{rid}: movie zip not in the backup', flags
    movie_bytes, ext, zip_err = _read_backup_movie(zips[0], rid)
    if zip_err:
        return False, zip_err, flags
    oversize = movie_refusal(movie_bytes)
    if oversize:
        return False, f'{rid}: {oversize}; ask on the forum to have it archived', flags

    encodes = []
    for u in (p.get('urls') or []):
        pv = providers.resolve(u)
        if pv:
            encodes.append({'kind': pv['kind'], 'url': u})
    thumb_name, thumb_bytes = _thumbnail(dumps, pid, encodes, thumb_base)
    if not thumb_name:
        return False, f'{rid}: no thumbnail obtainable (backup + platform)', flags
    if not encodes:
        flags.append(f'{rid}: no supported encode among the publication urls')

    notes_md = _import_notes(dumps, p, rid, flags)
    files = _import_files(sub, notes_md)
    return True, {
        'p': p, 'sub': sub, 'rid': rid, 'all_authors': all_authors,
        'movie_bytes': movie_bytes, 'movie_sha1': hashlib.sha1(movie_bytes).hexdigest(),
        'ext': ext, 'encodes': encodes, 'thumb_name': thumb_name,
        'thumb_bytes': thumb_bytes, 'notes_md': notes_md, 'files': files,
    }, flags


def write_one(archive, prep, username, today):
    """Write one prepared publication into the archive checkout atomically with clash check first."""
    rid = prep['rid']
    flags = []
    # Check clash BEFORE mutating systems.json, game.json, categories.json, or authors/.
    clash = next(iter(archive.glob(f'games/*/*/runs/{rid}')), None)
    if clash is not None:
        return False, f'{rid}: a run with this id already exists ({clash.parent.parent.name}); not overwriting', flags

    p, sub = prep['p'], prep['sub']
    sys_slug, systems = _import_system(archive, p, rid, flags)
    gdir, gslug, okey = _import_game(archive, sys_slug, p, sub)

    adir = archive / 'authors'
    adir.mkdir(exist_ok=True)
    afile = adir / f'{slugify(username)}.json'
    if not afile.exists():
        afile.write_text(json.dumps({'username': username, 'claimed': True},
                                    indent=1, allow_nan=False) + '\n')

    run = _import_run(p, sub, rid, sys_slug, gslug, okey, prep['all_authors'],
                      systems, prep['ext'], prep['movie_sha1'], prep['thumb_name'],
                      prep['files'], prep['encodes'], username, today)
    rdir = gdir / 'runs' / rid
    rdir.mkdir(parents=True)
    (rdir / f'{rid}.{prep["ext"]}').write_bytes(prep['movie_bytes'])
    (rdir / prep['thumb_name']).write_bytes(prep['thumb_bytes'])
    (rdir / 'run.json').write_text(json.dumps(run, indent=1, allow_nan=False) + '\n')
    (rdir / 'notes.md').write_text(prep['notes_md'])
    return True, rid, flags


def import_one(dumps, archive, p, sub, username, today, thumb_base,
               allow_multi=False):
    """Write one publication into the archive checkout.
    Returns (ok, run_id_or_reason, flags)."""
    ok, prep_or_reason, flags = prepare_one(dumps, p, sub, thumb_base, allow_multi=allow_multi)
    if not ok:
        return False, prep_or_reason, flags
    ok2, what, wflags = write_one(archive, prep_or_reason, username, today)
    return ok2, what, flags + wflags
