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
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776ab" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/Tauri-2-ffc131" alt="Tauri 2">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-informational" alt="Windows and Linux">
  <img src="https://img.shields.io/badge/status-v0.1.0%20development-orange" alt="v0.1.0 development">
</p>

<p align="center"><a href="README.md">简体中文</a> · English · <a href="#quick-start">Quick start</a> · <a href="#what-works-today">What works today</a> · <a href="#safety-by-design">Safety</a> · <a href="#faq">FAQ</a></p>

> **Honest status first:** GG-Agent is a working development build, not yet a one-click installer. The backend, sidecar API, and five-page GUI are wired end to end and tested on Windows and Linux with real tools. Baidu Netdisk, online translation search, and LunaTranslator producing Chinese in a real game aren't finished — the [matrix](#what-works-today) below says exactly where each feature stands.

## The problem

Playing Japanese visual novels, the game is rarely the time sink. It's everything around it: share text with the link, extraction code, and archive password mashed together; renamed split archives hiding an encrypted archive inside, with CP932 filenames turned to mojibake; passwords scattered across chat logs; games installed everywhere with saves you can't find; and a cleanup session that takes a save folder with it.

The individual tools are great. Nobody connects them. GG-Agent is that orchestration layer — it calls mature download engines, 7-Zip / UnRAR, and LunaTranslator as external processes, and it handles detection, ordering, state, and safety checks itself, stopping for your confirmation whenever your files are about to move.

<p align="center"><img src="assets/pipeline-en.svg" alt="GG-Agent pipeline: paste link, download, extract, library, translate, safe cleanup" width="100%"></p>

## What works today

| Capability | Status | Notes |
|---|---|---|
| Direct downloads | ✅ Working | Range resume, SHA256 verification, real byte progress over SSE |
| Quark cloud-drive downloads | ✅ Working* | Verified on real hardware through an external pan-engine; *you configure the engine |
| Smart extraction | ✅ Working | Magic-byte format detection, nested archives, split-volume checks, CP932 filenames, traversal and symlink guards |
| Archive password vault | ✅ Backend | Candidate passwords tried automatically, never logged; the GUI entry point is still coming |
| Game library | ✅ Working | Four-zone layout, scan and deploy, storage analysis, junk candidates listed, never auto-deleted |
| Cleanup and uninstall | ✅ Working | Plan → confirm → execute into a restorable quarantine; saves in scope mean a hard refusal |
| Five-page GUI | ✅ Wired | Downloads, extraction, library, translation, and cleanup all use the real API |
| MCP / AI agents | ✅ Working | stdio MCP server, six tools; destructive actions only exist as plans plus confirmed execution |
| Share-text parsing | ✅ Working | Paste messy share text, get links and codes back, ranked by quality |
| Engine detection | ✅ Working | Unity, RPG Maker, Kirikiri, Ren'Py and friends; unknown stays unknown |
| LunaTranslator | 🧪 Experimental | Config aligned with the real upstream schema (#22/#23 in review); in-game verification pending |
| Ollama local translation | 🧪 Experimental | Japanese→Chinese verified on real hardware, full workflow still being wired |
| Baidu / UC / 115 drives | 📋 Planned | Quark works first; Baidu needs a real QR-login test before it ships |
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

Open http://127.0.0.1:1420 and enter your token. On Windows PowerShell, set environment variables one at a time, like `$env:GG_AGENT_PORT="8765"`. Cloud-drive downloads are an optional add-on: point `GG_AGENT_PAN_ENGINE` at your own [pan-engine](https://github.com/MoyerZhang-Claude/pan-engine) process, or cloud links will fail loudly instead of pretending to queue. [docs/sidecar-api.md](docs/sidecar-api.md) covers the API in detail.

For AI agents, the stdio MCP server is one command:

```bash
uv run gg-agent mcp ~/GG-Agent
```

## Architecture

A Tauri 2 shell spawns a Python sidecar on 127.0.0.1 with token auth; the React GUI talks to it over HTTP and SSE, and MCP clients reach the same tool registry over stdio. Download, extraction, translation, and library modules sit on a shared safety core and SQLite. The rule throughout: orchestrate mature tools as external processes, never link GPL code, and only write the scheduling, adapters, safety gates, and state ourselves. See [docs/architecture.md](docs/architecture.md).

## Roadmap

1. Real-hardware closeout: LunaTranslator showing Chinese in an actual game, full Tauri window launch.
2. Dual-platform CI with real tools installed on both ubuntu and windows runners.
3. Packaging: PyInstaller sidecar plus Tauri installer, guided external-tool downloads with hash checks, then the v0.1.0 tag.
4. The missing entry points: password-vault GUI, Baidu QR-login flow, read-only save parsing with backups.

## FAQ

**Does GG-Agent distribute games?** No. It's a local manager with no bundled games or translation resources — online search doesn't even have a data source yet. What you paste and download is your call, and you should make sure you have the rights to it.

**Does it cost anything or need an account?** Neither. MIT-licensed, runs entirely on your machine, no servers of ours involved.

**Which cloud drives work?** Quark is verified on real hardware through your own pan-engine, and direct links work out of the box. Baidu, UC, and 115 come after real login tests, one at a time.

**Will it eat my saves?** It's designed so it can't: quarantine instead of deletion, save lists bound into the uninstall plan hash, hard refusal while saves are in scope, and no way for an AI agent around the confirmation gate.

**How is this different from LunaTranslator?** LunaTranslator is an excellent real-time translator, and GG-Agent doesn't replace it. It handles the parts before and after: getting the game down, unpacked, catalogued, and identified, then handing Luna a config that matches.

## Contributing and thanks

Issues and PRs are welcome — sample reports should carry metadata only, never game files. Read [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) first; this repo is built by several agents and humans together, and "don't claim you verified what you didn't" is a hard rule.

Built on [LunaTranslator](https://github.com/HIllya51/LunaTranslator), [7-Zip](https://www.7-zip.org/), UnRAR, [pan-engine](https://github.com/MoyerZhang-Claude/pan-engine), [Ollama](https://ollama.com/), and [Tauri](https://tauri.app/).

## License

[MIT](LICENSE). Third-party tools keep their own licenses; GPL/AGPL components run as external processes only.

---

<sub>Keywords: visual novel manager · galgame manager · galgame translator · Japanese game translation · smart archive extractor · encrypted archive password vault · cloud drive downloader · game library manager · LunaTranslator · Ollama · MCP server · AI agent · galgame 管理器 · 视觉小说 · 日文游戏汉化</sub>
