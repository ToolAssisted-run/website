#!/usr/bin/env python3
"""Negative tests for the archive validator.

validate.py is the only thing standing between a malformed commit and the
permanent record, and until now every test only ever asserted that a GOOD
archive passes — a validator with all its rules deleted would have been just
as green. Here each rule gets exactly one mutation of a known-good archive,
and must reject it with its own message (so an unrelated error cannot make a
case pass by accident).

Hermetic: everything happens inside a temp dir; the real archive is only ever
read (validate.py and schema/ are copied out of it).

Usage: tests/test_validate.py [real_archive_dir]
"""
import hashlib
import io
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

if len(sys.argv) > 1:
    REAL_ARCHIVE = pathlib.Path(sys.argv[1])
elif (pathlib.Path.home() / 'ToolAssisted-archive').exists():
    REAL_ARCHIVE = pathlib.Path.home() / 'ToolAssisted-archive'
elif (pathlib.Path.home() / '~' / 'ToolAssisted-archive').exists():
    REAL_ARCHIVE = pathlib.Path.home() / '~' / 'ToolAssisted-archive'
else:
    REAL_ARCHIVE = pathlib.Path.home() / 'ToolAssisted-archive'
PNG = mkarchive.PNG
ROM_SHA1 = hashlib.sha1(b'romlike bytes').hexdigest()

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))
    if not cond:
        failures.append(name)


def baseline(root):
    """A valid archive: one plain run, one fully-verified run with rosters and
    a closed case, one unclassified run, one run carrying attachments."""
    mkarchive.make_archive(root, [
        mkarchive.run_spec('M900201', frames=6000, authors=['Ada']),
        mkarchive.run_spec(
            'M900202', frames=5000, authors=['Bo'],
            status={'reproduced': 'community', 'verified': 'provisional'},
            reproductions=[{'user': 'Rep', 'date': '2026-03-01'}],
            verifications=[{'user': 'Ver', 'date': '2026-03-02'},
                           {'user': 'Ver2', 'date': '2026-03-03'}],
            likes=[{'user': 'Fan', 'date': '2026-03-04'}],
            comments=[{'user': 'Fan', 'date': '2026-03-05', 'at': '2026-03-05T10:00:00Z', 'post': 2}],
            cases=[{'id': 1, 'openedBy': 'Skeptic', 'date': '2026-03-05',
                    'reason': 'Closed case fixture.',
                    'verifiers': ['Ver', 'Ver2'],
                    'reaffirmations': [{'user': 'Ver', 'date': '2026-03-06', 'reaffirm': True},
                                       {'user': 'Ver2', 'date': '2026-03-06', 'reaffirm': True}],
                    'status': 'closed'}],
            reports=[{'id': 1, 'kind': 'spam-malicious', 'by': 'Fan',
                      'date': '2026-03-07', 'details': 'x', 'status': 'open'}]),
        mkarchive.run_spec('M900203', goal='unclassified', frames=900, authors=['Cy'],
                           goalDescription='A playaround.'),
        mkarchive.run_spec('M900204', frames=4000, authors=['Dee'],
                           attachments=[{'file': 'attachments/config.txt', 'role': 'config'},
                                        {'file': 'attachments/card.ps2', 'role': 'save'},
                                        {'file': 'attachments/saves.zip', 'role': 'save'}],
                           contract={'emulator': 'BizHawk 2.11',
                                     'rom': {'name': 'Game (U).nes', 'sha1': ROM_SHA1}}),
    ])
    att = root / 'games/nes/testgame/runs/M900204/attachments'
    att.mkdir(parents=True, exist_ok=True)
    (att / 'config.txt').write_text('key = value\n')
    # a save file and a zip of save files: the baseline being valid proves
    # both are accepted
    (att / 'card.ps2').write_bytes(b'Sony PS2 Memory Card Format ' + b'\0' * 1000)
    (att / 'saves.zip').write_bytes(zip_of({'game.sav': b'\1' * 512, 'sub/slot.srm': b'\2' * 64}))
    # an alternate encode beside the verification encode, with the title, the
    # description and the selector thumbnail it may carry, marked main: the
    # baseline being valid is the proof that a well-formed one is accepted
    alt_run = root / 'games/nes/testgame/runs/M900204'
    alt_doc = json.loads((alt_run / 'run.json').read_text())
    alt_doc['encodes'] = alt_doc['encodes'][:1] + [
        {'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=altALTalt01',
         'title': 'Commentary', 'description': 'The author talks it through.',
         'thumbnail': ALT_THUMB, 'main': True},
        # an imported run's second encode: a bare link, as it always was
        {'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=altALTalt02'}]
    (alt_run / 'run.json').write_text(json.dumps(alt_doc, indent=1) + '\n')
    (alt_run / ALT_THUMB).write_bytes(b'\x89PNG\r\n\x1a\n' + b'\0' * 50)
    # the validator lives beside the data it checks
    shutil.copy2(REAL_ARCHIVE / 'validate.py', root / 'validate.py')
    shutil.copytree(REAL_ARCHIVE / 'schema', root / 'schema', dirs_exist_ok=True)
    return root


def zip_of(files, method=zipfile.ZIP_DEFLATED):
    """A zip held in memory: name -> bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', method) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def run_validate(root):
    r = subprocess.run([sys.executable, str(root / 'validate.py')],
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def rj(root, rid, game='nes/testgame'):
    return root / 'games' / game / 'runs' / rid / 'run.json'


def edit(root, rid, fn, game='nes/testgame'):
    p = rj(root, rid, game)
    d = json.loads(p.read_text())
    fn(d)
    p.write_text(json.dumps(d, indent=1) + '\n')


def rdir(root, rid, game='nes/testgame'):
    return root / 'games' / game / 'runs' / rid


ALT_THUMB = 'alt-0123456789ab.png'


def alt_edit(root, fn):
    """Change the fixture's titled alternate encode (M900204, the second encode)."""
    edit(root, 'M900204', lambda d: fn(d['encodes'][1]))


# ---------------------------------------------------------------- mutations
def m_alt_thumb_missing(root):
    (rdir(root, 'M900204') / ALT_THUMB).unlink()

def m_alt_thumb_not_an_image(root):
    (rdir(root, 'M900204') / ALT_THUMB).write_bytes(b'<svg onload=alert(1)>')

def m_alt_thumb_too_big(root):
    (rdir(root, 'M900204') / ALT_THUMB).write_bytes(b'\x89PNG\r\n\x1a\n' + b'\0' * (300 * 1024))

def m_alt_thumb_elsewhere(root):
    alt_edit(root, lambda e: e.update(thumbnail='../M900201/thumb.png'))

def m_alt_thumb_undeclared(root):
    (rdir(root, 'M900204') / 'alt-ffffffffffff.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'\0' * 50)

def m_alt_title_too_long(root):
    alt_edit(root, lambda e: e.update(title='T' * 61))

def m_alt_description_too_long(root):
    alt_edit(root, lambda e: e.update(description='d' * 301))

def m_verification_encode_titled(root):
    edit(root, 'M900204', lambda d: d['encodes'][0].update(title='The main one'))

def m_verification_encode_marked_main(root):
    edit(root, 'M900204', lambda d: d['encodes'][0].update(main=True))

def m_main_mark_not_true(root):
    alt_edit(root, lambda e: e.update(main='yes'))

def m_two_alternates_main(root):
    def both(d):
        d['encodes'][2].update(title='Second', thumbnail='alt-fedcba987654.png', main=True)
    edit(root, 'M900204', both)
    (rdir(root, 'M900204') / 'alt-fedcba987654.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'\0' * 50)

def m_main_alternate_without_thumbnail(root):
    def move(d):
        d['encodes'][1].pop('main')
        d['encodes'][2]['main'] = True
    edit(root, 'M900204', move)

def m_too_many_alternates(root):
    edit(root, 'M900204', lambda d: d['encodes'].extend(
        {'kind': 'youtube', 'url': f'https://www.youtube.com/watch?v=extraALT0{n:02d}',
         'title': f'Extra {n}'} for n in range(5)))

def m_stray_file(root):
    (root / 'games/nes/testgame/runs/stray.txt').write_text('x')

def m_missing_runjson(root):
    rj(root, 'M900201').unlink()

def m_id_mismatch(root):
    edit(root, 'M900201', lambda d: d.update(id='M999999'))

def m_unknown_category(root):
    edit(root, 'M900201', lambda d: d.update(category={'goal': 'no-such-goal'}))

def m_sub_required(root):
    # the option grows subcategories; the run names none
    cp = root / 'games/nes/testgame/categories.json'
    d = json.loads(cp.read_text())
    opt = next(o for o in d['dimensions'][0]['options'] if o['key'] == 'fastest')
    opt['subcategories'] = [{'key': 'any', 'label': 'any%'}]
    cp.write_text(json.dumps(d, indent=1) + '\n')

def m_sub_unknown(root):
    m_sub_required(root)
    edit(root, 'M900201', lambda d: d['category'].update(sub='nope'))

def m_sub_without_subs(root):
    edit(root, 'M900201', lambda d: d['category'].update(sub='any'))

def m_uncl_no_description(root):
    edit(root, 'M900203', lambda d: d.pop('goalDescription'))

def m_uncl_verified(root):
    edit(root, 'M900203', lambda d: d.update(
        verifications=[{'user': 'Ver', 'date': '2026-03-01'}],
        status={'reproduced': 'none', 'verified': 'provisional'}))

def m_movie_missing(root):
    (rdir(root, 'M900201') / 'M900201.bk2').unlink()

def m_movie_too_big(root):
    (rdir(root, 'M900201') / 'M900201.bk2').write_bytes(b'\0' * (101 * 1024 * 1024))

def m_notes_too_big(root):
    (rdir(root, 'M900201') / 'notes.md').write_text('x' * (1024 * 1024 + 10))

def m_thumb_missing(root):
    (rdir(root, 'M900201') / 'thumb.png').unlink()

def m_thumb_too_big(root):
    (rdir(root, 'M900201') / 'thumb.png').write_bytes(PNG + b'\0' * (256 * 1024))

def m_thumb_not_image(root):
    (rdir(root, 'M900201') / 'thumb.png').write_bytes(b'definitely not a png')

def m_attachment_missing(root):
    (rdir(root, 'M900204') / 'attachments/config.txt').unlink()

def m_attachment_too_big(root):
    (rdir(root, 'M900204') / 'attachments/config.txt').write_text('x' * (128 * 1024 + 10))

def m_attachment_not_utf8(root):
    (rdir(root, 'M900204') / 'attachments/config.txt').write_bytes(b'\xff\xfe\x00binary')

def m_attachment_bad_ext(root):
    p = rdir(root, 'M900204')
    (p / 'attachments/evil.exe').write_text('x')
    (p / 'attachments/config.txt').unlink()
    edit(root, 'M900204', lambda d: d.update(
        attachments=[{'file': 'attachments/evil.exe', 'role': 'x'}]))

def m_attachment_is_rom(root):
    (rdir(root, 'M900204') / 'attachments/config.txt').write_bytes(b'romlike bytes')

def m_attachments_total(root):
    p = rdir(root, 'M900204') / 'attachments'
    files = []
    for i in range(6):
        (p / f'big{i}.txt').write_text('x' * (100 * 1024))
        files.append({'file': f'attachments/big{i}.txt', 'role': 'x'})
    edit(root, 'M900204', lambda d: d.update(
        attachments=d['attachments'] + files))

def _att(root, name, data, rid='M900204'):
    """Add one declared attachment to a run."""
    (rdir(root, rid) / 'attachments' / name).write_bytes(data)
    edit(root, rid, lambda d: d.update(attachments=d['attachments']
         + [{'file': f'attachments/{name}', 'role': 'save'}]))

MIB = 1024 * 1024

def m_save_too_big(root):
    _att(root, 'huge.raw', b'\0' * (32 * MIB + 1))

def m_saves_total(root):
    for i in range(3):
        _att(root, f'card{i}.raw', b'\0' * (32 * MIB))

def m_save_zip_with_exe(root):
    _att(root, 'bad.zip', zip_of({'game.sav': b'x', 'run.exe': b'MZ'}))

def m_save_zip_bomb(root):
    # 48 MiB of zeros packs to about 50 KB
    _att(root, 'bomb.zip', zip_of({f'c{i}.raw': b'\0' * (32 * MIB) for i in range(3)}))

def m_save_zip_one_big_file(root):
    _att(root, 'bomb.zip', zip_of({'huge.raw': b'\0' * (200 * MIB)}))

def m_save_zip_many_entries(root):
    _att(root, 'many.zip', zip_of({f's{i}.sav': b'x' for i in range(65)}))

def m_zip_text_not_utf8(root):
    _att(root, 'scripts.zip', zip_of({'bad.lua': b'\xff\xfe\x00not utf8'}))

def m_zip_text_too_big(root):
    _att(root, 'scripts.zip', zip_of({'big.lua': b'a' * (128 * 1024 + 1)}))

def m_zip_text_total_exceeded(root):
    _att(root, 'scripts.zip', zip_of({f's{i}.lua': b'a' * (110 * 1024) for i in range(5)}))

def m_zip_text_combined_total(root):
    p = rdir(root, 'M900204') / 'attachments'
    extra = []
    for i in range(4):
        (p / f't{i}.txt').write_text('x' * (100 * 1024))
        extra.append({'file': f'attachments/t{i}.txt', 'role': 'x'})
    edit(root, 'M900204', lambda d: d.update(attachments=d['attachments'] + extra))
    _att(root, 'more.zip', zip_of({'s.lua': b'a' * (120 * 1024)}))

def m_zip_text_is_rom(root):
    _att(root, 'sneaky.zip', zip_of({'rom.lua': b'romlike bytes'}))

def m_zip_text_only_padded(root):
    # prepended bytes keep the central directory valid while bloating a text-only zip
    _att(root, 'padded.zip', b'\0' * (1024 * 1024 + 100) + zip_of({'ok.lua': b'print(1)\n'}))

def m_save_zip_traversal(root):
    _att(root, 'trav.zip', zip_of({'../../evil.sav': b'x'}))

def m_save_zip_absolute(root):
    _att(root, 'abs.zip', zip_of({'/etc/evil.sav': b'x'}))

def m_save_zip_not_a_zip(root):
    _att(root, 'fake.zip', b'this is not a zip file')

def m_save_zip_nested_zip(root):
    _att(root, 'nest.zip', zip_of({'inner.zip': zip_of({'a.sav': b'x'})}))

def m_save_zip_empty(root):
    _att(root, 'empty.zip', zip_of({}))

def m_save_7z_refused(root):
    _att(root, 'saves.7z', b'7z\xbc\xaf\x27\x1c' + b'\0' * 40)

def m_save_bin_refused(root):
    _att(root, 'card.bin', b'\0' * 100)

def m_self_reproduction(root):
    edit(root, 'M900202', lambda d: d.update(
        reproductions=[{'user': 'Bo', 'date': '2026-03-01',
                        'screenshot': 'reproductions/1-Rep.png'}]))

def m_duplicate_reproduction(root):
    edit(root, 'M900202', lambda d: d.update(
        reproductions=d['reproductions'] + [{'user': 'Rep', 'date': '2026-03-09',
                                             'screenshot': 'reproductions/1-Rep.png'}]))

def m_self_verification(root):
    edit(root, 'M900202', lambda d: d['verifications'].append(
        {'user': 'Bo', 'date': '2026-03-09'}))

def m_duplicate_verification(root):
    edit(root, 'M900202', lambda d: d['verifications'].append(
        {'user': 'Ver', 'date': '2026-03-09'}))

def m_screenshot_missing(root):
    (rdir(root, 'M900202') / 'reproductions/1-Rep.png').unlink()

def m_screenshot_too_big(root):
    (rdir(root, 'M900202') / 'reproductions/1-Rep.png').write_bytes(
        PNG + b'\0' * (512 * 1024))

def m_screenshot_bad_ext(root):
    p = rdir(root, 'M900202')
    (p / 'reproductions/1-Rep.bmp').write_bytes(PNG)
    (p / 'reproductions/1-Rep.png').unlink()
    edit(root, 'M900202', lambda d: d['reproductions'][0].update(
        screenshot='reproductions/1-Rep.bmp'))

def m_screenshot_not_image(root):
    (rdir(root, 'M900202') / 'reproductions/1-Rep.png').write_bytes(b'not an image')

def m_self_like(root):
    edit(root, 'M900202', lambda d: d['likes'].append({'user': 'Bo', 'date': '2026-03-09'}))

def m_duplicate_like(root):
    edit(root, 'M900202', lambda d: d['likes'].append({'user': 'Fan', 'date': '2026-03-09'}))

def m_self_comment(root):
    edit(root, 'M900202', lambda d: d['comments'].append({'user': 'Bo', 'date': '2026-03-09', 'post': 3}))

def m_duplicate_comment(root):
    edit(root, 'M900202', lambda d: d['comments'].append({'user': 'Fan', 'date': '2026-03-09', 'post': 3}))

def m_comment_by_nobody(root):
    edit(root, 'M900202', lambda d: d['comments'].append({'user': 'Ghost', 'date': '2026-03-09', 'post': 3}))

def m_comment_without_post(root):
    edit(root, 'M900202', lambda d: d['comments'].append({'user': 'Ver', 'date': '2026-03-09'}))

def m_editor_granted_after_retirement(root):
    rp = root / 'roles.json'
    doc = json.loads(rp.read_text())
    doc['events'].append({'user': 'Ada', 'role': 'editor', 'action': 'granted', 'by': 'Root',
                          'date': '2026-11-01', 'reason': 'the role is gone; this must fail'})
    rp.write_text(json.dumps(doc, indent=1) + '\n')

def m_editor_still_held(root):
    rp = root / 'roles.json'
    doc = json.loads(rp.read_text())
    doc['events'].append({'user': 'Ada', 'role': 'editor', 'action': 'granted', 'by': 'Root',
                          'date': '2026-09-01', 'reason': 'granted while the role existed, never ended'})
    rp.write_text(json.dumps(doc, indent=1) + '\n')

def m_system_creator_half_recorded(root):
    sp = root / 'systems.json'
    doc = json.loads(sp.read_text())
    doc['nes']['createdBy'] = 'Root'
    sp.write_text(json.dumps(doc, indent=1) + '\n')

def m_report_id_collision(root):
    edit(root, 'M900201', lambda d: d.update(reports=[
        {'id': 1, 'kind': 'other', 'by': 'Fan', 'date': '2026-03-09',
         'details': 'collides', 'status': 'open'}]))

def m_resolved_without_resolver(root):
    edit(root, 'M900202', lambda d: d['reports'][0].update(status='resolved'))

def m_duplicate_case_id(root):
    edit(root, 'M900202', lambda d: d['cases'].append(dict(d['cases'][0])))

def m_case_verifier_not_in_roster(root):
    edit(root, 'M900202', lambda d: d['cases'][0].update(
        verifiers=['Ver', 'Ver2', 'Ghost']))

def m_vote_outside_snapshot(root):
    edit(root, 'M900202', lambda d: d['cases'][0]['reaffirmations'].append(
        {'user': 'Outsider', 'date': '2026-03-09', 'reaffirm': True}))

def m_duplicate_vote(root):
    edit(root, 'M900202', lambda d: d['cases'][0]['reaffirmations'].append(
        {'user': 'Ver', 'date': '2026-03-09', 'reaffirm': True}))

def m_case_status_lies(root):
    edit(root, 'M900202', lambda d: d['cases'][0].update(status='open'))

def m_upheld_without_invalidation(root):
    def f(d):
        d['cases'][0]['reaffirmations'] = [
            {'user': 'Ver', 'date': '2026-03-06', 'reaffirm': False},
            {'user': 'Ver2', 'date': '2026-03-06', 'reaffirm': False}]
        d['cases'][0]['status'] = 'upheld'
    edit(root, 'M900202', f)

def m_status_reproduced_lies(root):
    edit(root, 'M900201', lambda d: d.update(
        status={'reproduced': 'community', 'verified': 'none'}))

def m_status_verified_lies(root):
    # claiming confirmed with no expert-stamped verification behind it
    edit(root, 'M900202', lambda d: d.update(
        status={'reproduced': 'community', 'verified': 'confirmed'}))

def m_undeclared_file(root):
    (rdir(root, 'M900201') / 'secret.bin').write_bytes(b'\0\1\2')

def m_schema_violation_run(root):
    edit(root, 'M900201', lambda d: d.update(thumbnail='picture.gif'))

def m_schema_violation_author(root):
    (root / 'authors' / 'ada.json').write_text(json.dumps({'username': 'Ada'}))

def m_missing_categories(root):
    (root / 'games/nes/testgame/categories.json').unlink()

def m_run_without_movie(root):
    edit(root, 'M900201', lambda d: d.pop('movie'))

def m_negative_frames(root):
    edit(root, 'M900201', lambda d: d['movie'].update(frames=-5))

def m_broken_json(root):
    rj(root, 'M900201').write_text('{ this is not json')

def _groups(root, doc):
    (root / 'groups.json').write_text(json.dumps(doc, indent=1))

def _experts(root, entries):
    """Grant each entry as a role event, which is where scopes live now."""
    events = [{'user': e['user'], 'role': 'expert', 'scope': e['scope'],
               'action': 'granted', 'by': 'founder', 'date': '2026-01-01',
               'reason': 'a fixture grant, long enough to pass'}
              for e in entries]
    (root / 'roles.json').write_text(json.dumps({'events': events}, indent=1))

def m_group_unknown_game(root):
    _groups(root, {'groups': [{'key': 'fam', 'title': 'Fam',
                               'games': ['nes/testgame', 'nes/ghost']}]})

def m_group_duplicate_key(root):
    _groups(root, {'groups': [{'key': 'fam', 'title': 'Fam', 'games': ['nes/testgame']},
                              {'key': 'fam', 'title': 'Other', 'games': []}]})

def m_founder_revoked(root):
    import json as _json
    f = root / 'roles.json'
    d = _json.loads(f.read_text())
    d['events'].append({'user': 'Root', 'role': 'founder', 'action': 'revoked',
                        'by': 'committee', 'date': '2026-03-01',
                        'reason': 'a coup, which the validator must refuse'})
    f.write_text(_json.dumps(d, indent=1))

def m_ratified_without_date(root):
    g = root / 'games' / 'nes' / 'testgame' / 'game.json'
    d = json.loads(g.read_text())
    d['ratifiedBy'] = 'SomeExpert'          # and no ratifiedAt: not an act
    g.write_text(json.dumps(d, indent=1))

def _former_keys(root, keys):
    g = root / 'games' / 'nes' / 'testgame' / 'game.json'
    d = json.loads(g.read_text())
    d['formerKeys'] = keys
    g.write_text(json.dumps(d, indent=1))

def m_former_key_is_a_game(root):
    _former_keys(root, ['nes/testgame'])      # a game's address today

def m_former_key_claimed_twice(root):
    other = root / 'games' / 'nes' / 'othergame'
    other.mkdir(parents=True)
    shutil.copy(root / 'games' / 'nes' / 'testgame' / 'categories.json', other)
    (other / 'game.json').write_text(json.dumps(
        {'title': 'Other Game', 'system': 'nes', 'formerKeys': ['nes/old-game']}, indent=1))
    _former_keys(root, ['nes/old-game'])

def m_former_key_bad_shape(root):
    _former_keys(root, ['Not An Address'])

def m_attested_without_expert(root):
    (root / 'authors' / 'ada.json').write_text(json.dumps(
        {'username': 'Ada', 'claimed': True, 'claimMethod': 'attested',
         'attestation': 'verified by a long enough method'}, indent=1))

def m_attested_without_method(root):
    (root / 'authors' / 'ada.json').write_text(json.dumps(
        {'username': 'Ada', 'claimed': True, 'claimMethod': 'attested',
         'attestedBy': 'Root', 'attestation': 'trust me'}, indent=1))

def m_attested_by_without_method_field(root):
    (root / 'authors' / 'ada.json').write_text(json.dumps(
        {'username': 'Ada', 'claimed': True, 'attestedBy': 'Root'}, indent=1))

def m_content_removed_but_movie_present(root):
    edit(root, 'M900201', lambda d: d.__setitem__('withdrawn', {
        'by': 'Root', 'date': '2026-08-17', 'role': 'expert',
        'reason': 'Imported without every author.', 'contentRemoved': True}))

def m_unclaimed_author_record(root):
    (root / 'authors' / 'ghost.json').write_text(json.dumps(
        {'username': 'Ghost', 'claimed': False}, indent=1))

def m_actor_without_member_record(root):
    (root / 'authors' / 'rep.json').unlink()

def m_group_reserved_key(root):
    _groups(root, {'groups': [{'key': 'unclassified', 'title': 'Fam',
                               'games': ['nes/testgame']}]})

def m_group_bad_key(root):
    _groups(root, {'groups': [{'key': 'Not A Key', 'title': 'Fam', 'games': []}]})

def m_scope_unknown_group(root):
    _experts(root, [{'user': 'Root', 'scope': 'group:nonexistent'}])

def m_scope_unknown_game(root):
    _experts(root, [{'user': 'Root', 'scope': 'nes/ghost'}])

def m_scope_unknown_system(root):
    _experts(root, [{'user': 'Root', 'scope': 'megadrive'}])


def _rename_rec(root, new_name, old_name):
    (root / 'authors' / f'{new_name.lower()}.json').write_text(json.dumps(
        {'username': new_name, 'claimed': True, 'claimedBy': old_name,
         'claimedAt': '2026-08-19', 'claimMethod': 'committee',
         'attestedBy': 'Root',
         'attestation': 'fixture: a name claim was approved'}, indent=1) + '\n')

def m_ghost_record(root):
    # 'Ada' keeps her record AND is claimed away: the approval must have
    # deleted the old record, so this state is an error
    _rename_rec(root, 'SecondAda', 'Ada')

def m_former_name_selfact(root):
    # Ada renamed to RenAda (old record gone), then likes her own run under
    # the new name: the credit under the former name is still hers
    (root / 'authors/ada.json').unlink()
    _rename_rec(root, 'RenAda', 'Ada')
    edit(root, 'M900201', lambda d: d.update(
        likes=[{'user': 'RenAda', 'date': '2026-03-08'}]))

CASES = [
    ('stray file in runs/', m_stray_file, 'stray file'),
    ('a run in a category with subcategories must name one', m_sub_required, 'has subcategories'),
    ('a subcategory the category does not define', m_sub_unknown, 'not one of them'),
    ('a subcategory where the category has none', m_sub_without_subs, 'has none'),
    ('a superseded name cannot keep its member record', m_ghost_record, 'superseded by'),
    ('self-acts resolve through renames', m_former_name_selfact, 'their own run'),
    ('missing run.json', m_missing_runjson, 'missing run.json'),
    ('run id must match its folder', m_id_mismatch, '!= folder name'),
    ('unknown category option', m_unknown_category, 'unknown category'),
    ('unclassified needs a goal description', m_uncl_no_description, 'goalDescription'),
    ('unclassified cannot be verified', m_uncl_verified, 'cannot hold a live verification'),
    ('declared movie must exist', m_movie_missing, 'declared movie'),
    ('movie size cap', m_movie_too_big, 'movie exceeds'),
    ('notes size cap', m_notes_too_big, 'notes.md exceeds'),
    ('declared thumbnail must exist', m_thumb_missing, 'declared thumbnail'),
    ('thumbnail size cap', m_thumb_too_big, 'thumbnail exceeds'),
    ('thumbnail must be a real image', m_thumb_not_image, 'not a real'),
    ('declared attachment must exist', m_attachment_missing, 'declared attachment'),
    ('attachment size cap', m_attachment_too_big, 'attachment'),
    ('attachment must be UTF-8', m_attachment_not_utf8, 'not valid UTF-8'),
    ('attachment extension allowlist', m_attachment_bad_ext, 'extension not allowed'),
    ('attachment may not be the ROM', m_attachment_is_rom, 'matches the declared ROM hash'),
    ('attachments total cap', m_attachments_total, 'text attachments exceed'),
    ('a save file has its own size cap', m_save_too_big, 'save file'),
    ('save files have a total cap per run', m_saves_total, 'save files exceed'),
    ('a zip attachment may not hold unallowlisted files', m_save_zip_with_exe, 'not an allowed text or save file type'),
    ('a zip attachment unpacking saves past the total is refused', m_save_zip_bomb, 'more than 64 MiB unpacked'),
    ('a zip attachment holding one huge save is refused', m_save_zip_one_big_file, 'over 32 MiB'),
    ('a zip attachment has an entry cap', m_save_zip_many_entries, 'more than 64 files'),
    ('a zip attachment may not climb out of its folder', m_save_zip_traversal, 'unsafe name'),
    ('a zip attachment may not hold an absolute name', m_save_zip_absolute, 'unsafe name'),
    ('a .zip must be a zip', m_save_zip_not_a_zip, 'not a readable zip'),
    ('a zip attachment may not hold another zip', m_save_zip_nested_zip, 'not an allowed text or save file type'),
    ('a zip attachment may not be empty', m_save_zip_empty, 'holds no files'),
    ('a zip text entry must be valid UTF-8', m_zip_text_not_utf8, 'not valid UTF-8'),
    ('a zip text entry has a per-file size cap', m_zip_text_too_big, 'over 128 KB'),
    ('a zip text total is capped at 512 KB', m_zip_text_total_exceeded, '512 KB'),
    ('zip text counts toward the run text total', m_zip_text_combined_total, 'text attachments exceed'),
    ('a zip text entry may not match the ROM hash', m_zip_text_is_rom, 'matches the declared ROM hash'),
    ('a text-only zip cannot be padded past 1 MiB', m_zip_text_only_padded, 'exceeds 1 MiB'),
    ('.7z is not accepted', m_save_7z_refused, 'extension not allowed'),
    ('.bin is not a save file type', m_save_bin_refused, 'extension not allowed'),
    ('no self-reproduction', m_self_reproduction, 'reproduction by'),
    ('no duplicate reproduction', m_duplicate_reproduction, 'duplicate reproduction'),
    ('no self-verification', m_self_verification, 'verification by'),
    ('no duplicate verification', m_duplicate_verification, 'duplicate verification'),
    ('declared screenshot must exist', m_screenshot_missing, 'declared screenshot'),
    ('screenshot size cap', m_screenshot_too_big, 'screenshot'),
    ('screenshot extension allowlist', m_screenshot_bad_ext, 'extension not allowed'),
    ('screenshot must be a real image', m_screenshot_not_image, 'not a real'),
    ('no self-like', m_self_like, 'cannot like their own run'),
    ('no duplicate like', m_duplicate_like, 'duplicate like'),
    ('an author is not a commenter on their own run', m_self_comment, 'not listed as commenters'),
    ('one comment pointer per member', m_duplicate_comment, 'duplicate comment'),
    ('a commenter is a member', m_comment_by_nobody, 'no member record'),
    ('a comment pointer names its post', m_comment_without_post, 'post'),
    ('a system creator comes with the date', m_system_creator_half_recorded, 'createdBy and createdAt out of step'),
    ('the Editor role is not granted any more', m_editor_granted_after_retirement, 'not granted any more'),
    ('nobody holds the retired Editor role', m_editor_still_held, 'a revocation event ends it'),
    ('report ids are globally unique', m_report_id_collision, 'collides'),
    ('resolved report needs a resolver', m_resolved_without_resolver, 'resolvedBy'),
    ('no duplicate case id', m_duplicate_case_id, 'duplicate case id'),
    ('case verifiers come from the roster', m_case_verifier_not_in_roster,
     'not in the verifications roster'),
    ('only the snapshot may vote', m_vote_outside_snapshot, 'snapshot may vote'),
    ('no duplicate vote', m_duplicate_vote, 'duplicate vote'),
    ('case status cannot lie', m_case_status_lies, 'votes derive'),
    ('upheld case invalidates its verifications', m_upheld_without_invalidation,
     'not invalidated'),
    ('status.reproduced cannot lie', m_status_reproduced_lies, 'status.reproduced'),
    ('status.verified cannot lie', m_status_verified_lies, 'status.verified'),
    ('no undeclared files', m_undeclared_file, 'undeclared file'),
    ("an alternate encode's thumbnail that is not there", m_alt_thumb_missing,
     'alternate encode thumbnail'),
    ("an alternate encode's thumbnail that is no image", m_alt_thumb_not_an_image,
     'is not a real'),
    ("an alternate encode's thumbnail over the cap", m_alt_thumb_too_big, 'exceeds'),
    ("an alternate encode's thumbnail outside the run", m_alt_thumb_elsewhere,
     'thumbnail'),
    ('a thumbnail no alternate encode declares', m_alt_thumb_undeclared, 'undeclared file'),
    ("an alternate encode's title over 60", m_alt_title_too_long, 'title'),
    ("an alternate encode's description over 300", m_alt_description_too_long, 'description'),
    ('a verification encode that carries a title', m_verification_encode_titled,
     'first encode is the verification encode'),
    ('a verification encode marked main', m_verification_encode_marked_main,
     'first encode is the verification encode'),
    ('a main mark that is not true', m_main_mark_not_true, 'true or absent'),
    ('two alternates marked main', m_two_alternates_main, 'at most is marked main'),
    ('an alternate marked main with no thumbnail', m_main_alternate_without_thumbnail,
     'marked main has no thumbnail'),
    ('more alternate encodes than a run takes', m_too_many_alternates, 'alternate encodes at most'),
    ('run schema enforced', m_schema_violation_run, 'schema violation'),
    ('author schema enforced', m_schema_violation_author, 'schema violation'),
    ('missing categories.json is reported', m_missing_categories, 'categories.json'),
    ('run without movie is reported', m_run_without_movie, 'movie.file'),
    ('negative frame counts', m_negative_frames, 'schema violation'),
    ('unparseable run.json is reported', m_broken_json, 'not valid JSON'),
    ('a group cannot list a game that is not here', m_group_unknown_game,
     'not a game in this archive'),
    ('group keys are unique', m_group_duplicate_key, 'duplicate group key'),
    ('group key shape enforced', m_group_bad_key, 'schema violation'),
    ('the unclassified key is reserved', m_group_reserved_key, 'is reserved'),
    ('a content-removed withdrawal that kept its movie',
     m_content_removed_but_movie_present, 'still here'),
    ('a revoked founder role', m_founder_revoked, 'permanent'),
    ('a former address that is a game today', m_former_key_is_a_game, 'address today'),
    ('a former address two games claim', m_former_key_claimed_twice, 'also claimed by'),
    ('a former address of the wrong shape', m_former_key_bad_shape, 'schema violation'),
    ('a ratification with no date on it', m_ratified_without_date,
     'ratifiedBy and ratifiedAt go together'),
    ('an attestation with no expert behind it', m_attested_without_expert,
     'without the expert'),
    ('an attestation with no stated method', m_attested_without_method,
     'without a public method'),
    ('attestedBy without the matching method', m_attested_by_without_method_field,
     'claimMethod is neither'),
    ('an author record that is not a member', m_unclaimed_author_record,
     'records exist only for members'),
    ('an act by somebody with no member record', m_actor_without_member_record,
     'no member record'),
    ('expert scope over an unknown group', m_scope_unknown_group, 'no such group'),
    ('expert scope over an unknown game', m_scope_unknown_game,
     'not a game in this archive'),
    ('expert scope over an unknown system', m_scope_unknown_system,
     'not a system in systems.json'),
]


def main():
    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)
        base = baseline(td / 'base')
        code, out = run_validate(base)
        ck('baseline archive is valid', code == 0, out[-400:])
        if code:
            print(out[-2000:])
            print('---', len(failures), 'failures')
            sys.exit(1)

        import os
        from concurrent.futures import ThreadPoolExecutor

        def execute_case(item):
            i, (name, mutate, expect) = item
            work = td / f'case{i}'
            shutil.copytree(base, work)
            try:
                mutate(work)
                code, out = run_validate(work)
                ok = code == 1 and expect in out
                return name, ok, f'exit={code} expected {expect!r} in output; got: {out.strip()[-200:]}'
            finally:
                shutil.rmtree(work, ignore_errors=True)

        max_workers = min(8, os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            results = list(ex.map(execute_case, enumerate(CASES)))

        for name, ok, detail in results:
            ck(f'rejects: {name}', ok, detail)

        # the sizes the caps were chosen for are accepted exactly: a standard
        # PS2 card (8,650,752 bytes), a 16 MB PS2 card (17,301,504), a GameCube card of 16 MiB, and a zip of a card
        work = td / 'cards-ok'
        shutil.copytree(base, work)
        _att(work, 'Bujingai.ps2', b'\0' * 8650752)
        _att(work, 'gc.raw', b'\0' * (16 * MIB))
        _att(work, 'big.ps2', b'\0' * 17301504)
        code, out = run_validate(work)
        ck('a PS2 card, a 17,301,504-byte PS2 card and a 16 MiB GameCube card are accepted', code == 0, out.strip()[-300:])
        shutil.rmtree(work)
        work = td / 'zipcard-ok'
        shutil.copytree(base, work)
        _att(work, 'both.zip', zip_of({'Bujingai.ps2': b'\0' * 8650752}))
        code, out = run_validate(work)
        ck('a zip holding a PS2 card is accepted', code == 0, out.strip()[-300:])
        shutil.rmtree(work)

        work = td / 'ziplua-ok'
        shutil.copytree(base, work)
        _att(work, 'scripts.zip', zip_of({
            'ss_combined.lua': b'-- main script\nrequire("lib/helper")\n',
            'lib/helper.lua': b'return { ok = true }\n',
            'README.txt': b'Run ss_combined.lua\n',
        }))
        code, out = run_validate(work)
        ck('a zip holding .lua scripts and a README is accepted', code == 0, out.strip()[-300:])
        shutil.rmtree(work)

        work = td / 'zipmix-ok'
        shutil.copytree(base, work)
        _att(work, 'bundle.zip', zip_of({
            **{f's{i}.lua': b'-- ok\n' for i in range(63)},
            'start.sav': b'\x00' * 1024,
        }))
        code, out = run_validate(work)
        ck('a zip holding 64 mixed text and save files is accepted', code == 0, out.strip()[-300:])
        shutil.rmtree(work)

        # an act recorded under a name later renamed away is still a member's
        # act: the record moved, the person did not
        work = td / 'renamed-ok'
        shutil.copytree(base, work)
        (work / 'authors/dee.json').unlink()
        _rename_rec(work, 'NewDee', 'Dee')
        edit(work, 'M900201', lambda d: d.update(
            likes=[{'user': 'Dee', 'date': '2026-03-08'}]))
        code, out = run_validate(work)
        ck('an act under a former name belongs to the member it became',
           code == 0, out.strip()[-300:])
        shutil.rmtree(work)

        # a missing dependency must fail loudly, not silently skip schema checks
        work = td / 'nodep'
        shutil.copytree(base, work)
        stub = work / 'stub'
        stub.mkdir()
        (stub / 'jsonschema.py').write_text('raise ImportError("simulated absence")\n')
        nodep_env = dict(os.environ)
        nodep_env['PYTHONPATH'] = str(stub)
        if os.name != 'nt':
            nodep_env['PATH'] = '/usr/bin:/bin'
        r = subprocess.run([sys.executable, str(work / 'validate.py')],
                           capture_output=True, text=True, env=nodep_env)
        ck('missing jsonschema fails loudly', r.returncode != 0
           and 'jsonschema' in (r.stdout + r.stderr), (r.stdout + r.stderr)[-200:])

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
