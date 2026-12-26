"""Environment, limits and shared constants. Imports nothing local."""
import base64
import hashlib
import hmac
import json
import logging
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib

from attach_exts import ATTACH_EXTS, SAVE_ARCHIVE_EXTS, SAVE_EXTS
import movieparse

MOVIE_EXTS = set(movieparse.PARSERS) | set(movieparse.KNOWN_UNPARSED)

ARCHIVE = pathlib.Path(os.environ.get('ARCHIVE_DIR', '/opt/archivist/archive'))

# Where references written in the legacy notes dialect (movie and submission
# numbers, wiki paths) point when a run's notes are upgraded; set on the host,
# never in code. Unset, those references upgrade to their plain labels.
LEGACY_SITE_URL = os.environ.get('LEGACY_SITE_URL', '')

SUBMIT_KEY = os.environ['SUBMIT_KEY']

BRANCH = os.environ.get('ARCHIVIST_BRANCH', 'main')

GIT_SSH = os.environ.get(
    'GIT_SSH_COMMAND',
    'ssh -i /opt/archivist/deploy_key -o IdentitiesOnly=yes '
    '-o BatchMode=yes -o ConnectTimeout=15 '
    '-o ServerAliveInterval=15 -o ServerAliveCountMax=3 '
    '-o StrictHostKeyChecking=accept-new',
)

DISCOURSE_URL = os.environ.get('DISCOURSE_URL', 'https://forum.toolassisted.run').rstrip('/')
# Optional local transport for server-to-server Discourse API calls (e.g.
# http://127.0.0.1:8088 on the VPS so calls skip Cloudflare hairpinning).
# Public URLs stored in the archive always use DISCOURSE_URL.
DISCOURSE_API_URL = (os.environ.get('DISCOURSE_API_URL') or DISCOURSE_URL).rstrip('/')
DISCOURSE_API_HOST = (urllib.parse.urlparse(DISCOURSE_URL).netloc
                      if DISCOURSE_API_URL != DISCOURSE_URL else '')


def discourse_request(path, data=None, method=None, headers=None):
    """Build a Request to the Discourse API transport, setting Host when local."""
    hdrs = dict(headers or {})
    if DISCOURSE_API_HOST and 'Host' not in hdrs and 'host' not in hdrs:
        hdrs['Host'] = DISCOURSE_API_HOST
    if method is None:
        method = 'POST' if data is not None else 'GET'
    return urllib.request.Request(f'{DISCOURSE_API_URL}{path}', data=data,
                                  method=method, headers=hdrs)

# Every outgoing request names the archivist. The forum sits behind Cloudflare
# since 2026-08-22, whose bot protection answers urllib's default agent
# ("Python-urllib/3.x") with 403; a named agent passes. Install once here,
# so every urlopen in every module carries it without each call site knowing.
USER_AGENT = 'toolAssisted.run archivist (+https://toolassisted.run)'
_urlopen = urllib.request.urlopen

def _urlopen_with_user_agent(url, *args, **kwargs):
    """Inject our User-Agent without building urllib openers at import time."""
    if isinstance(url, urllib.request.Request):
        if not url.has_header('User-Agent'):
            url.add_unredirected_header('User-Agent', USER_AGENT)
        return _urlopen(url, *args, **kwargs)
    data = kwargs.pop('data', None)
    rest = list(args)
    if data is None and rest:
        data = rest.pop(0)
    req = urllib.request.Request(url, data=data, headers={'User-Agent': USER_AGENT})
    return _urlopen(req, *rest, **kwargs)

urllib.request.urlopen = _urlopen_with_user_agent

DISCOURSE_KEY = os.environ.get('DISCOURSE_KEY', '')

# Admin username sent in Discourse Api-Username headers for governance, 2FA,
# and username-reservation calls. Defaults to the configured admin user and
# can be moved to 'system' or a dedicated admin bot via DISCOURSE_ADMIN_USER.
DISCOURSE_ADMIN_USER = (os.environ.get('DISCOURSE_ADMIN_USER') or 'eien86').strip() or 'system'

BOT_USER = 'archivist'          # our own account, never a role holder

GAMES_CATEGORY_ID = int(os.environ.get('GAMES_CATEGORY_ID', '12'))
# one topic per archived run lives in Movies; a game's anchor topic in Games
MOVIES_CATEGORY_ID = int(os.environ.get('MOVIES_CATEGORY_ID', '13'))

SITE_URL = 'https://toolassisted.run'

ARCHIVE_TREE_URL = ('https://github.com/ToolAssisted-run/archive/tree/'
                    + os.environ.get('ARCHIVIST_BRANCH', 'main'))

DUMPS_DIR = pathlib.Path(os.environ.get('DUMPS_DIR', '/opt/archivist/tasvideos-dumps'))

THUMB_FETCH_BASE = os.environ.get('THUMB_FETCH_BASE', 'https://img.youtube.com/vi/')

YT_ID_RE = re.compile(r'(?:youtube\.com/watch\?(?:.*&)?v=|youtu\.be/|youtube\.com/shorts/)([\w-]{6,20})')

# Who a member may be, as the archive will file them: 2 to 30 characters,
# starting alphanumeric because a name that begins with a dot or a dash is a
# path that reads as something else.
#
# Two is the floor, not three. TASVideos has published authors with
# two-character names (SJ, co-author of M5363), and a third of this rule was
# the only thing still refusing them once the forum's own minimum came down.
# One pattern, used at every door: the same rule lived in four places with
# two different shapes and two different minimums, so some endpoints took a
# name the acting-identity check had already refused.
USERNAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{1,29}')

CLAIM_FETCH_BASE = os.environ.get('CLAIM_FETCH_BASE', 'https://tasvideos.org/HomePages/')

SSO_SECRET = os.environ.get('DISCOURSE_CONNECT_SECRET', '')

SESSION_SECRET = os.environ.get('SESSION_SECRET', '')

SELF_URL = os.environ.get('SELF_URL', 'https://forum.toolassisted.run:8100')

SITE_ORIGIN = os.environ.get('SITE_ORIGIN', 'https://toolassisted.run')
# The site answers on www as well as on the apex, and a browser there is on a
# different ORIGIN: its calls to this service were refused by CORS, so every
# page on www said the archivist was unreachable. The canonical host is still
# the apex (a redirect belongs in front of this), but a reader who typed www
# is a reader, not a forgery.
SITE_ORIGINS = tuple(dict.fromkeys(
    [SITE_ORIGIN]
    + ([SITE_ORIGIN.replace('://', '://www.', 1)] if '://www.' not in SITE_ORIGIN else [])
    + [o.strip() for o in os.environ.get('SITE_ORIGINS_EXTRA', '').split(',') if o.strip()]))

SESSION_TTL = 14 * 24 * 3600

# From this day on, a role (expert, Committee, Founder) is only in
# force for a session whose forum account has two-factor authentication on.
# Until then nothing is enforced and a role holder without it is told the
# date. The day is fourteen days after the rule shipped; 'never' turns the
# rule off, which is also the lever if the forum ever stops answering the
# question. An account's roles are public and its password is one phished
# page away from somebody else's hands: the second factor is what stands
# between that and every logged edit path an expert has.
ROLE_2FA_FROM = os.environ.get('ROLE_2FA_FROM', '2026-10-27').strip()
# how long a "no" from the forum is believed before it is asked again (a
# "could not be asked" is believed for half as long): short enough that
# turning the second factor on is felt at once, long enough that a role
# holder without it does not turn every request into a call to the forum
ROLE_2FA_RECHECK_SECONDS = float(os.environ.get('ROLE_2FA_RECHECK_SECONDS', '60'))

# The archive is the authority on what it will hold, and its rules live in
# its own validate.py. Intake reads them there rather than keeping a second
# copy: the copies drift, and a drifted copy takes a member's correct
# submission, archives it, and leaves the archive invalid (a .chimeraProject
# movie, then two .wch watch files, within a day of each other). A stat per
# call, re-read only when the file changes, and intake's own roster stands in
# when the archive has no validator to read.
_roster_cache = {}

def _archive_roster(name):
    """The extensions the archive's validate.py names in set literal `name`,
    or None when it cannot be read."""
    script = ARCHIVE / 'validate.py'
    try:
        stamp = script.stat().st_mtime_ns, script.stat().st_size
    except OSError:
        return None
    hit = _roster_cache.get(name)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        body = script.read_text(encoding='utf-8').split(f'{name} = {{', 1)[1]
        found = set(re.findall(r"'(\.[a-z0-9]+)'", body.split('}', 1)[0])) or None
    except (OSError, IndexError, UnicodeDecodeError):
        found = None
    _roster_cache[name] = (stamp, found)
    return found

def allowed_movie_exts():
    """Movie formats intake accepts, dotless: what this service can read,
    narrowed to what the archive will hold."""
    theirs = _archive_roster('MOVIE_ATTACH_EXT')
    return MOVIE_EXTS if theirs is None else {e for e in MOVIE_EXTS
                                              if '.' + e in theirs}

def allowed_attach_exts():
    """Text attachments intake accepts, dotted, narrowed the same way."""
    theirs = _archive_roster('ALLOWED_ATTACH_EXT')
    return ATTACH_EXTS if theirs is None else ATTACH_EXTS & theirs

def allowed_save_exts():
    """Save-file types intake accepts, dotted, narrowed the same way."""
    theirs = _archive_roster('SAVE_ATTACH_EXT')
    return SAVE_EXTS if theirs is None else SAVE_EXTS & theirs

def allowed_save_archive_exts():
    """Containers of save files intake accepts, dotted, narrowed the same way."""
    theirs = _archive_roster('SAVE_ARCHIVE_EXT')
    return SAVE_ARCHIVE_EXTS if theirs is None else SAVE_ARCHIVE_EXTS & theirs


MOVIE_MAX = 32 * 1024 * 1024        # accepted on raw size alone

MOVIE_RAW_MAX = 100 * 1024 * 1024   # raw size nothing may pass, however well it packs

MOVIE_PACKED_MAX = 4 * 1024 * 1024  # what one movie may cost every clone

NOTES_MAX = 256 * 1024

ATTACH_MAX_EACH = 128 * 1024

ATTACH_MAX_TOTAL = 512 * 1024

ATTACH_MAX_COUNT = 8

# One save file, or one file inside a .zip: a GameCube memory card of the
# largest common size is exactly 16 MiB, a standard PS2 card 8,650,752 bytes
# and the larger PCSX2 card 17,301,504 bytes; 32 MiB leaves room for all, and
# stays under GitHub's 50 MB warning and 100 MB refusal.
SAVE_MAX_EACH = 32 * 1024 * 1024

# All the save files of one run, a .zip counted by what is inside it. The
# archive is plain Git (no LFS); GitHub refuses a file over 100 MB and warns
# over 50 MB; no single file reaches either and 64 MiB a run allows two cards.
SAVE_MAX_TOTAL = 64 * 1024 * 1024

# Files inside one .zip attachment: enough for a multi-file Lua/script bundle
# or save files, never a bomb of thousands.
SAVE_ZIP_MAX_ENTRIES = 64

# A run has one verification encode: its thumbnail is the run's, and it is the
# one a verifier judges. It may carry alternates beside it (another angle, a
# commentary, a higher resolution), each with a title and a description the
# run page shows in its selector, and one of them may be made main (shown
# first, its thumbnail standing for the run). Few, short, plain text.
ENCODE_ALT_MAX = 5
ENCODE_TITLE_MAX = 60
ENCODE_DESC_MAX = 300

# An attachment keeps the name it was uploaded under, below a path the archive
# decides (games/<system>/<game>/runs/<id>/attachments/), and Windows refuses
# a whole path over 260 characters: a 102-character name once made a checkout
# that could not be copied (#105). 80 leaves room for the longest game address
# and for a folder of the reader's own in front. The member shortens the name;
# the archive never renames what it was given.
ATTACH_NAME_MAX = 80

SHOT_MAX_EACH = 512 * 1024

SHOT_MAX_TOTAL = 8 * 1024 * 1024


def _archive_cap(name, ours):
    """The archive's own limit for `name`, when it is stricter than ours.

    Intake is deliberately tighter than the archive in places (a 32 MB movie
    against the archive's 100 MB), and that direction is fine: what breaks
    the archive is intake being looser, so the smaller of the two is the one
    that governs. Read from validate.py's source, arithmetic and all, so a
    limit tightened there takes effect here without a code change.
    """
    script = ARCHIVE / 'validate.py'
    try:
        found = re.search(rf'^{name} = ([0-9 *]+)$',
                          script.read_text(encoding='utf-8'), re.M)
    except (OSError, UnicodeDecodeError):
        return ours
    if not found:
        return ours
    theirs = 1
    for factor in found.group(1).split('*'):
        theirs *= int(factor.strip())
    if theirs < ours:
        LOG.warning('%s: the archive caps this at %d, tighter than intake\'s '
                    '%d, so intake takes the archive\'s', name, theirs, ours)
    return min(ours, theirs)

MOVIE_MAX = _archive_cap('MOVIE_MAX', MOVIE_MAX)
MOVIE_RAW_MAX = max(MOVIE_MAX, _archive_cap('MOVIE_MAX', MOVIE_RAW_MAX))
NOTES_MAX = _archive_cap('NOTES_MAX', NOTES_MAX)
ATTACH_MAX_EACH = _archive_cap('ATTACH_MAX_EACH', ATTACH_MAX_EACH)
ATTACH_MAX_TOTAL = _archive_cap('ATTACH_MAX_TOTAL', ATTACH_MAX_TOTAL)
SAVE_MAX_EACH = _archive_cap('SAVE_MAX_EACH', SAVE_MAX_EACH)
SAVE_MAX_TOTAL = _archive_cap('SAVE_MAX_TOTAL', SAVE_MAX_TOTAL)
SAVE_ZIP_MAX_ENTRIES = _archive_cap('SAVE_ZIP_MAX_ENTRIES', SAVE_ZIP_MAX_ENTRIES)
SHOT_MAX_EACH = _archive_cap('SHOT_MAX_EACH', SHOT_MAX_EACH)
SHOT_MAX_TOTAL = _archive_cap('SHOT_MAX_TOTAL', SHOT_MAX_TOTAL)


def movie_oversize(size, packed):
    """Why a movie of this size cannot be archived, or None when it can.

    The cap exists so the archive stays a repository people can clone, and
    what a clone pays for a file is its compressed size, not its own. The
    two diverge wildly by format: Dolphin's .dtm and Chimera's
    .chimeraproject are fixed-width uncompressed input logs that deflate
    300:1, while a .bk2 is a zip already and packs to itself. Judging both
    by raw bytes turns away files that cost the archive nothing, which is
    how a 46-minute GameCube run (97 MB on disk, 345 KB packed, lighter
    than half the movies already here) came to be refused at three times
    the cap. So the raw size is only the cheap first answer, and past it the
    packed size decides.

    Anything crossing the wire is additionally bounded by what nginx and
    Flask accept for one request, which is the smaller number today.

    `packed` may be None when the caller only has the raw size to hand, as
    the import listing does for a movie stored rather than deflated in its
    backup zip. Unknown weight is not refused: the listing offers the movie
    and the import, which holds the bytes, gives the real answer. Better a
    refusal that explains itself than a row quietly withheld.
    """
    if size <= MOVIE_MAX:
        return None

    def mb(n):
        return f'{n / (1 << 20):.1f} MB'.replace('.0 ', ' ')

    if size > MOVIE_RAW_MAX:
        return (f'movie is {mb(size)}, past the {mb(MOVIE_RAW_MAX)} the '
                f'archive holds at any compression')
    if packed is not None and packed > MOVIE_PACKED_MAX:
        return (f'movie is {mb(size)} and still {mb(packed)} compressed, past '
                f'the {mb(MOVIE_PACKED_MAX)} one movie may add to every clone '
                f'of the archive')
    return None


def movie_refusal(data):
    """Why this movie cannot be archived, or None. The rule, applied to bytes.

    Compresses only when the raw size has already failed, so the ordinary
    2 MB movie costs nothing and the 97 MB one costs half a second.
    """
    if len(data) <= MOVIE_MAX:
        return None
    return movie_oversize(len(data), len(zlib.compress(data, 6)))


def save_zip_check(data, save_exts, text_exts=()):
    """Check a .zip attachment holding allowlisted text and/or save files
    without unpacking it to disk.

    Returns (problem, text_bytes, save_bytes): `problem` is why the zip is
    refused (None when it may be archived), `text_bytes` what its text files
    add up to unpacked, and `save_bytes` what its save files add up to
    unpacked. The listing is read first (entry count, names, types, declared
    sizes), then every file is streamed through memory to verify UTF-8 text
    and count what really comes out, because a header can lie about its size
    (a zip bomb).
    """
    import io
    import zipfile
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, NotImplementedError):
        return 'is not a readable zip', 0, 0
    with zf:
        everything = zf.infolist()
        files = [i for i in everything if not i.is_dir()]
        if len(everything) > SAVE_ZIP_MAX_ENTRIES * 4 or len(files) > SAVE_ZIP_MAX_ENTRIES:
            return f'holds more than {SAVE_ZIP_MAX_ENTRIES} files', 0, 0
        if not files:
            return 'holds no files', 0, 0
        declared_text = 0
        declared_saves = 0
        has_saves = False
        for i in files:
            name = i.filename
            parts = re.split(r'[/\\]', name)
            if (name.startswith(('/', '\\')) or ':' in name or '\x00' in name
                    or any(p in ('', '.', '..') for p in parts)):
                return f'has the unsafe name {name[:40]!r}', 0, 0
            if i.flag_bits & 0x1:
                return f'holds {name[:40]!r}, which is encrypted', 0, 0
            # Reject Unix symlinks and special files (fifos, devices) inside zips.
            unix_mode = i.external_attr >> 16
            if (unix_mode & 0o170000) != 0 and (unix_mode & 0o170000) != 0o100000:
                return f'holds {name[:40]!r}, which is not a regular file', 0, 0
            ext = pathlib.PurePosixPath(parts[-1]).suffix.lower()
            if ext in text_exts:
                if i.file_size > ATTACH_MAX_EACH:
                    return f'holds {name[:40]!r}, over {ATTACH_MAX_EACH >> 10} KB', 0, 0
                declared_text += i.file_size
                if declared_text > ATTACH_MAX_TOTAL:
                    return f'holds more than {ATTACH_MAX_TOTAL >> 10} KB of text unpacked', 0, 0
            elif ext in save_exts:
                has_saves = True
                if i.file_size > SAVE_MAX_EACH:
                    return f'holds {name[:40]!r}, over {SAVE_MAX_EACH >> 20} MiB', 0, 0
                declared_saves += i.file_size
                if declared_saves > SAVE_MAX_TOTAL:
                    return f'holds more than {SAVE_MAX_TOTAL >> 20} MiB unpacked', 0, 0
            else:
                return f'holds {name[:40]!r}, which is not an allowed text or save file type', 0, 0
        if not has_saves and len(data) > max(ATTACH_MAX_TOTAL * 2, 1024 * 1024):
            return 'exceeds 1 MiB for a zip with no save files', 0, 0
        real_text = 0
        real_saves = 0
        try:
            for i in files:
                parts = re.split(r'[/\\]', i.filename)
                ext = pathlib.PurePosixPath(parts[-1]).suffix.lower()
                seen = 0
                if ext in text_exts:
                    buf = bytearray()
                    with zf.open(i) as f:
                        while True:
                            chunk = f.read(65536)
                            if not chunk:
                                break
                            seen += len(chunk)
                            real_text += len(chunk)
                            if seen > ATTACH_MAX_EACH or real_text > ATTACH_MAX_TOTAL:
                                return 'holds more than it says: a zip bomb', 0, 0
                            buf.extend(chunk)
                    try:
                        buf.decode('utf-8')
                    except UnicodeDecodeError:
                        return f'holds {i.filename[:40]!r}, which is not valid UTF-8 text', 0, 0
                else:
                    with zf.open(i) as f:
                        while True:
                            chunk = f.read(1 << 20)
                            if not chunk:
                                break
                            seen += len(chunk)
                            real_saves += len(chunk)
                            if seen > SAVE_MAX_EACH or real_saves > SAVE_MAX_TOTAL:
                                return 'holds more than it says: a zip bomb', 0, 0
        except (zipfile.BadZipFile, ValueError, NotImplementedError, EOFError, OSError):
            return 'is damaged or uses a method this service does not read', 0, 0
    return None, real_text, real_saves


def save_attachment_refusal(name, data, suffix):
    """For an upload whose type is a save file or a .zip attachment: why it is
    refused, or None. Returns (problem, text_weight, save_weight) counted
    toward the run's ATTACH_MAX_TOTAL and SAVE_MAX_TOTAL respectively."""
    if len(data) > SAVE_MAX_EACH:
        return (f'save file {name!r} is {len(data) / (1 << 20):.1f} MiB, past the '
                f'{SAVE_MAX_EACH >> 20} MiB one file may be'), 0, 0
    if suffix in allowed_save_archive_exts():
        problem, text_bytes, save_bytes = save_zip_check(
            data, allowed_save_exts(), allowed_attach_exts())
        if problem:
            return (f'zip {name!r} {problem}; a zip may hold allowlisted text '
                    f'files (such as .lua, .py, .txt) and/or save files '
                    f'({", ".join(sorted(allowed_save_exts()))})'), 0, 0
        return None, text_bytes, save_bytes
    return None, 0, len(data)


def attachment_weights_on_disk(path):
    """What an existing attachment counts toward (ATTACH_MAX_TOTAL, SAVE_MAX_TOTAL)."""
    suffix = path.suffix.lower()
    try:
        if suffix in allowed_attach_exts():
            return path.stat().st_size, 0
        if suffix in allowed_save_exts():
            return 0, path.stat().st_size
        if suffix in allowed_save_archive_exts():
            _, text_bytes, save_bytes = save_zip_check(
                path.read_bytes(), allowed_save_exts(), allowed_attach_exts())
            return text_bytes, save_bytes
    except OSError:
        pass
    return 0, 0


def save_weight_on_disk(path):
    """What an existing save attachment counts toward SAVE_MAX_TOTAL (0 when
    it is not one, or cannot be read)."""
    return attachment_weights_on_disk(path)[1]


THUMB_MAX = 256 * 1024

IMAGE_MAGIC = {'.png': [b'\x89PNG\r\n\x1a\n'], '.jpg': [b'\xff\xd8\xff'],
               '.jpeg': [b'\xff\xd8\xff'], '.webp': [b'RIFF']}

ACT_NOTES_MAX = 2000

LOG = logging.getLogger('archivist')

# An accented letter keeps its letter in an address: Pokémon is pokemon,
# not pok-mon (website issue 114). NFKD splits é into e and its accent, and
# the accent goes; the few letters that do not split are spelled out.
_PLAIN_LETTERS = str.maketrans({'ß': 'ss', 'æ': 'ae', 'œ': 'oe', 'ø': 'o', 'ł': 'l',
                                'đ': 'd', 'ð': 'd', 'þ': 'th', 'ı': 'i'})

def fold_accents(s):
    """Lower-case text with its accents taken off: 'pokémon' -> 'pokemon'."""
    s = unicodedata.normalize('NFKD', s).translate(_PLAIN_LETTERS)
    return ''.join(c for c in s if not unicodedata.combining(c))

def slugify(s):
    """Turn a source name into a safe lowercase slug."""
    s = re.sub(r"['’]", '', fold_accents(s.lower()))
    s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
    return s[:60]

MOVIE_EXT_RE = re.compile(r'[a-z0-9][a-z0-9_-]{0,19}')

def movie_ext_of(filename):
    """Extract and validate a safe movie filename extension (without dot), or None."""
    name = pathlib.PurePosixPath((filename or '').replace('\\', '/')).name
    if '.' not in name:
        return None
    ext = name.rsplit('.', 1)[-1].lower()
    return ext if MOVIE_EXT_RE.fullmatch(ext) else None

REFRESH_MAX_AGE = float(os.environ.get('ARCHIVE_REFRESH_SECONDS', '20'))

# Operational state directory (visits.json, notify-spool.json): an
# archivist-owned directory allows true atomic temp-file + fsync + os.replace()
# writes instead of falling back to in-place truncation under root-owned
# /opt/archivist/. Uses STATE_DIR if set, else ARCHIVE.parent/state when it
# exists, else ARCHIVE.parent for backward compatibility.
_default_state_dir = (ARCHIVE.parent / 'state'
                      if (ARCHIVE.parent / 'state').is_dir()
                      else ARCHIVE.parent)
STATE_DIR = pathlib.Path(os.environ.get('STATE_DIR', str(_default_state_dir)))

# run visit counters: operational state, not an archive fact, so the file
# sits beside the checkout, never inside it (refresh git-cleans the tree)
VISITS_FILE = pathlib.Path(os.environ.get('VISITS_FILE',
                                          str(STATE_DIR / 'visits.json')))

EXPERT_GROUP = 'experts'

COMMITTEE_GROUP = 'committee'

ROLE_GROUP = {'expert': (EXPERT_GROUP, 'Experts'),
              'committee': (COMMITTEE_GROUP, 'Steering Committee')}

DISCORD_WEBHOOK = os.environ.get('DISCORD_WEBHOOK_URL', '')
# Dedicated private webhook for operational alerts (sync divergence, build
# failures, backup/cert checks). When unset, ops alerts fall back to
# DISCORD_WEBHOOK with host paths stripped.
OPS_DISCORD_WEBHOOK = os.environ.get('OPS_DISCORD_WEBHOOK_URL', '').strip()

DISCOURSE_HOOK_SECRET = os.environ.get('DISCOURSE_HOOK_SECRET', '')

# GitHub tells the live origin that main moved (the second door beside CI's
# sync-vps key, for when Actions is backed up or a push produces no run).
GITHUB_HOOK_SECRET = os.environ.get('GITHUB_HOOK_SECRET', '')
SITE_SYNC_CMD = os.environ.get('SITE_SYNC_CMD', '/usr/local/bin/tar-site-sync')

NOTIFY_LINK_WAIT = float(os.environ.get('NOTIFY_LINK_WAIT_SECONDS', '900'))

RECONCILE_SECONDS = float(os.environ.get('ROLE_RECONCILE_SECONDS', '600'))
# a fine-grained token (website repo, Actions read-write) that lets the
# archivist ask the site to rebuild the moment a push lands; unset = the
# archive repo's CI dispatch alone carries it, ~15 s slower
WEBSITE_DISPATCH_TOKEN = os.environ.get('WEBSITE_DISPATCH_TOKEN', '')
# Debounce hot-standby GitHub Pages rebuild dispatches so active bursts stay
# well below GitHub Pages' 10 deployments/hour soft limit (live origin rebuilds
# locally in ~2s regardless).
SITE_DISPATCH_DEBOUNCE_SECONDS = float(
    os.environ.get('SITE_DISPATCH_DEBOUNCE_SECONDS', '900'))



def now_iso():
    """The arrival moment, seconds, UTC: every event record carries it
    beside its human-readable date, and the site orders by it."""
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
