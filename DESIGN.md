# toolAssisted.run — Design Document

> The canonical snapshot of the site's rationale: what exists, how it is
> structured, why it works the way it does. It is written so that a person, or
> an AI agent with no other context, can continue the work from here alone.
> **Maintenance rule: this is a snapshot, not a log.** When a decision is made
> or changed, rewrite the section it belongs to so the document always
> describes the present; do not append dated entries. Decision *attribution*
> lives in git history and the site's own public logs, never here.

---

## 1. What this is

toolAssisted.run is an **open community archive of tool-assisted speedruns**
(speedruns, score attacks, superplays). The founding idea: **archival comes
first**; curation emerges from the community afterwards. Every verifiable work
is preserved the moment it arrives, and merit is decided in the open by the
people who care about it.

The community's **constitutional document** (Community Principles §1,
Governance §2, Submission Policy §3, Terms of Use §4, Code of Conduct §5,
Privacy Policy §6) lives at
https://github.com/ToolAssisted-run/.github/blob/main/profile/README.md and
**outranks every implementation choice**: when code and constitution disagree,
the code is wrong. The constitution is amended only through its own process
(§2.3.6: hard majority after a 14-day comment period; it takes full force on
2027-01-01, before which changes need no procedure). Cite clauses as `§2.3.4`.

Its pillars, compressed: innovation is first-class (tools documented, never
banned) · archival is immediate and automatic · gaming only, zero politics ·
everybody is welcome; a ban elsewhere is not a status here · we are not the
internet's police · moderation in moderation (logged, appealable, never
automatic) · the organization belongs to everyone (open source, open data) ·
credit is sacred (humans and tools attributed) · free forever (donations fine,
no commerce).

**The repositories:**

| Repo | Holds |
|---|---|
| `ToolAssisted-run/archive` | The data: every run, game, group, member record, role event, log. Facts only. |
| `ToolAssisted-run/website` | This repo: the static-site generator, the archivist service, the frontend, tests. |
| `ToolAssisted-run/.github` | The constitution (`profile/README.md`) and the branding kit (`branding/`). |

Related local paths: the archive checkout at `~/ToolAssisted-archive`; the
TASVideos backup corpus at `~/tasvideos-dumps` (mirrored to a private backup
repo); the TASVideos reference implementation at `~/tasvideos`.

---

## 2. The content hierarchy

```
system  (nes, snes, dos, flash, …)        systems.json: name + default fps
 └─ game  (games/<sys>/<slug>/)           game.json + categories.json
     └─ category option                   per-game dimensions (e.g. Goal),
     │                                    each option a key + label + rule
     └─ run  (runs/M<id>/)                run.json + movie + notes.md + files

group  (groups.json)                      a game family ACROSS systems
                                          (e.g. prince-of-persia); each game
                                          belongs to at most one group
```

**A system is created like a game: by whoever needs it** (`/api/system/create`).
The submit form asks for the system first, as the substep before the game, and
it narrows the game list; a machine nobody has listed yet is added right there
from **its name alone**, the key made from the name (lowercase, spaces to
hyphens, everything else dropped: "Bandai Terebikko" becomes
`bandai-terebikko`) and the frame rate starting at 60. A run on an unlisted
machine is a run the archive wants, and a rate is a correction rather than a
reason to turn somebody away. The panels send the key, rate and flags outright.

**One system holds every game that has no machine under it: `native`,
"Native".** A Chimera **game core** is the game itself (its own engine, run
from the game's own data files) rather than a machine that plays many games,
so there is nothing to call its platform: Prince of Persia, Prince of Persia
2, Sword of the Samurai, Syndicate, Another World, the Doom-engine games, 4D
Sports Boxing, the Ikemen GO games and Sonic Robo Blast 2 are all filed under `native/<slug>`, and their project's Platform header (the
core's `systemId`) maps there in `BIZ_TO_TASV`. The system's stored rate is a
placeholder and nothing is timed by it: every game core states its own in the
movie (12.5 fps for rawgl, 16 for SyndicatFX, 35 for DSDA-Doom, 70.09 for
OpenSamurai), and `run_fps` prefers the movie's. **A core whose step is the
game's own tick has no single rate**: SDLPoP and SDLPoP2 run the frames up to
the next tick, which is their `base_speed` in play and `fight_speed` in a
fight, and one frame in the title, the story scenes and the menus, so a
SDLPoP2 run moves between 14.02, 11.68 and 70.09 fps (70.0863 Hz over 5, 6
and 1) and down to 1 fps for a step that reads nothing. The project states
the rate of the step that ran last, so `movieparse` takes it as the rate but
says in a warning that a duration derived from the frame count is an
estimate; `VARIABLE_STEP_CORES` holds the cores this is true of. A project
that carries `CycleCount` over `ClockRate` needs none of that, because the
measured rate IS the run's average and `_chimera_cycle_rate` prefers it: that
is the way for such a core to state its timing exactly, and the reason a
category over one of them is better ranked by the game's own clock (below)
than by a time derived from frames. A standalone `.lmp` Doom demo still lands in `pc` at
`DOOM_FPS`, which is the one place where the same run reaches two systems by
two routes.

**A whole-site expert or the Committee corrects one** (`/api/system/edit`, on
both panels): name, frame rate, and the hard-to-reproduce flag, each logged
in `edits.json` like any expert edit.
The key is never among them: it opens every game address filed under the
system, and a run cannot move between systems. **Removing one is the Steering
Committee's alone** (`/api/system/delete`), refused while any game is filed
under it or any expert holds scope over it, and it asks for a public reason.
On the system's own page (`/systems/<system>/`), the Expert menu allows covering
system experts and site-wide experts to curate that system's mapped
TAS tools, version presets, system-specific cores, and quick chips via
`/api/emulators/edit`.


- **Groups** gather one family of games across every system it appeared on.
  A game sits in at most one group (validator-enforced). Games no group has
  claimed belong to **Uncategorized**, which is *derived, never stored*: the
  archive records facts, not what can be computed, and a derived group can
  never be deleted. The reserved keys `uncategorized` and `unclassified`
  cannot name a real group. Every group has a page and a card,
  however empty: a group somebody just made IS the state worth seeing.
- **Categories** are per-game dimensions; each option carries a rule
  (the notes language of §4, up to 2000 characters; a subcategory adds its
  own fragment), and a game may carry game-wide rules of its own (#64, same
  language and cap, a game property edited in the game editor); game rules, then the
  category's, then the subcategory's compose per combination and open in a
  "View rules" dialog on the game page rather than cluttering the board (#60). New options exist the moment they are
  created; experts refine the wording, and delete unused mistakes. A
  category's (or subcategory's) **key** — the address rankings, links and
  runs point at — is renameable from the game editor (#69: kebab-case,
  unique per game, `unclassified` reserved); every run in it follows the
  rename in the same commit, nothing is voided, and the editor runs the
  rename last so the save's other edits still find the old address.
- **Subcategories** (issue #43): a category option may define a second
  level (`subcategories`: key, label, optional rule fragment), e.g. Episode 1
  → any%, 100%. A run in such a category names one (`category.sub`,
  validator-enforced, required exactly when the category defines some);
  each subcategory is its own leaderboard, labelled "Category · Sub", its
  rule composed from both fragments, ranked by the category's metrics (a
  subcategory has none of its own). Where no subcategories exist nothing
  mentions them: no selector row, no label suffix, no form field. Created
  from the create-category page ("subcategory of") or the game editor; the
  first subcategory added to a category takes the runs already in it;
  removable while empty; experts move runs with goal `option/sub`. The
  issue's full cross-product of dimensions was judged wider than needed.
- **The Unclassified category** exists on every game: entertainment,
  experiments, playarounds. No defined goal; the run carries its own mandatory
  `goalDescription` (≤200 chars, shown in the ranking row). These runs cannot
  be verified, can be reproduced, and rank **solely by ★ likes** in their own
  always-visible shelf. They are never "pending".
- **Terminology**: always "group", never "series". Say "forum group" when
  Discourse's role groups are meant.

---

## 3. The people hierarchy

A person can relate to the site in these ways, from lightest to heaviest:

- **A credited name**: anyone may be credited on a run's author list,
  including people who have never heard of the site. A credit is text; it gets
  no profile, no record, no page. Honest attribution of every human author is
  the one hard rule (§4.3). The tool used gates reproduction only (§4.3):
  a run is archived and verified without it, but its reproduction bounty is
  waiting until the tool is named (the empty reproduction roster says so,
  and names the tool when it is known); the submit form asks but never
  requires, and anything beyond the tool is a badge, never an obligation
  (§1.10).
- **A member**: somebody with a forum account who has logged into the site at
  least once. First login writes their record in `authors/` (exactly two
  facts: the username, and that they are here; written in a background thread
  so nobody waits on git to log in). Every act on a run is performed by a
  member; the validator enforces that every actor has a record.
- **An author**: a member credited on archived runs. Their profile lists their
  runs, stars, contributions, news, and role history. News shows ten entries
  initially; expanding the rest preserves the same spacing between every entry.
- **A contributor**: a member who has earned tAr points (§7): a run of
  their own, a reproduction, a verification, a creation, a star or a comment
  given, any one of them. The Contributor badge says exactly this, and this
  is the "contributor base" of Governance 2.7.

**Roles** (all recorded in `roles.json`, an append-only event log; who holds
what is the fold of it, never stored twice):

| Role | Granted by | Powers |
|---|---|---|
| **Founder** | Recorded role, irrevocable (§2.2.2); succession under §2.3.12 is a new grant, never a rewrite | Public reasoned veto (once per decision, never on moderation, overridable by hard majority); seats/unseats Steering Committee from `/founder/` (every use a public role event + a PM to the person); the only one who may delete a sitting Committee member's record |
| **Steering Committee** | The Founder (directly), or the Committee's own poll | Decides name claims and identity (it ALONE assesses identity — §2.5.8, §4.8); appoints experts at any scope (§2.5.3); records role decisions from Committee polls; deletes member records (never a seated member: the Committee does not eat itself); decides appeals |
| **Expert** (scoped) | Any Committee seat at any scope, or a strictly wider expert scope (downward, never sideways: equal scope cannot clone itself); annulled by Committee poll (simple majority, §2.5.4); resignation needs nobody | See "what experts do" below |
| **Moderator** | Committee poll | Forum moderation; enforce on everyone; may admonish but never remove Founder/Committee |

A Committee seat is a forum administrator by virtue of the seat: the
archivist's role publishing (`forumapi.publish_group`) requests forum admin
on every committee grant and revokes it on removal. Discourse only grants
admin over the API after the acting admin confirms by email, so a grant
lands as a confirmation link in the Founder's inbox; revocation is
immediate. Forum tags stay enabled (every game's "Discuss" link is a tag
page and the archivist tags each run's topic) but only staff may create or
apply them, so members never meet a tag picker.

**A role is in force only with a second factor.** From the day
`ROLE_2FA_FROM` names (fourteen days after the rule shipped; `never` turns it
off), a member's roles (expert, Committee, Founder) are in force for
a session only when the forum account behind it has two-factor
authentication on. The forum is the one that knows, and it is asked at
login, of everybody, since a member may be given a role tomorrow; the answer
rides in the session. A session that logged in with a second factor re-checks
the forum every twelve hours in a bounded cache; if the forum is unreachable
during a re-check, the session keeps its roles so a forum outage takes nobody's
powers away mid-session, whereas disabling two-factor authentication takes
roles out of force at the next re-check. One that logged in without, or when
the forum could not be asked, is asked about again whenever a role is needed
(a "no" is believed for a minute), so turning it on takes effect at once and
without logging in again. **Not being able to ask counts as no**: the roles
stay out of force until the forum answers. Out of force means the session is an
ordinary member's: every role check answers no for the member making the
request, and the refusal says why. Nothing is revoked and nothing is written;
the record of who holds what is untouched, and the operator's key, which is no
session, is not asked. A role holder without a second factor sees a notice
on every page: before the day, the day; after it, that their roles are out
of force and what puts them back. `/api/me` carries what the notice needs
(`roles2fa`), for role holders only. It is a login-time protection: it does
nothing against a stolen session cookie.

Committee thresholds (§2): **simple majority** = >50% of votes cast in a 7-day
window, no quorum (grants, and every removal except a Committee seat's);
**hard majority** = two thirds of all sitting members (unseating the
Committee, veto override, amendments). The archivist reads decisions
from Discourse polls (`/api/role/decide`, `/api/expert/annul`): the caller must
be a sitting Committee member or the Founder (with 2FA active), and the poll
must be authored by a sitting Committee member or the Founder, single-choice,
exclusively restricted to the `committee` group (no additional groups), public,
closed, unused as proof for any earlier recorded decision, match affirmative
options as whole non-negated words, and meet the threshold: a simple majority
is counted against the poll's own votes cast (`voters`), a hard majority
against `committee_size()` counted from `roles.json`, never from a forum
group's member count.

**Expert scopes** nest: `site` → system → `group:<key>` → `sys/slug` (game).
Any covering scope can act. Group experts are assumed experts of the games
inside the group. Authority over a group is derived, not granted: site scope,
the group's own scope, or covering every game in it (an emptied group belongs
to whoever made it). Deleting a game or group revokes the scopes over it in
the same commit: nobody holds authority over a ghost (validated on HELD roles
only; history may name things later deleted).

**What experts do** (every act logged, public, appealable):
invalidate faulty
reproductions/verifications · resolve/dismiss reports ·
edit everything in their jurisdiction (see §4, "Edits") · create games in
their group, groups at site scope · delete outright what was never a
work · withdraw any run in scope. Experts never
judge merit: reproduction and verification stay open to all; experts police
the trust layer's quality and curate taxonomy.

**Badges**: the site shows three chips beside a name: **Steering Committee**
(red), **Expert** (unqualified; which scopes is on the member's page), and
**Contributor** (green, earned by the first tAr point; the medals carry
the honors, §7). Founder and Moderator are recorded and shown in each
member's role log, never as chips. The **Editor role is retired**
(2026-10-19, §14): the library's shape is the experts' work, whole-site
experts' above all, and the two members who held it continue as whole-site
experts; the events that granted and ended it stay in `roles.json`, the
validator refuses any new grant, and the role log still reads them.

**Standing interpretation, the Founder panel**: the constitution names no
seat/unseat mechanism, and the panel IS that mechanism: the Founder seats and
unseats Committee members through it and is accountable for using it
appropriately (every use is a public role event with a reason, and a PM to
the person). The Committee's own poll route stands beside it. This is a
deliberate reading, not an oversight; do not re-flag it.

**The panels**, reached from the account menu, each shown only to holders:
`/expert/` (your scopes, appoint, step down, annul),
`/committee/` (open claims with masked emails, whole-site-expert appointment,
record a Committee poll decision), `/founder/` (seat/unseat Committee). Panels
run on need-to-know: no roster tables to browse.

---

## 4. The life of a run

### Submission (`/submit/`, session-authenticated)

Arrives with: game (type-to-find combobox; game context pre-filled and locked
when coming from a game page via `/submit/?game=<key>`; a question + button
beside the selector points at `/create-game/` in a new tab — the selector
never creates) · category (fetched per game from the archive's raw URL on
pick, metric definitions included; "Category not there?" points at
`/create-category/?game=<key>`) · the category's stated metrics, required,
in a dashed box (§5) · authors (chips picker; may credit non-members as
text) · **verification encode link,
mandatory** (six platforms; the run's thumbnail derives from it, and is taken again whenever the encode is changed, by its author or by an expert: a link no thumbnail can be had from is refused there as it is at submission) and the alternate encodes beside it (see **A run has one verification encode** below) · emulator/
core (optional) · the files the movie was made against, 0 to n rows of
name+sha1 (`contract.files`: ROMs, disc images, executables, sources; each
picked and hashed locally, **the file never leaves the machine**, or typed;
revisable from Edit run; the legacy single `contract.rom` on older records
is shown as one row and never rewritten) · movie file, **optional**: a run
without one is video-only (see below). Any extension is archived as it is;
a supported format is parsed mechanically (`archivist/movieparse/`:
Chimera's own `.chimeraProject`, the TASVideos emulator formats, classic
ones included (smv, zmv, fcm, fmv, vmv,
nmv, mmv, mcm, pjm, pxm, mc2, ymv, bkm, dof, rec), plus the game-specific
tools the Tools page marks with a check. A Chimera project IS the movie: it
is a zip of `project.json` and its input log, one frame a line, in
`input.input`. A project saved before that form is one JSON file holding the
log as `inputs` (`columns`, and `entries`, one string a frame), and one
older still holds `input`, the log's text block as one string; Chimera opens
only the zip, but archived runs carry the older forms, so the parser reads
all three. What it reports is the run's own length: the frame count stops at the last
frame anything is pressed on, Chimera's own rule for its "Last input"
marker, and idle frames left after it are warned about rather than counted.
Its rate is read the way Chimera reads it: the cycle count over the clock
rate first (measured), then the recorded vsync, then the archive's figure
for the system, with a round 50 or 60 treated as nominal and deferred. The
exception is a core with no one machine under it whose rate could be kept
(`CONTENT_RATE_CORES`: Ruffle, MAME, the Godot cores): what it plays states
its own rate, a Flash movie's is a number in its header and as readily 50
as 24, an arcade board's refresh is that board's alone, as readily an exact
60 as 57.5, and a Godot game runs at the core's Frame Rate setting, part of
the machine a movie needs, so the project's rate is the run's and the
system's is only a default. Two
of Chimera's cores (PCSX2, Flycast) end a frame when the machine presents a
picture rather than at a vblank, so a game that drops frames makes a
frames-over-rate time a lower bound; the form says so, and the author states
the time regardless; every parser validated against
real movies from the TASVideos corpus. Chimera's cores are listed in one
file, `generator/cores.json`: each core's home, the Tools table's wording for
it, and the machines it runs under Chimera's own ids. The Tools page renders
its core tables from it in two groups, official cores (made, published and
supported by the Chimera project) and third-party cores (made and published
by somebody else from their own repository, listed for information only with
their author, problems reported in their own repository), each split into
emulation and games. **The systems index** marks a third-party core as such;
it
(`/systems/`) reads it to say which cores run what: one row per system the
archive keeps (its key, its cores, the other tool families its runs were
made with, counted, its games and runs) plus a row for every machine a core
runs that the archive has no system for yet, marked so and unlinked. A
core's machine is placed by the same map that places a project
(`BIZ_TO_TASV`), so a system the archive later gains is picked up by
itself. One filter box searches the whole row. Listing a new core is one
entry in that file. The Tools page carries three tables
(rendered dynamically from the archive's `emulators.json` catalog): Emulator-based
TAS tools, Old emulator formats (the retired rerecording emulators whose
movies still parse in full), and Game-specific TAS tools, each row marked parsed
or not; GPL-3.0 with TASVideos contributors credited; the rest of the repo is
MIT), and a parse failure or an unknown format is a warning at the form, never a
refusal · optional completion
date (real date, 1980+, not future; shown beside the submission date;
author-editable later) · content warnings, required where they apply (§3.1.7; mature/violent,
sexual, photosensitivity, strong language; sexual blurs thumbnails behind a
session-scoped 18+ overlay) · text attachments (allowlisted plain-text extensions
for configs, scripts, solvers, memory watches, cheats, subtitles, and diffs,
UTF-8, ≤128 KB each/≤512 KB total/≤8 files, plus up to 4 extra movie
files, plus the **save file or memory card** a run starts from (a short list
of binary save types: PS2 `.ps2`, PS1 `.mcd` `.mcr` `.mc`, `.sav`, `.srm`,
Nintendo 64 `.eep` `.sra` `.fla`, GameCube `.gci` `.raw`, DeSmuME `.dsv`;
`.bin` is left out as too generic), each ≤32 MiB (a GameCube card of the largest
common size is 16 MiB, a standard PS2 card 8,650,752 bytes, a larger PCSX2 card
17,301,504) and ≤64 MiB per run;
a `.zip` is accepted when every file inside is an allowlisted text attachment
or a save type, read from its listing and streamed through memory, never
written to disk (≤64 files, no path traversal or absolute names, no
encryption; text entries valid UTF-8, ≤128 KB each and counted in the run's
512 KB text total, with text-only zips ≤1 MiB; save entries ≤32 MiB each
and counted in the 64 MiB save total, so a zip bomb is refused); `.7z` is not
accepted because nothing the site depends on can read it.
The archive is plain Git, no LFS: GitHub refuses a file over 100 MB and warns over
50 MB, and no single file reaches either. The archive's `validate.py` holds the
lists and caps and intake reads them from there; a name over 80 characters is refused, at the form and at the door,
because the name is kept as given under a path the archive decides and
Windows cannot copy a path over 260: the member shortens it, the archive
never renames) · notes (the author's write-up) · consent: **CC BY 4.0** license grant
plus agreement with the Community Principles (§1), the Run submission policy
(§3.1) and the Multiple author submission policy (§3.2); the constitution's
§3 intro says submitting is that agreement, so the checkbox and the
document state the same thing.

The run is **archived instantly and appears immediately, as pending**. One
commit per run; git history is the public submission log. Duplicates are
refused at intake: same movie bytes (`movie.sha1`), the same work saved again
(same game+category+frames+author set), or for video-only the same encode URL.
Caps are on what a movie costs a clone, not on what it weighs: up to 32 MB
is accepted outright, past that up to the validator's 100 MB if it compresses
to 4 MB or less, and a human decides anything beyond. The two numbers diverge
by format. A Dolphin `.dtm` or a Chimera `.chimeraproject` of the older JSON
forms is a fixed-width uncompressed input log that deflates 300:1, so a 46-minute GameCube run is
97 MB on disk and 345 KB in the packfile, lighter than half the movies in the
archive; a `.bk2` is a zip already and packs to itself. Raw size alone would
turn away the free ones and admit the expensive ones. What grows in the band
above 32 MB is the working tree a clone writes out, not the history it
fetches, and 100 MB is the validator's own ceiling and GitHub's hard blob
limit, so nothing past it could be pushed in any case. **An upload is bounded
by Cloudflare, not by us**: the Free plan refuses a request body over 100 MiB
at the edge, with its own 413 and no origin involvement (measured:
101,000,000 bytes reaches the service, 115,000,000 does not). nginx is set
above that (`client_max_body_size 120m`) so that it is never the one to
refuse what the edge allowed, and waits 300 s for the reply, because the
reply waits on that blob being committed and pushed to GitHub and the
default 60 s would turn a write that succeeded into a 504. So a movie-only
submission can be just under 100 MiB and screenshots eat into that, while
the self-service import has no such ceiling because it never crosses HTTP:
it reads the backup already on the host. The per-IP `limit_req` in front of
`/archivist/` is what keeps a large body from being a flood. What a movie
**unpacks to** is capped too, since a small zip can hold a file that unpacks
to gigabytes: a file read whole (a header, an lsnes entry, a libTAS config, a
gzipped replay) stops at 50 MB, an input log is counted line by line without
ever being held whole and stops at 1 GB (the largest archived, a 2.6 million
frame PlayStation run, is 240 MB and counts in under half a second), a
Chimera project's input log is read line by line too, each frame parsed and
only running totals kept (per analog axis, how many frames hold each value
and the last that does, since its rest is known only at the end), and stops
at 200 MB (some 4 million frames, a few seconds, memory flat), and a tar
is read header by header up to 10,000 entries. A movie past any of these is
refused with a message naming the file and the limit, and pointing to the
forum; nothing past the cap is unpacked first. Movie frame counts are ≥0 by schema; a movie
whose own frame rate differs from the system default carries `movie.fps`
(the fallback rate for older runs whose time still derives from frames).

**Video-only runs**: no movie file was provided (there is no checkbox: the
absence of the file is the fact; the API's `video_only` flag survives for
callers, and a flag plus a file is refused as a contradiction); the encode
IS the run. Nothing exists to
reproduce: the gate is marked `not-applicable`
(a status only video-only runs may carry), the endpoint refuses the act, and
the page says so plainly. Verification ranks it exactly like any other run.

**Reproduction tool, Preset Assistant, and Curator Maintenance**: reproduction
information names the tool used to produce the movie (`contract.emulator` in
`run.json`). Presets, version presets, cores, and quick chips are
authoritatively defined in `emulators.json` at the root of the archive:
structured with `systems` first (one object per platform, containing its
quick chips and mapped tools with system-specific version presets and cores)
followed by the `catalog` of all supported tools across the three categories:
*Emulator-based TAS tools*, *Old emulator formats*, and *Game-specific TAS tools*.
Because game-specific tools belong to particular games or engines rather than platforms,
they are never mapped to systems and cannot be added to a system's tools list.
Curation is maintained directly on each platform's system page
(`/systems/<system>/#sys-emu-curate`) and on the tools page
(`/tools/#toolexpertmenu`) via `/api/emulators/edit`:
system experts curate their assigned system's quick chips, mapped catalog tools,
version presets, and system-specific cores; site-wide experts
have site-wide authority over all systems and the global catalog itself,
editing and removing tools directly in the tool tables or adding new ones across all
three categories, with pending changes tracked dynamically above the save bar
in the expert panel before saving. Only multi-core
emulators (e.g. BizHawk, Chimera) expose core curation and core chips; standalone
emulators never have core options. Every curation act requires a public reason,
logs to `edits.json`, commits `emulators.json` directly to the archive git history,
and automatically dispatches a site rebuild.
On the submit form (`/submit/`) and run edit panel, the Preset Assistant consumes
this catalog, grouping presets into `<system> Emulators` (filtered to the
chosen game's system), `Multi-system` emulators (BizHawk, Ares, Mednafen,
Chimera), `Other Emulators`, and a separate `Game-specific TAS tools` group,
accompanied by system-filtered one-click Quick chips (e.g. `BizHawk 2.11.1`,
`FCEUX 2.6.6`, `Snes9x 1.63`, `lsnes rr2-β23`, `Dolphin 5.0`, `mGBA 0.10.3`;
with `libTAS` strictly scoped to PC and Flash), version presets (or a direct
version text input when no presets are configured for the system, plus a `+ Version…`
chip to input a custom version when presets exist), and predefined core chips
with a `+ Core…` option for multi-core emulators. A direct
`⚙ Manage presets` link routes curators directly to `/systems/<system>/#sys-emu-curate`.
The question's controls share its first row: the preset selector, then
`⚙ Manage presets` (curators only) and **From movie**; the version and core
chips, the Quick chips and the text input follow below it.
The single text input remains the canonical source of truth submitted and
stored; authors can type any unlisted tool, custom version, or core freely, and
historical records (including non-standard strings, hyphens, and stacks like
`libTAS 1.4.6 // ruffle-nightly-...`) load verbatim with zero migration or
string mutation. The public `/tools/` page dynamically renders all three catalog
categories directly from `emulators.json`.

**The stated time is the record** (fully decoupled from the movie): whenever
the category ranks by time, the submitter states the run's time through the
segmented h/m/s/ms picker (a format mistake is impossible; stored as
`duration` seconds). The field is filled in for them only by a Chimera
project (below), and only while it is empty; an **Import from…**
selector beside it lists the sources the form has actually checked, each with
its value: the movie file (when it parsed to a time) and the video encode
(when the platform states its length; the archivist asks YouTube, Niconico,
Bilibili, Vimeo and Dailymotion through `providers.duration_seconds`, cached
with the encode check). Picking one fills the segments and the selector
resets. Numeric metric fields carry their own **From movie** button that
fills the movie's frame or step count (for categories ranked by frames,
steps or ticks; formats whose frame count is readable but whose rate is not,
like `.otts` and `.gmtas`, still feed this), and a time-typed metric field
carries one that fills **the game's own timer**: a Chimera game core may
name one of its properties as the game's timer, and a project then ends with
`GameTimeMs`/`GameTime`/`GameTimeFrame`, which the engine writes only when
the machine ran to the end since the last edit and strips otherwise (SDLPoP
and SDLPoP2 carry it). `movieparse` reads it as `igt` seconds and
`/api/movie/inspect` hands it over. It is never offered for the run's time:
a game counts its clock its own way (SDLPoP's stops in cutscenes), so it
belongs to the metric that ranks by it and to nothing else. **What the clock
counts from is part of the number**: a core may let the player choose, and
SDLPoP2 does (its clock starts only after level 4, and `igt_from_level_1`
adds the play before it), so two runs counted from different places are not
comparable. The project records the setting, the header does not, so
`movieparse` reads the project's settings and warns when the basis is not the
one that counts from the start; `IGT_BASIS_SETTINGS` holds the settings this
is true of. **Importing is a copy/paste,
never a commitment**: it only writes the value into the field, which stays
hand-editable like any typed value. Every import control sits on the same
line as the field it fills (the tool's on its question's first row, beside
the presets), and its sources track the form live: removing
the movie file takes its option out of the selector and disables the
From movie buttons. **A Chimera project fills in by itself everything it
says**, so none of those buttons needs pressing for it: the tool, the files,
the run's time, and a metric that names what the movie measures (one whose
key, label or unit says frames, steps or ticks takes the frame count; a time
metric named for the in-game time, or IGT, takes the game's own timer; any
other metric, a score or an RTA, is never guessed at). A field is filled only
while it is empty or still holds what the previous project put there, so
nothing typed is ever overwritten, and a project picked in place of another
takes back the values the first one wrote and the author left alone; the
movie note lists what was filled. Other formats, and the archived movie in an
edit, keep to the buttons. `run_seconds` prefers the stated
`duration` and falls back to frames/fps for older runs that never stated
one; a time-less category stores no duration at all (§5).

**"You may also like"** (every run page): a reel of 8 cards filled closest scope
first — the run's own designated picks (`related` on run.json: up to 8 run ids,
chosen in the edit form through a search-as-you-type chips picker over
`/api/search?kind=runs`, author- or expert-edited, presentation only so nothing
is voided), then the same category in a different subcategory, the same game,
the same group, the same system, then the site's most liked, most viewed and
most recent. Computed buckets exclude obsoleted runs (any verified run beaten
by a faster verified run on the same category board, and any pending run no
faster than that board's verified leader), keeping the current fastest run of
each category, unbeaten pending runs, and Unclassified runs; designated picks
keep their designated order (`reel_for` in views/run_pages.py). Within every
computed bucket the verified come first, then the most liked, then the most
recent. On desktop viewports, the section sits in
the space to the right of the video player in a vertical scrollable column
(YouTube style) with compact horizontal cards; on mobile/tablet viewports, it
wraps down below the player as a horizontal scrolling reel.

**The home page's run grids**: Freshly archived (every run, newest
arrival first), Most liked (every starred run, most stars first) and Most
viewed (every visited run, most visits first, only where visit counts
live), then Random picks. None scrolls sideways: each is a grid four across
(two on a phone) that starts with a few rows (16 slots for Freshly
archived: four rows of four, eight of two on a phone; eight slots for Most
liked and Most viewed: two rows of four, four of two on a phone; 32 for
Random picks: eight rows of four, sixteen of two). No grid grows by itself
as the reader scrolls.
Each sits under a title that stands out however deep the grid above it
was opened: a wide gap, then the title large beside the ▶| mark, over a
frame ruler. Its bottom-right
slot is the **more tile**: the run that would come there, darkened under a
heavy shade with a big plus. A press puts that run in its place and deals
twenty rows more of the same list (as many cards as the grid is wide for
each, plus as many as keep the tile in the bottom-right slot), and the tile
moves to the new bottom-right; when a list is spent the tile goes. A
list's title links to the runs list sorted the same way (`browse/?sort=`
`archived`, `stars` or `views`; the runs list offers those orders, ties to
the newer arrival as here, and keeps the order in its address), and so does
its tile for a reader without scripting (with it, a press that asks for a
new tab still opens the list). Freshly archived ships its first 15 cards
and the tile in the page, and Most liked / Most viewed ship their first
seven cards and the tile; the rest (capped at 840 cards per list, i.e. 10
pages of 84 cards each; the full list lives at `browse/`) is written in
order as files of ready-made cards (`assets/shelves/<list>/<n>.json`, 84
cards each, starting with the run under the tile), read one after another
as far as the reader goes.

**Random picks** (home page) is the grid for the runs the others never
reach: Most liked and Most viewed only show what already has attention, so a
run nobody has starred or opened has nowhere else to appear once it leaves
Freshly archived. Its pool is every run the other grids do not start with
(their initial slots) with no
stars and no visits (the rest join, quiet ones first, only while fewer than
72 quiet runs remain), and only ever the best run of a category, the one its
board puts first (an obsoleted run, a pending one or an author's slower
entry is never picked; Unclassified runs have no board to be beaten on, so
every one of them may be picked), and never an imported run: the shelf shows what members brought, not
the seeded corpus. The build stays byte-identical for the same archive,
so the dice are the reader's: the pool is written as shard files of
ready-made cards (`assets/picks/<n>.json`, at most 72 cards each, dealt round
the pool so each mixes all of it, fetched under a stamp of their content
because the pool moves with the archive and not with the site's commit), and
the browser fetches one shard at random and fills 32 slots from it at
random, the last the more tile. The tile deals twenty rows a press (80
across four, 40 across two), fetching as many shards as that takes. Later
deals come from the rest of the first shard, then from the other shards in
random order, so no card comes twice in one pass through the pool. Its tile never goes: once every card has been dealt, the pool is
shuffled anew and dealt again, as often as the reader presses. A tile
shows "…" while a deal is under way.
The page itself ships 32 cards of the pool inside `noscript`: a reader
without scripting sees them as they are, and with scripting they are laid out
at once with their thumbnails held back (the blurred placeholder shows) until
the shard replaces them, so a visit downloads only the thumbnails it shows.
The held thumbnails load only when no shard arrives
(`views/home.py`, `assets/page-home.js`).

**The site looks like what it archives**, not like a generic product page.
Behind every page stands a wall of the archive's own frames, tilted,
darkened, scanlined and veiled in the ground colour so text stays readable
in both themes (`render.compose_wall`): each wall is one JPEG composed at
build time from one thumbnail per game, stamped by its bytes (no Pillow, no
walls). Games are dealt in an order fixed by run id: the front page's hero
wall takes the first 88, then eight shorter page walls take the next 55
each (`assets/walls/<n>.jpg`), so no two walls repeat a game while the
archive has games enough. Every other page wears the wall its title hashes
to, behind the top of the column, fading downward, tilted one way or the
other by its number; it reaches past the column but never past the window.
The front page goes further (`assets/page-home.css`): over the headline an
emulator's on-screen readout gives the archive's real totals of movie frames
and rerecords (summed from what each movie states); the headline ends in a
blinking frame-advance cursor (`steps()`, still under reduced motion); the
counters sit on a scanlined, slightly see-through screen (the brand's plate
in the dark, a pale one in the light); the cards
are three parts picture to one part words (the system and Pending, when
applicable, on the picture; Verified and Unclassified have no badge, leaving
the upper right open. The length sits lower right, likes stacked above views
lower left; under it the title, then category · authors across the whole line,
no frame count; when host visit data is unavailable, an eye with an em dash
marks the view count unknown rather than implying zero); Join in is one centred line;
the ground is a faint pixel lattice and the bar's underline is the green
playhead. Glows are dark-theme only, and
the light theme draws its greens deeper than the accent for contrast on white.
All of it is styling and decoration around the pages' unchanged elements.

Run encodes use a sticky floating player while reading long run pages. The
template renders `.run-video-anchor` and `.run-video-float` statically around
`#run-player` so `page-run-video-float.js` adopts the wrapper in place without
reparenting the `<iframe>`, avoiding a double embed load. Playback activates
the behavior when the provider confirms that it started; providers without a
reliable playback event fall back to the first click or tap on the player area.
Once the inline player leaves the viewport, desktop docks it in a draggable,
four-corner-resizable frame at the lower right, defaulting to the facts aside
width. Resizing preserves the inline player's measured aspect beneath its
fixed-height title bar; its maximum width is twice the former
default-plus-200-pixel bound. Portrait mobile docks it at the top at full width
while keeping the inline player's measured aspect rather than filling the screen;
landscape mobile hides it and restores it when portrait returns. The frame's
close button pauses and hides it. Resuming from the inline player restores the
default frame geometry and continues from the stopped moment.

### States and the ranking gate

**Verification is the ranking gate.** Reproduction gates nothing: it is a
recorded, paid act of assurance.

| Stored enum | Shown as | Meaning |
|---|---|---|
| `none` | Pending | awaiting its first verification |
| `provisional` | **Verified** | one verification, from anybody; ranked |
| `confirmed` | **Verified** | same: a verification that happened to be an expert's. No tier, no permanence; shown identically |
| `unverified` | **Unverified** (red) | a covering expert judged the run failed verification; unranked, excluded from every front-page shelf/pick/wall and Contribute worklists, shown in its own closed "Unverified: failed verification" fold below Pending on the game page |
| `imported` | **Verified** | verified+reproduced at the trusted source site, irrevocable. No badge of its own anywhere: the run page's Status box alone says where it was verified, names the importer and the CC BY attribution |
| `not-applicable` | (explained in place) | video-only runs, the repro gate |

**There are no verification tiers**: zero verifications is not verified,
one (from whoever) is verified, and the verifier is trusted by default; a
covering expert may invalidate a wrong verification, or mark a pending or
verified run **Unverified** (`outcome=fail` on `/api/verify`, recording
`failed: true`, `expert: true`, and a required public reason in `notes`, and
invalidating any live passing verifications in the same logged act). The
expert earns the same verification curation points either way (while the
author does not earn the run-verified bonus for a failed verification). Non-experts cannot verify a run while a live failed verification stands;
editing the verification encode or category obsoletes it (returning the run
to Pending), or a covering expert may invalidate the ruling in the Expert
menu. The stored enum names never change, and the expert-ness of a
verification stays **stamped on the act** (`expert: true`) as a fact about
who acted. One `/api/verify` endpoint serves everybody. Unclassified runs
rank by likes and are never pending.

**One run per author set per category** is derived, not stored: the fastest
ranked run per exact author set counts; slower ones render in a History
fold with frame deltas, closed by default. A faster submission supersedes;
nothing is erased. Ranked tables sort by seconds (`run_seconds()` unifies
frames/fps and stated duration).

**Every event carries its arrival second**: beside the human-readable
`date` (day), event records (acts, invalidations, withdrawals, reports,
cases, role events, edits, deletions, claims; and
`ratifiedAtTime`/`claimedAtTime` on games, groups and author records) carry
an optional `at` (ISO seconds, UTC), stamped by the archivist at write time.
Boards and logs sort by the moment (`at` falling back to `date`) and display
the day; run arrivals were always second-exact via git commit times. Events
predating the history collapse share the day-only date honestly.

### Acts (all: any member except the run's authors, one live act per member per
roster; an edit that obsoletes an act reopens the slot, while an expert
invalidation of a faulty act does not)

- **Verification**: watched the encode, confirms the stated goal is met.
  Requires an encode. Goal-bound: moving a run to unclassified voids live
  verifications (system-invalidated, on the record).
- **Reproduction**: loaded the movie on their own setup, confirms it syncs.
  Mandatory ending screenshot (png/jpg/webp, magic-checked, ≤512 KB each/8 MB
  per run, never matching the ROM hash); optional notes forming a per-run
  how-to. Goal-free: survives category moves.
- **Like** (★): anyone, once per run, never your own (rename-resolved). The
  one reversible act: a second press erases the like outright, no tombstone,
  no log — a like is a mood, not a judgement. Orders the Unclassified shelves.
- **Comment** (a recorded fact, not an act through the site): a member's
  first post in the run's forum topic becomes a pointer in the run's
  `comments[]` (member, day, moment, post number; never the text, which
  stays on the forum). The archivist writes it from the forum's signed post
  event, and takes it back when the forum deletes that post, as an unlike
  erases a like. Never the run's own authors, never the bot, and only
  people with a member record: a forum account that never logged in here
  gets no record it never asked for (§6), so its posts are read and not
  counted. Imported runs take comments as they take likes. Feeds author news
  ("commented") and tAr points (§7).

Author self-acts are refused with names resolved through renames (see §6).
Imported runs refuse all acts: they are irrevocably verified.

### Disputes (cases)

A dispute opens a case, never auto-disqualifies. The **verifier set is
snapshotted at open time**; only they vote, one each; one open case per run.
Reaffirmations beyond half the snapshot close it; all voting without that
majority, or enough withdrawals to make it impossible, uphold it. A
withdrawal immediately invalidates that member's own verification; an upheld
case invalidates every snapshot verification, deriving the run back to
pending; anyone else may then re-verify. Status holds while a case is open
(banner shown). CI derives case status from the votes: a stored status cannot
lie.

### Reports

Every run has a Report button (members): missing content warnings ·
spam/malicious/deceitful · not credited correctly · licensing/copyright ·
other. Reports get globally unique `R#` ids, live in `reports[]`, are
resolved or dismissed by a covering expert with mandatory public text, and
render with linkable anchors in the site log. Non-members with rights
concerns use **contact@toolassisted.run** (§10).

### Leaving the archive

- **Withdrawal**: a voluntary act of the run's own authors alone, with a
  mandatory public reason (an expert who must remove a run deletes it, on
  the record; historical expert withdrawals keep their `role: expert`
  stamp). The run leaves every listing; the page becomes a tombstone;
  movie file, record and history remain. The form is shown only to the
  run's authors.
- **Erasure**: only when **every** credited author asks (§4.1); movie, notes,
  thumbnail and record all go, permanently. Tombstoned withdrawals with
  `contentRemoved: true` mark works whose files were taken down while the id
  and record stay (ids are never reused).
- **Deletion**: things that were never works — spam, tests, non-TAS,
  mistakes (§4.1.1). Experts delete runs/games/groups outright from the
  page (confirmation dialog + mandatory public reason); the Committee deletes
  member records from its own panel (`/committee/`, never from the member's
  page: a delete button on a profile reads as a threat; refused while they
  authored runs; a seated member is the Founder's alone; the Founder is
  nobody's). Every deletion lands in
  `deletions.json` and the site log; a deleted run's own forum announce
  topic is closed with the reason posted into it (never deleted: member
  replies stay readable) and Discord is notified, both best-effort after
  the archive write; deleting a game deletes every run in
  it, one logged entry per run beside the game's own, because the use case
  is content that should never have been archived (rule violations, spam).
  A genuine work in a wrong game record is moved by an expert through
  `/submit/?move=M1234`, never deleted with the record. The expert must cover
  both games; `/api/run/move` relocates the intact run folder, changes
  `run.json`'s game/category and invalidates verifications bound to the old
  goal, records who/from/to/why in `edits.json`, and commits the whole
  correction once. A move is refused when the run lacks values required by
  the destination category; structural correction never invents scoring.

### Edits (the record can be corrected; the history always shows)

**The general voiding rule: an edit voids exactly the acts that attested
what it changed.** A change to the run's **goal or scoring** (its category,
stated time or any metric value) invalidates every live verification (the run leaves the
ranking until verified again). A change to its **reproduction
information** (the movie file, the tool it plays in, the files it was
made against) invalidates every live reproduction (they synced the old
setup). Nothing else voids anything:
encode, notes, dates, disclosures and authors are free. The archivist
enforces this on both edit paths (`SCORING_FIELDS` / `REPRO_FIELDS` +
`metric:*` in `void_acts_for`), logs it, and a dry run announces it
(`would_void`), so the Edit run form asks "are you sure" before sending.
The prefilled record sent back unchanged is never a change: only a real
difference is recorded or voids anything. Times are compared at the
resolution the time picker can express: every value the picker is handed
(the record, an import from the movie, an import from the encode, a
restored draft) is rounded once to whole milliseconds, and the archivist
compares the value it gets against that same rounding. A round trip is
therefore silent even when the stored duration is finer than a
millisecond, and a correction of one millisecond is still a correction.
This is what keeps replacing a video link from touching the scoring.

- **One "Edit run" panel serves authors, covering experts, and the Steering
  Committee** (`/api/edit`):
  notes, emulator, completion date, goal description, encode, stated time
  (whenever the category ranks by it), metric values, the movie file, and
  (for covering experts) same-game category/subcategory changes (`goal`,
  applied atomically before description, metrics, and time so transitions
  between Unclassified and defined categories validate and clear stale
  unclassified descriptions in one commit).
  Authors may also revise the author list (refused if it would credit somebody
  who already acted on the run) and manage **supplementary files** (add new,
  replace, or delete existing attachments; same validation and caps as
  submission's attachments, counted together; stored under `attachments/` with
  role `supplementary`).
  **Steering Committee members and site-wide experts** may also revise a run's
  author list through `/api/edit`, with a mandatory public reason (2–500 chars)
  logged with the before/after author names in `edits.json` (and still subject
  to the same non-author self-act conflict check); a Committee member without a
  covering expert scope edits the author list and derivative-work attribution
  alone. **Derivative-work attribution** (`derivedFrom`, free-text Markdown,
  2–1000 chars) may be declared optionally by the submitter on `/submit/` to
  credit source movie URLs, original authors, license, and changes without
  attaching unwilling original authors to `authors`; after archival, only
  covering experts and the Steering Committee may add, edit, or clear it via
  `/api/edit` (logged in `edits.json`, voiding no acts). Whenever `derivedFrom`
  is set, the generator appends `and others` (with a hover preview) everywhere
  the author list renders (cards, leaderboards, browse, search, contribute,
  run header, run log, SEO) and renders a prominent Derivative work callout
  below the run page's video player with auto-linked URLs/run references and a
  standard notice that the original authors did not co-submit the run and may
  claim co-authorship, request name removal under Terms 4.9, or request
  removal of the work under Terms 4.10. Scoped (game,
  group, or system) experts using the panel must state a public reason (2–500
  chars) and never touch the author list or the uploads; their changes log
  exactly like `/api/expert/edit` ones. Replacing a movie invalidates the live
  reproductions that synced the old file, but keeps those historical acts in
  the roster marked **Obsoleted**; the run then needs reproduction again.
- **Experts** additionally correct structural facts through
  `/api/expert/edit` (API; the old per-field run form is retired from the
  page): a run's goal (existing options; unclassified refused while live
  verifications exist); a game's title
  and thumbnail (validated image ≤256 KB, shown on the page and preferred by
  the game card); a category option's label, rule or metrics (target
  `sys/slug:option`); a group's title and composition.
- **Moving a run between games** uses the submit form in a separate expert-only
  move mode (`/submit/?move=M1234`, reached from the run's Expert menu). It
  keeps only two panels: destination game/category/subcategory, then the public
  reason and Move. Newly created games or categories require refreshing this
  already-open form. An expert must cover both the source and destination
  game.
- Every edit, both kinds, is an event in `edits.json` (who/from/to/why;
  author revisions auto-reason "The author's own revision.") and reversible
  through git. Run pages carry a small "change history · N revisions" link to
  the folder's commit history, and each run has its own audit log at
  `/runs/<id>/logs/` detailing its full history of edits, reports, cases,
  and moderation actions. **What may never be edited by anyone through
  us**: the author list beyond the logged `/api/edit` path for the run's
  authors, the Steering Committee, and site-wide experts, and forum posts. Bulk sweeps over
  member content are forbidden absolutely; problems with member content go
  through reports/cases/invalidation.

### The notes language (run notes, rules, act notes)

**One language, one renderer.** Run notes, game and category rules, and the
free-text notes on acts are written in **CommonMark with the GitHub
extensions** (tables, strikethrough, autolinks, footnotes), plus this site's
additions, all built from three mechanisms: **attribute lists**
(`{#id .class key=value}` after a heading, image, fence or span), **bracketed
spans** (`[text]{.small}`; small, quote, sup, sub, frames) and **fenced
directives** (`:::name{attrs}` … `:::`, one more colon per level of nesting;
quote, div, tabs/tab, toc, embed). Site references are `[M100001]` (a run:
game, category, time and authors, with a hover thumbnail) and `[user:Name]`
(a member), or the same as links, `[label](run:M100001)`. Raw HTML is never
rendered (it shows as text; a comment shows nothing), links are limited to
http(s), mailto and in-page/relative paths, attribute lists keep only what
each element is known to take, and `#` is the second heading level on a
page (the run's title owns the first). `archivist/markup.py` is the only
renderer (built on a CommonMark library, not regexes): the generator renders
published pages with it and the archivist renders every live preview with it
(`/api/preview`), so a preview cannot drift from the page. The formatting
guide at `/formatting/` documents it from the same list the tests use. Because
attachable filename extensions (such as `.py`, `.sh`, `.md`, `.nl`, `.pl`,
`.mc`) overlap with country-code TLDs that linkifiers otherwise auto-link as
external websites, bare filenames with attachable extensions are resolved against
the run's attached files: attached filenames link to the attachment's raw
archive URL, unattached ones stay plain text (requiring explicit link syntax
when a hyperlink is intended), while website TLDs (`.com`, `.ua`, `.org`, etc.)
and explicit `http(s)://` URLs still link out as before. The
submission notes field keeps Markdown as plain text and offers a toolbar for
common inline and block constructs, links, and tables; its Ctrl/Cmd shortcuts
work on both desktop platforms. Pasting an HTTP(S) URL over selected notes
opens an editable link confirmation, and the Link action edits a link or bare
URL at the caret. The formatting guide documents the common shortcuts and briefly distinguishes
standard Markdown, shared extensions and site-specific references; its
intro identifies both run notes and game and category rules.

**A run says which language its notes are in.** `run.json` carries
`notesFormat: "markdown"`; absent means the notes are in the older dialect
(every run written before the flag, and every import). Every new submission
writes the flag. The generator picks the renderer by the flag; the older one
is kept only to display such runs and is never offered for new writing.

**Upgrade happens on edit, by the person, never behind anyone's back.** The
edit form asks the archivist for the run's record; for a run on the older
dialect the archivist upgrades the notes text (`archivist/notes_upgrade.py`,
a one-way converter through the old parser's own rules, escaping whatever
literal text would otherwise turn into markup) and the form shows the
result as if it were what was stored. Saving the edit, whatever else it
changes, stores the notes in the new language and sets the flag; the form
declares it with `notesFormat`, so a script that posts old-dialect text is
never misread. Opening the form and leaving changes nothing. Upgrade
loses nothing visible: a table without a header row gets an empty one, a
ragged table is padded, header cells below the top row become bold, viewer
conditionals are flattened, a footnote line nobody refers to stays text; each
of these is said to the editor in a notice above the notes. References to
other sites (movie and submission numbers, wiki paths) become ordinary links
to the site named by `LEGACY_SITE_URL` in `/etc/archivist.env` (unset, they
upgrade to their plain labels and the notice says so); a movie reference
that is a run here becomes a run reference. This is the person's edit, shown
before it is saved, logged like any other notes edit and reversible through
git; nothing converts runs in bulk.

---

## 5. Games and groups: lifecycle

- **Creation is free and real on arrival**: anyone creates a game or a
  category through the dedicated creation pages (never from inside the
  submit selectors; see §5 metrics); it exists the moment it is made. **Ratification is retired as a mechanism** (2026-08-20):
  nothing is provisional, nothing waits for a vouch. This is about content
  taxonomy only: **a name claim still waits for the Steering Committee**
  (§6); identity is a judgement, not a creation. The counterweight is
  the fast lane: a creation that should not exist is deleted by an expert,
  logged, and reversible through git. Historical `ratifiedBy/At` (and
  `rejected`) fields survive on old records and in the site log's
  ratifications section as the record of who vouched while the mechanism
  existed; the validator keeps only their internal consistency.
- **Groups are acts, not hand edits**: `/api/group/create` (only games you
  already speak for) and `/api/group/edit`; every change logged. The edit's
  `add` refuses a game that already has a home (409); `move` is the explicit
  transfer, pulling each game out of whatever group held it. The group page
  offers "Move games into this group": a filterable checkbox multi-selector
  of every game not already in it (new games are made on the create page,
  not from group pages).
- **A game leaves through deletion** (public reason; its runs survive in the
  system's Uncategorized game). **A group is deleted outright the same way**
  (covering expert, public reason): its games become ungrouped and
  the derived Uncategorized group gathers them; that group is computed from
  whatever no real group claims, so it can never be deleted. The old
  ask-then-decide removal-request flow is fully retired (2026-08-21):
  endpoints gone, UI gone, and nothing in the archive ever used it.
- **The game editor** (`/games/<key>/edit/`, linked from the game page's
  Expert menu, revealed only to covering experts, enforced server-side):
  edits one local draft of the whole game record (title, thumbnail, game
  properties, categories with their rules, metrics, subcategories, and the
  order of both levels; unused categories are deletable while categories
  holding runs stay protected). Thumbnail uploads are guided toward 16:9
  and prepared in the browser: experts may apply a locked 16:9 crop,
  otherwise the client uploads the largest centered 16:9 crop (validated
  and size-capped server-side without letterboxing or pillarboxing).
  Nothing writes until the single **Save all changes** at the bottom, which
  submits the draft's ordered operations atomically to
  `POST /api/game/edit-batch` under one public reason (falling back to the
  individual endpoints like `/api/category/add` and `/api/category/delete`
  only for direct API callers): all operations validate in memory before
  any file changes, record individual per-field entries in `edits.json`,
  and land as one archive commit, one validation, and one site rebuild. If
  any operation fails, nothing is committed and the draft stays intact. The
  page shows "N changes pending: …" as you go, guards the tab against
  leaving with unsaved changes, and carries no governance acts (game
  deletion lives on the game page's Expert menu alone).
- Every game and group page ends with the **Expert menu** (§9) holding the
  governance acts for those entitled; content editing lives on the editor.
- **The game log** (`/games/<key>/logs/`, linked from the game page header and the
  Expert menu), **the group log** (`/groups/<key>/logs/`, linked from the
  group header and Expert menu), **the system log** (`/systems/<key>/logs/`,
  linked from the system header and Expert menu), and **the member log**
  (`/authors/<slug>/logs/`, linked from the member profile header): dedicated audit logs displaying the unabridged
  history of metadata revisions, curation or membership changes, run reports,
  cases, and moderation actions across all runs in that scope. Member logs record both
  actions on the account (roles, identity attestations, reports, cases, and moderation targeting the member's runs or contributions)
  and actions by the account (revisions, moderation invalidations, reports filed and resolved, disputes opened and voted).

### Game properties

A game record carries, beyond title and system, four optional facts about
the game itself: **released** (first public release, at whatever precision
is known: `YYYY`, `YYYY-MM` or `YYYY-MM-DD`, shown as "1989", "March 1989"
or "3 March 1989"), **unofficial** (a ROM hack, mod, fangame or other
unofficial release; absent means official), **discord** (a permanent invite
to the game's community server; only `discord.gg/…` and
`discord.com/invite/…` are accepted) and **website** (the community hub,
wiki or leaderboard), **rta** (where the real-time records live, e.g.
speedrun.com) and **rules** (game-wide rules, the notes language up to 2000
characters, composed above every category's own rule in View rules; #64). They are set at creation by whoever creates the game,
and afterwards by a covering expert through the game editor,
one logged edit per field; an empty value clears the field.

**Who speaks for a game shows closest scope first** (#65): the game page's
expert line names the game's own experts (marked with a muted `Game` pill badge),
then its group's (marked `Group`), then its system's (marked `System`), and rolls
site-wide experts into a quiet "+N site-wide" count whose tooltip carries the
names; nothing renders when nobody holds a game, group, or system scope. Group
and system pages likewise name their own experts (marked `Group` or `System`)
with a "+N site-wide" rollup; the permission data the action zones read keeps
the full covering union.

The game page
shows the release date and the unofficial mark as chips beside the system,
and the links as buttons in the header, opened apart and referrer-free.
Group and system pages sort their cards by stars, views, title or release
date (oldest first, undated last) and can hide unofficial games. The slug
is derived from the title and is never typed in: it is the archive path
and every link into it, so the folder is the address and the archive reads
without an index. An accented letter keeps its letter (Pokémon
is `pokemon`, issue 114), in game, category and member addresses alike. A
game created under a wrong name is fixed in the game editor: the expert
corrects the title, and when the new title makes another address the editor
offers to move the game there (#119), as the last step of the save so the
save's other edits still find it. The move is one logged expert edit
(`field=address`; the value can only be the address the title makes, and
one that is another game's, or that still forwards to another game, is
refused) and one commit: the folder moves whole, each of its runs' `game`
field follows (that line alone changes), the groups holding it follow, and
an expert appointment over the game alone is ended at the old address and
given at the new in `roles.json`, because a held scope must name a game
that exists. No movie, note or credit changes. A game that moved names the
addresses it had in `game.json` (`formerKeys`;
the validator refuses one that is a game's address today, or one two games
claim): each keeps a page that forwards to the game and its log, what the
edit log recorded under it is read as the game's history, and the
archivist renames its forum tag to the new address, or merges the old tag
into the new one when that exists already. Links to the old folder on
GitHub, in forum posts written before a move, stop resolving; the site's
own old address keeps forwarding.

### Per-category metrics (shipped 2026-08-20)

A category defines what it ranks by.

- **Model**: a category option may carry `metrics: [{key, label, type:
  time|number, better: lower|higher, unit?}]` (schema-checked, at most 4).
  Array order IS the tie-break hierarchy; the first entry is the primary
  metric, shown wherever time shows classically (browse, thumbnails, home
  shelf, member lists, group records). The reserved key `time` (which a
  metric labeled Time slugifies to) is the run's classic time: stated by the
  author like any other metric, stored as `duration`, importable from the
  movie file or the encode on demand; metrics and the movie are fully
  decoupled. **Absent `metrics`
  means the implicit classic metric** (real time, lower better): zero
  migration. **An explicit empty list `metrics: []` means no metric**: a
  purely artistic category that still requires verification to rank
  (pending runs wait in Pending), stores no stated time or metric values,
  ranks verified runs purely by ★ stars descending (earlier submission
  breaks ties), and shows every verified run on the board without
  author-set History hiding. Runs store stated values in `run.json` `metrics: {key: number}`
  (times as seconds); `0` means "not yet stated", renders as the dash and
  sorts LAST at its level regardless of direction, falling through to the
  next metric. The final tie-break is the submission date (imports: original
  publication), earlier wins, so ranks are always plain 1, 2, 3.
- **Verification attests the goal and the scoring**: metrics order the
  achievers, and editing a stated value afterwards voids the live
  verifications (the general voiding rule above); dishonest values that
  slip past are a moderation matter.
- **Derivation lives in the generator only**: `model.py` `run_metric_defs`
  / `metric_value` / `rank_key` (comparator), `render.py` `fmt_metric` /
  `primary_metric_html` / `primary_metric_text`. The archive stores facts;
  nothing ranking-shaped is written.
- **Submission**: the category's stated metrics are required fields; they
  appear on category pick in a **dashed-edge box** in the Scoring panel
  (segmented h/m/s/ms for time-types, number+unit otherwise; posted
  as `metric_<key>`, times as seconds). The stated-time input appears
  whenever `time` is among the category's metrics, whatever the movie holds;
  a time-less or no-metric category stores no duration at all (schema +
  validator enforce), and a no-metric category hides the dashed box and
  notes that verified runs rank by ★ stars alone.
- **Creation is everybody's; curation is the experts'**: any logged-in
  member creates a game (`/create-game/`: title, system, plus the first
  category) or a category (`/create-category/?game=<key>`, game locked).
  The game creation system selector sorts by name, ignoring case.
  Both forms share the **metrics editor** (up to 4 rows: label, type,
  direction, unit, reorder; fields use four columns when space permits, two
  in the creation form and one on narrow screens, with short name/unit
  examples and vertically centered controls; time is a row like any other,
  locked to type time and lower-is-better with a reserved badge, and a row
  labeled Time becomes the run's classic time; a **No metric** checkbox
  disables the rows and sends `[]` for a purely artistic stars-only category;
  keys derive from labels;
  `unclassified` refused; skipping metrics with No metric unticked yields
  the classic category). Entry points: "Create a game" on `/games/`,
  "Create a category" on every game page, and a question + button BESIDE
  the submit form's selectors ("Game not there? Create it") opening in a
  new tab so a half-filled submission survives. The selectors themselves
  never create. Both creations notify Discord and log to edits.json;
  `/api/game/create` and `/api/category/add` take any member (placing a
  game into a group still needs scope over the group). Only experts edit
  what exists.
- **Editing values**: authors state metric values at submission and may
  correct them via the author edit path (`metric_<key>` fields); experts
  via `/api/expert/edit` field `metric:<key>` on a run, both logged.
  Experts manage a category's metric definitions in the game editor
  (field `metrics`, JSON: empty string for classic, `[]` for no metric,
  array for custom): adding a metric writes an explicit `0` onto
  every run of that category in the same commit (nothing is unranked;
  experts fill values and the board re-sorts); switching away from time
  clears unused `duration` on video-only runs in that category; switching
  to a time-ranked definition is refused while video-only or unparsed runs
  in that category have no stated duration; removing a custom metric keeps
  stored run values, they just stop being read.
- **Leaderboards**: one column per metric of the category (classic shows
  the single Time column, unchanged; no-metric shows zero metric columns);
  a "Ranked by:" line names the
  hierarchy (or "★ stars (no metric)"); History deltas are direction-aware on the primary metric
  (frames against frames when time rules and both sides are movies).
  Browse coalesces Frames/Time into one untitled column showing each run's
  own primary metric (`Stars` / `—` for no-metric categories); a flat cross-category list has no honest metric sort,
  so browse orders by date/stars/title only. Browse filters by system, game
  group, status and **tool**. A run states its tool in its own words, so the
  filter reads a family out of them at build time and stores nothing: the
  catalog entry whose alias the text begins with (longest alias first, so a
  fork is not its parent), else a family of its own under the first word,
  else "Not stated". Each option says how many runs it holds, and teaching
  the filter a new spelling is adding an alias to the catalog the experts
  already curate. The run page's fact box keeps
  everything: frames, derived time when it exists, every stated metric with
  its label ("not yet stated" for 0).

---

## 6. Identity

- **Accounts are forum accounts** (Discourse, DiscourseConnect SSO). An
  account is a username, an email, a password (bcrypt). The site sets one
  session cookie (`tar_session`, signed, 14 days sliding — renewed by `/api/me`
  once a day of its lifetime has elapsed, Secure/HttpOnly/
  SameSite=Lax, since `toolassisted.run` and `forum.toolassisted.run` are
  same-site) after the SSO round-trip, which binds a short-lived
  `tar_sso_nonce` cookie (Secure/HttpOnly/SameSite=Lax) to prevent login
  CSRF; no cookie before starting login; no analytics anywhere. Open tabs
  re-check `/api/me` when restored from bfcache (`pageshow`), when returning to
  focus after a minute (`visibilitychange`, which also slides the cookie on
  long-lived tabs), on network `online` recovery after an unreachable state,
  and when another tab broadcasts a login or logout on
  `BroadcastChannel('tar-archive')` (reloading cleanly if the auth state
  changed and no form holds unsaved input, or offering a refresh pill if a
  draft is in progress). Signup requires agreeing to the four constitutional
  sections and the age floor (13, or the country's higher digital-consent
  age).
- **Held names**: every author name from the imported corpus (~1,284) is
  reserved in Discourse; nobody can register it but its owner. A name
  credited to an author from ANY other TAS site is held for them. Discourse
  refuses a held name in the same words it uses for a name somebody already
  registered ("Not available. Try Nymx1?"), which turns away the one person
  it is held for, so `/api/name/status` says which of the two it is (free,
  taken, held, unknown; the forum unreachable is never read as free, and the
  reserved list is read from the forum's own setting through a ten-minute
  cache). The forum's signup form asks it as the name is typed and explains
  the held case, through the theme component in
  `infra/discourse-theme/held-name/`; the claim page carries the same
  sentence for anyone who arrives there first. **A name somebody leaves
  behind is held too**: an approved claim renames the forum account, which
  frees the name the claimant signed up under, and a session carrying that
  name resolves through `claimedBy` to the name they hold now. Whoever
  registered it next would be read as them, with their likes, their
  verifications and their imports. The rename therefore reserves the old
  name in the same call that un-reserves the claimed one, and a rename that
  fails puts the claimed name's reservation back rather than leaving it
  open. The cookie carries the forum's `external_id` but identity is
  resolved by name, which is why the reservation, and not the id, is what
  holds this shut.
- **Claims**: `/api/claim/request` files one (one open claim per member);
  the claimant TYPES the name, and no page anywhere offers the held ones
  as a list: that list is the roll of people who have not come here, and
  handing it out is not ours to do. Every other registered thing is still
  picked rather than typed;
  the **Steering Committee alone** decides (`/committee/` panel), seeing a
  **masked** form of the requester's forum email (`jo***oe@e****.com`),
  computed live, shown only to those entitled, **never stored**: the
  validator refuses any `@` in `claims.json`. The claim form states the masked
  email disclosure, with the full policy explanation in a collapsed
  "More about identity claims" section below it. Approval renames the forum
  account to the claimed name, unlocks self-import, and PMs the person;
  denial requires a reason and PMs it. Committee members may also **attest**
  an identity directly, publicly naming how they verified it (the one place
  the archive accepts judgement instead of proof — token-based proof was
  abandoned because it depended on another site's permissions, §4.8). A ban
  or inactivity elsewhere never blocks a claim.
- **A claim supersedes the registration name**: approving deletes the member
  record the old name wrote at first login (validator refuses a name that is
  both a record and another record's `claimedBy`). Nothing recorded under
  the former name is rewritten; instead all three derivation layers resolve
  names through the `claimedBy` map (`canon()`): credits keep their text but
  link, score and self-act-check as the member they became. Live sessions
  follow the rename too (`session_user()` translates), so nobody is stranded
  behind their old cookie.
- **Nobody gets a profile they never asked for**: records exist only for
  members; a mere credit stays text (this was enforced retroactively by
  deleting seeded records and collapsing the archive history that held them).

---

## 7. tAr points

**One currency, tAr points**, recomputed at every build from the archive's
facts and never stored: every point traces to a run, a roster entry, a
star, a comment pointer, an edit event or a `createdBy`. It is the
Members page's ranking and the one number on a profile, the account menu
and the member log; the stars on a member's runs stay beside it as a
plain count (the ★ button, the per-run count, the home counter, the Most
liked shelf and the Unclassified ordering are untouched). **No currency
buys anything**: tAr points rank members and nothing else (a currency
without privileges is not worth gaming), and every act stays open to
everyone regardless of it.

The weights (`generator/model.py`, the one place they live; the Contribute
page prints them from the same constants):

| What | Who earns | tAr points |
|---|---|---|
| Authorship of an archived run, imports included | each credited member author | 500 |
| Your run gets verified / reproduced | each author, once per run each | 5 / 5 |
| First reproduction of a run | the reproducer | 100, +2 a day the run waited, up to 300 |
| Later reproductions | the reproducer | 20 |
| First verification of a run | the verifier | 50, +1 a day the run waited, up to 100 |
| Later verifications | the verifier | 10 |
| Creating a game, a group or a system | the creator | 20 |
| Adding a category / a subcategory | the creator | 10 / 5 |
| Starring a run | the giver | 5 |
| A star on your run | each author, per star | 50 |
| Your first post in a run's forum topic | the commenter | 10 |
| A member's first post in your run's topic | each author, per member | 5 |

Everything else pays nothing: importing a run (the authorship pays its
authors, the importer earns nothing), submitting one you are not credited
on, edits and moves, reports, cases, invalidations, appointments, claims,
deletions, withdrawals, visits (host state, not a fact), forum likes and
posts outside run topics, the bot's posts. Governance and moderation are
duties, not scores (Principles 1.7).

Rules around the table:
- **Never on your own run**: you cannot star, verify, reproduce, or be
  counted as a commenter on a run you are credited on (rename-resolved).
- **Points once earned are kept.** An invalidation, by an edit of the run
  or by an expert finding the act faulty, changes the run's status and
  never anybody's points; the author's verified and reproduced bonuses
  stay with it. The archive is permanent and so is what it paid. A star
  taken back or a post the forum deleted takes its points with it, because
  the fact is gone: those are the only points that ever go down.
- **What no longer stands pays nothing**: a withdrawn or deleted run, a
  game, group, system or category an expert deleted as junk (its
  `createdBy` leaves with it).
- **A credit without a record earns nothing** until its owner claims the
  name; the next build pays them everything at once. Co-authors each take
  the full payout: collaboration is not taxed.
- **No guard on audience payouts** (a friend starring every run you have
  is worth 50 a star): the posture of reward-first, punish-manually holds.
  Points mint immediately, contradiction opens a case, a pattern of farming
  is a human, logged, appealable matter, never automatic. Accepted residual
  risk, deliberately traded for openness and simplicity.
- **Hard-to-reproduce systems** keep their flag (it names the systems a
  reproducer should expect to fight) but pay no bonus.
- **Bounties** on the Contribute worklists are the first-act payouts as
  they stand today (rising daily to their caps); the lists sort by them.
- The weights are provisional; the community settles them (Governance 2.7).

**Surfaces**: the Members page sorts by tAr points (then runs, then name)
and keeps ★ and run count beside it; a profile opens with the number, a
one-line breakdown by source (reproducing and verifying · runs you
authored · stars and comments on your runs · creations · stars you gave
and runs you commented on) and the itemised ledger (date, what, where,
points), in which the audience lines are summed into "N stars given" and
"N runs commented on", never listed run by run: a profile says how much
somebody took part, not what they looked at. The Contribute page carries
the whole table in a "How tAr points work" disclosure below the worklists
(`#points`); the Members page and profiles link there. Those
links automatically open the panel. The **Contributor board is retired**: the Members page is the one ranking.

**Badge and medals**: one plain **Contributor** badge, earned by the first
tAr point, shown beside a name everywhere. **Medals** (#59) on the Members
page and the profile, little gold/silver/bronze discs with the achievement
in the tooltip, all recomputed from the facts: **W** and **M** for whoever
earned the most tAr points, from any source, in the last 7 / 30 days
(ties share), ten / a hundred / five hundred reproductions (R) or
verifications (V), twenty-five / a hundred firsts (1); one medal per
family, the highest earned.

The **Contribute page** is the public worklist: needs-verification and
needs-reproduction tables with rising bounties, recent contributions in
the side rail (the curation acts alone: the list sits beside the work it
is about), and open cases. Two controls below the worklists, "Rules"
and "How tAr points work", open full-width panels, at most one at a time;
both start closed unless a link targets `#points`. Without JavaScript, both
sections remain readable. A run page carries the board's ask ("This run needs help") only while the run is still waiting
for the verification that would rank it; an Unclassified run ranks by
likes, so it never asks. **No claiming, no assignment**: anyone may do
anything anytime; first to finish earns the most.

---

## 8. Architecture and data flow

Read `ARCHITECTURE.md` for the code map (MVC layout of generator and
archivist, module responsibilities). What matters designwise:

- **The archive is a plain git repo, no database, no LFS.** Facts in, derived
  state out. Layout: `games/<sys>/<slug>/{game.json, categories.json,
  runs/M<id>/{run.json, movie, notes.md, attachments/, reproductions/}}`
  plus `authors/`, `groups.json`, `roles.json`, `claims.json`,
  `edits.json`, `deletions.json`, `systems.json`, `schema/`, `validate.py`.
  Rosters are the facts (`reproductions[]`, `verifications[]`, `likes[]`,
  `comments[]`); the stored `status` is a checked cache that CI refuses to
  let lie. Invalidated acts stay on the record with by/date/reason. Games,
  groups and systems made here carry `createdBy`/`createdAt`.
- **Intake reads the archive's rules, it does not copy them.** The extensions
  intake accepts (`settings.allowed_movie_exts` / `allowed_attach_exts`) are
  this service's own roster narrowed by the lists in the archive's
  `validate.py`, and its size caps are clamped to the archive's; both are
  re-read when that file changes, and intake's own values stand in when there
  is no validator to read. Intake stricter than the archive is fine and
  deliberate (a movie must pack small to use the band between intake's 32 MB
  and the archive's 100 MB); intake looser is
  what archives a correct submission and then breaks the archive, which
  happened twice in a day (a `.chimeraProject` movie, two `.wch` watch
  files). A member hears no at the door, in the words of the rule.
- **A write answers once it is committed and validated on the server, and
  goes out to GitHub behind the answer.** A like used to wait on a fetch, a
  validation of the whole archive and a push, 4 to 6 seconds of git and
  network for a one-line change. Now a write cleans the tree locally
  (`checkout_branch`, no network), writes, validates, commits to the local
  checkout (durable on disk) and answers, in about 0.4 s on a full-size
  archive; the confirmation is the real one, never a guess the page might
  take back. The **syncer** (`gitstore.sync_once`, a background thread)
  pushes once writes pause (1.5 s with no new commit, ten at most, so a
  burst of likes commits each at once and goes out together, never slowed
  by a sync running beside it), fetches when a push is refused because
  GitHub moved and every `REFRESH_MAX_AGE` seconds otherwise, and puts
  whatever arrived from elsewhere under the commits not yet pushed (a
  fast-forward, or a rebase of ours on top). It touches the network holding
  no lock and takes the write lock only to change the tree, so a write never
  waits on GitHub. A GitHub outage therefore refuses nothing: writes are
  kept on the server and go out when it answers, and `/api/health` (`sync`)
  says since when and why they wait. Commits waiting more than ten minutes,
  or ours and a hand push changing the same file so the rebase stops, are
  said on Discord once (and their recovery); the second needs a person, and
  writes keep being accepted meanwhile. The deploy keeps a checkout's
  unpushed commits (it moves the archive to GitHub's state only when nothing
  waits), and the service pushes them as it starts. The cost of the design
  is a window of seconds (longer while GitHub is down) in which a commit
  exists only on the server's disk.
- **A write that would break the archive's rules is refused, not reported.**
  `gitstore.commit_push` stages, runs the archive's `validate.py`, and raises
  `ArchiveInvalid` if the verdict names a path this request wrote; the
  endpoint answers 422 with what the validator said, and `checkout_branch()`
  puts the tree back to the last commit, so nothing lands and nothing wedges.
  The validator runs with its result cache (`VALIDATE_CACHE`, kept in
  `.git/validate-cache.json`, outside the worktree): a game whose files' git
  blob ids are unchanged is replayed whole (including its `formerKeys` and
  report ids for cross-game uniqueness checks), `edits.json` validates newly
  appended events incrementally against the cached prefix, and
  `commit_push` passes `VALIDATE_ALL_STAGED=1` immediately after staging so
  the validator inspects staged blob ids directly without re-scanning
  untracked directories. Path-scoped staging (`git add -A -- <paths>`), an
  in-memory lock-guarded archive index (`gitstore.py` O(1) run, duplicate,
  topic, report-id, and `formerKeys` lookups), mtime-cached governance reads,
  batched `edits.json` writes (`log_edits`), an LRU thumbnail cache in
  `providers.py`, parallel Discourse topic creation outside `gitstore.lock`
  over a pooled keep-alive `DISCOURSE_API_URL` transport, and `GET
  /api/build/wait?serial=N` long-polling keep write roundtrips fast and
  non-blocking. Role checks verify membership before consulting two-factor
  state so ordinary members never trigger forum lookups, and only mutating
  commits stamp an archive `serial`. The validator runs in a validator host
  that has already imported `jsonschema` and forks a child per run; the
  service warms the cache at startup, while CI and the daily sweep validate
  from scratch.
  Refusal beats reporting
  because 2.8.2 forbids rewriting history: an invalid state that lands is in
  the archive for good. Only complaints about the paths this write touched
  can refuse it, since a gate that took the whole verdict would turn one bad
  record anywhere into a total outage of writes. Problems elsewhere are
  logged and left to the daily sweep, as is a validator that could not run at
  all (absent, no `jsonschema`, crashed, hung), which has said nothing about
  the content and so never blocks a member.
- **Reads take what is on the server's disk.** Permissions are read out of
  the working tree, so content pushed from elsewhere (an appointment, a role
  event pushed by hand) arrives through the syncer's own fetch; a read that
  finds the last fetch older than `REFRESH_MAX_AGE` wakes it and answers from
  the tree it has, and `refresh_archive(0)` (publishing, the operator's
  rebuild, the role reconcile) syncs before answering. `ArchiveUnreachable`
  remains the typed, JSON-answered error for a fetch that fails where one is
  awaited.
- **Nothing under `/api/` answers in anything but JSON, whatever failed.**
  The two typed errors above are failures somebody had already met, and
  handling them one at a time only ever covers the last one. So
  `unforeseen_failure` is registered for `Exception`: any error no other
  handler claims answers `{ok: false, error, ref}` with status 500, where
  `ref` is eight hex digits written to the log beside the traceback. The
  answer never carries the exception's text or a path on the server, since
  what an unknown failure says is unknown too; the reference is how the
  operator finds it. One failure is worded for what it is: an `OSError` that
  says the service may not write a file inside the archive (`EACCES`,
  `EPERM`, a read-only or full filesystem) names the file as the archive
  names it and says that trying again will not help, because it will not.
  Flask's own refusals under `/api/` (no such route, wrong method, a body
  over `MAX_CONTENT_LENGTH`) are JSON by the same handler, with their own
  status; pages outside `/api/` keep the answer a browser expects. A write
  that fails this way has changed files it never committed, and reads decide
  from the working tree, so the handler calls `gitstore.distrust_checkout()`:
  the next request, a read included, puts the tree back to the last commit
  first, rather than reading a system that was never created as "already
  here".
- **The page tells an answer it cannot read from a request that never
  arrived.** `post()` and the import page's own fetch parse every answer as
  JSON. A body that is not JSON (a proxy's error page, or anything that slips
  past the rule above) is reported as "the archivist answered (HTTP 502) with
  nothing this page can read", states that it is reachable and that nothing
  is confirmed as written, and asks for a reload before another try. Before
  sending a form and again if `fetch` rejects, `post()` also probes selected
  upload files so a file that changed, moved, or was removed on disk names the
  file and asks the member to re-select it rather than calling the archivist
  unreachable. Only a fetch that rejects with readable files is called a
  network error, because only then is "the archivist may be unreachable" a
  thing the page knows.
- **Three derivations must always agree** (change all or none):
  `archivist/records.py::sync_status`, the archive's `validate.py`, and
  `generator/model.py::eff_state`. Same for rename resolution
  (`identity.py::current_name` / `canon()` in the other two).
- **The archivist** (Flask, VPS, `/opt/archivist/`, systemd `archivist`) is
  the archive's single writer: validates mechanically (parse + schema, no
  emulation), runs the archive's own `validate.py` over the tree before it
  commits, commits, and pushes in the background over SSH with a deploy key
  (`GIT_SSH_COMMAND` in `/etc/archivist.env`, so any fresh clone can push).
  Identity: session first, shared key + explicit username as operator
  fallback; cookie-authenticated writes are CSRF-guarded by Origin. Reads
  refresh the checkout at most every 20 s; role projections reconcile to the
  forum every 600 s. Reached publicly at same-origin
  `https://toolassisted.run/archivist/` (and also proxied on
  `https://forum.toolassisted.run/archivist/` for SSO/compat); nginx
  terminates TLS and proxies to the Waitress server over the loopback
  (`127.0.0.1:8100`), so 8100 is neither public nor encrypted and the
  service holds no certificate. **It runs unprivileged**,
  as the system user `archivist` under a systemd sandbox (`ProtectSystem=
  strict`, an empty `CapabilityBoundingSet`, `SystemCallFilter=@system-
  service`; exposure 1.7). It parses untrusted uploads in 25+ binary formats,
  so a parser bug has to cost a service rather than the machine: the archive,
  the built site and its own state directory (`/opt/archivist/state`) are
  all it can write, and its code is root-owned and read-only to it. Its
  `archivist.py` remains the executable Flask/Waitress entrypoint;
  feature-grouped endpoints live in `archivist/routes/`. Movie parsers,
  notes rendering and the consenting-member import flow use their own
  same-named Python packages while retaining their existing public imports.
- **Run visit counters are operational state, not archive facts**: the run
  page's script POSTs `/api/visit` (no auth; a visit is anonymous, and
  counting from the script keeps plain crawlers out), the archivist
  deduplicates per visitor IP per run per hour in a bounded in-memory map
  (never storing addresses on disk), tallies into `visits.json` inside
  `/opt/archivist/state/` (`VISITS_FILE`; backed up daily in the encrypted
  state tarball, never committed to git), and the page shows the number live
  in a small grey eye badge in the header chips.
- **The generator** builds the whole site from the archive checkout
  (`generator/build.py <archive> <out>`; `ARCHIVE_REF` names the branch in
  links). Frontend is real files, shipped with `ENCODE_HOSTS`/`ENCODE_NAMES`
  provider substitution, `?v=` query rewriting on relative ES imports, and
  `.gz` precompression for nginx `gzip_static`: `assets/app.js` is the
  **shared, page-agnostic** ES module every page loads (nav, account menu,
  view-as, the type-to-find picker, clickable table rows, the busy/note/mark
  helpers, file rows, the metrics editor, navbar instant search); every
  page-specific behavior lives in a real per-page module
  (`assets/page-home.js`, `page-library.js`, `page-run.js`,
  `page-run-video-float.js`, `page-game-edit.js`, `page-submit.js`,
  `page-create.js`, `page-panels.js`, `page-member.js`, `page-import.js`,
  `page-claim.js`, `page-contribute.js`, `page-search.js`, `page-system.js`,
  `page-tools.js`, `page-core.js`, `notes-formatting.js`),
  each declared through the page renderer's `scripts=` and each importing
  the shared bindings it needs with an explicit `import … from './app.js'`
  (all in `assets/`, so the import resolves the same regardless of how
  deep the HTML page itself sits). Pages embed JSON blobs the client reads
  (always `.replace('<', '\\u003c')`-armoured). Site-wide search is common
  across games, game groups, systems, runs, and authors: pre-computed at build
  time into a lean standalone `assets/search-index.json` asset (including indexed
  game and run counts for systems and groups), lazy-loaded on demand by the client
  runtime for an instant, keyboard-navigable navbar dropdown, and presented in full
  with match-strength relevance ranking, per-category pagination, and tabbed filtering
  on `/search/`. **Pages are long**: every paged list (tables, the browse
  and search results, the game and system card grids) holds all its items
  already and paging only hides the rest, so a page shows plenty: 100 rows
  (50, 100, 250 or 500 to choose from) and 96 cards (48, 96, 192 or 384,
  plus All where a grid offers it), the reader's choice remembered per list
  in the browser. Navigable table rows share one delegated handler: left-click
  follows the row, Ctrl/Cmd-click and middle-click open a new tab; actual
  links and controls inside rows retain their native behaviour. Ctrl/Cmd-click
  on other cells suppresses Firefox's native table-cell selection; ordinary
  text selection is preserved. The Contribute
  worklists keep opening runs in a new tab even on an ordinary click. The
  primary destination is also a real link. Run arrival dates come from
  git history (`fetch-depth: 0` in CI), falling back to
  `importedAt`/`submitted`.
- **The pipeline**: the archivist is the publisher. The moment a write
  commits, `archivist/sitebuild.py` rebuilds the site, refuses any incomplete
  build (the same guard CI applies: every run has a page, core assets exist),
  and swaps an atomic `current` symlink that host nginx serves. It builds from
  a clean git worktree snapshot in the builder's directory (`site/.archive`,
  sharing objects; `SITE_BUILD_TREE`; the archive's parent is root's, so
  nothing can be made beside it), which nothing writes, so **a write never
  waits on a build**. To keep rebuilds in the sub-second to few-second range,
  `sitebuild.py` drives a persistent, secret-free warm builder worker
  (`generator/worker.py`, spawned under `safe_subproc_env()`, auto-restarted
  when website code changes or on timeout/error, with one-shot `build.py`
  fallback) backed by content-addressed caches in `SITE_CACHE_DIR`
  (`site/.cache`, outside the build output): bounded-LRU git blob-OID keyed
  JSON/text reading (with per-build active-OID sweeping so superseded edits
  never accumulate in worker RAM), incremental git arrival timestamps,
  deterministically optimized & hardlinked immutable media (`/thumbs/`
  progressive JPEGs capped at 800×450 alongside 480×270 WebP card variants,
  `/shots/` JPEGs capped at 1280×1280, preserving exact URLs while extending
  GitHub Pages 1 GB runway past ~7,000 runs), cached wall JPEGs (`compose_wall`
  runs in parallel on misses and tolerates corrupt/bomb images safely),
  reference-tracked `notes_html` caching, compiled Jinja2 templates, periodic
  `st_nlink == 1` disk cache garbage collection across `media/`, `cardthumbs/`,
  `walls/`, and `blurhash.json`, and exact per-page input fingerprinting with
  hardlink reuse from the previous build (`page_manifest.json`). Sitemaps
  automatically switch to a chunked `<sitemapindex>` above 25,000 URLs,
  `assets/news.json` caps at 50 events per member, home shelf expansion caps at
  840 cards before `/browse/` takes over, and renamed members (`claimedBy`)
  keep forwarding stubs at `/authors/<old>/` and `/authors/<old>/logs/`. Every
  build remains byte-for-byte identical to a cold build (`tests/test_incremental_build.py`
  enforces this via `golden_diff` across mutations). The generator is told where
  `visits.json` and `BLURHASH_CACHE_PATH` (`site/.cache/blurhash.json`) live.
  A burst of commits coalesces into one rebuild, callers can wait on a
  specific archive serial via `sitebuild.wait_for_serial()` (waking early if a
  build fails), and a failed build keeps the previous site serving (builder
  state, worker thread liveness, sync health, and Discourse circuit-breaker
  status are observable via `GET /api/health`, which returns 503 if a core
  background thread dies). Startup reaps any stale `.git/*.lock` files left by
  an OOM/SIGKILL crash regardless of age, disables uncontrolled background
  `git gc --auto`, debounces GitHub Pages standby dispatches
  (`SITE_DISPATCH_DEBOUNCE_SECONDS`, default 15 minutes), and keeps all
  outbound video-host and Discourse HTTP calls outside `gitstore.lock`.
  Content arriving from elsewhere is caught by the refresh loop
  (HEAD moved → rebuild). **GitHub Pages remains the hot standby**: the
  same push still fires the website's `deploy.yml` dispatch
  (`WEBSITE_DISPATCH_TOKEN`, debounced so bursts stay below Pages' 10
  deploys/hour limit; `reason=archive-content` skips the code-test
  gate), the archive repo's `rebuild-site` job (ungated, nothing before it,
  for the commits the archivist did not make: our own pushes, a merged PR)
  and a six-hourly schedule back that up, and Pages keeps a complete, current
  copy of the site that one DNS change puts back in front. The archive repo
  validates nothing on the push path any more, because the archivist refuses
  a bad write before it becomes a commit; what remains there is a daily
  sweep, which reports what reached the archive around that gate. Website pushes run the full suite
  before touching either origin; a red suite keeps the last good build
  everywhere.
- **The site serves its own images**: thumbnails at `/thumbs/`, proof
  screenshots at `/shots/` (raw.githubusercontent 429s a page with hundreds
  of hotlinks). Movie downloads stay on raw, one click at a time.
  Images carry Blurhash placeholders precomputed at build time via a vectorized
  discrete cosine transform with cached lookup tables and precomputed basis
  matrices (Uploadcare faster blurhash optimizations). To eliminate placeholder
  pop-in and ensure instant first-paint placeholders with zero network requests
  or script delay, the build embeds a compact 16x9 WebP data URL (~100 bytes)
  directly into the inline background CSS of thumbnail, poster, and collage
  tile containers, alongside `data-blurhash="..."` on the image tags. Full
  images fade in cleanly on load via frame-quantized steps (`steps(3)`), with
  client-side canvas decoding retained as a progressive enhancement for dynamic
  elements. A persistent build cache (`.cache/blurhash.json`, retained across CI
  builds via GitHub Actions cache) stores results keyed by each image's 16-byte
  content hash, ensuring instant incremental builds while automatically
  regenerating placeholders whenever an image changes.
- **Encodes come from six platforms** (YouTube, Niconico, Bilibili, Vimeo,
  Dailymotion, Internet Archive), registered once in
  `archivist/providers.py`: hosts + id pattern (both must match) + embed URL
  + thumbnail source. Everything (validation, players, submit copy, client
  host list, import resolution) derives from the registry; adding a platform
  is one entry. Internet Archive thumbnails are resolved from `/metadata/{id}`
  (the derived `.thumbs/` video frame, falling back to `__ia_thumb.jpg`) rather
  than `/services/img/{id}`, which returns placeholder PNGs for missing and
  still-deriving items. Twitch absent (authenticated thumbnails); Dailymotion
  cannot prove existence (community catches dead links).
- **A run has one verification encode and may have alternates beside it.**
  The first entry of `encodes` is the **verification encode**: mandatory,
  the one a verifier judges, and the run's `thumbnail` is a frame of it; it
  carries no title and is never moved. Up to five alternates may follow
  (another angle, a commentary, a higher resolution), each with a **title**
  (1 to 60 characters, required), a **description** (up to 300, optional),
  both plain text, and a selector thumbnail of its own, taken from the video
  when it is added and kept in the run's folder as `alt-<hash>.<ext>` (the
  archive's validator accounts for it as it does for the run's own). The
  same video is listed once, whatever address it is written under, and a
  link no thumbnail can be had from is refused, as the verification encode's
  is.
- **The main encode** is the one the run page opens on and whose thumbnail
  stands for the run everywhere: cards, walls and collages, hover cards, the
  page's Open Graph and VideoObject, and the Discord notice of a new run.
  By default it is the verification encode; one alternate at most may be
  made main instead (`"main": true` on it, which the validator refuses on
  the first encode, twice, or on an alternate without a thumbnail). Making
  one main moves nothing: both encodes persist, the verification encode
  stays first in the record and stays the one verified, and the run's own
  `thumbnail` stays its frame. The generator works the face out per run
  (`main_alternate`, `face_file`, `thumb_url`; `own_thumb_url` is the
  verification encode's frame), and the archivist names the same file for
  the Discord image. A mark the site cannot honour (no thumbnail on disk, a
  platform it does not know) leaves the verification encode main.
- **Stating them**: the submit form states the alternates as rows under the
  verification encode (link, title, description; add, remove, reorder, and
  **Make main**, a toggle: pressed, the row is main and its key reads
  "Main"; pressed again, the verification encode is main once more). The
  hidden `main_encode` field names the main row's link (empty: the
  verification encode), so a draft keeps it and an untitled imported
  alternate made main gets its thumbnail fetched then. The same rows are how
  the run's edit page changes them: an edit states the alternates as a whole,
  the main mark included (`alts=1` with `main_encode`), so a caller that
  knows nothing of them never erases them, and an expert's correction of the
  verification encode keeps them behind it (an alternate that is the same
  video as the new verification encode is dropped, its mark with it).
- **On the run page** the **selector** sits under the player, one key per
  playable encode with its thumbnail, title and description, the main one
  first and the rest in the record's order; the verification encode's key is
  named "Verification encode", and when the run has alternates the
  verification copy says to watch that one. Pressing a key puts that video
  in the player, and the key of the one playing is held down. **A run with
  no alternates has no selector.** Without script each key is a plain link
  to the video where it is hosted. An imported run's second bare link is
  offered as "Alternate encode" and may stay untitled: a title is asked of
  what a member states, not of what was there. Changing alternates or which
  one is main is logged like any edit (the log marks the main one) and voids
  nothing.
- **The forum** (Discourse, self-hosted): identity provider, discussion
  home, notifications. Every run gets a topic in the **Movies** category
  (id 13, `MOVIES_CATEGORY_ID`; created in the same commit as the archival,
  so the pointer is never lost). Its opening post says the run awaits
  verification and that the run page always shows where it stands; it is
  never edited afterwards (forum posts are never touched through us), so
  when the run's first verification lands the archivist says so in a new
  post in the topic (#121). Every game gets an **anchor topic** in
  **Games** (id 12) under its tag, and the tag page across categories
  (`/tag/<system>-<slug>`) IS the game's forum home, run topics included
  (`max_tag_length` raised to 60); a game that moves takes its tag along
  (`move_game_tags`, at start and on every reconcile pass), and runs archived
  during a brief Discourse outage have their topics backfilled automatically
  by `reconcile_loop`. Run pages proxy their thread through the archivist
  (`/api/discussion`, 60 s bounded cache with singleflight coalescing,
  concurrency cap, and a Discourse circuit breaker so a rebuilding forum fails
  fast without exhausting Waitress worker threads), fetching anonymously only
  for forum topic IDs recorded in the archive, dropping non-regular topics,
  moderator whispers and hidden posts, sanitizing post HTML server-side, and
  accepting replies session-only, posting under the member's own Discourse
  name. Admin API calls use `DISCOURSE_ADMIN_USER` instead of a hardcoded
  personal account. Theme components on the default theme: our own "toolAssisted tweaks" and the official **DiscoTOC**
  (#70: automatic table of contents; auto-applied in General and Emulators
  for posts with 3+ headings, insertable by any author from the composer
  gear elsewhere). Role groups on the forum
  are **printed projections** of `roles.json`, one-way, reconciled
  periodically; joining a forum group grants nothing. Private messages are
  never relayed anywhere.
- **The site answers on the apex and on www**, and the archivist treats both
  as its own origin (`SITE_ORIGINS`, the apex plus its www form, plus
  anything in `SITE_ORIGINS_EXTRA`): a credentialed response may name exactly
  one origin, so the caller's is echoed when it is ours and the apex is named
  otherwise. The CSRF guard on cookie writes accepts the same set. The apex
  stays canonical (pages link to it, and a redirect in front of the service
  is the tidier fix); this only stops a reader who typed www from being told
  the archivist is unreachable.
- **Discord notifications** (`DISCORD_WEBHOOK_URL` for community events,
  `OPS_DISCORD_WEBHOOK_URL` for private operational alerts such as sync
  divergence, build failures, and stuck fetches): one line per event,
  delivered by a single paced spool worker (`STATE_DIR/notify-spool.json`) that
  checks local `SITE_DIR/current` first, honours Discord `429 Retry-After`, and
  retries transient 5xx/network blips with exponential backoff up to 24 hours.
  Operational state (`visits.json`, `visits.json.bak`, `notify-spool.json`)
  lives in an archivist-owned `STATE_DIR` (when present) with `fsync` + atomic
  rename and debounced visit flushes so crashes never wipe view history.
  Links sit inside representative words (`<>` suppresses the preview); a movie
  is named the way people say it, the name carrying the link:
  `[\[SNES\] Prince of Persia](<url>) by eien86, Challenger`. Mentions
  disabled, sent only after the archive write landed, and
  **held until the page they link answers 200** (up to
  `NOTIFY_LINK_WAIT_SECONDS`). New-movie lines carry the run thumbnail (the
  main encode's) as an embed. Imports notify once per batch. **Every act names the category it
  was about** (verification, reproduction), since that is
  what was judged or synced. **Every edit is announced too**: a run revision,
  an expert edit of a run, game, category or group, a cross-game move, and a
  system correction, each naming the fields that changed, what the change
  invalidated, and the public reason where one was owed (an author revising
  their own work owes none). Forum posts relay through a HMAC-verified
  Discourse webhook, skipping PMs, moderator whispers, hidden posts,
  non-public categories (checked against the forum's public category list),
  and the bot's own posts; the same hook writes the run's comment pointer
  first (§4, idempotent, so a delivery the forum retries never reaches Discord
  twice) and handles the forum's post deletions and restorations, which are
  recorded and never relayed. `tools/backfill_comments.py` wrote the pointers for the replies
  that predate the hook, once, from the forum's public JSON.
- **Static-first is a commitment**: no server search endpoints, no
  server-rendered pages. Pages carry small indexes; per-game payloads are
  fetched from the archive's raw URL on demand.

---

## 9. UI rules (apply to every future surface)

- **The work is a "run", never a "movie"**, in every piece of copy: page
  titles, nav ("Runs"), buttons, Discord lines, log headings ("Run
  reports"), import flow ("Import my runs"). "Movie file" survives only as
  the name of the input artifact (the recorded inputs a video-only run
  lacks): "movie file", "movie format", "input movie". Member content and
  stored field names (`movie` in run.json) are untouched, as always.
- **Pick, never type**: anything registered (game, member, group) is chosen
  through a type-to-find selector, never a bare text box or a static
  `<select>` of everything. On the panels (expert, Committee, Founder) the
  member and game pickers are one shared widget (`armPicker` in the shared
  client runtime): it
  asks the archivist as you type, debounced (`GET /api/search?kind=members|
  games&q=`, a page of matches from a 20 s in-memory index), so no page
  carries the whole member or game list (#56); the group chips pickers fill
  their list the same way. Small registered sets (groups, systems, the
  roster) stay embedded; their `<select>` dropdown pickers mirror the
  themed visual treatment of `.gamelist` (customizable `appearance: base-select`,
  `var(--hairs)` border, 10 px radius, Signal Green highlight) with standard
  native fallback. **A picker never offers what would be refused**:
  the page keeps the eligibility rule (who already speaks for the scope, who
  is seated, which games are ungrouped) and filters the matches by it; grant
  lists offer who lacks, remove lists who holds. Free text only for things
  that do not exist yet, and author lists.
- **Buttons: one green, one verb.** Every action button is black-over-green
  (`.btn`; the "quiet" variant is the same green); only danger (red) and
  warn (amber) differ, because they mean something. Labels are a single verb
  ("Save", "Create", "Record"); exceptions need a real reason (navigation
  buttons name destinations, consent keeps its sentence).
- **A button is a key.** What can be pressed stands on a hard lower edge (a
  solid 3 px line in a darker shade of its own face, or in its own border
  colour when it is outlined; 2 px on the small keys: pagination, order
  arrows, attachment actions), and sinks onto that edge when pressed. That
  edge is what tells a button from a badge or a chip, which are flat. It is a
  line, never a blurred shadow, and the press takes one frame. A key that is
  held stays down: the page you are on, a fold that is open, the playing
  encode. Sort, view and category selectors use flat `.dimopt` pills on one
  level, with the active option highlighted in green; game pages accept
  `?cat=<ckey>` (and `#unclassified`) to open directly on a category board
  and keep `?cat=` updated on switch, while run, run-log, and game headers
  link their system and category chips to `/systems/<system>/` and the
  matching category board. One that cannot be
  pressed sits down too. Variants name their edge
  colour (`--edge`) and never their own shadow, so pressed and disabled look
  the same on all of them. A `<button>` and a link styled as one stand the
  same height.
- **Busy state**: every archivist-triggering button disables, sits down flat
  on its edge in greyscale, and spins (steps(8)) until the request answers.
- **The Expert menu**: every expert-only form on run, game and group pages
  gathers into one box at the very bottom — faint orange, dashed border,
  headed "Expert menu" — revealed only to covering experts, answering into
  its own message line.
- **Collapsed folds read as buttons** (bordered, monospace, standing on the
  same edge), never as bare text; open-by-default section folds stay
  headings.
- **Fail-proof inputs beat validated inputs**: the stated-time picker is four
  clamped number boxes, not a format to get wrong. Prefer this shape.
- **Voice**: no em dashes in user-facing copy (they read as AI-written); use
  periods, semicolons, colons, or " · ". The "—" empty-value placeholder in
  data cells is typography and stays. Notifications are one-liners.
- **Brand**: Signal Green `#22C55E` accent ("the color of a passing check");
  ink `#0F172A`/`#F1F5F9`; JetBrains Mono (technical/wordmark) + Inter (UI);
  surfaces on a soft ground with bold delineation (panels and the bar's
  rules 4 px, controls and small boxes 3 px, in hairline tokens dark enough
  to read against the ground in both themes; table rules stay finer);
  **frame-quantized
  motion**: CSS `steps()`, never easing. Assets in the `.github` repo's
  `branding/`.
- **Responsive traps**: `.wide`/`.narrow` are text-swap classes
  (display:none below 560 px) — never use them as layout modifiers; the
  layout modifier is `fullw`. Run pages use the full window (`wide=True` on
  `page()`); everything else keeps the 1160 px wrap. Nothing may scroll
  sideways at 360 px.
- **View as** (Steering Committee only): the account menu offers Yourself /
  Site-wide expert / Plain member / Signed out. Presentation only
  and per tab (sessionStorage, an amber fixed pill while active, one click
  back): the page reveals itself as the chosen role by filtering the baked
  role lists and page blobs client-side, while the archivist keeps treating
  every request as the real you — a pretend role must never reach the write
  path. A view-as key on a non-Committee account is ignored and cleared.
- **Honest failure**: an unreachable archivist shows an amber "archivist
  unreachable" marker with a retry; reading never needs the archivist.
  **Editing a run is the submit form in edit mode** (`/submit/?edit=M1234`,
  reached from the run page's "Edit run ↗"): one form, one set of rules, no
  second copy to drift. The record comes from the archivist's checkout
  (`/api/run/record`, with who may do what); every panel is open and
  prefilled; the game is fixed; category and subcategory are changeable by
  a covering expert only (their logged move edit); authors, the Steering
  Committee, and site-wide experts may change the author list (non-authors
  with a logged public reason; Committee members without a covering expert
  scope edit the author list alone); authors alone manage supplementary files
  (add, replace, delete); the movie file stays, a covering expert may replace it; non-authors state their public
  reason. "Save
  changes" asks the archivist first (dry run) and warns before an edit that
  voids the run's acts. No draft is kept in edit mode; "Discard changes"
  reloads.
  **Moving a run reuses the same submit shell** at
  `/submit/?move=M1234`: its subtitle identifies the run, game, authors and
  expert mode; the submission-policy prompt is hidden; Back to the run remains;
  and only the destination and agreement panels remain.
  The submit form is one form in six panels that unfold in sequence as
  the previous one is complete: 1 game, category, subcategory; 2 the run:
  encode (checked live), authors, completion date (today unless the author
  changes it, the reader's own today; the archivist refuses a date only once
  it is in the future everywhere, so against UTC+14); 3 reproduction
  information: the optional movie file, read at once by
  `/api/movie/inspect` with a status mark beside the picker: a spinner
  while it reads, a green check when it parsed, an outlined blue "!" when
  the format is unknown or unreadable, with a note saying the submission
  or edit continues but nothing is importable from the movie (the file is
  archived exactly as it is, `frames` 0), the tool and its version
  (assisted by presets, versions, cores, and quick chips; stored as free text), the files
  the movie was made against, supplementary uploads; a movie that says what
  it was made with (a Chimera project names its own version, the core and
  its version, and every file with its SHA1; the inspection answers it as
  `made`) arms a **From movie** button for the tool (on the tool
  question's first row) and one beside the files: a file already
  listed is left alone, one named without its SHA1 gains it; a Chimera
  project fills both by itself while they are empty (see **The stated time is the record**);
  4 scoring: the category's metric values, and the time, stated by the
  author (Import from movie fills it on demand when the movie parsed; a
  Chimera project fills it and the metrics that name what it measures by
  itself while they are empty); 5 submission notes: disclosures, notes, Preview;
  6 agreement and Submit, which appears once the notes have text, or once
  Preview was pressed for a run with none. An unfolded panel stays open, a
  folded one says what it waits for, without a trailing period. The game
  search uses a single input border, with its suggestion list positioned
  by an unstyled wrapper. A save or a submission is reported in
  two beats, like every other write: "Saved" at once, and the link to the
  run page only when the rebuilt site is serving that revision, so the link
  never opens the page as it was.
  The submit form arms the standard leave-page dialog once anything changes,
  and keeps a **draft** in the browser's localStorage (every field but the
  movie, which browsers refuse to restore; saved 300 ms after each change
  and flushed on `pagehide`, with a visible warning if storage is full or
  blocked; "Draft saved <time>" shown; restored on the next visit while
  protecting an existing draft when a `?game=` link opens a different
  game, and without letting async goal fetches overwrite fields already
  edited; dropped and reset in place on a successful submit or by "Clear the
  form", which asks first, with `autocomplete="off"` and reload/bfcache
  cleanup so cleared or submitted inputs never persist). Drafts older than
  30 days are ignored.
- Every page ends in the shared footer (constitution links, site log, social
  icons as CSS masks).
- **Static assets and media delivery**: every build generates cached
  `480×270` WebP card thumbnails (`/thumbs/c-<stem>.webp`, hardlinked from
  `SITE_CACHE_DIR/cardthumbs/<oid>.webp` on incremental builds) served
  inside `<picture><source type="image/webp">` on shelf, game, and collage
  cards with the original full-resolution thumbnail retained for
  `og:image`, JSON-LD `thumbnailUrl`, posters, and legacy fallback; the
  first four cards on the home page load `eager` with `fetchpriority="high"`.
  Relative local ES module imports (`./app.js`, etc.) are stamped with
  `?v=<SITE_COMMIT>` at build time, `base.html` emits `preconnect` to the
  forum and `modulepreload` for `app.js`, and text assets
  (`assets/*.{css,js,json,svg}` excluding `buildstamp.json`, plus
  `sitemap.xml`) ship deterministic (`mtime=0`) level-9 `.gz` siblings for
  nginx `gzip_static on`.
- **Freshness**: the live origin serves HTML `Cache-Control: no-cache`
  with an ETag, so each fresh navigation revalidates (a 304 nearly always)
  and a build swap is visible on the very next request; static assets are
  cached aggressively by nginx (1-year `immutable` for `?v=` versioned
  assets, `walls/`, and `shots/`; 1-day + 7-day SWR for `thumbs/`;
  30 s + 5 min SWR for archive-derived JSON feeds; `no-store` for
  `buildstamp.json`). For a tab left open across a change, every build
  still ships `/assets/buildstamp.json`; each page knows its own build
  (`window.TAR.v`), and when the reader returns to a tab open for over a
  minute (`visibilitychange`), the client checks `buildstamp.json` once
  and offers a green fixed pill ("This page has been updated · Refresh")
  when they differ. Never automatic: the reload is the reader's.
- **Search engines**: every public page carries a canonical URL, a meta
  description, Open Graph and Twitter cards (the run's thumbnail, the main
  encode's, as image), and JSON-LD: BreadcrumbList on content pages,
  VideoObject on run pages (the main encode's embed and thumbnail, duration), Person on profiles, WebSite with a
  SearchAction plus Organization on the home page. Titles name the search
  vocabulary: "Prince of Persia (DOS) TAS in 18:50 by GMP · Any%"; games,
  groups, systems and authors follow the same pattern. Thumbnails carry
  "<game> (<SYS>) TAS by <authors>" alt text. The build writes `sitemap.xml`
  (every indexable page) and `robots.txt`; tooling pages (submit, claim,
  import, panels, create pages, game editors, mocks) are noindexed and
  fenced. Search Console and Bing Webmaster verification are operator steps.
- **Confirmations mean "and you can see it"**: every successful mutating
  write's response carries the archive revision it produced (`serial`),
  and the buildstamp carries the revision the served site was built from.
  `waitBuilt()` first long-polls `GET /api/build/wait?serial=N&timeout=15`
  so the browser learns the instant the incremental build swaps live, and
  falls back to exponential-backoff polling of `assets/buildstamp.json`
  (up to 30 s) when the long-poll is busy or unavailable (for example on
  the GitHub Pages standby). On run pages, likes update optimistically
  with rollback on error, verification/reproduction/withdrawal patch the
  current page in place with a short-lived `sessionStorage` overlay until
  the rebuilt page catches up, discussions load lazily via
  `IntersectionObserver` and append replies directly from
  `/api/discussion/reply`, and cross-tab creations propagate between
  create/edit pages and `/submit/` via `BroadcastChannel('tar-archive')`.
  Follow-on links (submit a run to a just-created game or category) wait
  until the build catches up, degrading cleanly to "shortly" if 30 s elapse.
- **Client resilience and graceful degradation**: every interactive widget
  in `app.js` boots inside an isolated error boundary and reads embedded
  JSON blobs and `sessionStorage`/`localStorage` safely (surviving
  private-browsing `SecurityError` and blocked cookies). All client API
  fetches and uploads enforce explicit deadlines (8 s auth check, 8 s
  shelf/feed fetches, 45 s form writes, 180 s upload timeout with a 60 s
  stall watchdog). Non-2xx JSON errors from `/api/me` classify the
  archivist as unreachable (activating the `#navoffline` retry pill with
  debounced recovery) rather than falsely logging the reader out; failed
  search, shard, or stats fetches never poison in-memory caches and remain
  retryable; WebP card thumbnails that fail to decode automatically drop
  their `<source>` and fall back to the original image (preserving the
  blurhash placeholder on final failure); and post-login redirects
  preserve `?query` and `#hash` fragments.

---

## 10. Licensing, legal, privacy

- **The licensing chain**: native submissions are granted **CC BY 4.0** by an
  explicit consent checkbox (§4.2); works imported from TASVideos remain
  under their original **CC BY 2.0**. The archive's `LICENSE.md` states both,
  the attribution rules, and the contact. Imported notes contain **only the
  authors' own text** (judge/staff text stripped at the `----`/`[user:]`
  boundary; publication descriptions never used); every imported run links
  its exact source and names the license. CC BY 4.0's "indicate changes" is
  satisfied by `edits.json` + the change-history link.
- **Imports are voluntary, author by author** — never bulk. A claimed member
  imports their own catalogue from their profile: scan lists the whole
  catalogue (tickable pending rows, dimmed already-archived rows), the member
  picks by hand, batches of six, one commit per batch, idempotent by
  publication id. Picking a co-authored work is that member's stated
  responsibility that co-authors agree (§4.7, spelled out by the
  constitution's §3.2 multiple author submission policy, which the submit
  form and the import page link to; the site carries no policy page of its
  own); any author may withdraw it, all together may erase it. The importer never crawls the source site: it
  reads a local backup corpus, refreshed by a daily cron.
- **ROMs never touch the site.** Hashes and names are facts.
- **Privacy commitments** (§6, and they bind the implementation): no
  analytics, no tracker, one session cookie after login; the archive holds
  no personal data beyond usernames; emails never shown (masked, transient,
  Committee-only during claims — §6.4.1) and never stored in the archive;
  account deletion removes account, email and personal data while public
  contributions persist like git history (§6.8); third parties a page talks
  to are listed honestly (§6.9 — the reason Gravatar was switched off).
- **The public legal contact is contact@toolassisted.run** (§6.11: operator
  identity; §4.10: infringement claims from anyone, member or not; §6.12:
  data rights). The address appears in the constitution and the archive's
  LICENSE.md.
- **Accepted risks, on record**: thumbnails/screenshots are stills of
  copyrighted game footage (industry-standard exposure; the report route and
  responsiveness are the mitigation) · the 18+ gate is a click-through (no
  adult content archived; revisit if that changes) · no registered US DMCA
  agent (GitHub's own process fronts Pages content).

---

## 11. Operations

- **The legacy Infomaniak web-hosting plan is kept deliberately**: nothing
  serves from it (DNS-audited), but the domain's mail service rides its
  bundle, so terminating it risks the toolassisted.run mailboxes. Do not
  propose cancelling it.
- **Hosting**: everything on the Infomaniak VPS (Ubuntu 24.04 LTS). Host nginx
  terminates TLS (certbot) and serves three things: `toolassisted.run`
  statically from `/opt/archivist/site/current` (the archivist's freshest
  build; **`infra/nginx/` IS the live configuration** and the deploy installs
  it: `tar-site-sync` creates `/var/www/certbot`, copies the two vhosts, the
  hardening and shared `/archivist/` proxy snippets (`hardening.conf`,
  `tar-archivist-locations.conf`), and the gzip and rate-limit conf.d files
  into place, runs `nginx -t`, captures any stderr and puts the previous files
  back if the test fails and exits non-zero so CI says so, and reloads only
  when something changed. Both vhosts serve `/.well-known/acme-challenge/` from
  `/var/www/certbot` on **both ports 80 and 443** so `certbot renew --webroot`
  rotates TLS certificates cleanly behind Cloudflare's "Always Use HTTPS"
  without rewriting the nginx vhosts, while `cloudflare-realip.conf` is left
  out because cron owns it. `toolassisted.conf` blocks dotfiles except
  `/.well-known/`, `forum.conf` disables proxy buffering with a 120 s read
  timeout on `/message-bus/`, and `tar-archivist-locations.conf` scopes 120 m
  upload limits and long timeouts strictly to upload, inspection and import
  routes, defaults all other `/archivist/` routes to 2 m / 30 s, and replaces
  client-supplied `X-Forwarded-For` with `$remote_addr`),
  `forum.toolassisted.run` proxied over HTTP/1.1 keep-alive (`upstream
  tar_discourse`, HTTP/2 on 443) to the Docker Discourse in socketed mode
  (`web.socketed.template.yml`, unix socket, no ports, plus a loopback-only
  `127.0.0.1:8101` proxy so the archivist can reach Discourse locally via
  `DISCOURSE_API_URL=http://127.0.0.1:8101` without external Cloudflare
  hairpinning), and `/archivist/` on both hosts proxied over HTTP/1.1
  keep-alive (`upstream tar_archivist`) to the archivist on 8100 (served
  in-process by Waitress with `asyncore_use_poll=True`, single process,
  bounded thread pool, with hash-locked Python packages from
  `requirements-lock.txt`). Both HTTPS vhosts serve HTTP/2 (`listen 443 ssl
  http2;`), `toolassisted.conf` enables `gzip_static on` alongside
  tiered `Cache-Control` headers (`no-cache` on HTML, `no-store` on
  `buildstamp.json`, short SWR on archive JSON feeds, 1-day SWR on
  `thumbs/`, and 1-year `immutable` on versioned assets, `walls/`, and
  `shots/`, each repeating HSTS and `tar-hardening.conf`), and a dedicated
  `tarassets` rate zone (`100r/s`) prevents burst image/asset loads from
  hitting the HTML page rate limit. **GitHub Pages is the hot standby**: every build
  still deploys there (`CNAME` shipped, TLS by GitHub), and repointing the apex
  A records back at GitHub restores service if the VPS dies. Mail through
  Infomaniak (`mta-gw.infomaniak.ch`).
- **Cloudflare in front (Free plan: unmetered DDoS protection, any site)**.
  The zone is proxied (orange cloud) for the apex, `www` and `forum`; SSL
  mode *Full (strict)* against the origin's Let's Encrypt certificates;
  mail records stay DNS-only. The origin trusts Cloudflare's published
  ranges for the real visitor address (`/etc/nginx/conf.d/cloudflare-realip.conf`,
  regenerated monthly by `infra/vps/cloudflare-realip` from cron, validating
  every IPv4/IPv6 CIDR and minimum range count and rolling back on `nginx -t`
  failure) so Discourse's rate limits and IP logs still see people, not the
  edge. Cloudflare Authenticated Origin Pulls (mTLS) is enabled on both HTTPS
  vhosts (`include snippets/cloudflare-aop.conf;`, verifying Cloudflare's AOP
  CA at `/etc/nginx/certs/cloudflare-aop.pem`, documented in
  `infra/vps/RESTORE.md`), rejecting direct-to-origin HTTPS connections that
  bypass Cloudflare's edge and WAF. No
  cache rules are needed: pages answer `Cache-Control: no-cache` (never
  cached at the edge), `assets/buildstamp.json` answers
  `Cache-Control: no-store` explicitly, versioned assets carry `?v=` with
  `immutable`, and unversioned JSON stays uncached at the edge. Certbot renews
  via `--webroot -w /var/www/certbot` served on both ports 80 and 443 so
  HTTP-01 succeeds even behind "Always Use HTTPS" or gray-clouded direct origin
  traffic. On emergency failover to the GitHub Pages standby after >90 days on
  the VPS, temporarily relaxing Cloudflare SSL mode from *Full (strict)* to
  *Full* avoids HTTP 526 while GitHub Pages re-issues its custom-domain
  certificate (`infra/vps/RESTORE.md`).
- **Hardening headers** on both surfaces: nginx serves the site with
  nosniff, `X-Frame-Options: DENY`, a referrer policy, a frame-ancestors /
  object-src / base-uri CSP (a full CSP is impractical with inline scripts
  and third-party embeds) and HSTS (`infra/nginx/hardening.conf` included on
  the static location of `toolassisted.conf`, plus HSTS on both vhosts); the
  archivist adds its own security headers, strict `default-src 'none'` CSP,
  `Cache-Control: no-store, private`, and `Vary: Origin, Cookie` on every API
  answer without duplicating nginx headers. Found and fixed by an OWASP ZAP
  pass against a throwaway archivist (`tools/zap/`); never scan the live
  service, an active scan submits junk for good.
- **Everything works on the archive's `main`**. The old `staging` branch
  was merged in (a two-parent commit whose tree is staging's; nothing left
  behind) and stays **frozen** so old forum links into it keep resolving.
- **Deploying anything** = push to main or archive updates. CI (`deploy.yml`)
  pins every third-party Action by 40-character commit SHA (Node 24 runtimes,
  kept current monthly by `.github/dependabot.yml`) with least-privilege job
  permissions and explicit job timeouts, pins Python 3.12 via
  `actions/setup-python`, installs hash-locked Python dependencies from
  `requirements-lock.txt` and hash-locked `puppeteer-core` via `npm ci`
  (`tests/layout-deps/package-lock.json`), fans out tests into six parallel
  scoped jobs (`test-unit`, `test-output`, `test-generator`,
  `test-incremental`, `test-archivist-sec`, `test-archivist`, with pip/npm
  and Blurhash caching), and scopes concurrency to the
  deploy jobs (`mark-green`, `sync-vps`, and `deploy`) so archive content
  dispatches never cancel queued push test runs. The `scope` job captures the
  exact website SHA every downstream job tests and deploys; once all
  required test jobs pass on `main`, `mark-green` fast-forwards the
  `pages-green` tag (never moving backwards) so archive-content dispatches and
  six-hourly scheduled rebuilds deploy the last CI-verified website commit
  rather than raw untested `main`. `deploy` monitors the GitHub Pages 1 GB
  size ceiling (warning at 700 MB, refusing at 980 MB) and verifies Pages
  publication independently of the VPS origin, while `notify-failure` alerts
  the private `OPS_DISCORD_WEBHOOK_URL` channel on any CI failure. The
  `sync-vps` job runs ONLY after `scope` and all required test jobs succeed
  on code pushes (failing loudly if `VPS_SYNC_KEY` is missing, never on
  archive-content dispatches or scheduled rebuilds, since the VPS archivist
  already rebuilds locally on every archive commit) and reaches the VPS
  (`vars.VPS_HOST`, defaulting to `179.237.98.196`) through a forced-command
  SSH key with a pinned ed25519 host key (overridable via `VPS_KNOWN_HOSTS`)
  that invokes `/usr/local/bin/tar-site-sync` with the tested SHA, then
  verifies `https://toolassisted.run/` serves live chrome.
  `tar-site-sync` serializes overlapping calls with `flock`, configures
  `core.sshCommand` for both checkouts when missing, pulls the website
  checkout at `/opt/archivist/website` (pinning to a validated 40-hex commit
  SHA when supplied and refusing accidental downgrades unless `--force`),
  skips restarting only when HEAD matches both the previous commit and the
  completed `.last-synced-sha` marker while the service is active, installs
  hash-locked dependencies with `--no-cache-dir` (aborting before stopping
  the service if installation fails), installs nginx configs with test and
  rollback, atomically updates managed `/usr/local/bin/` scripts (closing its
  lock descriptor and re-executing itself when `tar-site-sync` changes),
  snapshots the running `/opt/archivist` code behind an `EXIT` recovery trap,
  stops the archivist cleanly (draining any write in flight on SIGTERM),
  installs updated `archivist/*.py` (pruning deleted top-level `.py` files),
  packages, and templates, reaps stale `.git/*.lock` files and brings
  `/opt/archivist/archive` up to date **as the checkout's owner, never as
  root** (via `as_archive_owner` with `runuser` and the owner's `HOME`;
  checking `archive_strays` and failing the deploy if any entry is not owned
  by the service user), starts the archivist, verifies direct package imports
  as the service user, and verifies `http://127.0.0.1:8100/api/health` answers
  ok (automatically rolling back to the previous code snapshot if startup
  health fails, while still exiting non-zero for CI) before recording
  `.last-synced-sha`. Both checkouts pull over **SSH with read-only deploy
  keys** (`/opt/archivist/website_deploy_key` and `/opt/archivist/deploy_key`)
  set in each checkout's own `core.sshCommand`. **The SSH path is the only one
  that deploys code.** GitHub's own webhook reaches `POST /api/hooks/github` on
  the archivist, HMAC-verified (`X-Hub-Signature-256`, `GITHUB_HOOK_SECRET`),
  and answers `unprivileged` (`503` for `deploy-now`) because the archivist
  runs unprivileged (`User=archivist`) with no sudo rule by design.
  **Break-glass is therefore `ssh ubuntu@… sync`**, which runs the same forced
  command as root; the manual path (scp the same files, restart) remains the
  last fallback, and the hosting console is the way in if sshd itself will not
  start.
- **Secrets** (never committed): `/etc/archivist.env` on the VPS
  (`SUBMIT_KEY`, `DISCOURSE_*` including `DISCOURSE_API_URL=http://127.0.0.1:8101`
  and `DISCOURSE_ADMIN_USER=system`, `SESSION_SECRET`, `SSO_SECRET`,
  `DISCORD_WEBHOOK_URL`, `OPS_DISCORD_WEBHOOK_URL`, `GITHUB_HOOK_SECRET`,
  `DISCOURSE_WEBHOOK_SECRET`, `GIT_SSH_COMMAND`, `ARCHIVIST_BRANCH=main`,
  `SITE_OUT_DIR`, `SITE_BUILD_TREE`, `VISITS_FILE`, `NOTIFY_SPOOL`,
  `LEGACY_SITE_URL`: not a secret, but host configuration that keeps a name
  out of the code); deploy keys under
  `/opt/archivist/`; `ARCHIVE_ACTION_WRITE_SECRET` on the archive repo — a
  non-expiring fine-grained token (resource owner ToolAssisted-run, website
  repo only, Actions read-write; the org's 366-day maximum-lifetime policy
  was lifted for this). GitHub still auto-revokes any token unused for a
  full year; ours fires on every act, so that only matters if the site goes
  dormant. If dispatches ever stop, deploys degrade silently to the
  six-hourly rebuild: check the token first. The retired FTP_* secrets are
  deleted from both repos (values survive in the operator's local netrc).
- **Backups, monitoring, and host hygiene: one snapshot restores 100% of the
  site** (tracked scripts, systemd unit, logrotate/journald/Docker templates,
  and `RESTORE.md` in `infra/vps/`). `archivist.service` runs unprivileged as
  `archivist` under `ProtectSystem=strict` with `TimeoutStopSec=90`,
  `MemoryHigh=1200M`, `MemoryMax=1800M`, and `OOMScoreAdjust=200` (protecting
  Discourse PostgreSQL from build/upload spikes), writing mutable operational
  files atomically under `/opt/archivist/state`. Two `flock`-serialized crons
  ship to encrypted Infomaniak Swiss Backup rclone crypt remotes (config in
  root's `rclone.conf` on the VPS; keep an offline copy plus a sealed Committee
  escrow copy): Discourse dumps daily (04:30, `ship-discourse-backups` →
  `discoursecrypt:`, verifying a fresh local `.tar.gz` dump exists, bounded by
  explicit timeouts, 30-day retention; 5 kept locally), and the whole site's
  state daily (04:45, `ship-site-backups` → `sitecrypt:`, 30-day retention):
  staged on disk-backed `/var/tmp` (reaping stale staging dirs >24h), creating
  and verifying (`git -c safe.directory=... bundle verify`, `tar -tzf`) a
  full-history git bundle of the archive, one of the website repo, and a state
  tarball carrying mandatory and optional operational files (copying mutable
  live files from `/opt/archivist/state` into staging before `tar` so live
  writes never cause `tar` exit 1), the archivist env and deploy keys,
  `authorized_keys`, nginx vhosts, snippets, and AOP certificates, cron files,
  managed `/usr/local/bin/` scripts, and Discourse `app.yml`; failures abort
  before uploading or pruning older snapshots and alert the private
  `OPS_DISCORD_WEBHOOK_URL` channel. Daily bundles are deleted before Mondays'
  verified TASVideos corpus bundle (`-c pack.windowMemory=128m -c pack.threads=1`
  → `corpuscrypt:`, 21-day retention). A daily `tar-health-monitor` cron (06:15
  UTC) checks disk and inode usage (<80%), Let's Encrypt cert expiry (<21d),
  Cloudflare AOP CA expiry (<90d), local `/api/health`, Discourse `/srv/status`,
  encrypted Swiss Backup freshness (<36h), and GitHub Pages standby drift
  (<48h), alerting `OPS_DISCORD_WEBHOOK_URL` on any fault. Logrotate,
  `journald` (500 MB / 30d cap), and Docker `json-file` limits cap disk growth.
- **History is rewritten only deliberately, for records about people**, and
  a force push is always a human hand, never tooling (the auto-mode
  classifier blocks it by design). After any rewrite: GitHub keeps old
  commits fetchable by SHA until Support gc's the repo, and clones elsewhere
  persist — §6.8 says so rather than promising what git cannot deliver.

**The site log page is a window, the archive is the log**: every section of
`/policy/site-log/` renders the last 7 days (always at least the latest 25
entries so a quiet section still reads, at most 50, and anything still open
whatever its age); the headings carry the full-history totals, and the page
says where the complete record lives (the archive repository and its git
log), so the page never grows with the archive. Complementing the site log,
dedicated audit logs provide unabridged history scoped to individual entities:
runs at `/runs/<id>/logs/`, games at `/games/<key>/logs/`, groups at
`/groups/<key>/logs/`, systems at `/systems/<key>/logs/`, and members at
`/authors/<slug>/logs/`. The empty-state messages for revisions, reports,
cases and moderation on run, game, group and system logs omit trailing
periods.

**Write pacing (log-flooding defence)**: every member-triggered write is a
commit, a rebuild and often a log entry, so the archivist paces writes per
member in memory (`pace_gate`: likes 12/10min, edits 40/h counting dry
runs, acts 30/h, submissions 12/h, reports 6/h, creations 20/h; 429 with a
plain sentence). The operator key is never paced (imports, tests). nginx holds per-IP rate and connection backstops in front (`limit_conn`
40 per IP; `limit_req` 5 r/s burst 20 on `/archivist/`, 1 r/s on heavy
parse/proxy/import routes, 2 r/s on `/api/visit`, and 30 r/s burst 80 on static
pages), keyed on the Cloudflare real IP; Cloudflare's own DDoS layer sits
before all of it. The submit helpers (`/api/movie/inspect`, `/api/preview`,
`/api/encode/check`) do real work (parsing uploads, fetching third-party
pages), so they require a session (with same-origin checks; operator key via
`X-Submit-Key` header only, never query strings): the form that uses them only
shows to a logged-in member. The anonymous `/api/visit` counter counts each
address once per run per hour, in a bounded in-memory map (no address is
stored), so reload loops cannot inflate view counts or exhaust memory. Account registration is the forum's: Discourse defaults apply
(email verification, at most 3 accounts per IP per day, its own signup
rate limits) with one deliberate exception, `min_username_length` lowered
to 2; registration stays open by principle (§1.5).
- **A member's name is 2 to 30 characters and starts alphanumeric**
  (`settings.USERNAME_RE`, one pattern used at every door that asks who is
  acting). Two, not three, because TASVideos has published authors with
  two-character names and a floor of three refused them: the forum's own
  minimum and this rule have to agree, or a person can hold an account the
  site will not let act. It starts alphanumeric because a name beginning
  with a dot or a dash is a path that reads as something else.
- **Code quality**: `bash tools/sonar.sh` runs a local SonarQube (docker)
  over the repo per `sonar-project.properties`.

---

## 12. Testing

- **Hermetic, absolutely**: suites never touch live archive data (temp
  copies; fixtures build their own governance records from scratch — live
  roles/claims drift under long-running suites), never push to GitHub
  (scratch local bare remotes), never call external services (local mock
  servers; notification waits set to 0). The CI test job holds no
  credentials by construction.
- `tests/` holds 19 suites (generator rendering, incremental build cache,
  output invariants, validator negatives, movie parsers, derivations and
  validator case parity, notes language `test_markup.py` /
  `test_notes_upgrade.py` / `test_wikitext.py`, preview parity, blurhash,
  news feed, video platforms, client runtime against real page DOM, layout
  in real Chrome, VPS deploy and health-monitor guards, security,
  robustness, and archivist end-to-end). `tests/mkarchive.py`
  builds synthetic archives for exact-value assertions. Frontend syntax and
  runtime checks cover the shared entrypoint and every page module emitted by
  the generator.
  `mkarchive.prune_superseded` brings live-archive copies to the state the
  claim flow enforces. `TESTPLAN.md` is the map.
- **Lessons encoded as practice**: a feature is not shipped until the
  generator has built an archive containing its output · CI-watching is not
  optional · byte-golden diffs make refactors provable · fixtures must carry
  every shape that ever crashed a build (empty games, decided claims).

---

## 13. Open items

- tAr point weights are provisional; the community settles them (§7).
- Full-launch checklist: re-review policy drafts and point weights.
- **v2, deferred by explicit decision**: automated client-side reproduction
  (browser/desktop Chimera replays locally, ROMs never leave the machine,
  signed receipts with state-hash samples corroborate independently). Revive
  when Chimera's WASM determinism is proven.

## 14. Retired, so nobody trips on it

The **Editor role** (2026-08-20 to 2026-10-19: unscoped keepers of the
library's shape, appointed by a single Committee seat; retired because a
whole-site expert covers everything it could do and more, so one role
fewer to explain; `/api/editor/appoint` gone, the chip gone, the
Committee panel's form gone, Governance 2.6 struck by amendment, adopted 2026-10-19;
the events stay on the record and the validator refuses new grants), the
hand-written landing page, `/stage/` indirection, the 21-view design
mock, the `/experts/` page (roles live on member pages), the `experts.json`
snapshot (now the `roles.json` log), the TASVideos-token claim flow (now
Committee judgement), the two-verification "full" tier (now the expert
stamp), the reproduction ranking gate (now verification), the "tools used"
field (notes carry tooling), the per-page giant game `<select>` (now the
combobox), FTP hosting (now Pages), the `SITE_BETA` beta bar (removed
2026-08-23, the site is out of beta), and the `staging` branch (merged,
frozen). Git history holds them all.
