<p align="center">
  <img src="assets/logo.svg" alt="GG-Agent — visual novel and galgame manager" width="520">
</p>

<p align="center"><strong>From pasting a link to a game in your library, translated and tidy — without the manual busywork in between.</strong></p>

<p align="center">
  GG-Agent is a local-first visual novel / galgame manager: cloud-drive and direct downloads,<br>
  smart extraction of encrypted and split archives, game library management, Japanese game<br>
  translation wiring, and cleanup that never permanently deletes anything. It also speaks MCP,<br>
  so an AI agent can drive it for you.
</p>

<p align="center">
  <a href="https://github.com/sucipnoto5-bit/gg-agent/actions/workflows/ci.yml"><img src="https://github.com/sucipnoto5-bit/gg-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/version-v0.1.0-orange" alt="version v0.1.0">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Node.js-frontend%20dev-339933" alt="Node.js for frontend development">
  <img src="https://img.shields.io/badge/Tauri-2%20%2F%20Rust-ffc131" alt="Tauri 2 and Rust">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-informational" alt="Windows and Linux">
</p>

<p align="center"><a href="README.md">简体中文</a> · English · <a href="#quick-start">Quick start</a> · <a href="#what-works-today">What works today</a> · <a href="#safety-by-design">Safety</a> · <a href="#faq">FAQ</a></p>

> **Honest status first:** GG-Agent is a working development build (v0.1.0, see [CHANGELOG](CHANGELOG.md)), not yet a one-click installer. The backend, sidecar API, and frontend workspace are wired end to end, tested with real tools on Linux and in Windows CI. Windows real-hardware acceptance, LunaTranslator producing Chinese in a real game, and signed packaging aren't finished — the [matrix](#what-works-today) below says exactly where each feature stands. The backend and dev mode target Windows / Linux; the Tauri shell has run as a debug build on macOS, not yet on Windows hardware.

## The problem

Playing Japanese visual novels, the game is rarely the time sink. It's everything around it: share text with the link, extraction code, and archive password mashed together; renamed split archives hiding an encrypted archive inside, with CP932 filenames turned to mojibake; passwords scattered across chat logs; games installed everywhere with saves you can't find; and a cleanup session that takes a save folder with it.

The individual tools are great. Nobody connects them. GG-Agent is that orchestration layer — it calls mature download engines, 7-Zip / UnRAR, and LunaTranslator as external processes, and it handles detection, ordering, state, and safety checks itself, stopping for your confirmation whenever your files are about to move.

<p align="center"><img src="assets/pipeline-en.svg" alt="GG-Agent pipeline: paste link, download, extract, library, translate, safe cleanup" width="100%"></p>

## Interface

<p align="center"><img src="docs/ui/agent-home.jpg" alt="GGA Agent workspace home" width="100%"></p>

<p align="center"><img src="docs/ui/01-library.jpg" alt="GG-Agent game library" width="100%"></p>

<sub>Real development-build screenshots from <code>docs/ui/</code> in this repo. The Agent workspace currently matches local commands and does not call an external model — the UI says so too.</sub>

## What works today

| Capability | Status | Notes |
|---|---|---|
| Direct downloads | ✅ Working | aria2 RPC multi-connection (8 by default, capped at 16) when aria2c is installed, automatic fallback to stdlib Range resume; SHA256 verification, real byte progress over SSE. Magnet/BitTorrent is a library function only — no sidecar endpoint yet |
| Cloud-drive downloads (pan-engine) | ✅ Working* | Quark verified end to end on real hardware; Baidu QR login + transfer + download start verified (free-tier throttling, large-file completion pending); 123 queues fine (platform free-traffic limit); Mega detection verified. *You configure the external engine |
| OpenList channel | ✅ Integrated* | Enumerate and download through your own OpenList instance (Thunder/UC/115 drivers log in inside OpenList; credentials never enter GG-Agent); verified against a local instance, per-drive real accounts still to test. *Needs `GG_AGENT_OPENLIST_URL` + token |
| Watch folder | ✅ Working | Files dropped into the downloads zone are only announced over SSE after completion checks (stability timer + temp-suffix blacklist) pass |
| Smart extraction | ✅ Working | Magic-byte detection, nested archives, split-volume checks and rename repair, CP932 filenames, disguised/self-extracting/NSIS/bare-split forms, damaged-archive rescue, traversal and symlink guards; optional in-process py7zr backend |
| Archive password vault | ✅ Working | GUI add/list/reveal/delete/readability-check, candidates tried automatically, never logged; built-in dictionary first batch shipped 2026-12-22 (contents and sources itemized in assets/pwd_dict/README.md), plus local dictionary files and an optional shared-vault fingerprint lookup (unconfigured means zero network requests). Windows DPAPI / Linux keyring storage still needs real-hardware verification; no credential backend means no plaintext fallback |
| Game library | ✅ Working | Four-zone layout, scan and deploy, storage analysis, junk candidates listed never auto-deleted; game metadata and covers (maker/title/release date/tags/memo stored locally only, cover: manual pick > folder rules > placeholder, no online metadata fetching); read-only pre-launch check (executable pick, PE bitness/imports, engine files, saves, disk; hardware-only items listed as manual checks) |
| Cleanup and uninstall | ✅ Working | Plan → confirm → execute into a restorable quarantine (quarantine internals never appear in lists/cleanup); quarantine browse/restore/purge API is wired (restore never overwrites, purge only clears entries past the 30-day retention with double confirmation; storage-page card still pending); save folders in scope mean a hard refusal |
| Jobs | ✅ Working | Job history persisted in SQLite with filter/pagination, cooperative cancel and retry (passwords/extraction codes are never stored — re-enter on retry); jobs left running by a sidecar restart are marked interrupted and retryable. GUI cancel/retry entry pending |
| Multiple workspaces | ✅ Working | Recent-workspace list in local config; switching accepts only existing writable absolute paths and refuses while jobs are running (listed, never interrupted); old plans are invalidated on switch. GUI switcher pending |
| Frontend workspace | ✅ Wired | Agent workspace (local commands, import pre-check → confirm → deploy → pre-launch check), library, acquire, extraction, translation, saves, storage, settings — all on the real API; standalone assistant window implemented, second native window on macOS unverified |
| MCP / AI agents | ✅ Working | stdio MCP server, six tools; destructive actions only exist as plans plus confirmed execution. `gg-agent mcp <root>` starts it |
| Share-text parsing | ✅ Working | Paste messy share text, get links and codes back, ranked by quality |
| Engine detection | ✅ Working | Unity, RPG Maker, Kirikiri, Ren'Py and friends; unknown stays unknown |
| LunaTranslator | 🧪 Experimental | Config aligned with the real upstream schema and merged; in-game verification pending |
| Ollama local translation | 🧪 Experimental | Japanese→Chinese verified on real hardware, full workflow still being wired |
| Thunder / UC / 115 drives | 🧪 To verify | Reached through the OpenList channel above; per-drive real-account login and download still to test one by one |
| Online translation search | 📋 Planned | No data source yet, and the API says so with a 501 instead of pretending |
| Save and game-data editing | 📋 Planned | Read-only parsing and backups first |
| Installers | 📋 Planned | Linux PyInstaller trial build works; signed packaging doesn't exist yet |

## Safety by design

- **No permanent deletes.** Cleanup and uninstall move files into a restorable quarantine, and a CI safety scan rejects code that tries otherwise.
- **Plan first, confirm second.** Destructive operations produce an explicit plan stored server-side and bound to a hash. Confirmation tokens are local and single-use; a tampered plan, a replayed token, or saves still in scope all mean refusal.
- **Credentials stay local.** Cloud logins and the password vault are encrypted on your machine, never committed or uploaded. Archive passwords don't reach logs, job records, or error messages — there's a test that asserts it. One known limit, stated plainly: Windows 7-Zip only accepts passwords on its command line, so we keep those processes short-lived and redact logs.
- **Archives are inspected before extraction.** Path traversal, absolute paths, symlink escapes, and bomb-like nesting get stopped before anything is written.
- **Agents can't skip the gate.** Over MCP, cleanup exists only as "make a plan" and "execute a confirmed plan." There's no direct-delete tool to abuse.

## Quick start

You'll need Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js, and 7-Zip plus UnRAR on your system for real archives.

```bash
git clone https://github.com/sucipnoto5-bit/gg-agent.git
cd gg-agent
uv sync --group dev
uv run pytest tests/ -q

# Terminal 1: the Python sidecar (creates downloads/extracted/games/backups on first run)
GG_AGENT_WORKSPACE=~/GG-Agent GG_AGENT_PORT=8765 GG_AGENT_TOKEN=pick-something \
  uv run python -m gg_agent.server

# Terminal 2: the frontend
cd frontend && npm ci && npm run dev
```

Open http://127.0.0.1:1420 and enter your token. On Windows PowerShell, set environment variables one at a time, like `$env:GG_AGENT_PORT="8765"`. Cloud-drive downloads are an optional add-on: point `GG_AGENT_PAN_ENGINE` at your own pan-engine process (see [channel roadmap](docs/channel-roadmap.md)), or set `GG_AGENT_OPENLIST_URL` + `GG_AGENT_OPENLIST_TOKEN` for your own [OpenList](https://github.com/OpenListTeam/OpenList) instance. With neither, cloud links fail loudly instead of pretending to queue. The Tauri shell has run as a macOS debug build; the browser + sidecar dev mode needs no Rust. [docs/sidecar-api.md](docs/sidecar-api.md) covers the API in detail.

For AI agents, the stdio MCP server is one command:

```bash
# Note: the gg-agent CLI entry point doesn't expose the mcp subcommand yet
# (it exists in the registry but main() doesn't mount it). This equivalent
# command works today — initialize + tools/list verified on Linux:
uv run python -c "from gg_agent.agent.mcp_server import serve; \
from gg_agent.agent.tools import ToolRegistry, Workspace; \
import os; serve(ToolRegistry(Workspace(os.path.expanduser('~/GG-Agent'))))"
```

## Architecture

```mermaid
flowchart LR
    GUI["React frontend workspace"] -->|"HTTP + SSE (127.0.0.1 + token)"| Sidecar["Python sidecar gg_agent.server"]
    Tauri["Tauri 2 shell (Rust)"] -->|"spawn + read port/token"| Sidecar
    Agent["MCP clients (AI agents)"] -->|"stdio"| Registry["Tool registry (confirmation gate)"]
    Sidecar --> Registry
    Registry --> M1["M1 downloads<br/>direct / pan-engine / OpenList / watch folder"]
    Registry --> M2["M2 extraction<br/>7-Zip / UnRAR / py7zr"]
    Registry --> M3["M3 translation<br/>LunaTranslator / Ollama"]
    Registry --> M5["M5 library and cleanup<br/>four zones / quarantine / pre-launch check"]
    M1 --> Core["core.safety guards + SQLite"]
    M2 --> Core
    M3 --> Core
    M5 --> Core
```

The rule throughout: orchestrate mature tools as external processes or local instances, never link or bundle GPL/AGPL code, and only write the scheduling, adapters, safety gates, and state ourselves. See [docs/architecture.md](docs/architecture.md), [sidecar API](docs/sidecar-api.md), and [platform matrix](docs/platform-matrix.md).

## Roadmap

Shipped in the v0.1.0 development build: direct and Quark downloads, OpenList channel, watch folder, smart extraction with password-vault GUI, library with quarantine cleanup, pre-launch check, frontend workspace with Agent import flow, six MCP tools. See [CHANGELOG.md](CHANGELOG.md).

Not yet closed, in dependency order:

1. Windows real-hardware acceptance: full Tauri window launch, DPAPI credential storage, MSI/antivirus/drive types, long paths (green CI is not hardware proof).
2. LunaTranslator showing Chinese in an actual game, including HOOK signal verification.
3. Packaging: PyInstaller sidecar plus Tauri installer, guided external-tool downloads with hash checks, the py7zr-in-installer decision, then a formal tag.
4. Missing entry points: online translation-search data source, read-only save parsing with backups (no M4 writes without backups), built-in password dictionary content, dual-platform CI (currently windows-latest only).

## FAQ

**Does GG-Agent distribute games?** No. It's a local manager with no bundled games or translation resources — online search doesn't even have a data source yet. What you paste and download is your call, and you should make sure you have the rights to it.

**Does it cost anything or need an account?** Neither. MIT-licensed, runs entirely on your machine, no servers of ours involved.

**Which cloud drives work?** Direct links work out of the box. Through your own pan-engine: Quark is verified end to end, Baidu QR login + transfer + download start is verified (free-tier throttling), 123 queues, Mega detection works. Thunder, UC, and 115 come through your own OpenList instance, with per-drive real-account tests still pending.

**Will it eat my saves?** It's designed so it can't: quarantine instead of deletion, save lists bound into the uninstall plan hash, hard refusal while saves are in scope, and no way for an AI agent around the confirmation gate.

**How is this different from LunaTranslator?** LunaTranslator is an excellent real-time translator, and GG-Agent doesn't replace it. It handles the parts before and after: getting the game down, unpacked, catalogued, and identified, then handing Luna a config that matches.

## Contributing and thanks

Issues and PRs are welcome — sample reports should carry metadata only, never game files. Read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) first; this repo is built by several agents and humans together, and "don't claim you verified what you didn't" is a hard rule.

Built on (licenses per upstream repo; GG-Agent only calls these as external processes or local instances and never links or bundles GPL/AGPL code): [LunaTranslator](https://github.com/HIllya51/LunaTranslator) (GPLv3), [7-Zip](https://www.7-zip.org/) (LGPL), UnRAR, [py7zr](https://github.com/miurahr/py7zr) (LGPL-2.1, optional), pan-engine (GPL-3.0), [OpenList](https://github.com/OpenListTeam/OpenList) (AGPL-3.0, user-installed), [Ollama](https://ollama.com/) (MIT), and [Tauri](https://tauri.app/) (MIT/Apache-2.0). Full survey and license policy: [docs/reference-projects.md](docs/reference-projects.md).

## License

[MIT](LICENSE). Third-party tools keep their own licenses; GPL/AGPL components run as external processes only.

---

<sub>Keywords: visual novel manager · galgame manager · galgame translator · Japanese game translation · smart archive extractor · encrypted archive password vault · cloud drive downloader · game library manager · LunaTranslator · Ollama · MCP server · AI agent · galgame 管理器 · 视觉小说 · 日文游戏汉化</sub>
