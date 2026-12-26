<div align="center">

# toolAssisted.run: website

**The official repository for the [toolAssisted.run](https://toolassisted.run) web platform.**  
*An open, community-driven archive dedicated to preserving tool-assisted speedruns, score attacks, and superplays.*

[![Build and deploy](https://github.com/ToolAssisted-run/website/actions/workflows/deploy.yml/badge.svg)](https://github.com/ToolAssisted-run/website/actions/workflows/deploy.yml)
[![Website](https://img.shields.io/badge/website-toolassisted.run-22C55E?style=flat&logo=firefox)](https://toolassisted.run)
[![Forum](https://img.shields.io/badge/forum-Discourse-0088CC?style=flat&logo=discourse)](https://forum.toolassisted.run)
[![Archive](https://img.shields.io/badge/archive-ToolAssisted--run%2Farchive-181717?style=flat&logo=github)](https://github.com/ToolAssisted-run/archive)
[![Discord](https://img.shields.io/badge/Discord-Join%20Chat-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/VsKDT9XB6u)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

</div>

---

> [!IMPORTANT]
> **Archival comes first; curation emerges from the community afterwards.**  
> Every verifiable work is preserved the moment it arrives, and merit is decided in the open by the people who care about it. [The community constitution](https://github.com/ToolAssisted-run/.github/blob/main/profile/README.md) outranks every implementation choice: when code and constitution disagree, the code is wrong.

---

## Overview

This repository powers [toolAssisted.run](https://toolassisted.run). The platform is divided into two programs sharing one single source of truth:

1. **The Static Site Generator** (`generator/`): A fast Python and Jinja2 generator that ingests facts from the [archive repository](https://github.com/ToolAssisted-run/archive), computes derivations (rankings, points, verification states), and renders the static site served live from the community VPS origin (behind host nginx and Cloudflare) with **GitHub Pages** continuously updated as a hot standby.
2. **The Archivist Service** (`archivist/`): A lightweight Flask + Waitress application running on the community server. It manages intake, member authentication via forum SSO, reviews, git-backed updates with public audit logging, and warm incremental local site rebuilds.

```mermaid
flowchart LR
    Archive[("ToolAssisted-run/archive<br/>Raw facts: runs, games, roles")]
    Generator["Static Generator<br/>(Python + Jinja2)"]
    Archivist["Archivist Service<br/>(Flask/Waitress API)"]
    Origin["VPS Origin + Cloudflare<br/>toolassisted.run<br/>(GitHub Pages standby)"]
    Browser(("Browser Client<br/>app.js + ES Modules"))

    Archive -->|reads facts| Generator
    Generator -->|emits static site| Origin
    Origin -->|serves assets| Browser
    Browser <-->|authenticated actions| Archivist
    Archivist -->|logged commits & warm rebuilds| Archive
```

> [!NOTE]
> **Design Record**: [`DESIGN.md`](DESIGN.md) is the canonical living snapshot of the site's rationale and decisions. It is continuously maintained to describe the present state rather than serving as a changelog. For code structure, consult [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## Repository Structure

| Path | Component | Description |
|---|---|---|
| [`generator/`](generator/) | Model & Generator | Reads archive facts, computes derivations (rankings, states), and compiles Jinja2 templates into static HTML. |
| [`archivist/`](archivist/) | Archivist Service | Flask API backend handling authentication, submission intakes, expert edits, and git-backed logs. |
| [`assets/`](assets/) | Frontend Runtime | Modular ES scripts (`app.js`, `page-*.js`) and stylesheets (`style.css`). Shipped directly with zero bundler friction. |
| [`tests/`](tests/) | Hermetic Test Suites | Rigorous test suites covering movie parsers, generator invariants, security policies, and layout fidelity. |
| [`infra/`](infra/) | Infrastructure | Discourse forum themes, server configurations, and operational scripts. |
| [`tools/`](tools/) | Utilities | Automation and diagnostic tools (zap, validation helpers, benchmarks). |
| [`serve_local.py`](serve_local.py) | Dev Server | Local development server with live reload, archive discovery, and archivist API mocks. |

---

## Features and Invariants

- [x] **Zero Server-Side Emulation**: Emulation is never executed server-side. Encodes and movie files are preserved, verified, and reproduced through transparent community workflows.
- [x] **Decoupled Architecture**: Frontend and backend communicate only through static JSON blobs embedded on pages and authenticated REST calls to the archivist API.
- [x] **Auditability and Integrity**: Member content is modified only by responsible experts inside their jurisdiction, with every change logged in `edits.json` and traceable in git history.
- [x] **Universal Verification**: One verification from any community member marks a run as verified; an expert can invalidate a flawed verification if needed.
- [x] **Privacy and Independence**: No third-party analytics, tracking scripts, or ad networks.

---

## Development Guide

<details>
<summary><b>Local Development Server</b></summary>

### Prerequisites
- Python 3.12 or newer (install hash-locked dependencies with `pip install --require-hashes -r requirements-lock.txt`)
- Git checkout of [`ToolAssisted-run/archive`](https://github.com/ToolAssisted-run/archive) (placed in `~/ToolAssisted-archive` or next to this repository)
- Node.js 24+ (for running frontend tests, layout checks, and formatting via Biome)

### Quick Start

Run the integrated development server (starts in logged-out mode by default):

```bash
python serve_local.py
```

Command-line flags can be combined freely depending on what you are testing:

```bash
# Example: rebuild site, point to local archive, and log in as an expert
python serve_local.py --rebuild --archive ../ToolAssisted-archive --user ExampleExpert

# Example: start logged in as a specific member on a custom port and launch the browser
python serve_local.py --user ExampleMember --port 8080 --open
```

| Flag | Description |
|---|---|
| `-u`, `--user <name>` | Explicitly log in as a member (e.g. `--user ExampleMember`) |
| `-b`, `--rebuild` | Rebuild static HTML from archive data before serving |
| `-a`, `--archive <path>` | Path to archive checkout (default: auto-detected in parent or home folder) |
| `-p`, `--port <port>` | Port to listen on (default: `8000`) |
| `-o`, `--open` | Open site in default browser on launch |
| `--logged-out` | Explicitly enforce logged-out mode (already default) |

> [!TIP]
> `serve_local.py` includes a built-in mock archivist API, so you can test expert tools, category creation, and run inspection locally without requiring remote server access.

</details>

<details>
<summary><b>Running Hermetic Tests</b></summary>

All tests are hermetic: they run against temporary synthetic fixtures, mock all external services, and never touch real archive data.

```bash
# Movie file parser tests
python tests/test_movieparse.py

# Derivation and ranking parity tests
python tests/test_derivation.py ../ToolAssisted-archive

# Notes language: renderer, upgrade of older notes, preview parity, older dialect
python tests/test_markup.py
python tests/test_notes_upgrade.py
python tests/test_preview_parity.py
python tests/test_wikitext.py

# Output invariants, generator, incremental build, and client runtime
python tests/test_output.py ../ToolAssisted-archive
python tests/test_generator.py ../ToolAssisted-archive
python tests/test_incremental_build.py ../ToolAssisted-archive
python tests/test_appjs_runtime.py

# Security, robustness, deploy guards, and archivist end-to-end suite
python tests/test_security.py ../ToolAssisted-archive
python tests/test_robustness.py ../ToolAssisted-archive
python tests/test_deploy_script.py
python tests/test_archivist.py ../ToolAssisted-archive
```

</details>

<details>
<summary><b>Deployment Process</b></summary>

- **Continuous Deployment**: Pushes to the `main` branch trigger the [Build and deploy](.github/workflows/deploy.yml) workflow, which runs the test suites, advances the `pages-green` tag on pass, deploys the tested SHA to the community VPS (`sync-vps`), and updates the **GitHub Pages** hot standby.
- **Content Synchronization**: Each archive write rebuilds the live site locally on the VPS in seconds; a workflow dispatch also rebuilds the GitHub Pages standby from `pages-green` so the standby stays current.

</details>

---

## Community & Resources

- **Website**: [toolassisted.run](https://toolassisted.run)
- **Forum**: [forum.toolassisted.run](https://forum.toolassisted.run)
- **Constitution**: [Governance & Principles](https://github.com/ToolAssisted-run/.github/blob/main/profile/README.md)
- **Archive**: [ToolAssisted-run/archive](https://github.com/ToolAssisted-run/archive)
- **Discord**: [Join the Discord Community](https://discord.gg/VsKDT9XB6u)

---

## License

- **Code**: Licensed under the [MIT License](LICENSE).
- **Archive Content**: Licensed under [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/) (see the archive repository).
