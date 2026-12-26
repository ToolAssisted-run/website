# Architecture

How this repository is put together, for a developer arriving cold.
`DESIGN.md` is the canonical record of *decisions*; this file is the map of
the *code*. The system is two programs sharing one truth:

```
ToolAssisted-run/archive  (a plain git repo of facts: runs, games, roles…)
        │                        ▲
        │ reads                  │ writes (logged, validated commits)
        ▼                        │
  the generator            the archivist
  (static site on VPS      (Flask/Waitress service on the VPS:
   origin behind nginx +    intake, acts, moderation,
   GitHub Pages standby)    warm local site rebuilds)
        ▲                        ▲
        │ pages + JSON blobs     │ JSON API (session or key)
        └──────── the browser ───┘
        assets/app.js + page modules
```

The archive repository is the single source of truth. It stores **facts,
never derived state** (who verified what, when; never "this run is ranked").
`validate.py` in that repo is CI's guard: every commit must validate.

## MVC, concretely

**Model** — what is true.
- `generator/model.py`: the archive loaded, plus every derivation
  (effective verification state, rankings, tAr points, author
  stats/news, rename resolution). Writes nothing, builds no HTML.
- `archivist/records.py` + `archivist/gitstore.py`: the same facts on the
  write side — records (members, roles, groups, claims, logs) and the git
  checkout that persists them.

**View** — how it looks.
- `assets/app.js`, page-specific `assets/page-*.js` (and `notes-formatting.js`),
  `assets/style.css`, and page-specific `assets/page-*.css` (and
  `notes-formatting.css`): the frontend, real files, shipped directly with
  `ENCODE_HOSTS`/`ENCODE_NAMES` provider substitution, `?v=<build>` query
  rewriting on relative ES module imports (so browsers never mix stale
  cached modules across builds), and `.gz` precompression for nginx
  `gzip_static`. `app.js` is shared and page-agnostic only (nav, account
  menu, view-as, the type-to-find picker, busy/note/mark, file rows, the
  metrics editor, navbar instant search); every page family's own behavior
  is a real ES module of its own (`page-home.js`, `page-library.js`,
  `page-run.js`, `page-run-video-float.js`, `page-game-edit.js`,
  `page-submit.js`, `page-create.js`, `page-panels.js`, `page-member.js`,
  `page-import.js`, `page-claim.js`, `page-contribute.js`, `page-search.js`,
  `page-system.js`, `page-tools.js`, `page-core.js`, `notes-formatting.js`),
  each with an explicit `import { … } from './app.js'` for the shared
  bindings it uses and wired in by the generator's `scripts=` on the
  templates that need it. Similarly, `style.css` carries shared design tokens,
  chrome, components, and layout; page-exclusive rules live in dedicated per-page
  stylesheets (`page-home.css`, `page-search.css`, `page-submit.css`,
  `page-game-edit.css`, `page-run.css`, `page-tools.css`, `page-system.css`,
  `page-import.css`, `page-game.css`, `page-contribute.css`) and feature
  stylesheets (`page-run-video-float.css`, `notes-formatting.css`),
  wired in by `styles=` on `page()`. Client code reads embedded `application/json`
  blobs and talks to the archivist's JSON API; it never scrapes pages.
- `generator/templates/*.html`: the markup, Jinja2, one template per page
  (plus `_*.html` macro files for shared fragments and `base.html` for the
  chrome). Autoescaping is on: `{{ x }}` is always text. The HTML helpers
  below are registered as safe globals, so `{{ tick(state) }}` is markup and
  nothing else is; `|safe` on a string is a test failure.
- `generator/render.py`: `tpl(name, **ctx)` and the HTML helpers templates
  call (escaping, chips, ticks, thumbnails, datalists, notes rendering by
  the run's format flag, the page chrome via `page()`).
- `generator/views/*.py`: one page family per module, and **no markup**:
  a view sorts, filters and groups model facts, then calls `tpl()` and
  writes the file. A view renders its pages on import; `build.py` imports
  them in build order. `tests/test_output.py` enforces the split (no tag in
  a view, no `|safe` on a string in a template).

**Controller** — what happens when.
- `generator/build.py`: scaffolding, build order, shared assets; backed by
  `generator/buildcache.py` (cross-build content-addressed caches and per-page
  hardlink reuse) and `generator/worker.py` (persistent warm worker driven by
  `archivist/sitebuild.py`).
- `archivist/archivist.py`: the executable Flask/Waitress entrypoint,
  response hooks and startup workers. `archivist/routes/` groups JSON
  endpoints by feature; routes validate requests, drive the layers and
  answer JSON. Request helpers shared by route families stay separate from
  the core service modules (`settings`, `webutil`, `forumapi`, `identity`,
  `gitstore`, `notify`, `records`, `sitebuild`), which never import the
  Flask controller.
- `archivist/markup.py` is the one renderer of the notes language (run
  notes, rules, act notes) for the generator and the archivist's previews;
  `archivist/notes_upgrade.py` upgrades older-dialect notes on edit and
  carries the per-run format flag; `archivist/wikitext/` renders only the
  older dialect, for runs not yet upgraded.
- `archivist/movieparse/`, `archivist/wikitext/` and
  `archivist/selfimport/` keep their existing public import names while
  grouping format parsers, notes rendering, and import steps respectively.

## Frontend/backend decoupling

The site is static; the browser is the only place frontend and backend
meet, and they meet **only** through:
1. the archivist's JSON API (`/archivist/api/...`, session-cookie or
   submitter-key authenticated, CORS-pinned to the site origin), and
2. the JSON blobs the generator embeds in pages (`<script
   type="application/json">`), which the shared runtime and page modules read.

Neither Python program emits JavaScript; neither JavaScript file contains
markup the generator depends on. `render.page(..., scripts=[...])` declares
page modules, `base.html` emits cache-busted module tags, and `build.py`
ships every file in the frontend asset directory. Page modules import the
shared entrypoint rather than relying on load-order globals.

## The three derivations that must agree

Effective run status is derived in three places that must change together
(a standing lesson): `archivist/records.py::sync_status`, the archive's
`validate.py`, and `generator/model.py::eff_state`. The same applies to
rename resolution (`identity.py::current_name`, `validate.py::canon`,
`model.py::canon`).

## Tests

`tests/` holds the hermetic suites (fixtures never copy live governance
records; nothing pushes to GitHub; external services are faked). CI runs
them on every push; a deploy only happens when they pass. `mkarchive.py`
builds fully synthetic archives for exact-value assertions. Client checks
parse and execute the shared entrypoint together with the emitted page
modules, so a template's script mapping cannot silently go stale.
The VPS installer copies both the flat service modules and Python package
directories into `/opt/archivist/`, preserving the script entrypoint.

## Code quality scanning

`tools/sonar.sh` runs a local SonarQube (community edition, docker) over
the repo; `sonar-project.properties` defines sources (generator, archivist,
assets) and tests. Run it before larger changes land.
