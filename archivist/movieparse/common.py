#!/usr/bin/env python3
# movieparse.py — TAS movie-file parsers for toolAssisted.run
#
# This module is a Python re-implementation of TASVideos' movie parsers
# (TASVideos.Parsers, C#), studied and ported from the TASVideos source code:
#   https://github.com/TASVideos/tasvideos  (TASVideos.Parsers project)
# Credit for the format knowledge and parsing logic belongs to the TASVideos
# contributors — they are the primary authors of the source material.
#
# The TASVideos code base is licensed under the GNU General Public License
# v3.0; accordingly, THIS FILE is likewise distributed under the GPL-3.0
# (unlike the rest of this repository, which is MIT). See
# https://www.gnu.org/licenses/gpl-3.0.html
"""Parse TAS movie files: frames, rerecords, start type, system, frame rate.

parse(filename, data) -> dict with keys:
  ok (bool) · format · frames · rerecords (None if absent) · start
  ('power-on'|'savestate'|'sram') · system (tasvideos system code or None) ·
  fps (float override or None) · warnings (list) · error (when not ok)
"""
import bz2
import gzip
import io
import json
import lzma
import math
import re
import struct
import tarfile
import zipfile
import zlib
import xml.etree.ElementTree as ET

MAX_FRAMES = 10**9
MAX_RERECORDS = 10**12
MAX_FPS = 10**7
MAX_GZIP_MEMBERS = 64

NTSC_NES = 60.0988138974405
NTSC_SNES = 60.0988138974405
PAL_SNES = 50.0069789081886
NTSC_SAT = 59.8830284837373
NTSC_PSX = 59.94006013870239
PAL_PSX = 50.00028192996979
DOOM_FPS = 35.0029869215506


def _ok(fmt, frames=0, rerecords=None, start='power-on', system=None, fps=None,
        warnings=None, igt=None):
    # Several formats derive the frame count from the file's own length
    # ((len - header) // stride) or from header bytes the uploader controls, so
    # a truncated or hostile file can compute negative, non-finite or absurd
    # numbers. Frames and rates feed rankings and JSON records, so refuse
    # rather than archive nonsense or poison JSON with NaN/Infinity.
    """Build a successful parse result, enforcing finite sanity bounds."""
    if isinstance(frames, bool) or not isinstance(frames, (int, float)):
        return _err(fmt, 'Invalid frame count')
    if isinstance(frames, float) and not math.isfinite(frames):
        return _err(fmt, 'Non-finite frame count')
    frames = int(frames)
    if frames < 0:
        return _err(fmt, 'Negative frame count: the file looks truncated')
    if frames > MAX_FRAMES:
        return _err(fmt, 'Implausible frame count')
    if fps is not None:
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not math.isfinite(fps):
            return _err(fmt, 'Invalid frame rate')
        fps = float(fps)
        if fps <= 0 or fps > MAX_FPS:
            return _err(fmt, 'Implausible frame rate')
    if rerecords is not None:
        if isinstance(rerecords, bool) or not isinstance(rerecords, int):
            rerecords = None
        elif rerecords < 0 or rerecords > MAX_RERECORDS:
            return _err(fmt, 'Implausible rerecord count')
    if igt is not None:
        if (isinstance(igt, bool) or not isinstance(igt, (int, float))
                or not math.isfinite(igt) or igt < 0 or igt > MAX_FRAMES):
            igt = None
        else:
            igt = float(igt)
    return {'ok': True, 'format': fmt, 'frames': frames,
            'rerecords': rerecords, 'start': start, 'system': system,
            'fps': fps, 'igt': igt, 'warnings': warnings or []}


def _err(fmt, msg):
    """Build a failed parse result."""
    return {'ok': False, 'format': fmt, 'error': msg}


# How much the site unpacks from one movie. A small upload can hold a file that
# unpacks to gigabytes, so nothing is unpacked without a bound. A file read
# whole stops at 50 MB. An input log is counted line by line, so neither it
# nor any line of it is ever held whole, and stops at 1 GB: the largest one
# archived (a 2.6 million frame PlayStation run) is 240 MB and counts in under
# half a second. A Chimera project's input log is read line by line too, each
# line parsed and only running totals kept, and stops at 200 MB: parsing
# costs more than counting (some 4.4 million frames, a few seconds), and
# memory stays flat. A tar is read header by header, and stops at 10,000
# entries.
UNPACK_WHOLE_MAX = 50 * 1024 * 1024
UNPACK_COUNTED_MAX = 1024 * 1024 * 1024
UNPACK_LOG_MAX = 200 * 1024 * 1024
TAR_ENTRIES_MAX = 10_000


class UnpackTooLarge(ValueError):
    """A file inside a movie unpacks past what the site reads. The message
    names the file and the limit, and is shown to the uploader as it is."""


def _mb(n):
    return f'{n // (1 << 30)} GB' if n >= 1 << 30 else f'{n // (1 << 20)} MB'


def _too_large(name, limit, what='file'):
    """The refusal for one file (`name`), or for the whole movie (None)."""
    it = f'the {what} "{name}" inside this movie' if name else 'this movie'
    return UnpackTooLarge(
        f'{it} unpacks to more than {_mb(limit)}, and the site reads at most '
        f'{_mb(limit)} of it; if the movie is right, ask on the forum to have it '
        f'archived')


def zip_read(archive, name):
    """A zip entry's bytes, read whole: at most UNPACK_WHOLE_MAX of them."""
    if archive.getinfo(name).file_size > UNPACK_WHOLE_MAX:
        raise _too_large(name, UNPACK_WHOLE_MAX)
    with archive.open(name) as entry:
        data = entry.read(UNPACK_WHOLE_MAX + 1)
    if len(data) > UNPACK_WHOLE_MAX:
        raise _too_large(name, UNPACK_WHOLE_MAX)
    return data


def count_lines_starting(stream, prefix, name):
    """How many lines of a byte stream start with `prefix` (ASCII), with lines
    split as _lines splits them. Uses C-level bytes.count over overlapping
    chunks so 1 GB of short lines cannot hold the GIL in a Python loop."""
    if not prefix:
        return 0
    width = len(prefix)
    nl_pref = b'\n' + prefix
    cr_pref = b'\r' + prefix
    count = 0
    total = 0
    # Virtual leading newline makes line 0 match nl_pref identically to later lines.
    tail = b'\n'
    while True:
        piece = stream.read(1 << 16)
        if not piece:
            break
        total += len(piece)
        if total > UNPACK_COUNTED_MAX:
            raise _too_large(name, UNPACK_COUNTED_MAX, 'input log')
        buf = tail + piece
        count += buf.count(nl_pref) + buf.count(cr_pref)
        tail = buf[-width:]
    return count


LINE_MAX = 1024 * 1024   # an input log's line is a frame: some dozens of bytes


def zip_lines(archive, name, limit=None):
    """A zip entry's nonempty lines, decoded, one at a time: the entry is
    read in pieces, so only the line being read is held, and stops past
    `limit` bytes (UNPACK_LOG_MAX unless given). A line past LINE_MAX is no
    line of a log (and one held whole while it grew would be copied with
    every piece), so it ends the reading as a parse failure."""
    limit = limit or UNPACK_LOG_MAX
    if archive.getinfo(name).file_size > limit:
        raise _too_large(name, limit)
    total = 0
    tail = b''
    with archive.open(name) as entry:
        while True:
            piece = entry.read(1 << 16)
            if not piece:
                break
            total += len(piece)
            if total > limit:
                raise _too_large(name, limit)
            parts = re.split(rb'\r\n|\r|\n', tail + piece)
            tail = parts.pop()
            if len(tail) > LINE_MAX:
                raise ValueError(f'a line of "{name}" is longer than {_mb(LINE_MAX)}')
            for part in parts:
                if part:
                    yield part.decode('utf-8', 'replace')
    if tail:
        yield tail.decode('utf-8', 'replace')


def zip_count_lines(archive, name, prefix):
    """count_lines_starting over a zip entry."""
    if archive.getinfo(name).file_size > UNPACK_COUNTED_MAX:
        raise _too_large(name, UNPACK_COUNTED_MAX, 'input log')
    with archive.open(name) as entry:
        return count_lines_starting(entry, prefix, name)


class _BoundedStream:
    """Wrap a decompressed stream with strict per-read and cumulative byte caps.

    Prevents TarInfo._proc_pax / _proc_gnulong from allocating multi-GB buffers
    before tarfile yields the entry to caller code.
    """

    def __init__(self, raw, max_total=UNPACK_COUNTED_MAX, max_single=UNPACK_WHOLE_MAX):
        self._raw = raw
        self._total = 0
        self._max_total = max_total
        self._max_single = max_single

    def read(self, size=-1):
        if size is not None and size > self._max_single:
            raise _too_large(None, self._max_single)
        if size is None or size < 0:
            chunks = []
            got = 0
            while True:
                piece = self._raw.read(65536)
                if not piece:
                    break
                got += len(piece)
                self._total += len(piece)
                if got > self._max_single:
                    raise _too_large(None, self._max_single)
                if self._total > self._max_total:
                    raise _too_large(None, self._max_total)
                chunks.append(piece)
            return b''.join(chunks)
        chunks = []
        remaining = size
        while remaining > 0:
            piece = self._raw.read(min(remaining, 65536))
            if not piece:
                break
            self._total += len(piece)
            if self._total > self._max_total:
                raise _too_large(None, self._max_total)
            chunks.append(piece)
            remaining -= len(piece)
        return b''.join(chunks)


def _open_decompressed_tar(data):
    """Wrap raw tar (or gzip/bz2/xz-compressed tar) bytes in a bounded stream."""
    raw = io.BytesIO(data)
    if data[:2] == b'\x1f\x8b':
        stream = gzip.GzipFile(fileobj=raw)
    elif data[:3] == b'BZh':
        stream = bz2.BZ2File(raw)
    elif data[:6] == b'\xfd7zXZ\x00':
        stream = lzma.LZMAFile(raw)
    else:
        stream = raw
    return _BoundedStream(stream)


def tar_collect(data, want_fn, max_extracted=UNPACK_WHOLE_MAX):
    """Stream a tar archive once (no seeking/rewinding) and extract matching members.

    Enforces TAR_ENTRIES_MAX, UNPACK_COUNTED_MAX on the outer decompressed
    stream, and a cumulative max_extracted cap across all kept members.
    """
    bounded = _open_decompressed_tar(data)
    extracted = []
    entries = 0
    total_extracted = 0
    try:
        with tarfile.open(fileobj=bounded, mode='r|') as archive:
            for member in archive:
                entries += 1
                if entries > TAR_ENTRIES_MAX:
                    raise UnpackTooLarge(
                        f'this movie holds more than {TAR_ENTRIES_MAX:,} files, and the site '
                        f'reads at most {TAR_ENTRIES_MAX:,}; if the movie is right, ask on '
                        f'the forum to have it archived')
                if not member.isfile():
                    continue
                if not want_fn(member):
                    continue
                if member.size > UNPACK_WHOLE_MAX:
                    raise _too_large(member.name, UNPACK_WHOLE_MAX)
                if total_extracted + member.size > max_extracted:
                    raise _too_large(member.name, max_extracted)
                fobj = archive.extractfile(member)
                if fobj is None:
                    continue
                buf = bytearray()
                while True:
                    chunk = fobj.read(65536)
                    if not chunk:
                        break
                    total_extracted += len(chunk)
                    if len(buf) + len(chunk) > UNPACK_WHOLE_MAX or total_extracted > max_extracted:
                        raise _too_large(member.name, max_extracted)
                    buf.extend(chunk)
                extracted.append((member.name, bytes(buf)))
    except UnpackTooLarge:
        raise
    except (tarfile.TarError, EOFError, OSError, zlib.error, lzma.LZMAError) as exc:
        raise tarfile.TarError(str(exc)) from exc
    return extracted


def tar_files(archive):
    """A tar's regular files, read header by header. Stops past
    TAR_ENTRIES_MAX entries, or when an entry would reach past
    UNPACK_COUNTED_MAX bytes of the unpacked tar, before unpacking it."""
    files = []
    entries = 0
    while True:
        member = archive.next()
        if member is None:
            return files
        entries += 1
        if entries > TAR_ENTRIES_MAX:
            raise UnpackTooLarge(
                f'this movie holds more than {TAR_ENTRIES_MAX:,} files, and the site '
                f'reads at most {TAR_ENTRIES_MAX:,}; if the movie is right, ask on '
                f'the forum to have it archived')
        if member.offset_data + member.size > UNPACK_COUNTED_MAX:
            raise _too_large(member.name, UNPACK_COUNTED_MAX)
        if member.isfile():
            files.append(member)


def tar_read(archive, member):
    """A tar entry's bytes, read whole: at most UNPACK_WHOLE_MAX of them."""
    if member.size > UNPACK_WHOLE_MAX:
        raise _too_large(member.name, UNPACK_WHOLE_MAX)
    return archive.extractfile(member).read()


def inflate(data, name, wbits):
    """zlib (wbits 15) or gzip (wbits 31, every member) data, unpacked whole:
    at most UNPACK_WHOLE_MAX bytes. Uses a memoryview cursor so multi-member
    gzip never performs quadratic tail copies."""
    view = memoryview(data)
    total_len = len(view)
    pos = 0
    out = []
    size = 0
    members = 0
    chunk_size = 65536
    while True:
        members += 1
        if members > MAX_GZIP_MEMBERS:
            raise ValueError('too many compressed members')
        unpacker = zlib.decompressobj(wbits)
        while not unpacker.eof:
            if pos >= total_len:
                raise EOFError('the compressed data ends early')
            end = min(total_len, pos + chunk_size)
            chunk = view[pos:end]
            piece = unpacker.decompress(chunk, UNPACK_WHOLE_MAX + 1 - size)
            size += len(piece)
            if size > UNPACK_WHOLE_MAX or unpacker.unconsumed_tail:
                raise _too_large(name, UNPACK_WHOLE_MAX)
            if piece:
                out.append(piece)
            consumed = (end - pos) - len(unpacker.unused_data)
            if consumed <= 0 and not unpacker.eof:
                raise EOFError('the compressed data ends early')
            pos += consumed
        if wbits != 31:
            return b''.join(out)
        # Skip zero-byte padding between gzip members in linear time.
        while pos < total_len and view[pos] == 0:
            pos += 1
        if pos >= total_len:
            return b''.join(out)


def _lines(text):
    """Return nonempty lines from text in any newline convention."""
    return [l for l in re.split(r'\r\n|\r|\n', text) if l]


def _value_for(lines, key):
    """Space-separated key/value lookup, case-insensitive; value lowercased
    (mirrors TASVideos' GetValueFor)."""
    key_l = key.lower()
    for l in lines:
        if l.lower().startswith(key_l):
            return l.lower().replace(key_l, '').strip()
    return ''


def _has_value(lines, key):
    """Check whether a header contains a nonempty value."""
    key_l = key.lower()
    return any(l.lower().startswith(key_l) and l.lower().replace(key_l, '').strip()
               for l in lines)


def _bool_for(lines, key):
    """Read a boolean movie header value."""
    v = _value_for(lines, key)
    if not v:
        return False
    try:
        return int(v) == 1
    except ValueError:
        return v == 'true'


def _int_for(lines, key):
    """Read a nonnegative integer movie header value."""
    v = _value_for(lines, key)
    try:
        n = int(v)
        return n if n >= 0 else None
    except ValueError:
        return None


def _pipe_header_and_frames(text):
    """Separate text movie headers from input frames."""
    header, frames = [], 0
    for line in text.splitlines():
        if line.startswith('|'):
            frames += 1
        else:
            header.append(line)
    return header, frames


# ---------------------------------------------------------------- bk2 family
BIZ_TO_TASV = {'gen': 'genesis', 'sat': 'saturn', 'dgb': 'gb', 'gb3x': 'gb',
               'gb4x': 'gb', 'gbl': 'gb', 'gbal': 'gba', 'a26': 'a2600',
               'a78': 'a7800', 'uze': 'uzebox', 'vb': 'vboy',
               'zxspectrum': 'zxs', 'nds': 'ds',
               'dc': 'dreamcast',      # Chimera writes the Dreamcast as DC
               # ares names each of its machines its own way, and a project
               # made on one carries that name: these are the ones the archive
               # keeps under a different key
               'ng': 'neogeo', 'ngpc': 'ngp', 'a52': 'a5200', 'ps1': 'psx',
               'sfc': 'snes', 'cv': 'coleco', 'ws': 'wswan', 'wsc': 'wswan',
               'mcd': 'segacd', 'sg': 'sg1000', 'mcd32x': 'segacd32x',
               # FBNeo's boards arrive under their own ids (CPS1, CPS2, CPS3,
               # SYS16 are keys here already). Its NEOGEO is the arcade MVS,
               # not the AES cartridge machine ares runs as NG, so it must not
               # fall through to that one; 'system16' is its setting's spelling
               # of the same board.
               'neogeo': 'mvs', 'system16': 'sys16',
               # MAME's X68000 names itself in full; the archive keeps the
               # short key the TASVideos corpus uses
               'x68000': 'x68k',
               # A game core IS the game, with no machine under it, and every
               # one of them is the Native system: the project names the game
               # (the core's systemId), and the game is the game, filed under
               # native/<slug>. The rate comes from the movie here and never
               # from the system, because each of these states its own (12 fps
               # for SDLPoP, 35 for DSDA-Doom, 70.09 for OpenSamurai).
               'princeofpersia': 'native', 'princeofpersia2': 'native',
               'swordofthesamurai': 'native', 'syndicate': 'native',
               'anotherworld': 'native', 'doom': 'native', '4dsportsboxing': 'native',
               'ikemengo': 'native', 'srb2': 'native'}
CYCLE_BASED_CORES = {'subgbhawk': 4194304, 'gambatte': 2097152}
VALID_CLOCK_RATES = {'4194304', '2097152', '5369318.18181818', '5320342.5',
                     '33868800', '21477272.7272727', '21281370', '16777216'}
BK2_INVALID = ['greenzonesettings.txt', 'laglog', 'markers.txt',
               'clientsettings.json', 'session.txt', 'greenzone']
TASPROJ_INVALID = ['greenzone']


# Chimera's own format: a project IS the movie (docs/project.md in
# ToolAssisted-run/chimera). One JSON file holding the core pin, the file
# manifest by SHA1, the settings, and the [Input] lump verbatim.
#
# The run's own markers (Run start, Last input, Run end) are DERIVED, never
# stored: Chimera recomputes them on load. Since 2026-08-28 a save writes
# the answer down as the LastInputFrame header, and the rate it actually
# ran at as VsyncNumerator / VsyncDenominator, so a project written by a
# current build is read exactly. Older ones are walked instead, by the rule
# Chimera itself uses: "the last frame anything is pressed on". Either way
# that is what the frame count reports, because idle frames a TASer left
# after the last press are not part of the run's time.
#
# A project saved before that date may hold ORDINARY markers named "Run
# start", "Last input" and "Run end" (a round-trip bug in Chimera, fixed
# there): they are stale snapshots of an old save, so nothing here reads a
# marker.
CHIMERA_LAST_INPUT_KEYS = ('lastInputFrame', 'lastInput')

# Game cores that end a step at the GAME's tick rather than at a fixed
# interval, so the project's VsyncNumerator/VsyncDenominator is the rate of
# the one step that ran last and not the rate the run held. SDLPoP and
# SDLPoP2 step the frames up to the next game tick (their own frame_delay,
# base_speed in play and fight_speed in a fight) and a single frame in the
# title, the story scenes and the menus, so one run visits several rates:
# for SDLPoP2 that is 70.0863 / 5, / 6 and / 1 Hz, and up to / 70 for a step
# that reads nothing. Frames over such a rate is an estimate, and the project
# says so rather than being quoted as exact. A core that writes CycleCount
# and ClockRate needs none of this: the measured rate IS the run's average,
# and _chimera_cycle_rate prefers it.
VARIABLE_STEP_CORES = {'sdlpop', 'sdlpop2'}

# A whole 50 or 60 with no cycle count behind it is, for a console core, a
# placeholder: the machine's real rate is a fraction near it, and the archive
# keeps that. These cores have no machine under them whose rate could be
# kept: what they play states its own rate, and the core reports exactly
# that. A Flash movie's rate is a number in its header, 50 as readily as 24,
# so the project's rate is the run's and the system's is only a default.
# MAME's Arcade is every board there is, each with a refresh of its own, and
# the core reports the running board's: one at exactly 60 Hz says 60 and
# means it, where the archive's figure for Arcade is one board's 59.637.
# (MAME X68000 is another core, by its full name, and is not one of these.)
# Godot runs a game at its Frame Rate setting, 60 by default and part of
# the machine (a movie needs the same value), and reports that setting as
# the project's rate: a game made for 50 keeps its 50. Each Godot 4 version
# is its own core, named with its version except the newest.
CONTENT_RATE_CORES = {'ruffle', 'mame', 'godot', 'godot 4.6', 'godot 4.5', 'godot 4.4'}

# A game core may let the player choose what its own timer counts from, which
# changes what the time MEANS and so what it may be ranked against. SDLPoP2's
# clock starts only with the first story scene after level 4; its
# igt_from_level_1 setting (the default) adds the play before that, so the
# time runs from the start of level 1. The project records the setting; the
# header carries only the number, so the basis is stated here instead.
IGT_BASIS_SETTINGS = {
    'igt_from_level_1': ("the game's clock starts after level 4, and this "
                         "project turned off counting the play before it: "
                         "levels 1 to 4 are not in this time"),
}


def _chimera_neutral_axes(counts):
    """The value each analog axis rests at, taken as the one it holds most.

    A digital button says plainly whether it is pressed ('.' or a letter);
    an axis does not, and its neutral belongs to the core package rather
    than to the movie. The value an axis spends most of the run at is that
    neutral in every real movie; a run that holds one axis off-centre for
    most of its length is the case this cannot see, and it is warned about.
    `counts` holds, for each axis in order, how many frames hold each value.
    """
    return {i: max(seen.items(), key=lambda kv: (kv[1], kv[0]))[0]
            for i, seen in enumerate(counts) if seen}


def _chimera_split(line):
    """One input line as (masks, axes): the dot-masks and the numeric fields."""
    masks, axes = [], []
    for section in line.strip('|').split('|'):
        if ',' in section or section.strip().lstrip('-').isdigit():
            axes.extend(v.strip() for v in section.split(','))
        else:
            masks.append(section)
    return masks, axes



__all__ = ['_too_large', 'MAX_FRAMES', 'MAX_RERECORDS', 'MAX_FPS', 'MAX_GZIP_MEMBERS', 'UNPACK_WHOLE_MAX', 'UNPACK_COUNTED_MAX', 'UNPACK_LOG_MAX', 'TAR_ENTRIES_MAX', 'UnpackTooLarge', 'zip_read', 'zip_lines', 'count_lines_starting', 'zip_count_lines', 'tar_collect', 'tar_files', 'tar_read', 'inflate', 'NTSC_NES', 'NTSC_SNES', 'PAL_SNES', 'NTSC_SAT', 'NTSC_PSX', 'PAL_PSX', 'DOOM_FPS', '_ok', '_err', '_lines', '_value_for', '_has_value', '_bool_for', '_int_for', '_pipe_header_and_frames', 'BIZ_TO_TASV', 'CYCLE_BASED_CORES', 'VALID_CLOCK_RATES', 'BK2_INVALID', 'TASPROJ_INVALID', 'CHIMERA_LAST_INPUT_KEYS', 'VARIABLE_STEP_CORES', 'CONTENT_RATE_CORES', 'IGT_BASIS_SETTINGS', '_chimera_neutral_axes', '_chimera_split', 'gzip', 'io', 'json', 'math', 're', 'struct', 'tarfile', 'zipfile', 'zlib', 'ET']
