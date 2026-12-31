"""Runs HTTP endpoints; registered by the executable archivist entrypoint."""
import concurrent.futures
import hashlib
import json
import math
import pathlib
import re
import shutil
import threading
import time
from flask import jsonify, request
import movieparse
import notes_upgrade as notefmt
import providers
from settings import now_iso, ACT_NOTES_MAX, ARCHIVE, BRANCH, ENCODE_ALT_MAX, ENCODE_DESC_MAX, ENCODE_TITLE_MAX, IMAGE_MAGIC, LEGACY_SITE_URL, NOTES_MAX, SHOT_MAX_EACH, SHOT_MAX_TOTAL, SITE_URL, THUMB_MAX, movie_ext_of, movie_refusal, slugify
from webutil import fail
from identity import current_name, run_authors_now, session_user
from gitstore import (
    checkout_branch,
    commit_push,
    duplicate_of,
    find_run,
    find_video_only_duplicate,
    former_key_owner,
    load_game,
    lock,
    next_id,
    refresh_archive,
    release_reserved_id,
    reserve_next_id,
)
from notify import movie_md, member_md, notify_discord
from records import append_role_event, covers_group, ensure_member, expert_covers, held_roles, is_committee, is_site_expert, is_uncl_run, load_groups, log_edit, log_edits, save_groups, sync_status
from forumapi import create_game_topic, create_run_topic, move_game_tags, note_in_topic
from routes import reading as reading_routes


def latest_today():
    """Today's date where it is latest, UTC+14: a date is in the future only
    once it is so everywhere. The submit form fills the completion date with
    the submitter's own today, which east of UTC is tomorrow in UTC for part
    of the day."""
    return time.strftime('%Y-%m-%d', time.gmtime(time.time() + 14 * 3600))


def register(app, *, CW_ALLOWED, EXPERT_EDITABLE, GAME_PROPERTY_FIELDS, INSPECT_CACHE, MOVIE_EMPTY, REPRO_FIELDS, SCORING_FIELDS, act_common, attach_movie, auth_precheck, in_category, live_acts, notify_edit, option_in, pace_gate, parse_file_rows, parse_game_property, parse_metric_defs, parse_stated_time, place_subcategory, read_attachments, request_identity, split_notes_header, void_acts_for):
    """Attach the runs endpoints with explicit request dependencies."""

    def _submission_uploaded_movie(movie_upload, submission, wants_time, goal):
        """Read and describe an uploaded movie without rejecting unknown formats."""
        duration = None
        ext = movie_ext_of(movie_upload.filename)
        if not ext:
            return None, fail('movie file needs a valid extension (letters, digits, hyphens or underscores)')
        movie_bytes = movie_upload.read()
        if not movie_bytes:
            return None, fail(MOVIE_EMPTY)
        oversize = movie_refusal(movie_bytes)
        if oversize:
            return None, fail(oversize)
        # any extension is archived as it is: an author may work in a tool
        # the archive has no parser for. A parse failure is a warning, never
        # a refusal; the record's time is the one the author states either
        # way (the form's own Import from movie fills it when it can).
        parsed = movieparse.parse(movie_upload.filename, movie_bytes)
        if parsed.get('tooLarge'):          # a file inside unpacks past the cap
            return None, fail(parsed['error'])
        if not parsed['ok']:
            parsed = {'ok': False, 'frames': 0, 'rerecords': None, 'start': 'power-on', 'fps': None}
        if wants_time and goal != 'unclassified':
            duration, time_error = parse_stated_time(submission.get('time'))
            if time_error:
                return None, fail(f'this category ranks by time, so the run states it '
                            f'(Import from movie fills it when the movie can be read): {time_error}')
        movie_sha1 = hashlib.sha1(movie_bytes).hexdigest()
        return (duration, ext, movie_bytes, movie_sha1, parsed), None

    def _inspect_owner_key():
        u = session_user()
        if u:
            return f'u:{u.lower()}'
        ip = request.headers.get('X-Real-IP') or request.remote_addr or '?'
        return f'ip:{ip}'

    def _submission_movie(submission, wants_time, goal):
        """Validate an optional movie (or recent inspect_token) and derive its stated time and identity."""
        movie_upload = request.files.get('movie')
        inspect_token = (submission.get('inspect_token') or '').strip()
        video_only_flag = (submission.get('video_only') or '').strip() in ('1', 'true', 'yes', 'on')
        has_movie = bool(movie_upload and movie_upload.filename)
        if video_only_flag and (has_movie or inspect_token):
            return None, fail('you attached a movie file and called the run video-only; '
                        'pick one')
        if not has_movie and inspect_token:
            with reading_routes._cache_lock:
                hit = INSPECT_CACHE.get(inspect_token)
            if not hit or time.monotonic() - hit[0] >= 300.0 or hit[1] != _inspect_owner_key():
                return None, fail('the inspected movie cache expired; please re-attach the movie file and submit again')
            _ts, _owner, _fname, ext, movie_bytes, raw_parsed = hit
            parsed = dict(raw_parsed) if raw_parsed.get('ok') else {
                'ok': False, 'frames': 0, 'rerecords': None, 'start': 'power-on', 'fps': None}
            duration = None
            if wants_time and goal != 'unclassified':
                duration, time_error = parse_stated_time(submission.get('time'))
                if time_error:
                    return None, fail(f'this category ranks by time, so the run states it '
                                f'(Import from movie fills it when the movie can be read): {time_error}')
            movie_sha1 = hashlib.sha1(movie_bytes).hexdigest()
            return (False, duration, ext, movie_bytes, movie_sha1, parsed), None
        video_only = video_only_flag or not has_movie
        if video_only:
            duration = None
            if wants_time and goal != 'unclassified':
                # the category ranks by time and there are no frames to derive it
                # from, so the submitter states it
                duration, time_error = parse_stated_time(submission.get('time'))
                if time_error:
                    return None, fail(f'a video-only run in a time-ranked category needs its time: {time_error}')
            ext = None
            movie_bytes = b''
            movie_sha1 = None
            parsed = {'frames': None, 'rerecords': None, 'start': None, 'fps': None}
        else:
            movie_details, error = _submission_uploaded_movie(movie_upload, submission, wants_time, goal)
            if error:
                return None, error
            duration, ext, movie_bytes, movie_sha1, parsed = movie_details
        return (video_only, duration, ext, movie_bytes, movie_sha1, parsed), None

    def _submission_category(submission):
        """Validate game, goal and optional subcategory."""
        game_selection = (submission.get('game') or '').strip()
        game_match = re.fullmatch(r'([a-z0-9-]+)/([a-z0-9-]+)', game_selection)
        if not game_match:
            return None, fail('game must be system/slug; create the game first at '
                        '/create-game/ if it is not archived yet')
        system, slug = game_match.groups()
        game, categories = load_game(system, slug)
        if not game:
            return None, fail(f'unknown game {system}/{slug}; create it first at /create-game/')

        goal = (submission.get('goal') or '').strip()
        goal_description = ''
        dim_keys = {}
        if goal == 'unclassified':
            # special category on every game: no defined goal, the run describes
            # its own; never verifiable, ranked by likes alone
            goal_description = (submission.get('goal_description') or '').strip()[:200]
            if not goal_description:
                return None, fail('Unclassified runs must describe their goal '
                            '(goal_description); it is shown in the ranking')
            dim_keys = {'goal': 'unclassified'}
        for dimension in categories['dimensions']:
            if goal in {option['key'] for option in dimension['options']}:
                dim_keys[dimension['key']] = goal
        if not dim_keys:
            return None, fail(f'unknown category {goal!r} for {system}/{slug}; create it '
                        f'first from the game page')
        # a category with subcategories (Episode 1: any%, 100%) wants one named
        sub_error = place_subcategory(categories, dim_keys, submission.get('sub'))
        if sub_error:
            return None, fail(sub_error)
        return (system, slug, game, categories, goal, goal_description, dim_keys), None

    def _submission_metric_value(submission, metric_def):
        """Read a required scoring value for a submitted run."""
        raw_value = (submission.get(f'metric_{metric_def["key"]}') or '').strip()
        if raw_value == '':
            return None, fail(f'this category ranks by {metric_def["label"]}: state its '
                              f'value (metric_{metric_def["key"]})')
        try:
            value = float(raw_value)
        except ValueError:
            return None, fail(f'{metric_def["label"]} must be a number (seconds for times)')
        if not math.isfinite(value) or value < 0:
            return None, fail(f'{metric_def["label"]} must be a finite non-negative number')
        return value, None

    def _submission_metrics(submission, categories, goal):
        """Validate required scoring metrics and author credits."""
        goal_opt = next((option for dimension in categories['dimensions'] for option in dimension['options']
                         if option['key'] == goal), None)
        metric_defs = (goal_opt or {}).get('metrics')
        wants_time = metric_defs is None or any(metric_def['key'] == 'time'
                                                for metric_def in metric_defs)
        stated_metrics = {}
        for metric_def in (metric_defs or []):
            if metric_def['key'] == 'time':
                continue                    # the run's time is stated via `time`
            value, value_error = _submission_metric_value(submission, metric_def)
            if value_error:
                return None, value_error
            stated_metrics[metric_def['key']] = value

        authors = [a.strip() for a in (submission.get('authors') or '').split(',') if a.strip()]
        if not authors:
            return None, fail('at least one author required')
        return (wants_time, stated_metrics, authors), None

    def _submission_files(submission):
        """Validate repeated file rows, including the legacy ROM pair."""
        files, files_error = parse_file_rows(submission)
        if files_error:
            return None, fail(files_error)
        if not files and (submission.get('rom_name') or submission.get('rom_sha1')):
            legacy = {'file_name': [submission.get('rom_name') or ''],
                      'file_sha1': [submission.get('rom_sha1') or '']}
            files, files_error = parse_file_rows(type('F', (), {'getlist': lambda self, k: legacy.get(k, [])})())
            if files_error:
                return None, fail(files_error)
        return files, None

    def _submission_metadata(submission):
        """Validate the encode, disclosures, notes and supplementary files."""
        encode = (submission.get('encode') or '').strip()
        encode_provider = providers.resolve(encode)
        if not encode_provider:
            return None, fail('a verification encode link is required, from one of: '
                        + ', '.join(providers.names())
                        + ' (the run thumbnail is derived from it)')
        thumb_bytes, thumb_ext = providers.thumbnail(encode_provider['kind'], encode_provider['id'], THUMB_MAX)
        if not thumb_bytes:
            return None, fail(f'the verification encode link does not resolve to a watchable '
                        f'{encode_provider["name"]} video; check the URL (the run thumbnail is '
                        f'derived from it)')

        # --- attachments: text configs, or additional movie files ---
        attachments, attachment_error = read_attachments()
        if attachment_error:
            return None, attachment_error

        completed = (submission.get('completed') or '').strip()
        if completed:
            if not re.fullmatch(r'(19[89]\d|20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])',
                                completed):
                return None, fail('completed must be a date like 2021-10-26')
            if completed > latest_today():
                return None, fail('completed cannot be in the future')

        notes = (submission.get('notes') or '').strip()
        if len(notes.encode()) > NOTES_MAX:
            return None, fail('notes exceed 256 KB')

        # voluntary content disclosures — separate flags, shown on the run page
        content_warnings = [w for w in request.form.getlist('content_warnings')]
        if any(w not in CW_ALLOWED for w in content_warnings):
            return None, fail('unknown content warning flag')

        # optional derivative-work attribution (free-text: source URLs, original
        # authors, license, changes); editable after archival only by Experts/Committee
        derived_from = (submission.get('derived_from')
                        or submission.get('derivedFrom') or '').replace('\r\n', '\n').replace('\r', '\n').strip()
        if derived_from and not (2 <= len(derived_from) <= 1000):
            return None, fail('derivative attribution must be between 2 and 1000 characters')

        # the files the movie was made against (0 to n): ROMs, disc images,
        # executables, sources. Name and SHA1 only, hashed in the browser; the
        # old single rom_name/rom_sha1 pair is accepted as one row still
        files, files_error = _submission_files(submission)
        if files_error:
            return None, files_error
        return (encode, encode_provider, thumb_bytes, thumb_ext, attachments, completed, notes, content_warnings, files, derived_from), None

    def _alternate_encodes(form, verify_provider, known=()):
        """Read the alternate encodes a form states, in the order it states them.

        One alt_url, alt_title and alt_desc per alternate, repeated. Each is a
        watchable video on a platform we accept, a different video from the
        verification encode and from the others, with a title and optionally
        a description, both plain text. Its selector thumbnail is taken from
        it here, as the run's is from the verification encode, so a link no
        thumbnail can be had from is refused.

        `main_encode` names the encode the run page opens on, whose thumbnail
        stands for the run: one of the alternates, which is marked
        `"main": true`, or the verification encode (or nothing), which leaves
        every alternate unmarked. The verification encode is never moved.

        `known` is the alternates the run already has. One of them that
        arrives unchanged keeps the thumbnail it has (nothing is fetched), and
        one that never had a title (an imported run's second encode) may stay
        without: a title is asked of what the member states, not of what was
        there. Answers ((entries, [(file name, bytes)]), error).
        """
        urls, titles, descs = (form.getlist('alt_url'), form.getlist('alt_title'),
                               form.getlist('alt_desc'))
        was = {}
        for entry in known:
            provider = providers.resolve(entry.get('url', ''))
            if provider:
                was[(provider['kind'], provider['id'])] = entry
        verify_ident = (verify_provider['kind'], verify_provider['id']) if verify_provider else None
        main_url = (form.get('main_encode') or '').strip()
        main_ident = None
        if main_url:
            main_provider = providers.resolve(main_url)
            if not main_provider:
                return None, fail('the encode made main must be one of the run\'s encodes')
            main_ident = (main_provider['kind'], main_provider['id'])
            if main_ident == verify_ident:
                main_ident = None   # the verification encode is the main one by default
        seen = {verify_ident} if verify_ident else set()
        entries, thumbs, to_fetch = [], [], []
        for i, raw in enumerate(urls):
            url = (raw or '').strip()
            title = ' '.join((titles[i] if i < len(titles) else '').split())
            desc = ' '.join((descs[i] if i < len(descs) else '').split())
            if not url:
                if title or desc:
                    return None, fail(f'the alternate encode "{(title or desc)[:40]}" has no link')
                continue
            provider = providers.resolve(url)
            if not provider:
                return None, fail('an alternate encode must be a watchable URL on a platform '
                                  'we accept: ' + ', '.join(providers.names()))
            ident = (provider['kind'], provider['id'])
            if ident in seen:
                return None, fail('the same video is listed twice among the encodes: '
                                  + url[:120])
            seen.add(ident)
            before = was.get(ident)
            if not title and not (before and not before.get('title')):
                return None, fail('an alternate encode needs a title, to tell it from the '
                                  'others in the selector')
            if len(title) > ENCODE_TITLE_MAX:
                return None, fail(f"an alternate encode's title fits in {ENCODE_TITLE_MAX} characters")
            if len(desc) > ENCODE_DESC_MAX:
                return None, fail(f"an alternate encode's description fits in {ENCODE_DESC_MAX} characters")
            entry = {'kind': provider['kind'], 'url': url}
            if title:
                entry['title'] = title
            if desc:
                entry['description'] = desc
            is_main = ident == main_ident
            if before and before.get('thumbnail'):
                entry['thumbnail'] = before['thumbnail']
            elif title or is_main:
                to_fetch.append((entry, provider, title, url))
            if is_main:
                entry['main'] = True
            entries.append(entry)
        if len(entries) > ENCODE_ALT_MAX:
            return None, fail(f'a run takes {ENCODE_ALT_MAX} alternate encodes at most')
        if main_ident and not any(e.get('main') for e in entries):
            return None, fail('the encode made main must be one of the run\'s encodes')
        if len(to_fetch) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(to_fetch))) as pool:
                fetched = list(pool.map(
                    lambda item: providers.thumbnail(item[1]['kind'], item[1]['id'], THUMB_MAX),
                    to_fetch))
        else:
            fetched = [providers.thumbnail(item[1]['kind'], item[1]['id'], THUMB_MAX)
                       for item in to_fetch]
        for (entry, provider, title, url), (thumb_bytes, thumb_ext) in zip(to_fetch, fetched):
            if not thumb_bytes:
                return None, fail(f'the alternate encode "{title or url[:80]}" does not resolve to a '
                                  f'watchable {provider["name"]} video; check the URL')
            entry['thumbnail'] = ('alt-' + hashlib.sha1(
                f'{provider["kind"]}:{provider["id"]}'.encode()).hexdigest()[:12] + thumb_ext)
            thumbs.append((entry['thumbnail'], thumb_bytes))
        return (entries, thumbs), None

    def _alternates_said(alternates):
        """The alternates as one line, for the edit log."""
        return '; '.join(f"{e.get('title') or '(untitled)'} {e.get('url', '')}"
                         + (f" ({e['description']})" if e.get('description') else '')
                         + (' [main]' if e.get('main') else '')
                         for e in alternates) or '(none)'

    def _write_alternate_thumbs(run, run_dir, thumbs):
        """Keep the selector thumbnails of the alternates the run has, and no others."""
        for name, data in thumbs:
            (run_dir / name).write_bytes(data)
        wanted = {e.get('thumbnail') for e in (run.get('encodes') or [])[1:]}
        for stale in run_dir.glob('alt-*'):
            if stale.is_file() and stale.name not in wanted:
                stale.unlink(missing_ok=True)

    def _submission_duplicate(video_only, encode, movie_sha1, system, slug, dim_keys, parsed, authors):
        """Refuse an active run with the same encode or movie under the archive lock."""
        if video_only:
            # no bytes to compare, so the encode is the fingerprint: the same
            # video twice is the same run twice (O(1) via archive index)
            dup_id = find_video_only_duplicate(encode)
            if dup_id:
                return fail(f'this video is already archived as '
                            f'{dup_id}: the encode is the run, and it is '
                            f'the same encode', 409)
        else:
            dup_id, why = duplicate_of(movie_sha1, f'{system}/{slug}',
                                       dim_keys.get('goal'), parsed['frames'], authors)
            if dup_id:
                return fail(f'this run is already archived as {dup_id}: it has {why}. '
                            f'If it is an improvement, submit the faster movie; if the '
                            f'archived one is wrong, its authors can edit it.', 409)
        return None

    def _save_submission(submitter, run_dir, run, run_id, video_only, ext, movie_bytes,
                         thumb_ext, thumb_bytes, notes, attachments, game, goal,
                         authors, system, slug, alternate_thumbs=(),
                         game_forum=None, run_forum=None):
        """Persist one run with pre-created discussion pointers and commit."""
        ensure_member(submitter)
        run[notefmt.FORMAT_KEY] = notefmt.CURRENT_FORMAT
        if run_forum:
            run['forum'] = run_forum
        run_dir.mkdir(parents=True)
        if not video_only:
            (run_dir / f'{run_id}.{ext}').write_bytes(movie_bytes)
        (run_dir / ('thumb' + thumb_ext)).write_bytes(thumb_bytes)
        for name, data in alternate_thumbs:
            (run_dir / name).write_bytes(data)
        (run_dir / 'run.json').write_text(json.dumps(run, indent=1))
        if notes:
            (run_dir / 'notes.md').write_text(notes + '\n')
        if attachments:
            (run_dir / 'attachments').mkdir()
            for name, data in attachments:
                (run_dir / 'attachments' / name).write_bytes(data)

        touched = [run_dir, 'authors']
        if game_forum:
            gfile = ARCHIVE / 'games' / system / slug / 'game.json'
            if gfile.is_file():
                gdoc = json.loads(gfile.read_text())
                if not gdoc.get('forum'):
                    gdoc['forum'] = game_forum
                    gfile.write_text(json.dumps(gdoc, indent=1) + '\n')
                    touched.append(gfile)
        commit_push(f'Archive {run_id}: {game["title"]} ({goal}) by {", ".join(authors)}\n\n'
                    f'Submitted-By: {submitter}\nVia: archivist',
                    paths=touched)

    def _face_path(run, thumb_ext):
        """Where the site serves the picture that stands for a run: the
        thumbnail of the alternate encode marked main, or the run's own (the
        verification encode's). The generator ships them under these names."""
        for enc in (run.get('encodes') or [])[1:]:
            if enc.get('main') and enc.get('thumbnail'):
                return f'/thumbs/{run["id"]}-{enc["thumbnail"].lower()}'
        return f'/thumbs/{run["id"]}{thumb_ext}'

    def _submission_record(run_id, system, slug, dim_keys, authors, stated_metrics,
                           video_only, duration, ext, movie_sha1, parsed, thumb_ext,
                           goal_description, content_warnings, files, submission,
                           encode_provider, encode, attachments, completed, submitter,
                           derived_from=''):
        """Assemble the immutable initial facts for a newly archived run."""
        run = {
            'id': run_id, 'game': f'{system}/{slug}', 'category': dim_keys,
            'authors': [{'user': a} for a in authors],
            **({'derivedFrom': derived_from} if derived_from else {}),
            'tools': [],
            **({'metrics': stated_metrics} if stated_metrics else {}),
            **({'videoOnly': True,
                **({'duration': duration} if duration else {})} if video_only else
               {**({'duration': duration} if duration else {}),
                'movie': {'file': f'{run_id}.{ext}', 'format': ext, 'sha1': movie_sha1,
                          'frames': parsed['frames'],
                          'rerecords': parsed['rerecords'],
                          'start': parsed['start'],
                          **({'fps': parsed['fps']} if parsed.get('fps') else {})}}),
            'thumbnail': 'thumb' + thumb_ext,
            **({'goalDescription': goal_description} if goal_description else {}),
            **({'contentWarnings': content_warnings} if content_warnings else {}),
            'contract': {'emulator': (submission.get('emulator') or '').strip(), **({'files': files} if files else {})},
            'status': ({'reproduced': 'not-applicable', 'verified': 'none'} if video_only else
                       {'reproduced': 'none', 'verified': 'none'}),
            'encodes': [{'kind': encode_provider['kind'], 'url': encode}],
            'attachments': [{'file': f'attachments/{name}', 'role': 'submitted attachment'} for name, _ in attachments],
            **({'completed': completed} if completed else {}),
            'submitted': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'submittedBy': submitter,
        }
        return run

    @app.post('/api/submit')
    def submit():
        """Archive a pending run as one folder and commit.

        Requires member session or `key` plus `submitter`, consent, game, goal,
        authors, encode and category-dependent time, sub and metrics. Accepts
        movie or video_only, metadata, supplementary files and dry_run.
        Answers {ok, id, archive, forum} or preview; 409 for duplicate media.
        """
        submission = request.form
        submitter, error = request_identity(submission, 'submitter')
        if error:
            return error
        paced = pace_gate(submission, submitter, 'submit')
        if paced:
            return paced
        if submission.get('consent') != 'yes':
            return fail('submission requires consent: licensing under CC BY 4.0, agreeing '
                        'with the Community Principles, Terms of Use, Code of Conduct and '
                        'Privacy Policy, and confirming the information, especially '
                        'authorship, is complete and truthful')

        # --- game and category exist beforehand (creation has its own flow) ---
        category_data, error = _submission_category(submission)
        if error:
            return error
        system, slug, game, categories, goal, goal_description, dim_keys = category_data

        # --- the category's metrics decide what the submitter must state ---
        metrics_data, error = _submission_metrics(submission, categories, goal)
        if error:
            return error
        wants_time, stated_metrics, authors = metrics_data

        # --- the movie, or the statement that there is none ---
        # A video-only run has no input movie: the encode IS the run. It can never
        # be reproduced, and it says so; verification
        # still gates its ranking like any other run's. The submitter states the
        # time, since there are no frames to derive it from.
        # a run without a movie file IS video-only: the encode is the run. The
        # explicit flag survives for API callers; sending both a flag and a file
        # is a contradiction to refuse, not to guess about
        movie_data, error = _submission_movie(submission, wants_time, goal)
        if error:
            return error
        video_only, duration, ext, movie_bytes, movie_sha1, parsed = movie_data

        # --- encode (mandatory) + thumbnail derived from it ---
        # The encode is validated here and the run's thumbnail is a frame of it
        # (maxres, falling back to hq) — no author upload, nothing to moderate.
        metadata, error = _submission_metadata(submission)
        if error:
            return error
        (encode, encode_provider, thumb_bytes, thumb_ext, attachments,
         completed, notes, content_warnings, files, derived_from) = metadata
        # --- alternate encodes beside the main one, each with its own frame ---
        alternates_data, error = _alternate_encodes(submission, encode_provider)
        if error:
            return error
        alternates, alternate_thumbs = alternates_data

        dry_run = submission.get('dry_run') in ('1', 'true', 'yes')

        run_number = None
        try:
            with lock:
                checkout_branch()
                # refuse a movie the archive already holds: the same bytes (a double
                # click, or a run already imported from TASVideos) or the same work
                # saved again. Checked under the lock, against the fresh checkout.
                duplicate_error = _submission_duplicate(
                    video_only, encode, movie_sha1, system, slug, dim_keys, parsed, authors)
                if duplicate_error is not None:
                    return duplicate_error
                if dry_run:
                    run_id = f'M{next_id()}'
                    run = _submission_record(run_id, system, slug, dim_keys, authors,
                                             stated_metrics, video_only, duration, ext, movie_sha1,
                                             parsed, thumb_ext, goal_description, content_warnings,
                                             files, submission, encode_provider, encode, attachments,
                                             completed, submitter, derived_from=derived_from)
                    run['encodes'] += alternates
                    return jsonify({'ok': True, 'dry_run': True, 'would_be': run_id, 'run': run,
                                    'game_key': f'{system}/{slug}'})
                run_number = reserve_next_id()
                run_id = f'M{run_number}'
                gfile = ARCHIVE / 'games' / system / slug / 'game.json'
                need_game_topic = not (gfile.is_file() and json.loads(gfile.read_text()).get('forum'))

            # Create forum topics outside gitstore.lock (in parallel when both
            # are needed) so Discourse latency never stalls concurrent writes.
            game_forum, run_forum = None, None
            if need_game_topic:
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    fg = pool.submit(create_game_topic, system, slug, game['title'])
                    fr = pool.submit(create_run_topic, run_id, game['title'], system, slug, goal, authors)
                    game_forum = fg.result()
                    run_forum = fr.result()
            else:
                run_forum = create_run_topic(run_id, game['title'], system, slug, goal, authors)

            with lock:
                checkout_branch()
                duplicate_error = _submission_duplicate(
                    video_only, encode, movie_sha1, system, slug, dim_keys, parsed, authors)
                if duplicate_error is not None:
                    return duplicate_error
                run_dir = ARCHIVE / 'games' / system / slug / 'runs' / run_id
                run = _submission_record(run_id, system, slug, dim_keys, authors,
                                         stated_metrics, video_only, duration, ext, movie_sha1,
                                         parsed, thumb_ext, goal_description, content_warnings,
                                         files, submission, encode_provider, encode, attachments,
                                         completed, submitter, derived_from=derived_from)
                run['encodes'] += alternates
                _save_submission(submitter, run_dir, run, run_id, video_only, ext,
                                 movie_bytes, thumb_ext, thumb_bytes, notes,
                                 attachments, game, goal, authors, system, slug,
                                 alternate_thumbs, game_forum=game_forum, run_forum=run_forum)
        finally:
            if run_number is not None:
                release_reserved_id(run_number)

        inspect_token = (submission.get('inspect_token') or '').strip()
        if inspect_token:
            with reading_routes._cache_lock:
                INSPECT_CACHE.pop(inspect_token, None)
        notify_discord(f'\U0001f3ac New run archived: '
                       + movie_md(run, game['title']) + f' ({goal})',
                       wait_for=f'{SITE_URL}/runs/{run_id}/',
                       image=SITE_URL + _face_path(run, thumb_ext))

        return jsonify({'ok': True, 'id': run_id,
                        'archive': f'https://github.com/ToolAssisted-run/archive/tree/{BRANCH}/games/{system}/{slug}/runs/{run_id}',
                        'forum': (run.get('forum') or {}).get('url')})


    def _reproduction_screenshot(run_dir):
        """Validate screenshot type, size and remaining storage capacity."""
        screenshot_upload = request.files.get('screenshot')
        if not screenshot_upload or not screenshot_upload.filename:
            return None, fail('an ending screenshot is required as proof of sync')
        ext = pathlib.Path(screenshot_upload.filename).suffix.lower()
        if ext not in IMAGE_MAGIC:
            return None, fail('screenshot must be png, jpg or webp')
        screenshot_bytes = screenshot_upload.read()
        if len(screenshot_bytes) > SHOT_MAX_EACH:
            return None, fail('screenshot exceeds 512 KB')
        if not any(screenshot_bytes.startswith(magic) for magic in IMAGE_MAGIC[ext]):
            return None, fail(f'screenshot is not a real {ext} image')
        stored_bytes = sum(sp.stat().st_size for sp in (run_dir / 'reproductions').glob('*')
                           if sp.is_file()) if (run_dir / 'reproductions').exists() else 0
        if stored_bytes + len(screenshot_bytes) > SHOT_MAX_TOTAL:
            return None, fail('this run has reached its screenshot storage cap')
        return (ext, screenshot_bytes), None

    def _locked_reproduce(dry_run, reproduction_form):
        """Process the reproduce request under the archive write lock."""
        auth_error = auth_precheck(reproduction_form)
        if auth_error:
            return auth_error
        if not dry_run:
            checkout_branch()
        act_error, run_dir, run, user = act_common(reproduction_form)
        if act_error:
            return act_error
        if run.get('videoOnly'):
            return fail('this run is video-only: there is no input movie to '
                        'replay, so reproduction does not apply')
        if any(a['user'].lower() == user.lower() and (not a.get('invalidated') or a['invalidated'].get('cause') != 'edit')
               for a in run.get('reproductions', [])):
            return fail('you have already reproduced this run; one reproduction per member')

        screenshot, screenshot_error = _reproduction_screenshot(run_dir)
        if screenshot_error:
            return screenshot_error
        ext, screenshot_bytes = screenshot

        ordinal = len(run.get('reproductions', [])) + 1
        shot_rel = f'reproductions/{ordinal}-{user}{ext}'
        entry = {'user': user, 'date': time.strftime('%Y-%m-%d', time.gmtime()), 'at': now_iso(),
                 'screenshot': shot_rel}
        if (reproduction_form.get('emulator') or '').strip():
            entry['emulator'] = reproduction_form.get('emulator').strip()[:120]
        if (reproduction_form.get('notes') or '').strip():
            entry['notes'] = reproduction_form.get('notes').strip()
        run.setdefault('reproductions', []).append(entry)
        sync_status(run)
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'would_record': entry,
                            'status': run['status']})

        (run_dir / 'reproductions').mkdir(exist_ok=True)
        (run_dir / shot_rel).write_bytes(screenshot_bytes)
        (run_dir / 'run.json').write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')}, indent=1))
        ensure_member(user)
        commit_push(f'Reproduce {run["id"]}: by {user}\n\nVia: archivist',
                    paths=[run_dir, 'authors'])
        return True, (run, user)

    @app.post('/api/reproduce')
    def reproduce():
        """Record a community reproduction: mandatory ending screenshot as proof.

        Who: a member (session, or `key` plus `user`) who is not one of the
            run's authors; refused on Imported, withdrawn and video-only runs
        Reads: form fields run, emulator, notes, dry_run; file screenshot (png/jpg/webp)
        Answers: {ok, run, status, reproductions}; dry_run: {ok, dry_run,
            would_record, status}
        """
        reproduction_form = request.form
        dry_run = reproduction_form.get('dry_run') in ('1', 'true', 'yes')
        with lock:
            locked_result = _locked_reproduce(dry_run, reproduction_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        run, user = locked_result[1]
        notify_discord(f'\u21bb **{member_md(user)}** reproduced '
                       + movie_md(run) + in_category(run),
                       wait_for=f'{SITE_URL}/runs/{run["id"]}/')
        return jsonify({'ok': True, 'run': run['id'], 'status': run['status'],
                        'reproductions': len([a for a in run['reproductions'] if not a.get('invalidated')])})


    def _locked_invalidate(dry_run, invalidation_form):
        """Process the invalidate request under the archive write lock."""
        auth_error = auth_precheck(invalidation_form)
        if auth_error:
            return auth_error
        if not dry_run:
            checkout_branch()
        expert, error = request_identity(invalidation_form, 'expert')
        if error:
            return error
        run_id = (invalidation_form.get('run') or '').strip()
        run_dir = find_run(run_id) if re.fullmatch(r'M[0-9]+', run_id) else None
        if not run_dir:
            return fail(f'unknown run {run_id}', 404)
        run = json.loads((run_dir / 'run.json').read_text())
        if run.get('status', {}).get('reproduced') == 'imported':
            return fail('Imported runs are irrevocably verified; no further acts apply')
        game_key = run['game']
        if not expert_covers(expert, game_key):
            return fail(f'{expert!r} is not an expert covering {game_key}', 403)
        kind = (invalidation_form.get('kind') or '').strip()
        ROSTER = {'reproduction': 'reproductions', 'verification': 'verifications'}
        if kind not in ROSTER:
            return fail('kind must be reproduction or verification')
        target = (invalidation_form.get('target') or '').strip()
        reason = (invalidation_form.get('reason') or '').strip()
        if not reason:
            return fail('an invalidation must state its reason; it is logged in the open')
        if len(reason) > ACT_NOTES_MAX:
            return fail(f'reason exceeds {ACT_NOTES_MAX} characters')
        acts = run.get(ROSTER[kind], [])
        act = next((a for a in acts if a['user'].lower() == target.lower()
                    and not a.get('invalidated')), None)
        if not act:
            return fail(f'no live {kind} by {target!r} on {run_id}', 404)
        act['invalidated'] = {'by': expert, 'date': time.strftime('%Y-%m-%d', time.gmtime()), 'at': now_iso(),
                              'reason': reason}
        sync_status(run)
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'would_invalidate': act,
                            'status': run['status']})
        (run_dir / 'run.json').write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')}, indent=1))
        ensure_member(expert)
        commit_push(f'Invalidate {kind} on {run_id}: {target} by expert {expert}\n\n'
                    f'Reason: {reason}\nVia: archivist')
        return True, (run, run_id)

    @app.post('/api/invalidate')
    def invalidate():
        """An expert invalidates a faulty reproduction/verification — a logged,
        appealable moderation act, never automatic. The run recomputes and the act
        can be redone by anyone else.

        Who: an expert covering the run's game (`key` plus `expert`, or session)
        Reads: form fields run, kind (reproduction|verification), target
            (the username whose act it is), reason, dry_run
        Answers: {ok, run, status, note}; dry_run: {ok, dry_run, would_invalidate,
            status}
        """
        invalidation_form = request.form
        dry_run = invalidation_form.get('dry_run') in ('1', 'true', 'yes')
        refresh_archive()
        with lock:
            locked_result = _locked_invalidate(dry_run, invalidation_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        run, run_id = locked_result[1]
        return jsonify({'ok': True, 'run': run_id, 'status': run['status'],
                        'note': 'Logged in the open site log; appealable; '
                                'the act may be redone by any other member.'})


    def _expert_run_metric(run, run_dir, value, field, dry_run):
        """Validate and apply the expert correction to the run's metric."""
        metric_key = field.split(':', 1)[1]
        if metric_key == 'time':
            return fail("the run's time is the duration field, not a stored metric")
        try:
            new_value = float(value)
        except ValueError:
            return fail('value must be a number (seconds for times)')
        if not math.isfinite(new_value) or new_value < 0:
            return fail('a metric value must be a finite non-negative number')
        old_value = (run.get('metrics') or {}).get(metric_key, 0)
        run.setdefault('metrics', {})[metric_key] = new_value
        value = str(new_value)
        return old_value, value, None

    def _expert_run_duration(run, run_dir, value, field, dry_run):
        """Validate and apply the expert correction to the run's duration."""
        sys_key, slug_key = run['game'].split('/')
        _, cats_doc = load_game(sys_key, slug_key)
        goal_key = (run.get('category') or {}).get('goal')
        opt_def = next((o for dim in (cats_doc or {}).get('dimensions', [])
                        for o in dim['options'] if o['key'] == goal_key), None)
        opt_metrics = (opt_def or {}).get('metrics')
        if not (opt_metrics is None or any(mm['key'] == 'time' for mm in opt_metrics)):
            return fail('this category does not rank by time; there is no stated time to correct')
        time_match = re.fullmatch(r'(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?',
                           value)
        if not time_match:
            return fail('value must be a time, [h:]mm:ss or [h:]mm:ss.mmm')
        hours, minutes, seconds, fraction = time_match.groups()
        new_value = (int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)
                 + (int(fraction.ljust(3, "0")) / 1000 if fraction else 0.0))
        if new_value <= 0:
            return fail('a run that takes no time at all is not a run')
        old_value = run.get('duration')
        run['duration'] = new_value
        return old_value, value, None

    def _expert_run_goal(run, run_dir, value, field, dry_run,
                         incoming_description=None, standalone=True):
        """Validate and apply the expert correction to the run's goal."""
        categories = json.loads((run_dir.parent.parent / 'categories.json').read_text())
        goal_value, _, sub_value = value.partition('/')
        valid_goals = {o['key'] for d in categories['dimensions'] for o in d['options']}
        valid_goals.add('unclassified')
        if goal_value not in valid_goals:
            return fail(f'{goal_value!r} is not a goal this game defines')
        if goal_value == 'unclassified' and any(
                not v.get('invalidated') for v in run.get('verifications', [])):
            return fail('this run holds live verifications, which are bound '
                        'to its goal; unclassifying it would void them, and '
                        'that is not an edit')
        if goal_value == 'unclassified':
            eff_desc = (incoming_description if incoming_description is not None
                        else run.get('goalDescription') or '').strip()
            if not eff_desc:
                return fail('an Unclassified run must state its own goal (goalDescription)')
        old_category = dict(run.get('category') or {})
        old_value = old_category.get('goal', '') + ('/' + old_category['sub'] if old_category.get('sub') else '')
        new_category = {'goal': goal_value}
        if goal_value != 'unclassified':
            sub_error = place_subcategory(categories, new_category, sub_value)
            if sub_error:
                return fail(sub_error)
        if old_value == value:
            return fail('that is already its goal')
        if standalone and goal_value != 'unclassified':
            dest_opt = option_in(categories, goal_value)
            dest_wants_time = _category_wants_time((dest_opt or {}).get('metrics'))
            needs_stated = (run.get('videoOnly')
                            or not (run.get('movie') or {}).get('frames'))
            if dest_wants_time and needs_stated and not run.get('duration'):
                return fail('the destination category ranks by time, so use Edit run '
                            'to state its time along with the category change')
            if not dest_wants_time and run.get('videoOnly') and run.get('duration') is not None:
                run.pop('duration', None)
        run['category'] = new_category
        if (old_category.get('goal') == 'unclassified'
                and goal_value != 'unclassified'
                and incoming_description is None):
            run.pop('goalDescription', None)
        return old_value, value, None

    def _retake_thumbnail(run, run_dir, encode_provider, dry_run):
        """Take the run's thumbnail again from the encode it now has.

        The thumbnail is a frame of the encode, so a run whose encode changed
        and whose thumbnail did not shows a picture of a video it no longer
        links (#109). The same refusal as at submission: an encode no
        thumbnail can be had from is not a watchable one. A dry run fetches
        too, so the refusal comes before anything is written.
        """
        thumb_bytes, thumb_ext = providers.thumbnail(encode_provider['kind'], encode_provider['id'], THUMB_MAX)
        if not thumb_bytes:
            return fail(f'the encode link does not resolve to a watchable '
                        f'{encode_provider["name"]} video; check the URL (the run thumbnail is '
                        f'derived from it)')
        if dry_run:
            return None
        old_thumb = str(run.get('thumbnail') or '')
        new_thumb = 'thumb' + thumb_ext
        if old_thumb and old_thumb != new_thumb and pathlib.PurePosixPath(old_thumb).name == old_thumb:
            (run_dir / old_thumb).unlink(missing_ok=True)
        (run_dir / new_thumb).write_bytes(thumb_bytes)
        run['thumbnail'] = new_thumb
        return None

    def _set_verification_encode(run, encode_provider, url):
        """Put a new verification encode first and keep the alternates behind it.

        An alternate that is the same video as the new verification encode
        is dropped from the alternates, its main mark with it (the
        verification encode is then the main one): a video is listed once.
        """
        verify_ident = (encode_provider['kind'], encode_provider['id'])
        kept = []
        for entry in (run.get('encodes') or [])[1:]:
            provider = providers.resolve(entry.get('url', ''))
            if not provider or (provider['kind'], provider['id']) != verify_ident:
                kept.append(entry)
        run['encodes'] = [{'kind': encode_provider['kind'], 'url': url}] + kept

    def _expert_run_encode(run, run_dir, value, field, dry_run):
        """Validate and apply the expert correction to the run's encode."""
        encode_provider = providers.resolve(value)
        if not encode_provider:
            return fail('value must be a watchable encode URL on a platform '
                        'we accept')
        old_value = (run.get('encodes') or [{}])[0].get('url', '')
        if value != old_value:
            thumb_error = _retake_thumbnail(run, run_dir, encode_provider, dry_run)
            if thumb_error is not None:
                return thumb_error
        _set_verification_encode(run, encode_provider, value)
        if not dry_run:
            _write_alternate_thumbs(run, run_dir, ())
        return old_value, value, None

    def _expert_run_goal_description(run, run_dir, value, field, dry_run):
        """Validate and apply the expert correction to the run's goal description."""
        if len(value) > 500:
            return fail('a goal description fits in 500 characters')
        old_value = run.get('goalDescription', '')
        if value:
            run['goalDescription'] = value
        else:
            run.pop('goalDescription', None)
        if is_uncl_run(run) and not value:
            return fail('an Unclassified run states its own goal; it cannot '
                        'lose its description')
        return old_value, value, None

    def _expert_run_notes(run, run_dir, value, field, dry_run):
        """Validate and apply the expert correction to the run's notes."""
        if len(value.encode()) > 64 * 1024:
            return fail('notes fit in 64 KB')
        notes_file = run_dir / 'notes.md'
        old_value = (notes_file.read_text()[:300] if notes_file.exists() else '')
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': value[:300]})
        if notefmt.is_legacy(run) and request.form.get(notefmt.FORMAT_KEY) == notefmt.CURRENT_FORMAT:
            run[notefmt.FORMAT_KEY] = notefmt.CURRENT_FORMAT
        if value:
            notes_file.write_text(value + ('\n' if not value.endswith('\n') else ''))
        elif notes_file.exists():
            notes_file.unlink()
        return old_value, value, None

    def _expert_run_movie(run, run_dir, value, field, dry_run):
        """Validate and apply the expert correction to the run's movie."""
        new_movie_upload = request.files.get('movie')
        if not new_movie_upload or not new_movie_upload.filename:
            return fail('attach the replacement movie file')
        movie_ext = movie_ext_of(new_movie_upload.filename)
        if not movie_ext:
            return fail('movie file needs a valid extension (letters, digits, hyphens or underscores)')
        movie_bytes = new_movie_upload.read()
        if not movie_bytes:
            return fail(MOVIE_EMPTY)
        oversize = movie_refusal(movie_bytes)
        if oversize:
            return fail(oversize)
        # the same door as submission: any extension, and a parse
        # failure keeps the file with frames unknown
        parsed_movie = movieparse.parse(new_movie_upload.filename, movie_bytes)
        if parsed_movie.get('tooLarge'):    # a file inside unpacks past the cap
            return fail(parsed_movie['error'])
        if not parsed_movie['ok']:
            parsed_movie = {'ok': False, 'frames': 0, 'rerecords': None, 'start': 'power-on', 'fps': None}
        old_value = (f"{run['movie']['file']} (sha1 {run['movie'].get('sha1', '?')[:12]})"
                     if run.get('movie') else 'none: the run was video-only')
        value = f"{run['id']}.{movie_ext} (sha1 {hashlib.sha1(movie_bytes).hexdigest()[:12]})"
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': value})
        if run.get('movie'):
            (run_dir / run['movie']['file']).unlink(missing_ok=True)
        (run_dir / f"{run['id']}.{movie_ext}").write_bytes(movie_bytes)
        run['movie'] = {'file': f"{run['id']}.{movie_ext}", 'format': movie_ext,
                      'sha1': hashlib.sha1(movie_bytes).hexdigest(),
                      'frames': parsed_movie['frames'],
                      'rerecords': parsed_movie['rerecords'],
                      'start': parsed_movie['start'],
                      **({'fps': parsed_movie['fps']} if parsed_movie.get('fps') else {})}
        # a run that gains its first movie stops being video-only, and
        # what was not applicable to it becomes merely undone
        run.pop('videoOnly', None)
        if run.get('status', {}).get('reproduced') == 'not-applicable':
            run['status']['reproduced'] = 'none'
        return old_value, value, None

    def _expert_run(actor, target, field, value, reason, dry_run, kind):
        """Apply one logged expert run correction within its jurisdiction."""
        if not re.fullmatch(r'M[0-9]+', target):
            return fail('target must be a run id like M100001')
        run_dir = find_run(target)
        if not run_dir:
            return fail(f'unknown run {target}', 404)
        game_key = f'{run_dir.parent.parent.parent.name}/{run_dir.parent.parent.name}'
        if not expert_covers(actor, game_key):
            return fail(f'{actor!r} is not an expert covering {game_key}', 403)
        run = json.loads((run_dir / 'run.json').read_text())
        handler = (_expert_run_metric if field.startswith('metric:') else {
            'duration': _expert_run_duration, 'goal': _expert_run_goal,
            'encode': _expert_run_encode, 'goalDescription': _expert_run_goal_description,
            'notes': _expert_run_notes, 'movie': _expert_run_movie,
        }[field])
        outcome = handler(run, run_dir, value, field, dry_run)
        if not isinstance(outcome, tuple) or len(outcome) != 3:
            return outcome
        old_value, value, _ = outcome
        would_void = []
        if (field in SCORING_FIELDS or field.startswith('metric:')) and live_acts(run)['verifications']: would_void.append('verifications')
        if field in REPRO_FIELDS:
            if live_acts(run)['reproductions']: would_void.append('reproductions')
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': value, 'would_void': would_void})
        voided = void_acts_for(run, [field], actor)
        (run_dir / 'run.json').write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')}, indent=1))
        log_edit('run', target, field, old_value, value, actor, reason)
        if voided:
            log_edit('run', target, 'acts voided', ', '.join(voided), 'by the change of ' + field, actor, reason)
        return old_value, value, voided, run_dir

    def _expert_game_title(game, target, field, value, dry_run):
        """Validate the game title and prepare its recorded value."""
        if not (1 <= len(value) <= 120):
            return fail('a title fits in 120 characters')
        old_value = game.get('title')
        if old_value == value:
            return fail('that is already its title')
        game['title'] = value
        return old_value, value, None

    def _expert_game_property(game, target, field, value, dry_run):
        """Validate the game property and prepare its recorded value."""
        old_value = game.get(field, '')
        value, property_error = parse_game_property(field, value)
        if property_error:
            return fail(property_error)
        if value is None:
            value = ''
        if old_value == value:
            return fail(f'that is already its {field}')
        if value == '':
            game.pop(field, None)
        else:
            game[field] = value
        # the record keeps the typed value (a real boolean); the log
        # and the answer carry it as text like every other edit
        old_value, value = str(old_value), str(value)
        return old_value, value, None

    def _expert_game_thumbnail(game, target, field, value, dry_run):
        """Validate the game thumbnail and prepare its recorded value."""
        screenshot_upload = request.files.get('thumbnail')
        if not screenshot_upload or not screenshot_upload.filename:
            return fail('attach the thumbnail image')
        upload_ext = pathlib.Path(screenshot_upload.filename).suffix.lower()
        stored_ext = '.jpg' if upload_ext == '.jpeg' else upload_ext
        if stored_ext not in IMAGE_MAGIC:
            return fail('thumbnail must be png, jpg or webp')
        image_bytes = screenshot_upload.read()
        if not image_bytes or len(image_bytes) > THUMB_MAX:
            return fail(f'thumbnail must be non-empty and under '
                        f'{THUMB_MAX >> 10} KB')
        if not any(image_bytes.startswith(magic) for magic in IMAGE_MAGIC[stored_ext]):
            return fail('that file is not the image its name claims')
        old_value = game.get('thumbnail', '')
        value = f'thumb{stored_ext}'
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': value})
        if old_value:
            (ARCHIVE / 'games' / target / old_value).unlink(missing_ok=True)
        (ARCHIVE / 'games' / target / value).write_bytes(image_bytes)
        game['thumbnail'] = value
        return old_value, value, None

    def _game_address_target(target, game, value):
        """The address the game's title makes, refused when it is not free.

        A game's address is made from its title, as at creation: an expert
        corrects the title, and the game can then move to the address the
        title makes (#119). Nothing else is ever typed in as an address."""
        system = target.split('/')[0]
        new_slug = slugify(game.get('title') or '')
        if not new_slug:
            return None, fail('its title makes no address')
        new_key = f'{system}/{new_slug}'
        if value and value != new_key:
            return None, fail(f'a game\'s address is made from its title: '
                              f'{game.get("title")!r} makes {new_key}')
        if new_key == target:
            return None, fail('the game already has the address its title makes')
        if (ARCHIVE / 'games' / new_key).exists():
            return None, fail(f'{new_key} is another game\'s address', 409)
        owner = former_key_owner(new_key)
        if owner and owner != target:
            return None, fail(f'{new_key} was the address of {owner}, and still '
                              f'forwards there', 409)
        return new_key, None

    def _point_run_at(run_json_path, new_key):
        """Change one run's game field and nothing else in the file."""
        text = run_json_path.read_text()
        new_text, n = re.subn(r'("game"\s*:\s*)"[^"]*"', lambda m: m.group(1) + json.dumps(new_key),
                              text, count=1)
        if n != 1 or json.loads(new_text).get('game') != new_key:
            run_doc = json.loads(text)
            run_doc['game'] = new_key
            new_text = json.dumps(run_doc, indent=1) + ('\n' if text.endswith('\n') else '')
        run_json_path.write_text(new_text)

    def _expert_game_address(actor, target, game, value, reason, dry_run):
        """Move the game to the address its title makes, with all that names it.

        One commit: the folder moves whole, each of its runs' game field
        follows, game.json names the old address (formerKeys, so the site
        forwards it and reads its logs as this game's), the groups that hold
        it and the expert appointments made over it follow, and edits.json
        records the move. No movie, note or credit changes."""
        new_key, error = _game_address_target(target, game, value)
        if error is not None:
            return error
        game_dir = ARCHIVE / 'games' / target
        run_files = sorted((game_dir / 'runs').glob('*/run.json'))
        scoped = [ev for (holder, role, scope), ev in held_roles().items()
                  if role == 'expert' and scope == target]
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': 'address',
                            'from': target, 'to': new_key, 'runs_moved': len(run_files),
                            'experts_following': [ev['user'] for ev in scoped]})
        former = [k for k in (game.get('formerKeys') or []) if k != new_key]
        if target not in former:
            former.append(target)
        game['formerKeys'] = former
        (game_dir / 'game.json').write_text(json.dumps(game, indent=1) + '\n')
        for run_json_path in run_files:
            _point_run_at(run_json_path, new_key)
        shutil.move(str(game_dir), str(ARCHIVE / 'games' / new_key))
        groups_doc = load_groups()
        if any(target in g.get('games', []) for g in groups_doc['groups']):
            for group in groups_doc['groups']:
                if target in group.get('games', []):
                    group['games'] = sorted((set(group['games']) - {target}) | {new_key})
            save_groups(groups_doc)
        # a held scope must name a game that exists, so an appointment over
        # this game moves with it: ended at the old address, given at the new
        today = time.strftime('%Y-%m-%d', time.gmtime())
        for ev in scoped:
            for action, scope, why in (
                    ('revoked', target, f'The game moved to {new_key}; the appointment follows it.'),
                    ('granted', new_key, f'Follows the game from {target}, where it was held.')):
                append_role_event({'user': ev['user'], 'role': 'expert', 'scope': scope,
                                   'action': action, 'by': actor, 'date': today,
                                   'at': now_iso(), 'reason': f'{why} {reason}'})
        log_edit('game', target, 'address', target, new_key, actor, reason)
        return target, new_key, [], None

    def _expert_game(actor, target, field, value, reason, dry_run, kind):
        """Apply one logged expert game correction within its jurisdiction."""
        target_match = re.fullmatch(r'([a-z0-9-]+)/([a-z0-9-]+)', target)
        if not target_match:
            return fail('target must be system/slug')
        game_file = ARCHIVE / 'games' / target / 'game.json'
        if not game_file.exists():
            return fail(f'unknown game {target}', 404)
        if not expert_covers(actor, target):
            return fail(f'{actor!r} is not an expert covering {target}', 403)
        game = json.loads(game_file.read_text())
        if field == 'address':
            return _expert_game_address(actor, target, game, value, reason, dry_run)
        handler = (_expert_game_title if field == 'title' else
                   _expert_game_property if field in GAME_PROPERTY_FIELDS else
                   _expert_game_thumbnail)
        outcome = handler(game, target, field, value, dry_run)
        if not isinstance(outcome, tuple) or len(outcome) != 3:
            return outcome
        old_value, value, _ = outcome
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': value})
        game_file.write_text(json.dumps(game, indent=1) + '\n')
        log_edit('game', target, field, old_value, value, actor, reason)
        return old_value, value, [], None

    def _expert_category_selector(game_key, option_key, sub_key, value, option, categories, categories_file, target, actor, reason, dry_run, kind, field):
        """Apply the category selector correction and its audit entry."""
        categories_file = ARCHIVE / 'games' / game_key / 'categories.json'
        if not categories_file.exists():
            return fail(f'unknown game {game_key}', 404)
        if not expert_covers(actor, game_key):
            return fail(f'{actor!r} is not an expert covering {game_key}', 403)
        if value not in ('buttons', 'dropdown'):
            return fail('selector is buttons or dropdown')
        categories = json.loads(categories_file.read_text())
        dimension = next((d for d in categories['dimensions'] if d['key'] == 'goal'),
                         categories['dimensions'][0] if categories['dimensions'] else None)
        if dimension is None:
            return fail('this game has no categories yet')
        old_value = dimension.get('selector', 'buttons')
        if old_value == value:
            return fail('that is already how they are shown')
        if value == 'buttons':
            dimension.pop('selector', None)
        else:
            dimension['selector'] = value
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field, 'from': old_value, 'to': value})
        categories_file.write_text(json.dumps(categories, indent=1) + '\n')
        log_edit('category', target, field, old_value, value, actor, reason)
        ensure_member(actor)
        commit_push(f'Expert edit category {target}: selector\n\nFrom: {old_value}\nTo: {value}\n'
                    f'By: {actor}\nReason: {reason}\nVia: archivist',
                    paths=[categories_file, 'edits.json', 'authors'])
        return jsonify({'ok': True, 'kind': kind, 'key': target, 'field': field,
                        'from': old_value, 'to': value})

    def _rename_category_runs(runs_dir, option_key, sub_key, new_key, dry_run):
        """Move every referenced run goal key with its renamed category."""
        moved = 0
        for run_json_path in runs_dir.glob('*/run.json'):
            run_doc = json.loads(run_json_path.read_text())
            run_cat = run_doc.get('category') or {}
            if run_cat.get('goal') != option_key:
                continue
            if sub_key:
                if run_cat.get('sub') != sub_key:
                    continue
            if dry_run:
                moved += 1
                continue
            if sub_key:
                run_cat['sub'] = new_key
            else:
                run_cat['goal'] = new_key
            run_json_path.write_text(json.dumps(run_doc, indent=1) + '\n')
            moved += 1
        return moved

    def _category_rename_target(option_key, sub_key, new_key, option, categories):
        """Find the renamed goal or subcategory and reject key collisions."""
        if sub_key:
            subs = option.get('subcategories', [])
            sub = next((s for s in subs if s['key'] == sub_key), None)
            if not sub:
                return None, fail(f'{option_key} has no subcategory {sub_key!r}', 404)
            if new_key == sub_key:
                return None, fail('that is already its key')
            if any(s['key'] == new_key for s in subs):
                return None, fail(f'{new_key!r} already exists in {option["label"]}', 409)
            return (sub_key, sub), None
        if new_key == option_key:
            return None, fail('that is already its key')
        if any(o['key'] == new_key for d in categories['dimensions']
               for o in d['options']):
            return None, fail(f'{new_key!r} already exists on this game', 409)
        return (option_key, option), None

    def _expert_category_key(game_key, option_key, sub_key, value, option, categories, categories_file, target, actor, reason, dry_run, kind, field):
        """Apply the category key correction and its audit entry."""
        new_key = slugify(value)
        if not new_key:
            return fail('a key is lowercase-with-hyphens')
        if new_key == 'unclassified':
            return fail('unclassified is reserved')
        target_entry, target_error = _category_rename_target(
            option_key, sub_key, new_key, option, categories)
        if target_error:
            return target_error
        old_value, renamed_entry = target_entry
        runs_dir = ARCHIVE / 'games' / game_key / 'runs'
        moved = _rename_category_runs(runs_dir, option_key, sub_key, new_key, dry_run)
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': new_key, 'runs_moved': moved})
        renamed_entry['key'] = new_key
        categories_file.write_text(json.dumps(categories, indent=1) + '\n')
        log_edit('category', target, field, old_value, new_key, actor, reason)
        ensure_member(actor)
        commit_push(f'Expert edit category {target}: key\n\n'
                    f'From: {old_value}\nTo: {new_key}\n'
                    f'Runs following the rename: {moved}\n'
                    f'By: {actor}\nReason: {reason}\nVia: archivist',
                    paths=[ARCHIVE / 'games' / game_key, 'edits.json', 'authors'])
        return jsonify({'ok': True, 'kind': kind, 'key': target, 'field': field,
                        'from': old_value, 'to': new_key, 'runs_moved': moved})

    def _expert_category_sub_selector(game_key, option_key, sub_key, value, option, categories, categories_file, target, actor, reason, dry_run, kind, field):
        """Apply the category sub selector correction and its audit entry."""
        if value not in ('buttons', 'dropdown'):
            return fail('subSelector is buttons or dropdown')
        old_value = option.get('subSelector', 'buttons')
        if old_value == value:
            return fail('that is already how they are shown')
        if value == 'buttons':
            option.pop('subSelector', None)
        else:
            option['subSelector'] = value
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field, 'from': old_value, 'to': value})
        categories_file.write_text(json.dumps(categories, indent=1) + '\n')
        log_edit('category', target, field, old_value, value, actor, reason)
        ensure_member(actor)
        commit_push(f'Expert edit category {target}: subSelector\n\nFrom: {old_value}\nTo: {value}\n'
                    f'By: {actor}\nReason: {reason}\nVia: archivist',
                    paths=[categories_file, 'edits.json', 'authors'])
        return jsonify({'ok': True, 'kind': kind, 'key': target, 'field': field,
                        'from': old_value, 'to': value})

    def _describe_metrics(defs):
        """Human-readable audit summary of a category's metric definition."""
        if defs is None:
            return '(classic: time)'
        if not defs:
            return '(none: stars only)'
        return json.dumps(defs)

    def _category_wants_time(defs):
        """Whether a category metric definition ranks by real time."""
        return defs is None or any(m['key'] == 'time' for m in defs)

    def _missing_duration_runs(runs_iter, option_key):
        """Runs in `option_key` that need a stated duration if time becomes ranked."""
        missing = []
        for rdoc in runs_iter:
            if (rdoc.get('category') or {}).get('goal') != option_key:
                continue
            needs_stated = (rdoc.get('videoOnly')
                            or not (rdoc.get('movie') or {}).get('frames'))
            if needs_stated and not rdoc.get('duration'):
                missing.append(rdoc.get('id', '?'))
        return missing

    def _seed_category_metrics(game_key, option_key, fresh, drop_video_duration=False):
        """Initialize newly added scoring metrics (and drop unused video-only
        durations when switching to a time-less category) on matching runs."""
        touched = 0
        if fresh or drop_video_duration:
            for run_json_path in (ARCHIVE / 'games' / game_key / 'runs').glob('*/run.json'):
                category_run = json.loads(run_json_path.read_text())
                if (category_run.get('category') or {}).get('goal') != option_key:
                    continue
                changed_run = False
                for fresh_key in fresh:
                    if fresh_key not in (category_run.get('metrics') or {}):
                        category_run.setdefault('metrics', {})[fresh_key] = 0
                        changed_run = True
                if drop_video_duration and category_run.get('videoOnly') and category_run.get('duration') is not None:
                    category_run.pop('duration', None)
                    changed_run = True
                if changed_run:
                    run_json_path.write_text(json.dumps(category_run, indent=1) + '\n')
                    touched += 1
        return touched

    def _expert_category_metrics(game_key, option_key, sub_key, value, option, categories, categories_file, target, actor, reason, dry_run, kind, field):
        """Apply the category metrics correction and its audit entry."""
        metric_defs, metric_error = parse_metric_defs(value)
        if metric_error:
            return fail(metric_error)
        old_defs = option.get('metrics')
        old_value = _describe_metrics(old_defs)
        new_value = _describe_metrics(metric_defs)
        if old_value == new_value:
            return fail('that is already its metric definition')
        new_wants_time = _category_wants_time(metric_defs)
        if new_wants_time:
            existing_runs = [json.loads(rp.read_text())
                             for rp in (ARCHIVE / 'games' / game_key / 'runs').glob('*/run.json')]
            missing = _missing_duration_runs(existing_runs, option_key)
            if missing:
                shown = ', '.join(sorted(missing)[:5])
                return fail(f'cannot add a time metric while video-only or unparsed runs '
                            f'in this category have no stated duration ({shown})')
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': new_value})
        if metric_defs is not None:
            option['metrics'] = metric_defs
        else:
            option.pop('metrics', None)
        categories_file.write_text(json.dumps(categories, indent=1) + '\n')
        # a freshly added metric writes the explicit empty value onto
        # every run already in the category: nothing gets unranked,
        # zeros rank last, and the experts fill them in from here
        old_keys = {metric_def['key'] for metric_def in (old_defs or [])}
        fresh = [metric_def['key'] for metric_def in (metric_defs or [])
                 if metric_def['key'] != 'time' and metric_def['key'] not in old_keys]
        touched = _seed_category_metrics(game_key, option_key, fresh,
                                         drop_video_duration=not new_wants_time)
        log_edit('category', target, field, old_value[:300], new_value[:300],
                 actor, reason)
        ensure_member(actor)
        commit_push(f'Expert edit category {target}: metrics\n\n'
                    f'By: {actor}\nReason: {reason}\n'
                    f'Runs seeded with empty values: {touched}\n'
                    f'Via: archivist',
                    paths=[ARCHIVE / 'games' / game_key, 'edits.json', 'authors'])
        return jsonify({'ok': True, 'kind': kind, 'key': target,
                        'field': field, 'from': old_value, 'to': new_value,
                        'runs_seeded': touched})

    def _expert_category_text(option, field, value, dry_run, categories_file, categories, target, actor, reason):
        """Change one category or subcategory label or markdown rule."""
        limit = 80 if field == 'label' else 2000   # rules are markdown
        if not (1 <= len(value) <= limit):
            return fail(f'a {field} fits in {limit} characters')
        old_value = option.get(field, '')
        if old_value == value:
            return fail(f'that is already its {field}')
        option[field] = value
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': value})
        categories_file.write_text(json.dumps(categories, indent=1) + '\n')
        log_edit('category', target, field, old_value, value, actor, reason)
        return old_value, value, [], None

    def _expert_category(actor, target, field, value, reason, dry_run, kind):
        """Apply one logged expert category correction within its jurisdiction."""
        target_match = re.fullmatch(r'([a-z0-9-]+/[a-z0-9-]+):([a-z0-9-]+|\*)(?:/([a-z0-9-]+))?', target)
        if not target_match:
            return fail('target must be system/slug:option, or system/slug:option/subcategory')
        game_key, option_key, sub_key = target_match.group(1), target_match.group(2), target_match.group(3)
        if option_key == '*' and field == 'selector':
            return _expert_category_selector(game_key, option_key, sub_key, value, None, None, None, target, actor, reason, dry_run, kind, field)
        categories_file = ARCHIVE / 'games' / game_key / 'categories.json'
        if not categories_file.exists():
            return fail(f'unknown game {game_key}', 404)
        if not expert_covers(actor, game_key):
            return fail(f'{actor!r} is not an expert covering {game_key}', 403)
        categories = json.loads(categories_file.read_text())
        option = next((o for d in categories['dimensions'] for o in d['options']
                    if o['key'] == option_key), None)
        if not option:
            return fail(f'{game_key} defines no category {option_key!r}', 404)
        if field == 'key':
            return _expert_category_key(game_key, option_key, sub_key, value, option, categories, categories_file, target, actor, reason, dry_run, kind, field)
        if field == 'subSelector' and (not sub_key):
            return _expert_category_sub_selector(game_key, option_key, sub_key, value, option, categories, categories_file, target, actor, reason, dry_run, kind, field)
        if sub_key:
            # a subcategory's label or rule: the same edit, on the inner record
            sub = next((s for s in option.get('subcategories', []) if s['key'] == sub_key), None)
            if not sub:
                return fail(f'{option["label"]} has no subcategory {sub_key!r}', 404)
            if field not in ('label', 'rule'):
                return fail('a subcategory has a label and a rule; metrics are the category\'s')
            option = sub
        if field == 'metrics':
            return _expert_category_metrics(game_key, option_key, sub_key, value, option, categories, categories_file, target, actor, reason, dry_run, kind, field)
        return _expert_category_text(option, field, value, dry_run, categories_file,
                                     categories, target, actor, reason)

    def _expert_group(actor, target, field, value, reason, dry_run, kind):
        """Apply one logged expert group correction within its jurisdiction."""
        groups_doc = load_groups()
        group = next((g for g in groups_doc['groups'] if g['key'] == target.lower()), None)
        if not group:
            return fail(f'no group with the key {target!r}', 404)
        if not covers_group(actor, group):
            return fail(f'{actor} holds no scope covering the {group["title"]} group',
                        403)
        if not (1 <= len(value) <= 80):
            return fail('a title fits in 80 characters')
        old_value = group.get('title')
        if old_value == value:
            return fail('that is already its title')
        group['title'] = value
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'field': field,
                            'from': old_value, 'to': value})
        save_groups(groups_doc)
        log_edit('group', target.lower(), field, old_value, value, actor, reason)
        return old_value, value, [], None

    def _notify_expert_edit(kind, actor, target, field, voided, reason, run_dir, value=''):
        """Announce a committed expert correction with its affected run or page."""
        if kind == 'game' and field == 'address':
            # the game is said where it lives now; its old address forwards
            target = value
        if kind == 'run':
            edited_run = json.loads((run_dir / 'run.json').read_text())
            what, where = (movie_md(edited_run) + in_category(edited_run),
                           f'{SITE_URL}/runs/{target}/')
        elif kind == 'game':
            what, where = (f'the game [{target}](<{SITE_URL}/games/{target}/>)',
                           f'{SITE_URL}/games/{target}/')
        elif kind == 'group':
            what, where = (f'the group [{target}](<{SITE_URL}/groups/{target}/>)', None)
        else:
            what, where = (f'the category {target}', None)
        notify_edit(actor, what, [field], voided if kind == 'run' else (), reason,
                    link=where)

    def _locked_expert_edit(dry_run, edit_form):
        """Process the expert edit request under the archive write lock."""
        auth_error = auth_precheck(edit_form)
        if auth_error:
            return auth_error
        actor, error = request_identity(edit_form, 'expert')
        if error:
            return error
        kind = (edit_form.get('kind') or '').strip()
        target = (edit_form.get('target') or '').strip()
        field = (edit_form.get('field') or '').strip()
        value = (edit_form.get('value') or '').strip()
        reason = (edit_form.get('reason') or '').strip()
        if kind not in EXPERT_EDITABLE:
            return fail('kind must be run, game, category or group')
        if field not in EXPERT_EDITABLE[kind] and not (
                kind == 'run' and field.startswith('metric:')):
            return fail(f'{field!r} is not expert-editable on a {kind}; the record '
                        f'allows: {", ".join(EXPERT_EDITABLE[kind])}. Member content '
                        f'is never edited by anybody but its author.')
        if not (2 <= len(reason) <= 500):
            return fail('say why, publicly: the edit log carries your reason')
        if not dry_run:
            checkout_branch()

        outcome = {
            'run': _expert_run, 'game': _expert_game,
            'category': _expert_category, 'group': _expert_group,
        }[kind](actor, target, field, value, reason, dry_run, kind)
        if not isinstance(outcome, tuple) or len(outcome) != 4:
            return outcome
        old_value, value, voided, run_dir = outcome

        ensure_member(actor)
        edit_paths = None
        if kind == 'run' and run_dir is not None:
            edit_paths = [run_dir, 'edits.json', 'authors']
        elif kind == 'game' and field != 'address':
            edit_paths = [ARCHIVE / 'games' / target, 'edits.json', 'authors']
        elif kind == 'category':
            edit_paths = [ARCHIVE / 'games' / target.split(':', 1)[0] / 'categories.json', 'edits.json', 'authors']
        elif kind == 'group':
            edit_paths = ['groups.json', 'edits.json', 'authors']
        commit_push(f'Expert edit {kind} {target}: {field}\n\n'
                    f'From: {str(old_value)[:120]}\nTo: {value[:120]}\n'
                    f'By: {actor}\nReason: {reason}\nVia: archivist',
                    paths=edit_paths)
        return True, (field, kind, old_value, target, value, actor, voided, reason, run_dir)

    @app.post('/api/expert/edit')
    def expert_edit():
        """Correct one field within expert jurisdiction, with a public audit trail.

        Never member authorship: who made a thing is moderation's question.
        Reads kind, target, field, value, reason (8–500 chars), dry_run and
        optional movie or thumbnail upload. Answers old/new values or preview;
        category metrics may also report seeded runs.
        """
        edit_form = request.form
        dry_run = edit_form.get('dry_run') in ('1', 'true', 'yes')
        refresh_archive()
        # Pre-fetch replacement verification encode thumbnail OUTSIDE gitstore.lock
        # so a slow or hanging video host never stalls concurrent site writes.
        if ((edit_form.get('kind') or '').strip() == 'run'
                and (edit_form.get('field') or '').strip() == 'encode'):
            pv = providers.resolve((edit_form.get('value') or '').strip())
            if pv:
                providers.thumbnail(pv['kind'], pv['id'], THUMB_MAX)
        with lock:
            locked_result = _locked_expert_edit(dry_run, edit_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        field, kind, old_value, target, value, actor, voided, reason, run_dir = locked_result[1]
        # a run is said the way runs are said; anything else names its kind
        _notify_expert_edit(kind, actor, target, field, voided, reason, run_dir, value)
        if kind == 'game' and field == 'address':
            # its forum home (the tag is the address) follows, best-effort
            threading.Thread(target=move_game_tags, daemon=True).start()

        return jsonify({'ok': True, 'kind': kind, 'key': target, 'field': field,
                        'from': old_value, 'to': value})


    def _batch_game_ops(game_key, ops, actor, reason, dry_run, thumb_payload):
        """Validate and apply an ordered list of Game Editor operations atomically
        in memory, then persist to disk in one commit and one edits.json write."""
        game_dir = ARCHIVE / 'games' / game_key
        game_file = game_dir / 'game.json'
        cats_file = game_dir / 'categories.json'
        if not game_file.is_file() or not cats_file.is_file():
            return fail(f'unknown game {game_key}', 404)
        if not expert_covers(actor, game_key):
            return fail(f'{actor!r} is not an expert covering {game_key}', 403)
        game = json.loads(game_file.read_text())
        categories = json.loads(cats_file.read_text())
        runs_dir = game_dir / 'runs'
        game_runs = {}
        if runs_dir.is_dir():
            for rp in sorted(runs_dir.glob('*/run.json')):
                game_runs[rp] = json.loads(rp.read_text())
        dirty_runs = set()
        game_dirty = False
        cats_dirty = False
        thumb_write = None       # (old_thumb_name, new_thumb_name, bytes)
        address_target = None
        audit_entries = []       # (kind, key, field, old_v, new_v, by, reason)
        changed_summary = []
        results = []

        def _goal_dim():
            dim = next((d for d in categories['dimensions'] if d['key'] == 'goal'),
                       categories['dimensions'][0] if categories['dimensions'] else None)
            if dim is None:
                categories['dimensions'] = [{'key': 'goal', 'name': 'Category', 'options': []}]
                dim = categories['dimensions'][0]
            return dim

        for idx, spec in enumerate(ops):
            if not isinstance(spec, dict):
                return fail(f'op #{idx + 1} must be an object')
            op = (spec.get('op') or '').strip()
            if op == 'game_field':
                field = (spec.get('field') or '').strip()
                value = (spec.get('value') or '').strip() if spec.get('value') is not None else ''
                if field == 'title':
                    out = _expert_game_title(game, game_key, field, value, dry_run)
                elif field in GAME_PROPERTY_FIELDS:
                    out = _expert_game_property(game, game_key, field, value, dry_run)
                else:
                    return fail(f'unsupported game field {field!r} in batch')
                if not isinstance(out, tuple) or len(out) != 3:
                    return out
                old_v, new_v, _ = out
                game_dirty = True
                audit_entries.append(('game', game_key, field, old_v, new_v, actor, reason))
                changed_summary.append(field)
                results.append({'op': op, 'field': field, 'from': old_v, 'to': new_v})
            elif op == 'game_thumbnail':
                if not thumb_payload:
                    return fail('attach the thumbnail image')
                stored_ext, image_bytes = thumb_payload
                old_v = game.get('thumbnail', '')
                new_v = f'thumb{stored_ext}'
                game['thumbnail'] = new_v
                thumb_write = (old_v, new_v, image_bytes)
                game_dirty = True
                audit_entries.append(('game', game_key, 'thumbnail', old_v, new_v, actor, reason))
                changed_summary.append('thumbnail')
                results.append({'op': op, 'field': 'thumbnail', 'from': old_v, 'to': new_v})
            elif op == 'category_selector':
                val = (spec.get('value') or '').strip()
                if val not in ('buttons', 'dropdown'):
                    return fail('selector is buttons or dropdown')
                dim = _goal_dim()
                old_v = dim.get('selector', 'buttons')
                if old_v == val:
                    return fail('that is already how they are shown')
                if val == 'buttons':
                    dim.pop('selector', None)
                else:
                    dim['selector'] = val
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:*', 'selector', old_v, val, actor, reason))
                changed_summary.append('selector')
                results.append({'op': op, 'from': old_v, 'to': val})
            elif op == 'category_add':
                label = (spec.get('label') or '').strip()
                rule = (spec.get('rule') or '').strip()
                if not (1 <= len(label) <= 80):
                    return fail('a label fits in 80 characters')
                if not (1 <= len(rule) <= 2000):
                    return fail('a rule fits in 2000 characters of markdown; it is what a verifier holds a run to')
                raw_metrics = spec.get('metrics')
                if isinstance(raw_metrics, list):
                    raw_metrics = json.dumps(raw_metrics)
                metric_defs, metric_err = parse_metric_defs(raw_metrics)
                if metric_err:
                    return fail(metric_err)
                opt_key = slugify((spec.get('option_key') or label).strip())
                if not opt_key:
                    return fail('the label yields an empty key')
                if opt_key == 'unclassified':
                    return fail('unclassified is reserved: every game already has it')
                dim = _goal_dim()
                if any(o['key'] == opt_key for d in categories['dimensions'] for o in d['options']):
                    return fail(f'{opt_key!r} already exists on this game', 409)
                dim['options'].append({'key': opt_key, 'label': label, 'rule': rule,
                                       **({'metrics': metric_defs} if metric_defs is not None else {})})
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:{opt_key}', 'added', '', label, actor, reason))
                changed_summary.append(f'+{opt_key}')
                results.append({'op': op, 'key': opt_key, 'label': label})
            elif op == 'category_edit':
                opt_key = (spec.get('option') or '').strip()
                field = (spec.get('field') or '').strip()
                val = (spec.get('value') or '').strip() if spec.get('value') is not None else ''
                opt = option_in(categories, opt_key)
                if not opt:
                    return fail(f'{game_key} defines no category {opt_key!r}', 404)
                if field in ('label', 'rule'):
                    limit = 80 if field == 'label' else 2000
                    if not (1 <= len(val) <= limit):
                        return fail(f'a {field} fits in {limit} characters')
                    old_v = opt.get(field, '')
                    if old_v == val:
                        return fail(f'that is already its {field}')
                    opt[field] = val
                    cats_dirty = True
                    audit_entries.append(('category', f'{game_key}:{opt_key}', field, old_v, val, actor, reason))
                    changed_summary.append(f'{opt_key}.{field}')
                    results.append({'op': op, 'option': opt_key, 'field': field, 'from': old_v, 'to': val})
                elif field == 'subSelector':
                    if val not in ('buttons', 'dropdown'):
                        return fail('subSelector is buttons or dropdown')
                    old_v = opt.get('subSelector', 'buttons')
                    if old_v == val:
                        return fail('that is already how they are shown')
                    if val == 'buttons':
                        opt.pop('subSelector', None)
                    else:
                        opt['subSelector'] = val
                    cats_dirty = True
                    audit_entries.append(('category', f'{game_key}:{opt_key}', field, old_v, val, actor, reason))
                    changed_summary.append(f'{opt_key}.subSelector')
                    results.append({'op': op, 'option': opt_key, 'field': field, 'from': old_v, 'to': val})
                elif field == 'metrics':
                    raw_metrics = spec.get('value')
                    if isinstance(raw_metrics, list):
                        raw_metrics = json.dumps(raw_metrics)
                    metric_defs, metric_err = parse_metric_defs(raw_metrics)
                    if metric_err:
                        return fail(metric_err)
                    old_defs = opt.get('metrics')
                    old_v = _describe_metrics(old_defs)
                    new_v = _describe_metrics(metric_defs)
                    if old_v == new_v:
                        return fail('that is already its metric definition')
                    new_wants_time = _category_wants_time(metric_defs)
                    if new_wants_time:
                        missing = _missing_duration_runs(game_runs.values(), opt_key)
                        if missing:
                            shown = ', '.join(sorted(missing)[:5])
                            return fail(f'cannot add a time metric while video-only or unparsed runs '
                                        f'in this category have no stated duration ({shown})')
                    if metric_defs is not None:
                        opt['metrics'] = metric_defs
                    else:
                        opt.pop('metrics', None)
                    old_keys = {m['key'] for m in (old_defs or [])}
                    fresh = [m['key'] for m in (metric_defs or [])
                             if m['key'] != 'time' and m['key'] not in old_keys]
                    seeded = 0
                    if fresh or not new_wants_time:
                        for rp, rdoc in game_runs.items():
                            if (rdoc.get('category') or {}).get('goal') != opt_key:
                                continue
                            changed_run = False
                            for fk in fresh:
                                if fk not in (rdoc.get('metrics') or {}):
                                    rdoc.setdefault('metrics', {})[fk] = 0
                                    changed_run = True
                            if not new_wants_time and rdoc.get('videoOnly') and rdoc.get('duration') is not None:
                                rdoc.pop('duration', None)
                                changed_run = True
                            if changed_run:
                                dirty_runs.add(rp)
                                seeded += 1
                    cats_dirty = True
                    audit_entries.append(('category', f'{game_key}:{opt_key}', 'metrics',
                                          old_v[:300], new_v[:300], actor, reason))
                    changed_summary.append(f'{opt_key}.metrics')
                    results.append({'op': op, 'option': opt_key, 'field': field, 'runs_seeded': seeded})
                else:
                    return fail(f'unsupported category field {field!r}')
            elif op == 'subcategory_add':
                parent_key = (spec.get('parent') or '').strip()
                label = (spec.get('label') or '').strip()
                rule = (spec.get('rule') or '').strip()
                if not (1 <= len(label) <= 80):
                    return fail('a label fits in 80 characters')
                if len(rule) > 2000:
                    return fail('a rule fits in 2000 characters of markdown')
                opt_key = slugify((spec.get('option_key') or label).strip())
                if not opt_key or opt_key == 'unclassified':
                    return fail('bad subcategory key')
                parent = option_in(categories, parent_key)
                if not parent:
                    return fail(f'{game_key} defines no category {parent_key!r}', 404)
                subs = parent.setdefault('subcategories', [])
                if any(s['key'] == opt_key for s in subs):
                    return fail(f'{opt_key!r} already exists in {parent["label"]}', 409)
                moved = 0
                if not subs:
                    for rp, rdoc in game_runs.items():
                        rc = rdoc.get('category') or {}
                        if rc.get('goal') == parent_key and not rc.get('sub'):
                            rc['sub'] = opt_key
                            dirty_runs.add(rp)
                            moved += 1
                subs.append({'key': opt_key, 'label': label, **({'rule': rule} if rule else {})})
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:{parent_key}/{opt_key}', 'added', '', label, actor, reason))
                changed_summary.append(f'+{parent_key}/{opt_key}')
                results.append({'op': op, 'parent': parent_key, 'key': opt_key, 'label': label, 'runs_moved': moved})
            elif op == 'subcategory_edit':
                opt_key = (spec.get('option') or '').strip()
                sub_key = (spec.get('sub') or '').strip()
                field = (spec.get('field') or '').strip()
                val = (spec.get('value') or '').strip() if spec.get('value') is not None else ''
                if field not in ('label', 'rule'):
                    return fail('a subcategory has a label and a rule; metrics are the category\'s')
                opt = option_in(categories, opt_key)
                if not opt:
                    return fail(f'{game_key} defines no category {opt_key!r}', 404)
                sub = next((s for s in opt.get('subcategories', []) if s['key'] == sub_key), None)
                if not sub:
                    return fail(f'{opt["label"]} has no subcategory {sub_key!r}', 404)
                limit = 80 if field == 'label' else 2000
                if not (1 <= len(val) <= limit):
                    return fail(f'a {field} fits in {limit} characters')
                old_v = sub.get(field, '')
                if old_v == val:
                    return fail(f'that is already its {field}')
                sub[field] = val
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:{opt_key}/{sub_key}', field, old_v, val, actor, reason))
                changed_summary.append(f'{opt_key}/{sub_key}.{field}')
                results.append({'op': op, 'option': opt_key, 'sub': sub_key, 'field': field, 'from': old_v, 'to': val})
            elif op == 'subcategory_delete':
                opt_key = (spec.get('option') or '').strip()
                sub_key = (spec.get('sub') or '').strip()
                opt = option_in(categories, opt_key)
                if not opt:
                    return fail(f'{game_key} defines no category {opt_key!r}', 404)
                subs = opt.get('subcategories') or []
                sub = next((s for s in subs if s['key'] == sub_key), None)
                if not sub:
                    return fail(f'{opt["label"]} has no subcategory {sub_key!r}', 404)
                holders = [rp for rp, rdoc in game_runs.items()
                           if (rdoc.get('category') or {}).get('goal') == opt_key
                           and (rdoc.get('category') or {}).get('sub') == sub_key]
                last = len(subs) == 1
                if holders and not last:
                    return fail(f'{sub_key!r} holds {len(holders)} run(s); a subcategory with runs '
                                f'in it is their home, not clutter', 409)
                released = 0
                if last:
                    for rp in holders:
                        game_runs[rp]['category'].pop('sub', None)
                        dirty_runs.add(rp)
                        released += 1
                opt['subcategories'] = [s for s in subs if s['key'] != sub_key]
                if not opt['subcategories']:
                    opt.pop('subcategories')
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:{opt_key}/{sub_key}', 'removed',
                                      sub.get('label', sub_key), '', actor, reason))
                changed_summary.append(f'-{opt_key}/{sub_key}')
                results.append({'op': op, 'option': opt_key, 'sub': sub_key, 'runs_released': released})
            elif op == 'category_key':
                opt_key = (spec.get('option') or '').strip()
                new_key = slugify((spec.get('value') or '').strip())
                if not new_key or new_key == 'unclassified':
                    return fail('bad category key')
                opt = option_in(categories, opt_key)
                if not opt:
                    return fail(f'{game_key} defines no category {opt_key!r}', 404)
                if new_key == opt_key:
                    return fail('that is already its key')
                if any(o['key'] == new_key for d in categories['dimensions'] for o in d['options']):
                    return fail(f'{new_key!r} already exists on this game', 409)
                moved = 0
                for rp, rdoc in game_runs.items():
                    if (rdoc.get('category') or {}).get('goal') == opt_key:
                        rdoc['category']['goal'] = new_key
                        dirty_runs.add(rp)
                        moved += 1
                opt['key'] = new_key
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:{opt_key}', 'key', opt_key, new_key, actor, reason))
                changed_summary.append(f'{opt_key}->{new_key}')
                results.append({'op': op, 'from': opt_key, 'to': new_key, 'runs_moved': moved})
            elif op == 'category_delete':
                opt_key = (spec.get('option') or '').strip()
                opt = option_in(categories, opt_key)
                if not opt:
                    return fail(f'{game_key} defines no category {opt_key!r}', 404)
                holders = [rdoc['id'] for rdoc in game_runs.values()
                           if (rdoc.get('category') or {}).get('goal') == opt_key]
                if holders:
                    return fail(f'{opt_key!r} holds {len(holders)} run(s) ({", ".join(holders[:4])}'
                                f'{"…" if len(holders) > 4 else ""}); a category with runs '
                                f'in it is their home, not clutter', 409)
                for dim in categories['dimensions']:
                    dim['options'] = [o for o in dim['options'] if o['key'] != opt_key]
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:{opt_key}', 'removed',
                                      opt.get('label', opt_key), '', actor, reason))
                changed_summary.append(f'-{opt_key}')
                results.append({'op': op, 'removed': opt_key})
            elif op == 'category_reorder':
                raw_order = spec.get('order')
                wanted = ([str(k).strip() for k in raw_order if str(k).strip()]
                          if isinstance(raw_order, list)
                          else [k.strip() for k in str(raw_order or '').split(',') if k.strip()])
                dim = _goal_dim()
                have = [o['key'] for o in dim['options']]
                if sorted(wanted) != sorted(have):
                    return fail(f'order must list exactly the categories: {", ".join(have)}')
                if wanted == have:
                    return fail('that is already the order')
                by_key = {o['key']: o for o in dim['options']}
                dim['options'] = [by_key[k] for k in wanted]
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:*', 'order',
                                      ', '.join(have), ', '.join(wanted), actor, reason))
                changed_summary.append('order')
                results.append({'op': op, 'order': wanted})
            elif op == 'subcategory_reorder':
                opt_key = (spec.get('option') or '').strip()
                raw_order = spec.get('order')
                wanted = ([str(k).strip() for k in raw_order if str(k).strip()]
                          if isinstance(raw_order, list)
                          else [k.strip() for k in str(raw_order or '').split(',') if k.strip()])
                opt = option_in(categories, opt_key)
                if not opt:
                    return fail(f'{game_key} defines no category {opt_key!r}', 404)
                subs = opt.get('subcategories') or []
                have = [s['key'] for s in subs]
                if sorted(wanted) != sorted(have):
                    return fail(f'order must list exactly the {opt_key} subcategories: {", ".join(have)}')
                if wanted == have:
                    return fail('that is already the order')
                by_key = {s['key']: s for s in subs}
                opt['subcategories'] = [by_key[k] for k in wanted]
                cats_dirty = True
                audit_entries.append(('category', f'{game_key}:{opt_key}', 'order',
                                      ', '.join(have), ', '.join(wanted), actor, reason))
                changed_summary.append(f'{opt_key}.order')
                results.append({'op': op, 'option': opt_key, 'order': wanted})
            elif op == 'game_address':
                val = (spec.get('value') or '').strip()
                new_key, addr_err = _game_address_target(game_key, game, val)
                if addr_err is not None:
                    return addr_err
                address_target = new_key
                changed_summary.append('address')
                results.append({'op': op, 'from': game_key, 'to': new_key})
            else:
                return fail(f'unknown batch op {op!r}')

        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'game': address_target or game_key,
                            'moved_to': address_target, 'count': len(results), 'results': results})

        # Persist all validated changes atomically in one commit.
        if thumb_write:
            old_t, new_t, img_bytes = thumb_write
            if old_t and old_t != new_t:
                (game_dir / old_t).unlink(missing_ok=True)
            (game_dir / new_t).write_bytes(img_bytes)
        if game_dirty:
            game_file.write_text(json.dumps(game, indent=1) + '\n')
        if cats_dirty:
            cats_file.write_text(json.dumps(categories, indent=1) + '\n')
        for rp in dirty_runs:
            rp.write_text(json.dumps(game_runs[rp], indent=1) + '\n')

        final_key = game_key
        if address_target:
            former = [k for k in (game.get('formerKeys') or []) if k != address_target]
            if game_key not in former:
                former.append(game_key)
            game['formerKeys'] = former
            game_file.write_text(json.dumps(game, indent=1) + '\n')
            for rp in sorted((game_dir / 'runs').glob('*/run.json')):
                _point_run_at(rp, address_target)
            shutil.move(str(game_dir), str(ARCHIVE / 'games' / address_target))
            groups_doc = load_groups()
            if any(game_key in g.get('games', []) for g in groups_doc['groups']):
                for group in groups_doc['groups']:
                    if game_key in group.get('games', []):
                        group['games'] = sorted((set(group['games']) - {game_key}) | {address_target})
                save_groups(groups_doc)
            scoped = [ev for (_h, role, scope), ev in held_roles().items()
                      if role == 'expert' and scope == game_key]
            today = time.strftime('%Y-%m-%d', time.gmtime())
            for ev in scoped:
                for action, scope, why in (
                        ('revoked', game_key, f'The game moved to {address_target}; the appointment follows it.'),
                        ('granted', address_target, f'Follows the game from {game_key}, where it was held.')):
                    append_role_event({'user': ev['user'], 'role': 'expert', 'scope': scope,
                                       'action': action, 'by': actor, 'date': today,
                                       'at': now_iso(), 'reason': f'{why} {reason}'})
            audit_entries.append(('game', game_key, 'address', game_key, address_target, actor, reason))
            final_key = address_target

        log_edits(audit_entries)
        ensure_member(actor)
        batch_paths = None if address_target else [game_dir, 'edits.json', 'authors']
        commit_push(
            f'Edit game {final_key}: {", ".join(changed_summary[:8])}'
            f'{"..." if len(changed_summary) > 8 else ""}\n\n'
            f'Operations: {len(results)}\nBy: {actor}\nReason: {reason}\nVia: archivist',
            paths=batch_paths)
        return True, (final_key, address_target, results, changed_summary, actor, reason)

    @app.post('/api/game/edit-batch')
    def game_edit_batch():
        """Apply a Game Editor draft's ordered changes atomically in one commit,
        one edits.json write, one archive validation, and one site rebuild.

        Who: an expert covering the game
        Reads: form fields game (system/slug), reason (8-500 chars), ops (JSON
            array of operation objects), optional file thumbnail, dry_run
        Answers: {ok, game, moved_to, count, results, serial}
        """
        form = request.form
        auth_error = auth_precheck(form)
        if auth_error:
            return auth_error
        dry_run = form.get('dry_run') in ('1', 'true', 'yes')
        game_key = (form.get('game') or '').strip()
        if not re.fullmatch(r'[a-z0-9-]+/[a-z0-9-]+', game_key):
            return fail('game must be system/slug')
        reason = (form.get('reason') or '').strip()
        if not (2 <= len(reason) <= 500):
            return fail('say why, publicly: the edit log carries your reason')
        try:
            ops = json.loads(form.get('ops') or '[]')
        except ValueError:
            return fail('ops must be a JSON array')
        if not isinstance(ops, list) or not ops:
            return fail('ops must be a non-empty JSON array')
        if len(ops) > 100:
            return fail('at most 100 operations per batch')

        # Pre-read and validate optional thumbnail outside gitstore.lock.
        thumb_payload = None
        thumb_upload = request.files.get('thumbnail')
        if thumb_upload and thumb_upload.filename:
            upload_ext = pathlib.Path(thumb_upload.filename).suffix.lower()
            stored_ext = '.jpg' if upload_ext == '.jpeg' else upload_ext
            if stored_ext not in IMAGE_MAGIC:
                return fail('thumbnail must be png, jpg or webp')
            img_bytes = thumb_upload.read()
            if not img_bytes or len(img_bytes) > THUMB_MAX:
                return fail(f'thumbnail must be non-empty and under {THUMB_MAX >> 10} KB')
            if not any(img_bytes.startswith(magic) for magic in IMAGE_MAGIC[stored_ext]):
                return fail('that file is not the image its name claims')
            thumb_payload = (stored_ext, img_bytes)

        refresh_archive()
        with lock:
            actor, error = request_identity(form, 'expert')
            if error:
                return error
            if not dry_run:
                checkout_branch()
            outcome = _batch_game_ops(game_key, ops, actor, reason, dry_run, thumb_payload)
        if not (isinstance(outcome, tuple) and len(outcome) == 2 and outcome[0] is True):
            return outcome
        final_key, moved_to, results, changed_summary, actor, reason = outcome[1]
        notify_edit(actor, f'the game [{final_key}](<{SITE_URL}/games/{final_key}/>)',
                    changed_summary[:10], (), reason, link=f'{SITE_URL}/games/{final_key}/')
        if moved_to:
            threading.Thread(target=move_game_tags, daemon=True).start()
        return jsonify({'ok': True, 'game': final_key, 'moved_to': moved_to,
                        'count': len(results), 'results': results})


    def _move_time_constraints(run, goal, wants_time):
        """Require the destination to agree with the run's stated time."""
        needs_stated_time = (run.get('videoOnly')
                             or not (run.get('movie') or {}).get('frames'))
        if goal != 'unclassified' and wants_time and needs_stated_time \
                and not run.get('duration'):
            return fail('the destination category ranks by time, but this run has '
                        'no stated duration')
        if not wants_time and run.get('videoOnly') and run.get('duration'):
            return fail('the destination category does not rank by time, but this '
                        'video-only run carries a stated duration')
        return None

    def _move_unclassified_guard(run):
        """Keep verified or undescribed runs from entering Unclassified."""
        if any(not verification.get('invalidated')
               for verification in run.get('verifications', [])):
            return fail('this run holds live verifications bound to a defined goal; '
                        'it cannot be moved to Unclassified')
        if not run.get('goalDescription'):
            return fail('an Unclassified run must already state what it does')
        return None

    def _move_goal(run_dir, target_game, goal, raw_sub, categories):
        """Validate the destination goal, subcategory, metrics and stated time."""
        valid_goals = {o['key'] for d in categories.get('dimensions', [])
                       for o in d.get('options', [])}
        valid_goals.add('unclassified')
        if goal not in valid_goals:
            return None, fail(f'{goal!r} is not a goal {target_game} defines')
        new_category = {'goal': goal}
        run = json.loads((run_dir / 'run.json').read_text())
        if goal == 'unclassified':
            guard = _move_unclassified_guard(run)
            if guard:
                return None, guard
        else:
            sub_error = place_subcategory(categories, new_category, raw_sub)
            if sub_error:
                return None, fail(sub_error)

        target_option = option_in(categories, goal)
        metric_defs = (target_option or {}).get('metrics')
        wants_time = metric_defs is None or any(
            metric_def['key'] == 'time' for metric_def in metric_defs)
        missing_metrics = [
            metric_def['label'] for metric_def in (metric_defs or [])
            if metric_def['key'] != 'time'
            and not isinstance((run.get('metrics') or {}).get(metric_def['key']),
                               (int, float))
        ]
        if missing_metrics:
            return None, fail('the destination category requires scoring values this run '
                        'does not carry: ' + ', '.join(missing_metrics))
        time_error = _move_time_constraints(run, goal, wants_time)
        if time_error is not None:
            return None, time_error
        return (run, new_category), None

    def _move_games(run_dir, target_game, actor):
        """Require coverage of both source and destination archived games."""
        source_game = f'{run_dir.parent.parent.parent.name}/{run_dir.parent.parent.name}'
        if source_game == target_game:
            return None, fail('pick a different game; category-only moves use Edit run')
        if not expert_covers(actor, source_game):
            return None, fail(f'{actor!r} is not an expert covering {source_game}', 403)
        if not expert_covers(actor, target_game):
            return None, fail(f'{actor!r} is not an expert covering {target_game}', 403)
        target_game_doc, categories = load_game(*target_game.split('/'))
        if not target_game_doc or categories is None:
            return None, fail(f'unknown game {target_game}', 404)
        return (source_game, categories), None

    def _commit_run_move(run_dir, run_id, target_game, source_game, goal, new_category, run, actor, reason):
        """Relocate the run and log its category and invalidated acts in one commit."""
        target_dir = ARCHIVE / 'games' / target_game / 'runs' / run_id
        if target_dir.exists():
            return None, fail(f'{run_id} already has a folder in {target_game}', 409)
        old_category = run.get('category') or {}
        old_place = source_game + ':' + old_category.get('goal', '')
        if old_category.get('sub'):
            old_place += '/' + old_category['sub']
        new_place = target_game + ':' + goal + (
            '/' + new_category['sub'] if new_category.get('sub') else '')

        run['game'] = target_game
        run['category'] = new_category
        if old_category.get('goal') == 'unclassified' and goal != 'unclassified':
            run.pop('goalDescription', None)
        voided = void_acts_for(run, ['goal'], actor)
        (run_dir / 'run.json').write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')}, indent=1) + '\n')
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(run_dir), str(target_dir))
        log_edit('run', run_id, 'game/category', old_place, new_place, actor, reason)
        if voided:
            log_edit('run', run_id, 'acts voided', ', '.join(voided),
                     'by the change of game/category', actor, reason)
        ensure_member(actor)
        commit_push(f'Move {run_id}: {source_game} to {target_game} by expert {actor}\n\n'
                    f'From: {old_place}\nTo: {new_place}\n'
                    f'Reason: {reason}\nVia: archivist')
        notify_discord(f'\u27a1\ufe0f **{member_md(actor)}** moved '
                       + movie_md(run) + f' to {new_place}'
                       + (' (' + ' and '.join(voided) + ' invalidated)' if voided else '')
                       + f' \u00b7 {" ".join(reason.split())[:160]}',
                       wait_for=f'{SITE_URL}/runs/{run_id}/')
        return (old_place, new_place, voided), None

    def _locked_run_move(move_form):
        """Process the run move request under the archive write lock."""
        auth_error = auth_precheck(move_form)
        if auth_error:
            return auth_error
        actor, error = request_identity(move_form, 'expert')
        if error:
            return error
        run_id = (move_form.get('run') or '').strip()
        target_game = (move_form.get('game') or '').strip()
        goal = (move_form.get('goal') or '').strip()
        raw_sub = (move_form.get('sub') or '').strip()
        reason = (move_form.get('reason') or '').strip()
        if not re.fullmatch(r'M[0-9]+', run_id):
            return fail('run must be a run id like M100001')
        if not re.fullmatch(r'[a-z0-9-]+/[a-z0-9-]+', target_game):
            return fail('game must be system/slug')
        if not (2 <= len(reason) <= 500):
            return fail('say why, publicly: the edit log carries your reason')

        checkout_branch()
        run_dir = find_run(run_id)
        if not run_dir:
            return fail(f'unknown run {run_id}', 404)
        game_data, error = _move_games(run_dir, target_game, actor)
        if error is not None:
            return error
        source_game, categories = game_data
        goal_data, error = _move_goal(run_dir, target_game, goal, raw_sub, categories)
        if error is not None:
            return error
        run, new_category = goal_data
        result, error = _commit_run_move(run_dir, run_id, target_game, source_game,
                                         goal, new_category, run, actor, reason)
        if error is not None:
            return error
        old_place, new_place, voided = result
        return True, (new_place, old_place, run_id, voided)

    @app.post('/api/run/move')
    def run_move():
        """Move a run recorded under the wrong game into its real game.

        Who: an expert covering both the source and destination games
        Reads: run, game, goal, sub (when required), reason (2 to 500 chars)
        Writes: the relocated run folder, its run.json game/category, and edits.json,
            all in one archive commit
        Answers: {ok, run, from, to}
        """
        move_form = request.form
        refresh_archive()
        with lock:
            locked_result = _locked_run_move(move_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        new_place, old_place, run_id, voided = locked_result[1]
        return jsonify({'ok': True, 'run': run_id, 'from': old_place, 'to': new_place,
                        'voided': voided})


    def _author_credit_conflict(run, new_authors):
        """Reject credit for someone who has acted on the run as a non-author."""
        acted = ({current_name(x['user']).lower() for x in run.get('reproductions', [])}
                 | {current_name(x['user']).lower() for x in run.get('verifications', [])}
                 | {current_name(l['user']).lower() for l in run.get('likes', [])})
        clash = [a for a in new_authors if current_name(a).lower() in acted]
        if clash:
            return fail(f'cannot credit {", ".join(clash)} as author: they already '
                        f'reproduced, verified, or liked this run (authors may not '
                        f'act on their own runs)')
        return None

    def _new_author_list(edit_form):
        """Read a nonempty list of credited run authors."""
        new_authors = [a.strip() for a in (edit_form.get('authors') or '').split(',') if a.strip()]
        if not new_authors:
            return None, fail('a run needs at least one author')
        return new_authors, None

    def _edit_goal(edit_form, run, run_dir, run_id, user, is_expert, dry_run, changed, befores):
        """Validate and apply a covering expert's category/subcategory change."""
        if 'goal' not in edit_form:
            return None
        raw_goal = (edit_form.get('goal') or '').strip()
        if not raw_goal:
            return None
        old_category = dict(run.get('category') or {})
        old_value = (old_category.get('goal', '')
                     + ('/' + old_category['sub'] if old_category.get('sub') else ''))
        if raw_goal == old_value:
            return None
        if not is_expert:
            return fail("only a covering expert may change a run's category", 403)
        outcome = _expert_run_goal(
            run, run_dir, raw_goal, 'goal', dry_run,
            incoming_description=edit_form.get('goalDescription'),
            standalone=False)
        if not isinstance(outcome, tuple) or len(outcome) != 3:
            return outcome
        befores['goal'] = outcome[0]
        changed.append('goal')
        return None

    def _edit_derived_from(edit_form, run, can_edit_derived, changed, befores):
        """Validate and apply a covering expert's or Committee member's derivative attribution edit."""
        if 'derived_from' in edit_form:
            raw = edit_form.get('derived_from') or ''
        elif 'derivedFrom' in edit_form:
            raw = edit_form.get('derivedFrom') or ''
        else:
            return None
        new_val = raw.replace('\r\n', '\n').replace('\r', '\n').strip()
        old_val = (run.get('derivedFrom') or '').strip()
        if new_val == old_val:
            return None
        if not can_edit_derived:
            return fail('only covering experts and the Steering Committee may edit or remove derivative attribution', 403)
        if new_val and not (2 <= len(new_val) <= 1000):
            return fail('derivative attribution must be between 2 and 1000 characters')
        befores['derivedFrom'] = old_val[:300]
        if new_val:
            run['derivedFrom'] = new_val
        else:
            run.pop('derivedFrom', None)
        changed.append('derivedFrom')
        return None

    def _edit_authors(edit_form, run, run_dir, run_id, user, can_edit_authors, dry_run, changed, befores):
        """Validate and apply the run's authors revision, if supplied."""
        if 'authors' in edit_form:
            if not can_edit_authors:
                return fail("only the run's authors, the Steering Committee, "
                            "or a site-wide expert may edit the author list", 403)
            new_authors, author_error = _new_author_list(edit_form)
            if author_error:
                return author_error
            conflict = _author_credit_conflict(run, new_authors)
            if conflict:
                return conflict
            old_authors = [a['user'] for a in run['authors']]
            if old_authors != new_authors:
                befores['authors'] = ', '.join(old_authors)[:300]
                run['authors'] = [{'user': a} for a in new_authors]
                changed.append('authors')
                if not dry_run:
                    ensure_member(user)
        return None

    def _edit_notes(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's notes revision, if supplied."""
        if 'notes' in edit_form:
            notes = (edit_form.get('notes') or '').replace('\r\n', '\n').replace('\r', '\n')
            if len(notes.encode()) > 1024 * 1024:
                return None, fail('notes exceed 1 MB')
            try:
                old_notes = (run_dir / 'notes.md').read_text()
            except OSError:
                old_notes = ''
            # the form edits the author's part; the archive's own header (an
            # import's disclaimer) stays on top, untouched, whatever is sent
            notes_header, old_body = split_notes_header(old_notes)
            sent = notes.strip() + '\n' if notes.strip() else ''
            if notes_header and sent.startswith(notes_header):
                sent = sent[len(notes_header):]
            notes = notes_header + sent
            # the edit form shows a legacy run's notes already upgraded: what
            # comes back, declared as such, is the notes in the current language
            upgraded = (notefmt.is_legacy(run)
                        and edit_form.get(notefmt.FORMAT_KEY) == notefmt.CURRENT_FORMAT)
            if upgraded:
                run[notefmt.FORMAT_KEY] = notefmt.CURRENT_FORMAT
            if old_body != sent or upgraded:
                changed.append('notes')
        return (notes if 'notes' in edit_form else None), None

    def _edit_emulator(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's emulator revision, if supplied."""
        if 'emulator' in edit_form:
            new_emulator = (edit_form.get('emulator') or '').strip()[:120]
            if new_emulator != run.get('contract', {}).get('emulator', ''):
                run.setdefault('contract', {})['emulator'] = new_emulator
                changed.append('emulator')
        return None

    def _edit_files(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's files revision, if supplied."""
        if 'files_set' in edit_form:
            # the files list, whole: the form always sends every row, so an
            # emptied list clears it. A legacy single `rom` is replaced by
            # the list the moment the author or an expert revises it
            new_files, files_error = parse_file_rows(edit_form)
            if files_error:
                return fail(files_error)
            old_files = run.get('contract', {}).get('files')
            if old_files is None and run.get('contract', {}).get('rom'):
                old_files = [run['contract']['rom']]
            if (old_files or []) != new_files:
                befores['files'] = '; '.join(f"{f.get('name', '')} {f.get('sha1', '')}".strip()
                                             for f in (old_files or []))
                contract = run.setdefault('contract', {})
                contract.pop('rom', None)
                if new_files:
                    contract['files'] = new_files
                else:
                    contract.pop('files', None)
                changed.append('files')
        return None

    def _edit_completed(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's completed revision, if supplied."""
        if 'completed' in edit_form:
            completed_value = (edit_form.get('completed') or '').strip()
            if completed_value:
                if not re.fullmatch(r'(19[89]\d|20\d{2})-(0[1-9]|1[0-2])'
                                    r'-(0[1-9]|[12]\d|3[01])', completed_value):
                    return fail('completed must be a date like 2021-10-26')
                if completed_value > latest_today():
                    return fail('completed cannot be in the future')
            if completed_value != run.get('completed', ''):
                befores['completed'] = run.get('completed', '')
                if completed_value:
                    run['completed'] = completed_value
                else:
                    run.pop('completed', None)
                changed.append('completed')
        return None

    def _edit_warnings(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's warnings revision, if supplied."""
        if 'content_warnings_set' in edit_form:
            # the content disclosures (#49): the form always sends the marker,
            # so no box ticked means "none" and clears them
            new_warnings = sorted(set(edit_form.getlist('content_warnings')))
            if any(w not in CW_ALLOWED for w in new_warnings):
                return fail('unknown content warning')
            old_warnings = sorted(run.get('contentWarnings', []))
            if new_warnings != old_warnings:
                befores['contentWarnings'] = ', '.join(old_warnings)
                if new_warnings:
                    run['contentWarnings'] = new_warnings
                else:
                    run.pop('contentWarnings', None)
                changed.append('contentWarnings')
        return None

    def _related_run_ids(raw_ids, run_id):
        """Validate unique recommendation IDs and their eight-run limit."""
        related_ids = []
        for rid_ in raw_ids:
            if not re.fullmatch(r'M[0-9]+', rid_):
                return None, fail(f'{rid_!r} is not a run id like M100001')
            if rid_ == run_id:
                return None, fail('a run cannot recommend itself')
            if not find_run(rid_):
                return None, fail(f'unknown run {rid_}', 404)
            if rid_ not in related_ids:
                related_ids.append(rid_)
        if len(related_ids) > 8:
            return None, fail('at most 8 designated runs')
        return related_ids, None

    def _edit_related(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's related revision, if supplied."""
        if 'related' in edit_form:
            # the run page's "You may also like" picks (up to 8 run ids,
            # shown before every computed suggestion); presentation only,
            # so nothing is voided
            raw_ids = [t for t in re.split(r'[,\s]+', edit_form.get('related') or '') if t]
            related_ids, error = _related_run_ids(raw_ids, run_id)
            if error is not None:
                return error
            if related_ids != run.get('related', []):
                befores['related'] = ', '.join(run.get('related', []))
                if related_ids:
                    run['related'] = related_ids
                else:
                    run.pop('related', None)
                changed.append('related')
        return None

    def _edit_description(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's description revision, if supplied."""
        if 'goalDescription' in edit_form:
            goal_description = (edit_form.get('goalDescription') or '').strip()
            if len(goal_description) > 500:
                return fail('a goal description fits in 500 characters')
            if is_uncl_run(run) and not goal_description:
                return fail('an Unclassified run states its own goal; it cannot lose '
                            'its description')
            if goal_description != run.get('goalDescription', ''):
                befores['goalDescription'] = run.get('goalDescription', '')
                if goal_description:
                    run['goalDescription'] = goal_description
                else:
                    run.pop('goalDescription', None)
                changed.append('goalDescription')
        return None

    def _edit_movie(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's movie revision, if supplied."""
        movie_upload = request.files.get('movie')
        if movie_upload and movie_upload.filename:
            old_movie = run.get('movie')
            old_value = (f"{old_movie['file']} (sha1 {old_movie.get('sha1', '?')[:12]})"
                         if old_movie else 'none: the run was video-only')
            if not dry_run:
                value, movie_error = attach_movie(run, run_dir, movie_upload)
                if movie_error:
                    return movie_error
                if old_movie and old_movie['file'] != run['movie']['file']:
                    (run_dir / old_movie['file']).unlink(missing_ok=True)
            else:
                ext = movie_ext_of(movie_upload.filename)
                if not ext:
                    return fail('movie file needs a valid extension (letters, digits, hyphens or underscores)')
                movie_bytes = movie_upload.read()
                if not movie_bytes:
                    return fail(MOVIE_EMPTY)
                oversize = movie_refusal(movie_bytes)
                if oversize:
                    return fail(oversize)
                value = f"{run['id']}.{ext} (sha1 {hashlib.sha1(movie_bytes).hexdigest()[:12]})"
            befores['movie'] = old_value
            changed.append('movie')
        return None

    def _edit_encode(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's encode revision, if supplied.

        `encode` is the verification encode. The alternates are replaced as a
        whole, their main mark (`main_encode`) included, and only when the
        form says it is stating them (`alts=1`), so a caller that knows
        nothing of alternates never erases them.
        """
        alternates_before = list((run.get('encodes') or [])[1:])
        if 'encode' in edit_form:
            encode_url = (edit_form.get('encode') or '').strip()
            if encode_url:
                encode_provider = providers.resolve(encode_url)
                if not encode_provider:
                    return fail('encode must be a watchable URL on a platform we accept')
                if encode_url != (run.get('encodes') or [{}])[0].get('url', ''):
                    thumb_error = _retake_thumbnail(run, run_dir, encode_provider, dry_run)
                    if thumb_error is not None:
                        return thumb_error
                    befores['encode'] = (run.get('encodes') or [{}])[0].get('url', '')
                    _set_verification_encode(run, encode_provider, encode_url)
                    changed.append('encode')
        if edit_form.get('alts') in ('1', 'true', 'yes'):
            verification = (run.get('encodes') or [])[:1]
            if not verification:
                return fail('a run takes alternate encodes beside a verification encode, and this run has none')
            alternates_data, error = _alternate_encodes(
                edit_form, providers.resolve(verification[0].get('url', '')), alternates_before)
            if error:
                return error
            alternates, alternate_thumbs = alternates_data
            if alternates != alternates_before:
                befores['alternates'] = _alternates_said(alternates_before)
                run['encodes'] = verification + alternates
                changed.append('alternates')
                if not dry_run:
                    _write_alternate_thumbs(run, run_dir, alternate_thumbs)
        elif 'encode' in changed and not dry_run:
            _write_alternate_thumbs(run, run_dir, ())
        return None

    def _edit_metric_value(run, metric_key, raw, metric_keys, changed, befores):
        """Validate and apply a single scoring metric revision."""
        if raw == '':
            return None
        if metric_key not in metric_keys:
            return fail(f'this category states no metric {metric_key!r}')
        try:
            metric_value = float(raw)
        except ValueError:
            return fail(f'{metric_key} must be a number (seconds for times)')
        if not math.isfinite(metric_value) or metric_value < 0:
            return fail(f'{metric_key} must be a finite non-negative number')
        if metric_value != (run.get('metrics') or {}).get(metric_key, 0):
            befores[f'metric:{metric_key}'] = str((run.get('metrics') or {}).get(metric_key, 0))
            run.setdefault('metrics', {})[metric_key] = metric_value
            changed.append(f'metric:{metric_key}')
        return None

    def _edit_metrics(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores):
        """Validate and apply the run's metrics revision, if supplied."""
        system, slug = run['game'].split('/')
        game, categories = load_game(system, slug)
        goal = (run.get('category') or {}).get('goal')
        option = next((o for dimension in (categories or {}).get('dimensions', [])
                     for o in dimension['options'] if o['key'] == goal), None)
        metric_keys = {mm['key'] for mm in (option or {}).get('metrics', [])
                  if mm['key'] != 'time'}
        for form_key in list(edit_form.keys()):
            if not form_key.startswith('metric_'):
                continue
            metric_key = form_key[len('metric_'):]
            raw = (edit_form.get(form_key) or '').strip()
            metric_error = _edit_metric_value(run, metric_key, raw, metric_keys, changed, befores)
            if metric_error:
                return None, metric_error
        return option, None

    def _legacy_run_duration(run, legacy_frames):
        """Derive the legacy run's time from movie frames and system FPS."""
        derived = None
        if legacy_frames:
            movie_fps = (run.get('movie') or {}).get('fps')
            if not movie_fps:
                try:
                    movie_fps = json.loads((ARCHIVE / 'systems.json').read_text()).get(
                        run['game'].split('/')[0], {}).get('fps')
                except (OSError, ValueError):
                    movie_fps = None
            if movie_fps:
                derived = run['movie']['frames'] / movie_fps
        return derived

    def _edit_time(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores, option):
        """Validate and apply the run's time revision, if supplied."""
        option_metrics = (option or {}).get('metrics')
        option_wants_time = option_metrics is None or any(mm['key'] == 'time' for mm in option_metrics)
        if not option_wants_time and run.get('videoOnly') and run.get('duration') is not None:
            befores['duration'] = str(run.get('duration'))
            run.pop('duration', None)
            changed.append('duration')
            return None
        stated_time = (edit_form.get('time') or '').strip()
        # a legacy run that never stated a duration still ranks by its
        # frames; an empty time on one means "keep deriving", never an error
        legacy_frames = run.get('duration') is None and (run.get('movie') or {}).get('frames')
        if not ('time' in edit_form and option_wants_time and not (stated_time == '' and legacy_frames)):
            return None
        time_match = re.fullmatch(r'(?:(\d{1,3}):)?(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?', stated_time)
        if not time_match:
            return fail('this category ranks by time, so the run states it as [h:]mm:ss or [h:]mm:ss.mmm')
        hours, minutes, seconds, fraction = time_match.groups()
        stated_ms = (int(hours or 0) * 3600000 + int(minutes) * 60000
                     + int(seconds) * 1000
                     + (int(fraction.ljust(3, '0')) if fraction else 0))
        duration = stated_ms / 1000
        if duration <= 0:
            return fail('a run that takes no time at all is not a run')
        # only a real change is a change: the form sends the record's own
        # value back on every save, and that must never void anything.
        # A legacy run's record is its frames-derived time: the form
        # prefills that, so getting it back (to the millisecond the form
        # rounds to) means "keep deriving", not a newly stated duration
        derived = _legacy_run_duration(run, legacy_frames)
        # The picker speaks in whole milliseconds and rounds half up, so
        # the record comes back through it rounded. Comparing against the
        # value the form WOULD show is what makes a round trip silent: a
        # stored duration of sub-millisecond precision (a time imported
        # from a movie or an encode) used to land a hair past a half-
        # millisecond tolerance and read as a scoring change, which voided
        # the verifications of somebody who only touched the encode.
        def form_ms(value):
            """Round a stored duration as the browser's picker displays it."""
            return int(value * 1000 + 0.5)      # as the picker rounds it
        same_as_record = (stated_ms == form_ms(run['duration']) if run.get('duration') is not None
                          else derived is not None and abs(duration - derived) < 0.002)
        if not same_as_record:
            befores['duration'] = str(run.get('duration'))
            run['duration'] = duration
            changed.append('duration')
        return None

    def _partition_attachments(old_attachments, attachments_delete):
        """Separate retained attachments from requested file removals."""
        remaining_existing = []
        deleted_files_to_remove = []
        for a in old_attachments:
            fname = pathlib.Path(a['file']).name
            if fname in attachments_delete:
                deleted_files_to_remove.append(a['file'])
            else:
                remaining_existing.append(a)
        return remaining_existing, deleted_files_to_remove

    def _add_revision_attachments(run, remaining_existing, changed, run_dir):
        """Validate and append new supplementary uploads."""
        new_attachments, attachment_error = read_attachments(remaining_existing, run_dir)
        if attachment_error:
            return None, attachment_error
        if new_attachments:
            existing_files = {pathlib.Path(a['file']).name for a in remaining_existing}
            clash = [name for name, _ in new_attachments if name in existing_files]
            if clash:
                return None, fail(f'attachment {clash[0]!r} already exists on this run')
            run.setdefault('attachments', []).extend(
                {'file': f'attachments/{name}', 'role': 'supplementary'}
                for name, _ in new_attachments)
            if 'attachments' not in changed:
                changed.append('attachments')
        return new_attachments, None

    def _edit_attachments(run, run_dir, is_author, changed, befores):
        """Apply attachment removals and additions after validating ownership and limits."""
        attachments_delete = [
            re.sub(r'[^A-Za-z0-9._-]', '_', pathlib.Path(f).name)
            for f in request.form.getlist('attachments_delete') if f
        ]
        has_new_attachments = bool(request.files.getlist('attachments'))
        if attachments_delete or has_new_attachments:
            if not is_author:
                return None, None, fail("supplementary files are the authors' own uploads", 403)

        old_attachments = list(run.get('attachments') or [])
        befores['attachments'] = ', '.join(pathlib.Path(a['file']).name for a in old_attachments) or '(none)'

        remaining_existing, deleted_files_to_remove = _partition_attachments(
            old_attachments, attachments_delete)
        if deleted_files_to_remove:
            run['attachments'] = remaining_existing
            if not run['attachments']:
                run.pop('attachments', None)
            if 'attachments' not in changed:
                changed.append('attachments')

        new_attachments, attachment_error = _add_revision_attachments(run, remaining_existing, changed, run_dir)
        if attachment_error:
            return None, None, attachment_error
        return deleted_files_to_remove, new_attachments, None

    def _persist_run_revision(run, run_dir, changed, user, notes, deleted_files_to_remove, new_attachments):
        """Void obsolete acts and write the changed run and uploaded files."""
        voided = void_acts_for(run, changed, user)
        if 'notes' in changed:
            (run_dir / 'notes.md').write_text(notes)
        for rel in deleted_files_to_remove:
            (run_dir / rel).unlink(missing_ok=True)
        if new_attachments:
            (run_dir / 'attachments').mkdir(exist_ok=True)
            for name, data in new_attachments:
                (run_dir / 'attachments' / name).write_bytes(data)
        if (run_dir / 'attachments').exists() and not any((run_dir / 'attachments').iterdir()):
            try:
                (run_dir / 'attachments').rmdir()
            except OSError:
                pass
        (run_dir / 'run.json').write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')},
            indent=1, allow_nan=False))
        return voided

    def _revision_field_value(run, field):
        """Describe a revised field for the public edit log."""
        mv = run.get('movie') or {}
        movie_desc = (f"{mv.get('file', '')} ({mv.get('frames', 0)} frames)"
                      if mv.get('file') else '(video-only)')
        return ('(see the run)' if field == 'notes' else
                      str((run.get('metrics') or {}).get(field.split(':', 1)[1], '')
                          if field.startswith('metric:') else
                          {'authors': ', '.join(a['user'] for a in run.get('authors', [])),
                           'derivedFrom': run.get('derivedFrom', ''),
                           'goal': ((run.get('category') or {}).get('goal', '')
                                    + ('/' + (run.get('category') or {}).get('sub')
                                       if (run.get('category') or {}).get('sub') else '')),
                           'emulator': run.get('contract', {}).get('emulator', ''),
                           'completed': run.get('completed', ''),
                           'goalDescription': run.get('goalDescription', ''),
                           'encode': (run.get('encodes') or [{}])[0].get('url', ''),
                           'alternates': _alternates_said((run.get('encodes') or [])[1:]),
                           'duration': run.get('duration', ''),
                           'movie': movie_desc,
                           'contentWarnings': ', '.join(run.get('contentWarnings', [])),
                           'related': ', '.join(run.get('related', [])),
                           'files': '; '.join(f"{f.get('name', '')} {f.get('sha1', '')}".strip()
                                              for f in run.get('contract', {}).get('files', [])),
                           'attachments': ', '.join(pathlib.Path(a['file']).name for a in (run.get('attachments') or [])) or '(none)',
                           }.get(field, ''))[:300])

    def _log_run_revision(run, run_dir, run_id, changed, befores, user, is_author, reason, voided, role_label='expert'):
        """Log every changed field in one edits.json write and commit the revision."""
        # every revision joins the same history the expert edits live in: the
        # author owes nobody a justification for editing their own work, but
        # the history prevails either way
        why = "The author's own revision." if is_author else reason
        ensure_member(user)
        log_edits([
            ('run', run_id, field,
             befores.get(field, '(previous value in git history)'),
             _revision_field_value(run, field), user, why)
            for field in changed
        ])
        commit_push(f'Edit {run_id}: {", ".join(changed)} by '
                    f'{"author" if is_author else role_label} {user}\n\nVia: archivist',
                    paths=[run_dir, 'edits.json', 'authors'])

    def _apply_edit_fields(edit_form, run, run_dir, run_id, user, is_author,
                           is_expert, can_edit_authors, can_edit_derived, dry_run, changed, befores):
        """Apply requested run fields in order, stopping at the first invalid edit."""
        # Category change runs first so goalDescription, metrics, and duration
        # validate against the destination category in the same atomic revision.
        error = _edit_goal(edit_form, run, run_dir, run_id, user, is_expert, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_authors(edit_form, run, run_dir, run_id, user, can_edit_authors, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_derived_from(edit_form, run, can_edit_derived, changed, befores)
        if error is not None:
            return None, None, error
        # Only what actually differs is a change (issue #38): the form sends
        # every field every time, and a browser textarea submits CRLF, which
        # used to rewrite an untouched 96-line notes file on every edit.
        notes, error = _edit_notes(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_emulator(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_files(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        # stated metric values: only the keys this run's category defines;
        # an empty field leaves the value untouched, an explicit 0 returns
        # it to "not yet stated" (which ranks last)
        option, error = _edit_metrics(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_completed(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_warnings(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_related(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_description(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        # Authors and covering experts may replace the movie one item at a time.
        # The reproduction roster remains historical, while void_acts_for
        # marks its records obsolete because they synced the old file.
        error = _edit_movie(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        error = _edit_encode(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores)
        if error is not None:
            return None, None, error
        # the run's time is the one its authors state, whatever the movie
        # holds; a score category has no time to state, so one left empty
        # there is no error (issue #62)
        error = _edit_time(edit_form, run, run_dir, run_id, user, is_author, dry_run, changed, befores, option)
        if error is not None:
            return None, None, error
        return notes, option, None

    def _preview_run_edit(run, changed, dry_run):
        """Report the acts a scoring or reproduction-information edit would void."""
        would_void = []
        if any(c in SCORING_FIELDS or c.startswith('metric:') for c in changed):
            if live_acts(run)['verifications']: would_void.append('verifications')
        if any(c in REPRO_FIELDS for c in changed):
            if live_acts(run)['reproductions']: would_void.append('reproductions')
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'would_change': changed, 'would_void': would_void})
        return None

    def _locked_edit_run(dry_run, edit_form):
        """Process the edit run request under the archive write lock."""
        auth_error = auth_precheck(edit_form)
        if auth_error:
            return auth_error
        if not dry_run:
            checkout_branch()
        user, error = request_identity(edit_form)
        if error:
            return error
        paced = pace_gate(edit_form, user, 'edit')
        if paced:
            return paced
        run_id = (edit_form.get('run') or '').strip()
        run_dir = find_run(run_id) if re.fullmatch(r'M[0-9]+', run_id) else None
        if not run_dir:
            return fail(f'unknown run {run_id}', 404)
        run = json.loads((run_dir / 'run.json').read_text())
        is_author = current_name(user).lower() in run_authors_now(run)
        is_expert = expert_covers(user, run['game'])
        is_comm = is_committee(user)
        can_edit_authors = is_author or is_comm or is_site_expert(user)
        can_edit_derived = is_expert or is_comm
        if not (is_author or is_expert or can_edit_authors or can_edit_derived):
            return fail("only the run's authors, a covering expert, or the Steering Committee may edit it", 403)
        reason = (edit_form.get('reason') or '').strip()
        if not is_author and not (2 <= len(reason) <= 500):
            return fail('a non-author edit states its public reason (2 to 500 '
                        'characters), published in the edit log')
        changed = []
        befores = {'emulator': run.get('contract', {}).get('emulator', '')}
        if not is_author and not is_expert:
            # Steering Committee without a covering expert scope may revise the author list and derivative attribution only.
            allowed_keys = {'run', 'authors', 'derived_from', 'derivedFrom', 'reason', 'dry_run', 'key', 'user', 'expert', 'submitter'}
            extra_keys = [k for k in edit_form if k not in allowed_keys]
            if extra_keys or any(f.filename for f in request.files.values()):
                return fail('without a covering expert scope, Steering Committee members may edit only the author list and derivative attribution', 403)
            error = _edit_authors(edit_form, run, run_dir, run_id, user, can_edit_authors, dry_run, changed, befores)
            if error is not None:
                return error
            error = _edit_derived_from(edit_form, run, can_edit_derived, changed, befores)
            if error is not None:
                return error
            notes = None
            deleted_files_to_remove, new_attachments = [], []
        else:
            notes, option, error = _apply_edit_fields(
                edit_form, run, run_dir, run_id, user, is_author, is_expert, can_edit_authors, can_edit_derived, dry_run, changed, befores)
            if error is not None:
                return error
            deleted_files_to_remove, new_attachments, error = _edit_attachments(
                run, run_dir, is_author, changed, befores)
            if error is not None:
                return error
        if not changed:
            return fail('nothing to change: every value sent already matches the '
                        'record (send goal, authors, derived_from, notes, emulator, completed, goalDescription, '
                        'encode, alternate encodes, attachments, or time)')
        # what this revision would void (the form asks before sending)
        preview = _preview_run_edit(run, changed, dry_run)
        if preview is not None:
            return preview
        voided = _persist_run_revision(run, run_dir, changed, user, notes,
                                       deleted_files_to_remove, new_attachments)
        role_label = 'committee' if (is_comm and not is_expert) else 'expert'
        _log_run_revision(run, run_dir, run_id, changed, befores, user, is_author, reason, voided, role_label=role_label)
        return True, (changed, run_id, voided, run, user, is_author, reason)

    def _prewarm_edit_thumbnails(edit_form):
        """Pre-fetch changed verification/alternate encode thumbnails into
        providers' LRU cache before acquiring gitstore.lock."""
        run_id = (edit_form.get('run') or '').strip()
        if not re.fullmatch(r'M[0-9]+', run_id):
            return
        rdir = find_run(run_id)
        if not rdir:
            return
        try:
            cur = json.loads((rdir / 'run.json').read_bytes())
        except (OSError, ValueError):
            return
        to_warm = []
        if 'encode' in edit_form:
            url = (edit_form.get('encode') or '').strip()
            if url and url != (cur.get('encodes') or [{}])[0].get('url', ''):
                pv = providers.resolve(url)
                if pv:
                    to_warm.append((pv['kind'], pv['id']))
        if edit_form.get('alts') in ('1', 'true', 'yes'):
            known_ids = set()
            for e in (cur.get('encodes') or [])[1:]:
                pv = providers.resolve(e.get('url', ''))
                if pv and e.get('thumbnail'):
                    known_ids.add((pv['kind'], pv['id']))
            for raw in edit_form.getlist('alt_url'):
                pv = providers.resolve((raw or '').strip())
                if pv and (pv['kind'], pv['id']) not in known_ids:
                    to_warm.append((pv['kind'], pv['id']))
        if len(to_warm) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(to_warm))) as pool:
                list(pool.map(lambda kv: providers.thumbnail(kv[0], kv[1], THUMB_MAX), to_warm))
        elif len(to_warm) == 1:
            providers.thumbnail(to_warm[0][0], to_warm[0][1], THUMB_MAX)

    @app.post('/api/edit')
    def edit_run():
        """Revise one run through the logged, git-reversible edit path.

        Authors may edit their work; covering experts require a public reason.
        Authors alone may change attribution or supplementary uploads.
        Reads run, editable fields, optional attachments, reason and dry_run.
        Answers {ok, run, changed} or a preview of proposed changes.
        """
        edit_form = request.form
        dry_run = edit_form.get('dry_run') in ('1', 'true', 'yes')
        # Pre-warm changed encode thumbnails for BOTH dry runs and real saves
        # so _locked_edit_run never performs outbound video-host I/O under lock.
        _prewarm_edit_thumbnails(edit_form)
        with lock:
            locked_result = _locked_edit_run(dry_run, edit_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        changed, run_id, voided, run, user, is_author, reason = locked_result[1]
        notify_edit(user, movie_md(run) + in_category(run), changed, voided,
                    '' if is_author else reason,
                    link=f'{SITE_URL}/runs/{run_id}/')
        return jsonify({'ok': True, 'run': run_id, 'changed': changed, 'voided': voided})


    def _record_movie_duration(run, game_key):
        """Resolve duration for a legacy movie lacking a stated duration."""
        fps = (run.get('movie') or {}).get('fps')
        if not fps:
            try:
                fps = json.loads((ARCHIVE / 'systems.json').read_text()).get(
                    game_key.split('/')[0], {}).get('fps')
            except (OSError, ValueError):
                fps = None
        if fps:
            return run['movie']['frames'] / fps
        return None

    def _record_duration(run, game_key):
        """Report the run's stated or legacy frame-derived duration."""
        seconds = None
        seconds_source = None
        if run.get('duration'):
            seconds = run['duration']
            seconds_source = 'record'
        elif not run.get('videoOnly') and (run.get('movie') or {}).get('frames'):
            seconds = _record_movie_duration(run, game_key)
            if seconds is not None:
                seconds_source = 'movie'
        return seconds, seconds_source

    @app.get('/api/run/record')
    def run_record():
        """The run's record as the archivist holds it right now, for the edit
        form: run.json, the notes text, the game's categories, and what the
        caller may do with it (author, covering expert).

        Who: anybody may read; the permissions reflect the session
        Reads: query run (M-id)
        Answers: {ok, run, notes, game: {key, title, system}, categories,
            may: {author, expert}}, Cache-Control: no-store; 404 unknown
        """
        run_id = (request.args.get('run') or '').strip()
        if not re.fullmatch(r'M[0-9]+', run_id):
            return fail('run must be a run id like M100001')
        refresh_archive()
        run_dir = find_run(run_id)
        if not run_dir:
            return fail(f'unknown run {run_id}', 404)
        run = json.loads((run_dir / 'run.json').read_text())
        notes_path = run_dir / 'notes.md'
        notes = notes_path.read_text() if notes_path.exists() else ''
        # the archive's own header (the import disclaimer, a leading quote block)
        # is not the author's notes; their own quotes further down are
        notes = split_notes_header(notes)[1]
        # a run still on the legacy dialect is shown to its editor already
        # upgraded: saving the edit stores it that way, and nobody is asked
        # to know there was another language
        notes_warnings = []
        if notefmt.is_legacy(run) and notes.strip():
            notes, notes_warnings = notefmt.upgrade(
                notes, LEGACY_SITE_URL,
                lambda n: f'M{n}' if find_run(f'M{n}') else None)
        game_key = f'{run_dir.parent.parent.parent.name}/{run_dir.parent.parent.name}'
        game = json.loads((run_dir.parent.parent / 'game.json').read_text())
        categories = json.loads((run_dir.parent.parent / 'categories.json').read_text())
        # the effective run time in seconds: stated duration wins; legacy runs
        # that never stated one derive it from frames/fps, falling back to the
        # system's fps when the movie file carries none
        seconds, seconds_source = _record_duration(run, game_key)
        who = session_user()
        is_author = bool(who) and current_name(who).lower() in run_authors_now(run)
        is_expert = bool(who) and expert_covers(who, game_key)
        is_comm = bool(who) and is_committee(who)
        may = {
            'author': is_author,
            'expert': is_expert,
            'committee': is_comm,
            'authors': is_author or is_comm or (bool(who) and is_site_expert(who)),
            'derivedFrom': is_expert or is_comm,
        }
        resp = jsonify({'ok': True, 'run': {k: v for k, v in run.items() if not k.startswith('_')},
                        'notes': notes, 'notesFormat': notefmt.CURRENT_FORMAT,
                        'notesUpgraded': notefmt.is_legacy(run), 'notesWarnings': notes_warnings,
                        'seconds': seconds, 'secondsSource': seconds_source,
                        'game': {'key': game_key, 'title': game.get('title'), 'system': game_key.split('/')[0]},
                        'categories': categories, 'may': may, 'user': who})
        resp.headers['Cache-Control'] = 'no-store'
        return resp


    def _locked_like(dry_run, like_form):
        """Process the like request under the archive write lock."""
        auth_error = auth_precheck(like_form)
        if auth_error:
            return auth_error
        if not dry_run:
            checkout_branch()
        user, error = request_identity(like_form)
        if error:
            return error
        paced = pace_gate(like_form, user, 'like')
        if paced:
            return paced
        run_id = (like_form.get('run') or '').strip()
        run_dir = find_run(run_id) if re.fullmatch(r'M[0-9]+', run_id) else None
        if not run_dir:
            return fail(f'unknown run {run_id}', 404)
        run = json.loads((run_dir / 'run.json').read_text())
        if run.get('withdrawn'):
            return fail(f'{run_id} has been withdrawn; no further acts apply')
        if current_name(user).lower() in run_authors_now(run):
            return fail('authors cannot like their own run')
        # The same star both ways: a second press takes the like back. Taking
        # it back deletes the entry outright, no tombstone and no log line, as
        # if it never happened: a like is a mood, not an act of authority, and
        # nobody owes the record an explanation for a change of heart. (The
        # git commit remains, as every commit does.)
        existing_like = [l for l in run.get('likes', []) if l['user'].lower() == user.lower()]
        if existing_like:
            run['likes'] = [l for l in run['likes'] if l['user'].lower() != user.lower()]
            liked = False
        else:
            run.setdefault('likes', []).append(
                {'user': user, 'date': time.strftime('%Y-%m-%d', time.gmtime()), 'at': now_iso()})
            liked = True
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'liked': liked,
                            'likes': len(run['likes'])})
        rj_path = run_dir / 'run.json'
        rj_path.write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')}, indent=1))
        ensure_member(user)
        commit_push(f'{"Like" if liked else "Unlike"} {run_id}: by {user}\n\nVia: archivist',
                    paths=[rj_path, 'authors'])
        return True, (liked, run, run_id)

    @app.post('/api/like')
    def like():
        """Thumbs-up: everybody except the run's own authors, one per run.
        Works on any run, Imported included: it feeds tAr points (the giver's
        and every author's) and orders the Unclassified rankings.

        Who: any member except the run's authors
        Reads: form fields run, dry_run
        Answers: {ok, run, liked, likes}
        """
        like_form = request.form
        dry_run = like_form.get('dry_run') in ('1', 'true', 'yes')
        with lock:
            locked_result = _locked_like(dry_run, like_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        liked, run, run_id = locked_result[1]
        return jsonify({'ok': True, 'run': run_id, 'liked': liked, 'likes': len(run['likes'])})


    def _locked_verify(dry_run, verification_form):
        """Process the verify (pass or expert fail) request under the archive write lock."""
        auth_error = auth_precheck(verification_form)
        if auth_error:
            return auth_error
        if not dry_run:
            checkout_branch()
        act_error, run_dir, run, user = act_common(verification_form)
        if act_error:
            return act_error
        outcome = (verification_form.get('outcome') or 'pass').strip().lower()
        if outcome not in ('pass', 'fail'):
            return fail('outcome must be pass or fail')
        is_fail = outcome == 'fail'
        if (run.get('category') or {}).get('goal') == 'unclassified':
            return fail('Unclassified runs cannot be verified because no goal is defined; '
                        'they can be reproduced and liked')
        if not run.get('encodes'):
            return fail('this run has no encode linked; verification needs one to judge from')

        game_key = f'{run_dir.parent.parent.parent.name}/{run_dir.parent.parent.name}'
        is_expert = expert_covers(user, game_key)
        notes = (verification_form.get('notes') or '').strip()
        if len(notes) > ACT_NOTES_MAX:
            return fail(f'notes exceed {ACT_NOTES_MAX} characters')
        has_live_fail = any(not a.get('invalidated') and a.get('failed')
                            for a in run.get('verifications', []))
        today = time.strftime('%Y-%m-%d', time.gmtime())
        stamp = now_iso()

        if is_fail:
            if not is_expert:
                return fail('only a covering expert may mark a run unverified', 403)
            if has_live_fail:
                return fail('this run is already marked unverified')
            if len(notes) < 2:
                return fail('marking a run unverified requires a public reason (at least 2 characters)')
            # Void any existing live passing verifications in the same logged act.
            inv_reason = f'marked unverified: {notes}'[:500]
            for a in run.get('verifications', []):
                if not a.get('invalidated') and not a.get('failed'):
                    a['invalidated'] = {'by': user, 'date': today, 'at': stamp,
                                        'reason': inv_reason}
            entry = {'user': user, 'date': today, 'at': stamp,
                     'expert': True, 'failed': True, 'notes': notes}
        else:
            if has_live_fail:
                if is_expert:
                    return fail('this run is marked unverified; invalidate the failed '
                                'verification in the Expert menu first (or edit the encode '
                                'or category) before verifying it')
                return fail('this run was marked unverified by an expert and cannot be '
                            'verified until that ruling is cleared or the run is updated', 403)
            if any(a['user'].lower() == user.lower()
                   and not a.get('failed')
                   and (not a.get('invalidated') or a['invalidated'].get('cause') != 'edit')
                   for a in run.get('verifications', [])):
                return fail('you have already verified this run; one verification per member')
            entry = {'user': user, 'date': today, 'at': stamp}
            if is_expert:
                entry['expert'] = True
            if notes:
                entry['notes'] = notes

        was_verified = (run.get('status') or {}).get('verified', 'none') in (
            'provisional', 'confirmed', 'imported')
        run.setdefault('verifications', []).append(entry)
        sync_status(run)
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'would_record': entry,
                            'status': run['status']})

        rj_path = run_dir / 'run.json'
        rj_path.write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')}, indent=1))
        ensure_member(user)
        if is_fail:
            commit_push(f'Unverify {run["id"]}: by expert {user}\n\nReason: {notes}\nVia: archivist',
                        paths=[rj_path, 'authors'])
        else:
            commit_push(f'Verify {run["id"]}: by {user}\n\nVia: archivist',
                        paths=[rj_path, 'authors'])
        return True, (run, user, was_verified, outcome, notes)

    @app.post('/api/verify')
    def verify():
        """Verify a run's goal from its encode, the ranking gate, or (for a
        covering expert) mark the run unverified when verification fails.

        A non-author member may pass an encoded run with a defined goal;
        expert scope is stamped at the time of the act. A covering expert may
        pass outcome=fail with a public reason in notes to mark a pending or
        verified run unverified. Reads run, notes, outcome (pass|fail),
        dry_run. Answers status and verifications, or a dry-run preview.
        """
        verification_form = request.form
        dry_run = verification_form.get('dry_run') in ('1', 'true', 'yes')
        with lock:
            locked_result = _locked_verify(dry_run, verification_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        run, user, was_verified, outcome, notes = locked_result[1]
        topic = (run.get('forum') or {}).get('topicId')
        if outcome == 'fail':
            notify_discord(f'\u2717 **{member_md(user)}** marked '
                           + movie_md(run) + ' unverified' + in_category(run)
                           + f': {notes[:200]}',
                           wait_for=f'{SITE_URL}/runs/{run["id"]}/')
            if topic:
                threading.Thread(target=note_in_topic, daemon=True, args=(
                    topic, f'This run has been marked **unverified** by {user}: {notes}\n\n'
                           f'The [run page]({SITE_URL}/runs/{run["id"]}/) '
                           f'always shows where it stands.')).start()
        else:
            # every act is about a run in a category, and the category closes the
            # line: "verified [PS2] Athens 2004 by toca, Pole Vault" says what
            # was judged, and the reproduction notice says the same
            notify_discord(f'\u2713 **{member_md(user)}** verified '
                           + movie_md(run) + in_category(run),
                           wait_for=f'{SITE_URL}/runs/{run["id"]}/')
            # the run's topic opened saying it awaited verification; it hears,
            # in a new post, the moment that stops being true (#121)
            if topic and not was_verified:
                threading.Thread(target=note_in_topic, daemon=True, args=(
                    topic, f'This run is now **verified**: {user} judged its goal met '
                           f'from the encode. The [run page]({SITE_URL}/runs/{run["id"]}/) '
                           f'always shows where it stands.')).start()
        return jsonify({'ok': True, 'run': run['id'], 'status': run['status'],
                        'outcome': outcome,
                        'verifications': len([a for a in run['verifications'] if not a.get('invalidated')])})


    def _locked_withdraw(dry_run, withdrawal_form):
        """Process the withdraw request under the archive write lock."""
        auth_error = auth_precheck(withdrawal_form)
        if auth_error:
            return auth_error
        if not dry_run:
            checkout_branch()
        user, error = request_identity(withdrawal_form)
        if error:
            return error
        run_id = (withdrawal_form.get('run') or '').strip()
        run_dir = find_run(run_id) if re.fullmatch(r'M[0-9]+', run_id) else None
        if not run_dir:
            return fail(f'unknown run {run_id}', 404)
        run = json.loads((run_dir / 'run.json').read_text())
        is_author = current_name(user).lower() in run_authors_now(run)
        if not is_author:
            return fail("withdrawing is the author's own voluntary act; an expert "
                        "who must remove a run deletes it instead", 403)
        if run.get('withdrawn'):
            return fail(f'{run_id} is already withdrawn')
        reason = (withdrawal_form.get('reason') or '').strip()
        if not reason:
            return fail('a withdrawal must state its reason; it is shown in the open')
        if len(reason) > ACT_NOTES_MAX:
            return fail(f'reason exceeds {ACT_NOTES_MAX} characters')

        run['withdrawn'] = {'by': user, 'date': time.strftime('%Y-%m-%d', time.gmtime()), 'at': now_iso(),
                          'reason': reason, 'role': 'author'}
        if dry_run:
            return jsonify({'ok': True, 'dry_run': True, 'would_withdraw': run['withdrawn']})
        rj_path = run_dir / 'run.json'
        rj_path.write_text(json.dumps(
            {k: v for k, v in run.items() if not k.startswith('_')}, indent=1))
        ensure_member(user)
        commit_push(f'Withdraw {run_id}: by {user}\n\nReason: {reason}\nVia: archivist',
                    paths=[rj_path, 'authors'])
        return True, (run, run_id)

    @app.post('/api/withdraw')
    def withdraw():
        """Take a run out of the listings.

        Withdrawing is a voluntary act: only the run's own authors may do it (an
        expert who must remove a run deletes it, on the record). Nothing is
        erased: the record, the movie file and the reason stay in the archive,
        because the principles forbid erasing a contribution (1.2, 2.8.2). The
        site stops listing it and says why.

        Who: one of the run's authors
        Reads: form fields run, reason, dry_run
        Answers: {ok, run, withdrawn}
        """
        withdrawal_form = request.form
        dry_run = withdrawal_form.get('dry_run') in ('1', 'true', 'yes')
        refresh_archive()
        with lock:
            locked_result = _locked_withdraw(dry_run, withdrawal_form)
        if not (isinstance(locked_result, tuple) and len(locked_result) == 2
                and locked_result[0] is True):
            return locked_result
        run, run_id = locked_result[1]
        return jsonify({'ok': True, 'run': run_id, 'withdrawn': run['withdrawn']})
