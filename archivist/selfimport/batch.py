from .catalog import pubs_for, load_pubs, archived_sources
from .intake import prepare_one, write_one


def prepare_batch(dumps, archive, username, thumb_base, limit=6, select=None):
    """Prepare up to `limit` selected publications WITHOUT holding gitstore.lock."""
    wanted = {int(s) for s in (select or [])}
    mine = pubs_for(dumps, username)
    _, subs = load_pubs(dumps)
    existing = archived_sources(archive)
    pending = [p for p in sorted(mine, key=lambda p: p['id'])
               if p['id'] not in existing and p['id'] in wanted]
    prepared, skipped, flags = [], [], []
    attempted = 0
    for p in pending:
        if len(prepared) >= limit or attempted >= limit * 6:
            break
        attempted += 1
        ok, what, fl = prepare_one(dumps, p, subs.get(p.get('submissionId'), {}),
                                   thumb_base, allow_multi=True)
        flags += fl
        if ok:
            prepared.append(what)
        else:
            skipped.append(what)
    return prepared, skipped, flags, max(0, len(pending) - attempted)


def apply_batch(archive, prepared, skipped, flags, remaining, username, today):
    """Write prepared publications into the archive checkout (caller holds lock)."""
    imported = []
    skipped = list(skipped)
    flags = list(flags)
    for prep in prepared:
        ok, what, fl = write_one(archive, prep, username, today)
        flags.extend(fl)
        (imported if ok else skipped).append(what)
    return {'imported': imported, 'skipped': skipped, 'flags': flags,
            'remaining': remaining}


def import_batch(dumps, archive, username, today, thumb_base, limit=6,
                 select=None):
    """Import up to `limit` of the SELECTED pending publications."""
    prepared, skipped, flags, remaining = prepare_batch(
        dumps, archive, username, thumb_base, limit=limit, select=select)
    return apply_batch(archive, prepared, skipped, flags, remaining, username, today)
