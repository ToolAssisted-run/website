# Agent instructions — toolAssisted.run website

**Read `DESIGN.md` first.** It is the canonical, always-current record of the site's
purpose, design decisions, and implementation plan. Do not re-litigate settled decisions
with the user unless they reopen them; do not contradict it in mocks or copy.

**Then read `AGENTS.md`**: the handbook for how work is done here (the rules
that never bend, where each kind of change lives, setup, the contribution
loop, conventions, CI and its deploy gates, operations, and the lessons that
each cost an outage once). Keep it current the same way as `DESIGN.md`:
rewrite the section a practice belongs to, never append dated entries.

**Keep `DESIGN.md` updated, snapshot-style**: it is a continuously maintained
snapshot of the site's entire rationale, not a decision log. When a decision is
made or changed, rewrite the section it belongs to so the document always
describes the present; never append dated entries, and never attribute
decisions to people in it (git history and the site's public logs carry
attribution).

Working rules:
- **The implementation always abides by the constitution.** The community's
  constitutional document (Principles, Governance, Submission Policy, Terms, Code of Conduct, Privacy) lives at
  https://github.com/ToolAssisted-run/.github/blob/main/profile/README.md and
  outranks every implementation choice: when code and constitution disagree,
  the code is wrong. Changing the constitution has its own amendment process
  (hard majority, 14-day comment period); never "fix" it from here to match
  what was built.
- **UNBREAKABLE, amended 2026-08-19 by Sergio: member content is edited only
  by a responsible person, never by us.** An **expert acting inside their
  jurisdiction** may modify member content (movie files, notes, goal
  descriptions) one item at a time through the logged expert edit paths
  (`/api/expert/edit`, or the shared `/api/edit` run panel, which demands
  their public reason): every edit is logged in `edits.json` with
  who/from/to/why and is reversible through git.
  What remains forbidden, absolutely: edits by us or our tooling on our own
  initiative, bulk sweeps over member content (style passes, renames), any
  unlogged alteration, and any change to an author list outside the logged
  `/api/edit` path reserved for the run's authors, the Steering Committee,
  and site-wide experts (scoped experts never touch author lists). Forum
  posts are never touched by anybody through us.
- The generated site IS toolassisted.run (live at the root since 2026-08-15, out of beta since 2026-08-23;
  the old hand-written landing page and /stage indirection are retired to
  git history). `generator/build.py <archive> <outdir>` builds it from a
  checkout of `ToolAssisted-run/archive` (default `~/ToolAssisted-archive`);
  `stage-build/`/`site-build/` are gitignored output.
- Deploy: push to main → GitHub workflow (`deploy.yml`) runs the suites,
  then its `sync-vps` job installs the code on the community server, which
  **serves toolassisted.run** (nginx behind Cloudflare, from the archivist's
  freshest build). Every run also publishes **GitHub Pages**, the hot
  standby (custom domain `toolassisted.run`, TLS from GitHub): repointing
  DNS brings the site back if the server dies. Archive content goes live on
  its own: each archivist write rebuilds the site on the server. Never
  deploy by hand unless CI is broken. Since 2026-08-20 everything works on
  the archive's `main` branch (staging merged in and frozen; its old links
  still resolve).
- Brand: follow `DESIGN.md §2` and the branding kit in the `ToolAssisted-run/.github`
  repo. Signal Green #22C55E accent; JetBrains Mono + Inter; frame-quantized motion
  (CSS steps(), no easing); components as surfaces on a soft ground, bold lines.
- Terminology matters: "verification" (goal met, judged from the encode) is THE
  ranking gate since 2026-08-19, with NO tiers since 2026-08-22: one
  verification from anybody makes a run "verified"; an expert may later
  invalidate a wrong one (the archive's stored enum names remain
  provisional/confirmed and never change; both show as verified). "reproduction" (movie file syncs) is a
  recorded, paid assurance and gates nothing. Video-only runs (no input
  movie; encode is the run; stated duration) mark both reproduction and
  console "not-applicable". "pending" (missing a
  gate), "imported" (seeded TASVideos import, stored enum; shown simply as verified since 2026-08-23, the run page's Status box alone says where), "experts" (scoped moderators), "archivist"
  (the intake bot). Never describe the site as running emulation server-side.
- Styles architecture: `assets/style.css` carries base tokens, resets, shared components, nav, footer, cards, tables, and hero/feed. Page-specific styles belong in individual page CSS files (`assets/page-*.css`) and rare feature styles in dedicated CSS files (e.g. `page-run-video-float.css`), linked via the view's `styles=[...]` parameter.
- Code formatting: all JS and CSS assets (`assets/`) must adhere to `biome.json`. Run `biome format --write` whenever modifying frontend code.
