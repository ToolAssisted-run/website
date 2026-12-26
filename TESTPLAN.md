# Test plan

Snapshot of the hermetic test suites wired into the CI gate
(`.github/workflows/deploy.yml`). Every push to `main` runs the suites
covering what changed, and a failure blocks both `sync-vps` and the
GitHub Pages standby deploy.

## Ground rules (unbreakable)

- **Hermetic, always**: work on temp copies of the archive, push only to
  scratch LOCAL bare remotes, mock every external service (YouTube, tasvideos,
  the forum) with a local HTTP server. The CI test job holds no FTP or push
  credentials.
- Tests never touch real archive data and never push to any GitHub repository.
- Member-authored content is read-only, including in fixtures derived from it.

## The suites

| Suite | Guards |
|---|---|
| `tests/test_generator.py` | page rendering per run state, act zones, imported panels, redirects, corrupt visits, chunked sitemaps |
| `tests/test_incremental_build.py` | warm worker and cross-build cache parity against cold builds |
| `tests/test_output.py` | output invariants across synthetic and real archives (below) |
| `tests/test_validate.py` | one negative case per archive validator rule |
| `tests/test_movieparse.py` | parser fixtures, fuzz, confusion, bombs, the unpack cap |
| `tests/test_derivation.py` | status/ranking, points, stars, history, news, archivist/validator case parity |
| `tests/test_markup.py` | notes and rules language renderer (CommonMark, spans, directives, refs, safety) |
| `tests/test_notes_upgrade.py` | upgrade of older-dialect notes on edit and per-run format flags |
| `tests/test_wikitext.py` | legacy wikitext dialect renderer for un-upgraded imported notes |
| `tests/test_preview_parity.py` | server vs client markup preview parity |
| `tests/test_blurhash.py` | blurhash encoding parity and thumbnail placeholders |
| `tests/test_bskyfeed.py` | Bluesky feed fetching, filtering, and graceful degradation |
| `tests/test_providers.py` | video platform parsing, refusals, thumbnails, Niconico intake |
| `tests/test_appjs_runtime.py` | client runtime (`app.js` and `page-*.js` modules) executed in Node against real page DOM |
| `tests/test_layout.py` | real Chrome box-model measurements across desktop, tablet, and 360px phone viewports |
| `tests/test_deploy_script.py` | VPS deploy script, systemd unit, nginx vhosts, backups, health monitor, and CI workflow guards |
| `tests/test_security.py` | CSRF, sessions, SSO, traversal, magic bytes, scopes, size caps, batch edits, non-finite metrics |
| `tests/test_robustness.py` | git recovery, concurrency, rollback, notification retries, JSON error answers |
| `tests/test_archivist.py` | the whole community loop end to end against a scratch bare remote |

`tests/mkarchive.py` builds a minimal, fully-controlled archive; the suites
that assert exact numbers or "nothing anywhere contains X" use it so real
member content cannot drown the signal.

**Tier 1 — output invariants**: no dead internal links (actual HTML attributes,
including row targets; JavaScript-generated Browse links are checked after
rendering) · every page is
`folder/index.html` · `.htaccess` shipped · assets resolve · cache-busting
token on every page · hostile author names and notes escaped · malformed markup
still balanced · `[M#]` resolution (known and unknown) · content-warning chips
and the 18+ gate · report anchors · `node --check` (as an ES module) on every
emitted client script, `app.js` and each `page-*.js` alike ·
server/client element contract · zero em dashes or "Legacy" in generated
chrome · every inline page script parses under `node --check` too (the
markup-embedded ones, distinct from the module files above) · game groups
(a page only for a group holding more than one game here, never a link to a
group that has no page, hostile group title escaped, withdrawn runs absent,
group-scoped experts named) · the three
views of the Games page (all three offered, exactly one visible without
javascript, one card per group whose thumbnail is a collage of
distinct games, no game links inside it, one list row per game, every game page
carrying a group line, and an Unclassified card and page holding exactly the
games no group claimed).

**Tier 2 — derivation**: the full (reproductions × verifications ×
invalidated × imported × unclassified) matrix mapped to ranked/pending/history
· exact tAr points per source (authorship, curation with the neglect
escalator and its caps, stars and comments given and received, creations;
points kept through invalidations) · star sums per game and system · supersession by author
set with frame deltas · author news across co-authors · exhaustive parity
between the archivist's and the validator's case resolution.

**Tier 3 — validator negatives**: 53 mutations of a known-good archive, each
asserting exit 1 *with that rule's own message*, plus a check that a missing
`jsonschema` fails loudly instead of skipping every schema check. Meta-tested
by gutting rules and confirming the suite goes red.

**Tier 4 — parsers**: byte-exact fixtures for 24 of 25 formats (lmp is a
heuristic cascade the fuzz layer covers instead) asserting frames, rerecords,
system and start type · fuzz over empty, tiny, random, truncated and
trailing-garbage input, asserting `parse()` never raises and never reports
negative frames · wrong-extension confusion · a compression bomb · the
unpack cap: each kind of read refused past its limit (50 MB whole, 1 GB
counted, 10,000 tar entries) with the file named, a header of exactly 50 MB
still read, and input logs counted in pieces equal to counting whole lines.

**Video platforms**: every URL shape each platform hands out, parsed to the
same id · refusals, above all a hostile URL that merely CONTAINS a platform
URL and a lookalike host · embeds are https player URLs · thumbnails via
direct template, via XML API and via JSON API (protocol-relative included) ·
an answer that is not an image, is oversized, or is a `javascript:` URL is
refused · a Niconico submission accepted end to end by the archivist.

**Tier 5 — security**: CSRF matrix over all cookie-authed endpoints ×
{evil, ours, forum, no origin} · forged, expired, truncated and non-numeric
session tokens · SSO bad signature, unknown nonce, missing username · CORS
headers · path-shaped and overlong usernames · traversal game titles and
scopes · files whose magic bytes contradict their extension and zip symlinks ·
oversized screenshots and movies · every accepted YouTube URL shape and
rejected host · thumbnail maxres/hq/failure chain · expert scope (site vs
system vs group, own vs other) · atomic `/api/game/edit-batch` rollback and
commit · `inspect_token` user isolation · non-finite metric refusal ·
a dozen rejection branches by status code.

**Tier 6 — robustness**: a genuinely wedged checkout heals itself (asserted to
wedge a plain checkout first) · a concurrent writer on the same branch ·
six simultaneous submissions taking distinct ids · a rejected request leaving
the archive byte-identical · Discord 429/503 notification retries · preview
parity across 14 block constructs.

**Layout**: a real Chrome over the built site (`tests/test_layout.py`).
Nothing visible collapses to zero height · the group mosaic fills and covers
its frame at every tile count · the top bar stays on one row at wide, mid,
and narrow widths · no page scrolls sideways at 360px. A missing browser is
fatal in CI and a skip locally, so it can never look green by being absent.

## What the tests found (all fixed the same day)

- An unknown report kind or content-warning key took the **entire build** down
  (raw dict index).
- Two contributor acts sharing a date, description and payout made the
  profile's contributions table sort compare run dicts: **another build
  killer**, reachable by anyone reproducing two runs in one day.
- Truncated `.wtf` and `.3ct` movies parsed to **negative frame counts**,
  which would have entered the archive as ranking data.
- A crashed request could leave the intake checkout wedged, after which
  **every later submission 500s** until someone intervenes on the server.
- Usernames with spaces or markup produced unreachable profile URLs.
- The preview renderer mis-nested lists inside quotes and escaped fewer
  characters than the server.
- The validator silently skipped all schema checks when `jsonschema` was
  missing, and crashed with a traceback on a malformed `run.json`.
- Game groups (2026-08-16): a game linked to its group's page even when that
  group held only one game here and no page was built, so every such game
  shipped a dead link; and the group page named its experts from the lowercased
  permission list, printing "grp" instead of the member's real name.

## Still open

- **Suite structure**: `test_archivist.py` is still one long `main()` with
  shared state. The newer suites are independent, so this is now cosmetic;
  convert to `unittest` if it starts to bite.
- **Not covered by design**: pixel-level visual regressions, live platform
  behaviour, Discourse-side rendering.
