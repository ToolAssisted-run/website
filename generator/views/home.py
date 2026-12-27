"""View: the home page and the 404 page (renders on import; see views/__init__)."""
import hashlib
import json

from config import OUT
from model import archived_at, games, is_unclassified, nlikes, nvisits, runs, visits_known
from views.game_pages import combo_iter, combo_section
from render import (HOME_WALL_ROWS, SITE_URL, WALL_COLS, compose_wall, page,
                    run_card_html, tpl, wall_order, wall_slice)


def fresh_selection(all_runs, slots=None):
    """The last runs to arrive, newest first. No balancing: the list answers
    "what was just added", so a bulk import legitimately fills it while it is
    the newest thing here. The runs list sorts the same way (?sort=archived)."""
    return sorted(all_runs, key=lambda r: (archived_at(r), r.get('submitted') or '',
                                           r['id']), reverse=True)[:slots]

def liked_selection(all_runs, slots=None):
    """The most-starred runs, ties to the newer arrival. Nothing with zero
    stars: an empty grid says more than a grid of unliked filler."""
    liked = [r for r in all_runs if nlikes(r) > 0]
    return sorted(liked, key=lambda r: (nlikes(r), archived_at(r),
                                        r.get('submitted') or '', r['id']),
                  reverse=True)[:slots]

def viewed_selection(all_runs, slots=None):
    """The most-visited runs, ties to the newer arrival; nothing unseen."""
    seen = [r for r in all_runs if nvisits(r) > 0]
    return sorted(seen, key=lambda r: (nvisits(r), archived_at(r),
                                       r.get('submitted') or '', r['id']),
                  reverse=True)[:slots]

HOME_FRESH_START = 16  # slots Freshly archived starts with: four rows of four, eight of two on a phone
HOME_START = 8         # slots Most liked and Most viewed start with: two rows of four, four of two on a phone
SHELF_CHUNK = 84     # cards in one file of a list, read in order as its more tile is pressed
SHELF_MAX_REST = SHELF_CHUNK * 10  # cap home expansion at 840 cards; browse/ carries the full archive
PICKS_SHOWN = 32     # slots Random picks starts with: eight rows of four, sixteen of two on a phone
PICKS_SHARD = 72     # cards in one shard file the browser draws them from: the first hand and more

def random_selection(all_runs, shown):
    """The pool for the runs the other shelves never reach.

    Most liked and Most viewed can only show what already has attention, so
    a run nobody has starred or opened yet has nowhere to appear once it
    falls off Freshly archived. This shelf is where it gets its chance: the
    pool is every run with no stars and no visits, and only while fewer than
    a shard's worth of those remain does it take in the rest as well,
    quiet ones first. Imported runs are never in it: the shelf shows what
    members brought here, not the seeded corpus. Nor is anything but the
    best run of its category, the one its board puts first: an obsoleted
    run, a pending one or an author's slower entry is never picked.
    Unclassified runs have no board to be beaten on, so every one of them
    may be picked.

    The order written here is a hash of the run id, not chance. A build has
    to give the same bytes for the same archive (every suite leans on that,
    and a shelf that reshuffled on every push would churn the page for
    nothing), so the dice are the reader's: the browser picks one shard of
    the pool at random and deals a random few of it, and more on demand
    (assets/page-home.js).
    """
    seen = {r['id'] for r in shown}
    best = category_leaders()
    left = [r for r in all_runs if r['id'] not in seen
            and (r['id'] in best or is_unclassified(r))
            and r.get('status', {}).get('reproduced') != 'imported']
    quiet = [r for r in left if not nlikes(r) and not nvisits(r)]
    loud = [r for r in left if nlikes(r) or nvisits(r)]
    def scramble(rs):
        return sorted(rs, key=lambda r: hashlib.sha1(r['id'].encode()).hexdigest())
    if len(quiet) >= PICKS_SHARD:
        return scramble(quiet)
    return scramble(quiet) + scramble(loud)

def category_leaders():
    """The ids of the run each category board puts first, read with the game
    pages' own ranking so the shelf and the boards cannot disagree."""
    out = set()
    for g in games.values():
        for combo in combo_iter(g['categories']['dimensions']):
            table = combo_section(g, combo)['table_runs']
            if table:
                out.add(table[0]['id'])
    return out

def movie_totals(all_runs):
    """The emulator readout over the hero: every frame and every rerecord in
    the archive's movies, summed from what each movie file states."""
    frames = rerecords = 0
    for r in all_runs:
        m = r.get('movie') or {}
        if isinstance(m.get('frames'), int):
            frames += m['frames']
        if isinstance(m.get('rerecords'), int):
            rerecords += m['rerecords']
    return frames, rerecords

def write_pick_shards(pool):
    """Write the pool as shard files of ready-made cards, and return how many
    there are and a stamp of their content for the shard URLs.

    The whole pool in one file would weigh every home page visit by a
    hundred kilobytes and more; one shard is a few. Shards are dealt round
    the pool (run i goes to shard i mod n) so each mixes the whole of it.
    The cards are the same markup the shelves render, so the browser only
    inserts them. The stamp is the content's, not the site commit's: the
    pool moves with the archive, which the site commit does not follow.
    """
    shard_dir = OUT / 'assets' / 'picks'
    shard_dir.mkdir(parents=True, exist_ok=True)
    count = -(-len(pool) // PICKS_SHARD)
    stamp = hashlib.sha1()
    for k in range(count):
        cards = [run_card_html(r, counts_in_thumb=True).strip() for r in pool[k::count]]
        blob = json.dumps(cards, ensure_ascii=False, separators=(',', ':'))
        (shard_dir / f'{k}.json').write_text(blob, encoding='utf-8')
        stamp.update(blob.encode())
    return count, stamp.hexdigest()[:12]

def write_shelf_files(key, rest):
    """Write the part of a list past what the page shows as files of
    ready-made cards, in order (assets/shelves/, a folder per list and a file
    per 84 cards, numbered from 0), and return
    how many there are and a stamp of their content.

    The list is the whole of it: a press of the more tile deals the next
    twenty rows, and the files are read one after another as far as the
    reader goes. The page itself ships the first cards, so the files start
    with the run under the tile."""
    shelf_dir = OUT / 'assets' / 'shelves' / key
    shelf_dir.mkdir(parents=True, exist_ok=True)
    count = -(-len(rest) // SHELF_CHUNK)
    stamp = hashlib.sha1()
    for k in range(count):
        cards = [run_card_html(r, counts_in_thumb=True).strip()
                 for r in rest[k * SHELF_CHUNK:(k + 1) * SHELF_CHUNK]]
        blob = json.dumps(cards, ensure_ascii=False, separators=(',', ':'))
        (shelf_dir / f'{k}.json').write_text(blob, encoding='utf-8')
        stamp.update(blob.encode())
    return count, stamp.hexdigest()[:12]

def home_shelf(key, title, sort, full, start=HOME_START):
    """One list grid as the page starts it: the first `start` slots, the
    last of them the more tile over the run that comes next, or every run as
    a card when they all fit. `sort` is the runs list's order for the same
    criterion: the title links there, and so does the tile without script."""
    if len(full) <= start:
        cards, nxt, rest = full, None, []
    else:
        cards, nxt, rest = full[:start - 1], full[start - 1], full[start - 1:start - 1 + SHELF_MAX_REST]
    files, stamp = write_shelf_files(key, rest) if rest else (0, '')
    return {'key': key, 'title': title, 'href': f'browse/?sort={sort}', 'cards': cards,
            'next': nxt, 'files': files, 'stamp': stamp}

_fresh = fresh_selection(runs)
_liked = liked_selection(runs)
_viewed = viewed_selection(runs) if visits_known else []
_shelves = [home_shelf('fresh', 'Freshly archived', 'archived', _fresh, HOME_FRESH_START)]
if _liked:
    _shelves.append(home_shelf('liked', 'Most liked', 'stars', _liked))
if _viewed:
    _shelves.append(home_shelf('viewed', 'Most viewed', 'views', _viewed))
# what the page shows of each list at first: Random picks is for the rest
_shown = _fresh[:HOME_FRESH_START] + _liked[:HOME_START] + _viewed[:HOME_START]
_pool = random_selection(runs, _shown)
_shards, _shard_stamp = write_pick_shards(_pool)
_wall = compose_wall(wall_slice(wall_order(), 0, WALL_COLS * HOME_WALL_ROWS),
                     HOME_WALL_ROWS, 'assets/herowall.jpg')
_frames, _rerecords = movie_totals(runs)

_visible_games = sum(1 for g in games.values() if not g.get('removed') and not g.get('rejected'))

body = tpl('home.html',
           total_likes=sum(nlikes(r) for r in runs),
           total_views=sum(nvisits(r) for r in runs),
           visible_games_count=_visible_games,
           shelves=_shelves,
           picks=_pool[:PICKS_SHOWN], picks_shown=PICKS_SHOWN,
           picks_shards=_shards, picks_stamp=_shard_stamp,
           hero_wall=_wall, total_frames=_frames, total_rerecords=_rerecords)
(OUT / 'index.html').write_text(page(
    'toolAssisted.run · the open archive of tool-assisted speedruns', body, full_title=True,
    seo={'path': '',
         'description': ('An open community archive of tool-assisted speedruns, score attacks '
                         'and superplays: every run preserved the moment it arrives, ranked by '
                         'community verification, with encodes and movie files.'),
         'ld': [{'@context': 'https://schema.org', '@type': 'WebSite',
                 'name': 'toolAssisted.run', 'url': SITE_URL + '/',
                 'potentialAction': {'@type': 'SearchAction',
                                     'target': SITE_URL + '/search/?q={search_term_string}',
                                     'query-input': 'required name=search_term_string'}},
                {'@context': 'https://schema.org', '@type': 'Organization',
                 'name': 'toolAssisted.run', 'url': SITE_URL + '/',
                 'logo': SITE_URL + '/assets/avatar-512-dark.png'}]},
    scripts=['page-home.js'], styles=['page-home.css'], wall=False), encoding='utf-8')

(OUT / '404.html').write_text(tpl('404.html'), encoding='utf-8')
