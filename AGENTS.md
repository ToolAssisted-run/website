# Agent handbook: toolAssisted.run website

This file is for any coding agent (and any person) who picks up work on this
repository. It says how the work is done here: the rules that never bend,
how to set up, how a change travels from an idea to the live site, and the
mistakes that already cost an outage once so they need not cost one again.

It does not repeat the other documents; it tells you when to read them:

| Document | What it holds | Read it |
|---|---|---|
| [Constitution](https://github.com/ToolAssisted-run/.github/blob/main/profile/README.md) | Principles, Governance, Submission Policy, Terms, Code of Conduct, Privacy | before anything touching people, moderation, credit or data |
| `DESIGN.md` | every product and design decision, as it stands today | **first**, and the section you are about to touch, every time |
| `ARCHITECTURE.md` | the code map: model, views, controller, the API boundary | before your first code change |
| `TESTPLAN.md` | what each suite guards | before adding or changing tests |
| `README.md` | quick start, `serve_local.py`, the suites | when setting up |
| this file | how to work here | now, and whenever a workflow question comes up |

Precedence: the constitution outranks `DESIGN.md`, which outranks the code.
When code and constitution disagree, the code is wrong. Never "fix" the
constitution from here to match what was built: it changes only by its own
amendment process (hard majority, 14-day comment period).

Keep this file current the way `DESIGN.md` is kept: a snapshot of how the
work is done now. Rewrite the section a change belongs to; never append
dated entries; never attribute practices to people.

---

## 1. Rules that never bend

1. **Member content is edited only by a responsible person, never by us.**
   An expert acting inside their jurisdiction may modify member content
   (movie files, notes, goal descriptions) one item at a time through the
   logged expert edit paths (`/api/expert/edit`, or the shared `/api/edit`
   run panel, which demands their public reason). Every such edit is logged
   in `edits.json` with who/from/to/why and is reversible through git.
   Absolutely forbidden: edits by an agent or our tooling on our own
   initiative, bulk sweeps over member content (style passes, renames,
   typo fixes, terminology updates), any unlogged alteration, and any
   change to an author list outside the logged `/api/edit` path reserved for
   the run's authors, the Steering Committee, and site-wide experts (scoped
   experts never touch author lists). Forum posts are never touched by
   anybody through us. A sweep over text must exclude member-written text;
   text our tooling generated (site chrome, bot posts, templated framing)
   may change, never the member words embedded in it. When member content
   is wrong or harmful the remedy is the public moderation path (reports,
   cases, expert invalidation with a logged reason).
2. **Tests are hermetic.** They work on temporary copies of the archive,
   push only to scratch local bare repositories, and fake every external
   service (YouTube and other video hosts, tasvideos.org, the forum,
   Discord) with a local server. No test ever touches real archive data or
   pushes to any GitHub repository. The CI test jobs hold no credentials;
   keep it that way when adding steps.
3. **Fixtures never copy live governance.** `roles.json`, `claims.json` and
   the like change under you as the Committee acts; fixtures build their
   own roster from scratch (`tests/mkarchive.py`).
4. **The public record never disparages anyone**, TASVideos included. Where
   it is mentioned, it is mentioned neutrally or positively. Define the
   site by what it is, not by what it differs from.
5. **The Principles carry fundamentals only.** Implementation and tooling
   detail (which service keeps a log, how a page is built) belongs in
   `DESIGN.md` and code comments, never in the constitution. The Privacy
   policy is the exception: naming hosts and providers there is the point.
6. **Never close an issue.** Closing is the reporter's or the
   maintainer's judgement that the fix worked. No `Closes #N` / `Fixes #N`
   trailers (they auto-close on merge), no `gh issue close`. Write `(#N)`
   or "see #N". If one closes by accident, reopen it.
7. **Privileged and production actions belong to the operator.** `sudo`,
   service restarts or rebuilds, mutating server writes, secrets, DNS, and
   `authorized_keys`: hand the maintainer a ready one-line command and let
   them run it. Read-only SSH log and status checks on the VPS are allowed
   for diagnostics. When the maintainer or a permission system declines an
   action, do not route around it by another path.
8. **History is rewritten only deliberately, by a human.** No force
   pushes, no rebases of published history by tooling.
9. **Personal data stays private.** Never put a member's or the
   maintainer's name, email or other details into requests to outside
   services. The site has no third-party analytics or trackers; do not add
   any.
10. **Never describe the site as running emulation server-side.** It never
    does; reproduction is done by people on their own machines.

---

## 2. The project in one page

toolAssisted.run is an open, community-run archive of tool-assisted
speedruns, score attacks and superplays. Archival comes first: a run is
preserved the moment it arrives; merit is decided afterwards, in the open,
by the community. `DESIGN.md §1` is the full statement.

**Two programs, one truth.**
- **The archive** (`ToolAssisted-run/archive`) is a plain git repository of
  facts: runs, games, groups, roles, claims, edits, deletions, as JSON plus
  movie files and thumbnails. It stores **facts, never derived state**: who
  verified what and when, never "this run is ranked first". Its own
  `validate.py` and `schema/` refuse anything inconsistent, and every
  commit must validate.
- **The generator** (`generator/`) reads the archive and derives everything
  else (states, rankings, points, stats, search) into a static site. The
  build is **deterministic**: the same archive gives byte-identical output.
  Anything random (Random picks on the home page) happens in the browser,
  from files the build writes.
- **The archivist** (`archivist/`) is a Flask JSON API on the community
  server. It takes submissions, acts (verify, reproduce, like), edits and
  moderation, validates them, commits them to the archive as one logged
  commit each, pushes in the background, rebuilds the live site in a second
  or two, and posts to the forum and Discord.
- **The browser** meets the back end only through the archivist's API and
  the JSON blobs the generator embeds in pages.

**Live topology** (`DESIGN.md §11` is the full account).
- The community server serves `toolassisted.run` directly: host nginx in
  front of the archivist's freshest build, with Cloudflare in front of
  that. The nginx configuration in `infra/nginx/` **is** the live one; the
  deploy installs it.
- The forum is Discourse at `forum.toolassisted.run`, on the same server,
  with single sign-on to the site.
- **GitHub Pages is the hot standby.** Every CI run deploys there too, so
  repointing DNS brings the site back if the server dies.

**People and words** (`DESIGN.md §3-4`). Use these terms exactly.
- **Verification**: goal met, judged from the encode. It is the one
  ranking gate. One verification from anybody makes a run "verified"; an
  expert may later invalidate a wrong one. There are no tiers. The
  archive's stored names `provisional`/`confirmed` stay as they are; both
  show as verified.
- **Reproduction**: the movie file syncs on someone's own setup. A
  recorded, paid assurance that gates nothing.
- **Video-only runs** have no input movie; the encode is the run, with a
  stated duration. Reproduction and console are "not-applicable".
- **Pending**: missing the gate.
- **Imported**: a seeded TASVideos import (a stored enum). Shown simply as
  verified; the run page's Status box alone says where it came from.
- **Experts** are scoped moderators. The **Committee** and the **Founder**
  are governance roles (constitution). The **archivist** is the intake
  bot.
- **Group**, never "series", for game groups ("forum group" when
  Discourse's groups are meant).
- **tAr points** are the one number for contribution (`DESIGN.md §7`).

---

## 3. Where things live

`ARCHITECTURE.md` is the map; this is the short version for finding the file
a request is about.

| To change | Touch |
|---|---|
| a derivation (state, rank, points, stats) | `generator/model.py` (and see §6.2) |
| a page's data | `generator/views/<family>.py` (no markup, ever) |
| a page's markup | `generator/templates/<page>.html`, shared bits in `_*.html` macros |
| HTML helpers templates call | `generator/render.py` (registered safe; `tpl()`, `page()`, `json_blob()`) |
| incremental build cache, warm worker, blurhash | `generator/buildcache.py`, `generator/worker.py`, `generator/fast_blurhash.py` |
| emulator & core catalogs | `assets/emulators.json`, `assets/cores.json` |
| shared client behaviour | `assets/app.js` (page-agnostic only) |
| one page's behaviour | `assets/page-<family>.js`, an ES module importing from `./app.js` |
| styles | tokens and shared components in `assets/style.css`; a page's own rules in `assets/page-<family>.css`; a rare feature's in its own file; linked by the view's `styles=[...]` |
| an API endpoint | `archivist/routes/{runs,library,community,reading}.py` |
| how facts are written | `archivist/records.py`, `archivist/gitstore.py` |
| identity, sessions, renames | `archivist/identity.py` |
| forum and Discord posts | `archivist/forumapi.py`, `archivist/notify.py` |
| the live site build on the server | `archivist/sitebuild.py` |
| movie formats | `archivist/movieparse/` |
| the notes language | `archivist/markup.py` (one renderer, used by the generator and previews); `archivist/notes_upgrade.py`; `archivist/wikitext/` for the older dialect |
| video hosts | `archivist/providers.py` |
| what the archive accepts | the archive repo's `validate.py` and `schema/*.schema.json` |
| nginx, server scripts, backups, health monitor, restore runbook | `infra/nginx/`, `infra/vps/` (`tar-site-sync`, `tar-health-monitor`, `RESTORE.md`) |
| the forum's look | `infra/discourse-theme/` |
| one-off and maintenance scripts | `tools/` |
| the CI pipeline | `.github/workflows/deploy.yml` |

Example: the home page is `generator/views/home.py`,
`generator/templates/home.html`, `assets/page-home.js` and
`assets/page-home.css`; the card markup is `generator/templates/_cards.html`.

---

## 4. Setting up

**Checkouts.**
- This repository.
- A **fresh clone** of `ToolAssisted-run/archive` with full history (the
  generator reads arrival times from git history). Do not work in someone
  else's long-lived checkout: it is usually behind, and it is theirs. Suites
  take the archive path as their first argument and copy its `validate.py`
  and `schema/`.

**Dependencies** (the CI list and `requirements-lock.txt` are the authority):
- Python 3.12+ (CI pins 3.12) with the hash-locked packages in
  `requirements-lock.txt` (`flask`, `waitress`, `jsonschema`, `pillow`,
  `numpy`, `markdown-it-py`, `mdit-py-plugins`, `linkify-it-py`; Flask
  brings Jinja2).
- Node 24+ on `PATH`. Without it `tests/test_output.py` falls back to a
  string heuristic and reports about ten false failures in untouched
  scripts.
- Biome at the version `biome.json` names (2.5.11 at the time of writing).
- A headless Chrome or Chromium plus `puppeteer-core` (locked in
  `tests/layout-deps/package-lock.json`) for layout tests and screenshots
  (`tests/test_layout.py`).
- If your harness gives the process a temporary `HOME`, user-site packages
  vanish: run Flask-using suites with
  `PYTHONPATH=$(python3 -m site --user-site)`.
- No system-wide installs are needed: a standalone Node, Biome and a
  headless Chrome unpacked into a scratch directory are enough.

**Building and looking.**
- `python3 generator/build.py <archive> <outdir>` builds the whole site
  (about 30 s against the full archive). Output directories are gitignored.
- `SITE_VISITS_FILE=<json>` points the build at visit counts (a
  `{run id: count}` map). Without one, views are unknown and the Most viewed
  grid and eye counters do not render, as on CI.
- `python3 serve_local.py` serves a build with a mock archivist API and
  optional login (`--user <name>`, `--rebuild`, `--archive`); see
  `README.md`. A plain `python3 -m http.server --directory <outdir>` is
  enough for logged-out pages.
- Look at visual changes in a real browser at desktop (1280×900) and phone
  (390×844) sizes, in both colour schemes (emulate
  `prefers-color-scheme`). Screenshots are cheap; a wrong guess about
  layout is not.

**Shell hygiene.** Stop only the processes you started, by PID or by an
anchored pattern (`pkill -f '^python3 -m http.server 8791'`): an
unanchored `pkill -f "http.server 8791"` also matches the shell running it.

---

## 5. The contribution loop

1. **Read.** `DESIGN.md` (the sections in play), the code, and the issue if
   there is one. Settled decisions are not reopened unless the maintainer
   reopens them.
2. **Agree on design before building it.** For anything the maintainer will
   look at (layout, copy, behaviour), restate the request in concrete terms
   with proposed defaults (counts, sizes, what happens at the edges) and
   ask "is this what you meant?" when the request leaves room. For a plain
   bug, fix it. Do not ask about things the code or `DESIGN.md` already
   answer.
3. **Change every layer the feature crosses** (§6), not just the visible
   one.
4. **Update `DESIGN.md`** in the same change: rewrite the owning section so
   it describes the present.
5. **Format and lint.** `biome format --write` on every JS/CSS file you
   touched; `biome lint` must not gain warnings.
6. **Build and look.** Build against a real archive; open the pages you
   changed; screenshot visual work.
7. **Commit** (§7 for the message style).
8. **Fetch, rebase, push.** Other contributors and their agents push to
   `main` too. `git fetch` and `git rebase origin/main` before pushing;
   keep deploy concurrency and scope diffs in mind (§8.3).
9. **Ship first, test alongside.** The maintainer reviews the live site
   and wants changes there quickly; CI runs the full suites and a red run
   never deploys. So push, then run the suites relevant to the change
   locally while CI runs, and report both. For risky or broad changes (the
   archivist's write paths, the validator, anything about people), run the
   relevant suites before pushing.
10. **Watch CI to the end** (§8.2). Fix a red run at once; a site a
    version behind looks like a working site.
11. **Report plainly**: what changed, what you checked and how, what
    failed and how you fixed it, anything you broke along the way, and
    anything left for the maintainer to decide. Say which issues are ready
    for them to verify and close.

Expect iteration. Visual work often comes back as small follow-ups ("bigger
titles", then "no box, 10% smaller"); keep each one a small, separate commit.

---

## 6. Conventions

### 6.1 Code

- **Views hold no markup.** A view sorts, filters and groups model facts,
  then calls `tpl()`. `tests/test_output.py` fails on anything tag-shaped in
  `generator/views/*.py`, **docstrings and comments included**: write
  "`assets/shelves/`, a folder per list" rather than
  `assets/shelves/<key>/<n>.json`.
- **Templates autoescape.** `{{ x }}` is always text. HTML helpers are
  registered safe in `render.py`; `|safe` on a string is a test failure.
- **JSON in pages** goes through `json_blob()` (or the `tojson_blob`
  filter), which escapes `<` so data can never close its own script tag.
- **Page scripts are ES modules** that import what they use from
  `./app.js`. Relative URLs are built with `rel` (the page's path back to
  the site root). Client code reads embedded JSON blobs and calls the API;
  it never scrapes pages.
- **Look at every layout change at phone width.** Responsive rules that
  hide or swap things under a breakpoint are easy to put on the wrong
  element; `tests/test_layout.py` measures some pages at 360 px, but not
  every page.
- **Pick, never type.** Wherever a form asks for a game, member or group
  that already exists, it is a type-to-find selector, never a bare text
  box: a `<datalist>` for single picks, the chips picker in `app.js` for
  several. A picker never offers what the endpoint would refuse (no member
  who already holds the role, no game already in the group, nothing
  removed). Free text is only for things that do not exist yet.
- **Determinism.** No randomness or wall-clock time in build output beyond
  the build stamps. Randomness belongs in the browser.
- **Brand** (`DESIGN.md §2` and the branding kit in
  `ToolAssisted-run/.github`): Signal Green `#22C55E`; JetBrains Mono for
  labels and figures, Inter for text; frame-quantised motion (CSS
  `steps()`, no easing); components as surfaces on a soft ground with bold
  lines; glows only in the dark theme.

### 6.2 Changes that cross layers

- **The archive's validator first.** The archive refuses any file or field
  it cannot account for, and website CI tests against archive `main`. A
  feature that stores something new (a field, a file kind, a rule) lands in
  the archive repo's `validate.py` and `schema/` first, pushed, then the
  website change. The archive's `main` moves constantly (the archivist
  commits every act), so `git pull --rebase` right before pushing there.
- **Three derivations agree.** Effective run status is derived in
  `archivist/records.py::sync_status`, the archive's `validate.py`, and
  `generator/model.py::eff_state`. Rename resolution likewise lives in
  `identity.py::current_name`, `validate.py::canon` and `model.py::canon`.
  A change to one is a change to all three, plus fixtures.
- **A new run field** usually means: schema and validator (archive), the
  archivist route that writes it and its error messages, the generator's
  reading and display, the submit/edit form, `tests/mkarchive.py`
  fixtures, and tests on both sides.
- **A feature is not shipped until a build has run against an archive that
  contains its output.** Twice a build died the day real members first
  produced a new shape (a game with no runs, a decided claim). Fixtures
  carry every shape that ever crashed a build; add yours.

### 6.3 Words on the site

- **No em dashes in user-facing copy.** They read as machine-written. Use
  periods, semicolons, colons and commas; `·` separates compact labels.
  The `—` placeholder in empty data cells is typography and stays.
- Plain, short, declarative sentences in a human voice. Policy text:
  bullet statements, positive framing, "admonish" rather than "sanction"
  or "ban", as few concrete time spans as possible.
- The terminology of §2, exactly.

### 6.4 `DESIGN.md`

A snapshot, not a log. Rewrite the section a decision belongs to; never add
dated entries; never attribute decisions to people (git and the site's
public logs carry attribution). Keep copy and mock-ups consistent with it.

---

## 7. Commits

- Subject: `[Area] What is now true`, a plain sentence (`[Home] Every run
  list is a grid with a more tile; its title links to the sorted runs
  list`). Areas in use include Home, Run, Submit, Games, Members, Tools,
  Archivist, Site, Infra, Tests.
- Body: prose explaining what changed and why, for someone reading the
  history in a year. Mention what the change also fixed or removed along
  the way.
- Issues as `(#N)`; never a closing keyword.
- An agent's commits end with a `Co-Authored-By:` trailer naming the agent.
- One concern per commit; a fix to your own previous push is its own
  commit that says what it fixes.
- Never commit secrets, local settings, or build output.

---

## 8. Shipping

### 8.1 What CI does (`.github/workflows/deploy.yml`)

- **scope** diffs the push against the previous one, records the exact
  tested `website_sha`, and decides which parallel test jobs the push needs
  (`code`, `generator`, `archivist`, `layout`).
- **Parallel test jobs** run against a fresh checkout of archive `main`
  (with cached hash-locked pip/npm deps):
  - `test-unit`: validator negatives, derivations (with validator case
    parity), movie parsers, notes language (`test_markup.py`,
    `test_notes_upgrade.py`, `test_wikitext.py`), preview parity, blurhash,
    news feed, video platforms, client runtime, deploy script, and real
    Chrome layout tests (when `layout=true`), parallelized across vCPUs.
  - `test-output`, `test-generator`, `test-incremental`: full-archive
    output invariants, generator rendering, and cold-vs-warm incremental
    build parity (when `generator=true`).
  - `test-archivist-sec` and `test-archivist`: security + robustness in
    parallel, and end-to-end archivist integration against a curated
    archive slice (when `archivist=true`).
- **mark-green** fast-forwards the `pages-green` tag on `main` once every
  required test job passes, so archive-content dispatches and scheduled
  rebuilds always deploy a CI-verified website commit rather than raw
  untested `main`.
- **sync-vps** then runs the server's forced-command deploy script with
  that exact tested SHA (`sync ${TARGET_SHA}`): pull, pin, install
  hash-locked deps, update nginx/scripts, restart only if code changed,
  verify `/api/health` (auto-rolling back on failure), and check live
  chrome on `https://toolassisted.run/`.
- **deploy** builds the site from the verified SHA, enforces the Pages
  size budget, refuses an incomplete build, and publishes the Pages
  standby.
- **notify-failure** posts to the private `OPS_DISCORD_WEBHOOK_URL`
  channel if any job fails.
- Archive content changes dispatch the same workflow
  (`reason=archive-content`), which skips the tests and `sync-vps` by
  design (the VPS already rebuilt locally) and rebuilds the Pages standby
  from `pages-green`; a six-hourly schedule is the safety net.

### 8.2 Watching a run

Filter by event **and** full commit SHA; content dispatches rebuild the
same commit and would otherwise be what you follow:

```sh
SHA=$(git rev-parse HEAD)
gh run list --workflow deploy.yml --event push --limit 10 \
  --json databaseId,headSha,status,conclusion \
  -q ".[] | select(.headSha==\"$SHA\")"
gh run view <id> --json jobs -q '.jobs[] | "\(.name) \(.status) \(.conclusion)"'
gh run view <id> --log-failed | grep -E 'FAIL|Error' | head
```

Done means every job is `success` (or `skipped` by scope) and the change is
visible on the live site.

### 8.3 Deploy concurrency and scope diffs

Concurrency is scoped to the deploy jobs (`mark-green`, `sync-vps`, and
`deploy`, never cancelling in-progress deploys) rather than the whole
workflow, so archive-content dispatches never cancel queued push test
runs, and `mark-green` guarantees standby rebuilds only publish a
CI-verified commit (`pages-green`). Avoid stacking rapid back-to-back code
pushes while an earlier run is still in progress when you need a clean
per-push scope diff; let the run finish or push related commits together.

### 8.4 Local suites

Suites live in `tests/`; `TESTPLAN.md` says what each guards. Most take the
archive path as their first argument:

```sh
python3 tests/test_output.py <archive>
python3 tests/test_derivation.py <archive>
PYTHONPATH=$(python3 -m site --user-site) python3 tests/test_archivist.py <archive>
```

- Run the suites closest to your change. The archivist suite takes 10 to 12
  minutes locally; run it in the background.
- Two archivist checks ("live page moments after", "served buildstamp
  reaches the write") wait 45 s for a rebuild and can fail on a slow
  machine when a full build takes longer than that. CI is the judge.
- `tests/mkarchive.py` builds synthetic archives for exact-value
  assertions; use it whenever a test needs exact numbers. The archivist
  commits locally and pushes in the background, so a suite reading the bare
  origin calls `mkarchive.wait_pushed(...)` first.
- `tools/golden_diff.py <old_build> <new_build>` proves a refactor changed
  no page.

---

## 9. Operations

`DESIGN.md §11` describes the server, Cloudflare, nginx, the deploy
command, secrets, backups and pacing in full. What an agent needs:

- **Code reaches the server only through CI's `sync-vps` job.** The
  archivist runs unprivileged and cannot deploy itself. Break-glass is the
  maintainer running the same forced command by hand.
- **Content goes live by itself**: each archive write rebuilds the site on
  the server in a second or two.
- **Scripts that call the forum from the server** must send the
  archivist's User-Agent (Cloudflare refuses Python's default with error
  1010), read the forum key from the service's env file in Python (never
  `source` it), pace requests and honour `Retry-After`, start with a dry
  run, and be idempotent. The maintainer runs them with `sudo`; remove them
  afterwards.
- **Never scan the live service** with an active scanner; it submits junk
  for good. `tools/zap/` runs against a throwaway archivist.
- Anything on the server that fetches GitHub over anonymous HTTPS fails
  (401); the server's checkouts use read-only deploy keys.
- **Settled, not to be proposed again** without a concrete new reason:
  cancelling the legacy hosting plan (the domain's mail depends on it),
  moving SSH off port 22, reinstating Tailscale, a sudo rule that would let
  the archivist deploy its own code, or further hardening in general.
  Nothing that risks minutes of downtime.

---

## 10. Working with the maintainer

The project's founder and maintainer is a veteran TAS author and TAS tool
developer. Talk to them as the domain expert they are; TAS basics need no
explaining.

- They review the live site and iterate fast. Ship small, then refine.
- They decide product questions. Offer a recommendation with defaults
  rather than a survey of options.
- They close issues; you report that a fix is ready.
- Their messages can arrive mid-task. Fold them into the work in hand
  rather than finishing the old plan first.
- They want the true state: a test that failed, a step skipped, a bug you
  shipped and then fixed. Say it plainly.
- Work in their checkouts (the archive checkout in their home directory,
  emulator sources) only when asked; clone fresh into a scratch directory
  instead.

---

## 11. Lessons that cost something

Each of these happened. The rule after the colon is the fix.

- A completeness check counted runs in the live archive while the build
  read a snapshot, so writes landing mid-build refused every build:
  compare against the snapshot the build read.
- An unconditional restart on every content dispatch cut off requests in
  flight, so a member's verification landed while they read "network error"
  (#117): restart only when code changed, and drain on SIGTERM.
- Two unwatched pushes hid a day-long build failure while members' work sat
  invisible: watch every run to the end.
- A suite seeded from live `roles.json` broke when real Committee members
  were seated: fixtures build their own governance records.
- A responsive class meant for text, put on a container, left a page's
  content invisible on phones for a day: check layouts at phone width.
- A name containing `<` ended a JSON blob early on the Committee panel:
  every embedded blob goes through `json_blob()`.
- A path written with angle brackets in a view's docstring failed the
  no-markup check: no tag-shaped text in views, even in comments.
- A cleanup that searched CSS for `.card {` matched inside `.hrow .card {`
  and shipped a stray global rule: anchor text searches, and read the whole
  diff of any mechanical edit before committing.
- A trailer `Closes #38` closed an issue the reporter had not verified:
  `(#N)` only.
- A game with no runs, and a decided claim, each crashed the build the day
  real members first produced one: build against an archive that contains
  your output; add the shape to the fixtures.
- Em-dash-heavy copy across the site read as machine-written: periods,
  colons, semicolons.
