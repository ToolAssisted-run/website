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
from .common import *


def _chimera_rate(lower, frames, warnings, core_name=''):
    """Choose measured cycle timing before recorded vsync or nominal system timing."""
    cycles, clock = lower.get('cyclecount'), lower.get('clockrate')
    fps = _chimera_cycle_rate(cycles, clock, frames)
    if fps is None:
        fps = _chimera_vsync_rate(lower)
    content_rate = str(core_name).strip().lower() in CONTENT_RATE_CORES
    if (fps is not None and not (cycles and clock) and not content_rate
            and abs(fps - round(fps)) < 1e-9 and round(fps) in (50, 60)):
        warnings.append(f'the project states a nominal {round(fps)} fps: the '
                        f'archive times this system at its own rate instead')
        fps = None
    if fps is None and str(lower.get('pal') or '').strip().lower() in ('1', 'true', 'yes'):
        warnings.append('the project says PAL: the rate applied is the system\'s own')
    return fps


def _chimera_cycle_rate(cycles, clock, frames):
    """Calculate measured frames per second from Chimera's cycle and clock counts."""
    try:
        if cycles and clock:
            elapsed = float(str(cycles).strip()) / float(str(clock).strip().replace(',', '.'))
            if elapsed > 0:
                return frames / elapsed
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return None


def _chimera_vsync_rate(lower):
    """Read Chimera's recorded vsync rate when measured cycle timing is absent."""
    num, den = lower.get('vsyncnumerator'), lower.get('vsyncdenominator')
    try:
        if num and den and float(den):
            return float(num) / float(den)
    except (TypeError, ValueError):
        pass
    return None


def _chimera_made(doc, lower, core_name):
    """What the project says it was made with, for the form to offer.

    A project names Chimera's own version, the core and its version, and each
    file it was made against with its SHA1: exactly what a submitter states
    under reproduction information, and until now retyped by hand (#102).
    The form fills them by itself while they are empty, and From movie fills
    them again on demand. Everything here comes
    from the uploader's file, so it is bounded and shaped before it leaves.
    """
    def text(value, cap):
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return ''
        return ' '.join(str(value).split())[:cap]

    core = doc.get('core') if isinstance(doc.get('core'), dict) else {}
    version = re.sub(r'^commit\s+', '', text(lower.get('emuversion'), 60), flags=re.I)
    files = []
    for entry in (doc.get('files') if isinstance(doc.get('files'), list) else [])[:32]:
        if not isinstance(entry, dict):
            continue
        name = re.split(r'[\\/]', text(entry.get('name'), 400))[-1][:200]
        sha1 = text(entry.get('sha1'), 40).lower()
        if name:
            files.append({'name': name,
                          'sha1': sha1 if re.fullmatch(r'[0-9a-f]{40}', sha1) else ''})
    return {'tool': 'Chimera', 'version': version, 'core': text(core_name, 60),
            'coreVersion': text(core.get('version'), 60), 'files': files}


def _chimera_log(lines):
    """What the parse needs from the input log, in one pass over its frames.

    `lines` may be a stream (a zipped project's input.input is read line by
    line): only lines starting with `|` are frames, and no frame is kept once
    read, so memory stays flat however long the log. Answers `frames` (the
    count), `axes` (how many analog fields the widest frame has),
    `first_pressed` (whether frame 0 presses anything) and `last` (the last
    frame anything is pressed in, or None when nothing ever is).

    An axis is pressed away from its rest, the value it holds most
    (_chimera_neutral_axes), which is known only at the end: so each axis
    keeps, for every value it takes, how many frames hold it and the last
    one that does. A run of frames whose axes do not move is added in one
    go, and a line seen before reuses its split.
    """
    frames = 0
    first = None
    last_digital = None
    counts, lasts = [], []
    axis_overflow = []
    split = {}
    run, run_len = None, 0
    max_axes = 64
    max_distinct_per_axis = 4096

    def add_run(axes, n, end):
        if len(axes) > max_axes:
            raise ValueError(f'too many analog axes in input log (max {max_axes})')
        for i, v in enumerate(axes):
            if i == len(counts):
                counts.append({})
                lasts.append({})
                axis_overflow.append(None)
            c = counts[i]
            if v in c or len(c) < max_distinct_per_axis:
                c[v] = c.get(v, 0) + n
                lasts[i][v] = end
            else:
                # Cap per-axis dictionary memory; record the latest frame index
                # seen for uncached values so last-input detection stays accurate.
                axis_overflow[i] = end

    for line in lines:
        if not line.startswith('|'):
            continue
        cacheable = len(line) <= 2048
        row = split.get(line) if cacheable else None
        if row is None:
            masks, axes = _chimera_split(line)
            if len(axes) > max_axes:
                raise ValueError(f'too many analog axes in input log (max {max_axes})')
            row = (any(c not in '. ' for mask in masks for c in mask), tuple(axes))
            if cacheable:
                if len(split) >= 1 << 14:
                    split.clear()
                split[line] = row
        if first is None:
            first = row
        if row[0]:
            last_digital = frames
        if row[1] != run:
            if run_len:
                add_run(run, run_len, frames - 1)
            run, run_len = row[1], 0
        run_len += 1
        frames += 1
    if run_len:
        add_run(run, run_len, frames - 1)
    neutral = _chimera_neutral_axes(counts)
    last = last_digital
    for i, seen in enumerate(lasts):
        for value, at in seen.items():
            if value != neutral[i] and (last is None or at > last):
                last = at
        if axis_overflow[i] is not None and (last is None or axis_overflow[i] > last):
            last = axis_overflow[i]
    first_pressed = first is not None and (
        first[0] or any(v != neutral.get(i) for i, v in enumerate(first[1])))
    return {'frames': frames, 'axes': len(counts),
            'first_pressed': first_pressed, 'last': last}


def _chimera_last_input(doc, lower, log, warnings):
    """Find the final pressed frame, preferring the project's explicit count."""
    frames = log['frames']
    if log['axes']:
        warnings.append('analog axes: their resting value is read off the log, '
                        'not off the core')
    last_input = log['last'] if log['last'] is not None else 0
    for stated in [lower.get('lastinputframe')] + [doc.get(k) for k in CHIMERA_LAST_INPUT_KEYS]:
        try:
            frame = int(str(stated).strip())
        except (TypeError, ValueError):
            continue
        if 0 <= frame < frames:
            last_input = frame
            break
    if last_input == 0 and not log['first_pressed']:
        warnings.append('nothing is pressed anywhere in this project: the '
                        'length is the input log, not the run')
        return frames
    idle = frames - 1 - last_input
    if idle > 0:
        warnings.append(f'{idle} frame{"s" if idle != 1 else ""} after the last '
                        f'input are not counted as run time')
    return last_input + 1


def _bk2_platform(header, pal):
    """Resolve the BizHawk platform and any platform-specific frame rate."""
    platform = _value_for(header, 'platform')
    platform = BIZ_TO_TASV.get(platform, platform)
    for override in (_bk2_primary_mode, _bk2_arcade_mode, _bk2_other_mode):
        mode = override(header, pal)
        if mode is not None:
            return mode
    return platform, None


def _bk2_primary_mode(header, pal):
    """Resolve high-priority console and cartridge modes."""
    if _bool_for(header, 'is32x'):
        return '32x', None
    if _bool_for(header, 'iscgbmode'):
        return 'gbc', None
    if _value_for(header, 'boardname') == 'fds':
        return 'fds', None
    if _bool_for(header, 'isvs'):
        return 'arcade', NTSC_NES
    return None


def _bk2_arcade_mode(header, pal):
    """Resolve arcade, Super Game Boy, and Sega mode timing."""
    if _bool_for(header, 'isstv'):
        return 'arcade', NTSC_SAT
    if _value_for(header, 'boardname') == 'sgb':
        return 'sgb', PAL_SNES if pal else NTSC_SNES
    if _bool_for(header, 'issegacdmode'):
        return 'segacd', None
    if _bool_for(header, 'isggmode'):
        return 'gg', None
    return None


def _bk2_other_mode(header, pal):
    """Resolve remaining BizHawk platform overrides without timing changes."""
    if _bool_for(header, 'issgmode'):
        return 'sg1000', None
    if _bool_for(header, 'isdsi'):
        return 'dsi', None
    if _bool_for(header, 'isdd'):
        return 'n64dd', None
    if _bool_for(header, 'isjaguarcd'):
        return 'jaguarcd', None
    return None


def _bk2_timing(header, core, frames, pal, fps, fmt):
    """Calculate frame count and rate from BizHawk's available clock fields."""
    cycle_count = _int_for(header, 'cyclecount')
    if core == 'octoshock':
        fps = PAL_PSX if pal else NTSC_PSX
    if cycle_count is not None:
        seconds = _bk2_cycle_seconds(header, core, cycle_count)
        if seconds is None:
            return None, None, _err(fmt, 'Missing or invalid ClockRate, could not parse movie time')
        fps = frames / seconds if seconds else None
    elif core == 'subneshawk':
        vblank_count = _int_for(header, 'vblankcount')
        if vblank_count is None:
            return None, None, _err(fmt, 'Missing VBlankCount, could not parse movie time')
        frames = vblank_count
    elif core == 'mame':
        vsync_atto = _int_for(header, 'vsyncattoseconds')
        if vsync_atto is None or vsync_atto <= 0:
            return None, None, _err(fmt, 'Missing or invalid VsyncAttoseconds, could not parse movie time')
        fps = 1e18 / vsync_atto
    return frames, fps, None


def _bk2_cycle_seconds(header, core, cycle_count):
    """Convert BizHawk cycles to seconds using a supported core clock."""
    clock_rate = _value_for(header, 'clockrate').replace(',', '.')
    if clock_rate == '1000':
        return cycle_count / 1000.0
    if clock_rate in VALID_CLOCK_RATES:
        return cycle_count / float(clock_rate)
    if core in CYCLE_BASED_CORES:
        return cycle_count / CYCLE_BASED_CORES[core]
    return None

def _bk2_input_frames(archive):
    """Count pipe-prefixed frames in the BizHawk input-log archive entry."""
    input_name = next((n for n in archive.namelist()
                       if n.lower().startswith('input log')), None)
    if input_name is None:
        return None
    return zip_count_lines(archive, input_name, b'|')


def _chimera_game_time(lower, log_frames, settings, warnings):
    """Read the game's own timer when Chimera's project carries one."""
    raw = lower.get('gametimems')
    if raw is None or str(raw).strip() == '':
        return None
    try:
        ms = int(str(raw).strip())
    except (TypeError, ValueError):
        warnings.append('the project states a game time that is not a number; '
                        'it is ignored')
        return None
    if ms < 0:
        warnings.append('the project states a negative game time; it is ignored')
        return None
    at = lower.get('gametimeframe')
    if at is not None and str(at).strip() != '':
        try:
            frame = int(str(at).strip())
        except (TypeError, ValueError):
            frame = None
        if frame is not None and frame != log_frames:
            warnings.append(f'the game time was read at frame {frame}, and the '
                            f'input log is {log_frames} frames: it may predate '
                            f'an edit')
    # The number alone does not say what it counts from, and two runs counted
    # from different places cannot be ranked against each other.
    for key, says in IGT_BASIS_SETTINGS.items():
        if key in settings and settings[key] is False:
            warnings.append(says)
    return ms / 1000.0


def _chimera_entries(doc):
    """The input log's frames of a project saved as one JSON file, one string
    each, or None for a project with none.

    A project saved since 2026-11-02 is a zip: project.json, and the frames,
    one `|..|....|` line each, in input.input (streamed by _chimera_zip, never
    held whole). One saved from 2026-10-28 is a JSON file holding
    them as `inputs`: `columns`, the log key's groups, and `entries`, one
    string a frame. One saved before holds `input`, the movie's whole text
    block as one string. Chimera opens only the zip, but runs already archived
    were made with the older forms, so all three are read.
    """
    inputs = doc.get('inputs')
    if isinstance(inputs, dict):
        entries = inputs.get('entries')
        if not isinstance(entries, list):
            return None
        return [e for e in entries if isinstance(e, str) and e.startswith('|')]
    if 'input' in doc:
        return [l for l in re.split(r'\r\n|\r|\n', str(doc.get('input') or ''))
                if l.startswith('|')]
    return None


def _chimera_zip(data, fmt):
    """A project saved since 2026-11-02: its project.json, and the lines of
    input.input as a stream (zip_lines, at most UNPACK_LOG_MAX of them); or
    the error to answer with."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return None, None, _err(fmt, 'Invalid file format, does not seem to be a chimeraProject')
    names = set(z.namelist())
    if 'project.json' not in names:
        return None, None, _err(fmt, 'Invalid chimeraProject, it holds no project.json')
    try:
        doc = json.loads(zip_read(z, 'project.json').decode('utf-8', 'replace'))
    except ValueError:
        return None, None, _err(fmt, 'Invalid chimeraProject, its project.json is not JSON')
    if not isinstance(doc, dict):
        return None, None, _err(fmt, 'Invalid chimeraProject, its project.json is not JSON')
    if 'input.input' not in names:
        return None, None, _err(fmt, 'Missing the input log, can not parse')
    return doc, zip_lines(z, 'input.input'), None


def parse_chimeraproject(data):
    """Parse Chimera project metadata and its input log's active frames."""
    fmt = 'chimeraProject'
    if data[:4] == b'PK\x03\x04':
        doc, lines, error = _chimera_zip(data, fmt)
        if error is not None:
            return error
    else:
        try:
            doc = json.loads(data.decode('utf-8', 'replace'))
        except ValueError:
            return _err(fmt, 'Invalid file format, does not seem to be a chimeraProject')
        if not isinstance(doc, dict):
            return _err(fmt, 'Invalid file format, does not seem to be a chimeraProject')
        lines = _chimera_entries(doc)
        if lines is None:
            return _err(fmt, 'Missing the input log, can not parse')
    log = _chimera_log(lines)
    warnings = []

    headers = doc.get('headers') if isinstance(doc.get('headers'), dict) else {}
    lower = {str(k).lower(): v for k, v in headers.items()}
    platform = str(lower.get('platform') or '').strip().lower()
    system = BIZ_TO_TASV.get(platform, platform) or None
    if not system:
        warnings.append('the project names no platform; the game decides the frame rate')

    rerecords = doc.get('rerecords')
    if not isinstance(rerecords, int) or isinstance(rerecords, bool) or rerecords < 0:
        rerecords = None
        warnings.append('missing rerecord count')

    if not log['frames']:
        return _err(fmt, 'The input log holds no frames, can not parse')

    core_name = ((doc.get('core') or {}).get('name') or '') if isinstance(doc.get('core'), dict) else ''
    fps = _chimera_rate(lower, log['frames'], warnings, core_name)
    # Two of Chimera's cores end a frame when the machine PRESENTS a picture
    # rather than at a vblank, so a game that renders slowly spans more than
    # one vblank in a frame. Frames over the rate then understate the elapsed
    # time by however much the game dropped: a lower bound, not a wrong
    # number, and the author states the time anyway.
    if str(core_name).strip().lower() in ('pcsx2', 'flycast'):
        warnings.append(f'{core_name} ends a frame when the machine presents a '
                        f'picture, so a game that drops frames makes this time a '
                        f'lower bound')

    # A game core whose step is the game's own tick states the last step's
    # rate, not the run's, so a duration derived from it is an estimate.
    if (fps is not None and str(core_name).strip().lower() in VARIABLE_STEP_CORES
            and not (lower.get('cyclecount') and lower.get('clockrate'))):
        warnings.append(f'{core_name} ends a step at the game\'s own tick, so '
                        f'the stated rate is the last step\'s and not the '
                        f'run\'s: a time derived from the frame count is an '
                        f'estimate')

    settings = doc.get('settings') if isinstance(doc.get('settings'), dict) else {}
    igt = _chimera_game_time(lower, log['frames'], settings, warnings)
    frames = _chimera_last_input(doc, lower, log, warnings)
    result = _ok(fmt, frames, rerecords, 'power-on', system, fps, warnings, igt)
    if result.get('ok'):
        result['made'] = _chimera_made(doc, lower, core_name)
    return result


def parse_bk2(data, fmt='bk2'):
    """Read BizHawk's zipped movie header and input log."""
    invalid_entries = TASPROJ_INVALID if fmt == 'tasproj' else BK2_INVALID
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return _err(fmt, f'Invalid file format, does not seem to be a {fmt}')
    names = {n.lower(): n for n in z.namelist()}
    for bad in invalid_entries:
        if bad in names:
            return _err(fmt, f'Invalid {fmt}, cannot contain a {bad} file')
    header_name = next((n for n in z.namelist()
                        if n.lower().startswith('header')
                        and not any(c.isdigit() for c in n)), None)
    if header_name is None:
        return _err(fmt, 'Missing header, can not parse')
    header = _lines(zip_read(z, header_name).decode('utf-8', 'replace'))

    warnings = []
    platform = _value_for(header, 'platform')
    if not platform:
        return _err(fmt, 'Could not determine the System Code')
    rerecords = _int_for(header, 'rerecordcount')
    if rerecords is None:
        warnings.append('missing rerecord count')
    pal = _bool_for(header, 'pal')
    platform, fps = _bk2_platform(header, pal)

    start = 'power-on'
    if _bool_for(header, 'startsfromsavestate'):
        start = 'savestate'
    elif _bool_for(header, 'startsfromsaveram'):
        start = 'sram'

    core = _value_for(header, 'core')

    frames = _bk2_input_frames(z)
    if frames is None:
        return _err(fmt, 'Missing input log, can not parse')

    frames, fps, error = _bk2_timing(header, core, frames, pal, fps, fmt)
    if error:
        return error
    return _ok(fmt, frames, rerecords, start, platform, fps, warnings)


# ---------------------------------------------------------------- text logs
