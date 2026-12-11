<p align="center">
  <img src="docs/assets/mica-banner.png" alt="Mica — Your Personal AI Think Tank: Let knowledge find you. Turn knowledge into value." width="100%" />
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-2d6a4f?style=flat-square" alt="MIT" /></a>&nbsp;<img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square" alt="Python 3.12+" />&nbsp;<img src="https://img.shields.io/badge/React-19-20232A?style=flat-square" alt="React 19" />&nbsp;<img src="https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?style=flat-square" alt="SQLite WAL" />&nbsp;<img src="https://img.shields.io/badge/MCP-6%20Primitives-2d6a4f?style=flat-square" alt="MCP Native" />
</p>

<p align="center">
  <b>English</b> · <a href="README.md">简体中文</a>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="#why-not-rss--obsidian--chatgpt">Why Mica</a> ·
  <a href="#four-core-capabilities-turn-raw-feeds-into-compounding-assets">Capabilities</a> ·
  <a href="#up-and-running-in-3-steps">3-Step Setup</a> ·
  <a href="#connect-to-cursor--claude-mcp">MCP Setup</a>
</p>

> **"Known ≠ Not Interested" · "AI Summaries Without Line Numbers Are Just New Noise" · "Your Private Docs Shouldn't Train Cloud Chats"**  
> A 100% local-first Personal AI Think Tank — zero Docker, single-machine SQLite, and **< $0.01/day** in LLM screening costs.

**Built for: R&D engineers · architects · independent researchers · knowledge creators** — anyone who follows a technical field and needs every judgment backed by retrievable evidence.

<p align="center">
  <img src="docs/screenshots/mica-hero-en.gif" alt="Mica Quick Product Tour: Filter Noise → Grounded Read → AI Vault → Sleep Gains → Mobile Sync" width="100%" />
  <br />
  <sub>▲ <b>Quick Product Tour</b> · Feedback while reading · Overnight sleep gains · Smarter daily · Seamless mobile sync</sub>
</p>

---

## Why Not RSS + Obsidian + ChatGPT?

If you are an R&D engineer, architect, independent researcher, or knowledge creator, your current workflow probably drains you in four ways:

| Your Daily Grind | With Mica |
| :--- | :--- |
| Dozens of RSS feeds, arXiv alerts, and GitHub Releases dumping 100+ unread items a day—95% fluff and minor bumps | Local gating + LLM triage strips **95%+ noise**, surfacing **3–5 real breakthroughs per day** |
| Skipping intro fluff tricks black-box feeds into hiding the entire topic | Marking **"Known" or "Too Shallow" never lowers topic interest**—it only raises your depth floor (`L1 → L4`) |
| Saved articles rot in folders; when writing an RFC, you still hunt for primary sources from scratch | One-click ingestion fetches full text and **anchors exact start/end line numbers** for every citation |
| Generic AI forgets your context, and internal specs or private benchmarks need to stay private | **Runs locally on SQLite with `local_only` content kept on-device by default**, with native MCP access for Cursor and Claude |

<p align="center">
  <img src="docs/screenshots/01-today.png" alt="Mica Daily Briefing: cross-source synthesis, 5-factor score breakdown, knowledge conflict alert, and question probes" width="100%" />
  <br />
  <sub>148 overnight updates → 3 high-signal cards by morning: Card #2 flags a new paper contradicting your saved vault note (rev.02) and immediately alerts the affected draft in Studio.</sub>
</p>

---

## A Self-Evolving Knowledge Flywheel

```mermaid
flowchart LR
    A["1. Your Cognitive Signals<br/>Reading Ratings · Known/Shallow · Keep · Cite · IDE MCP"] --> B["2. Nightly Sleep Review<br/>Audit Day · Distill Concepts · Spawn Gap Searches"]
    B --> C["3. White-Box Taste Model<br/>Interest ⊥ Depth Floor · Lockable · Rollbackable"]
    C --> D["4. Knowledge Finds You & Compounds<br/>95% Noise Cut · Conflict Diff · Studio · MCP"]
    D --> A
```

**Read deeper → Sleep Review sharpens your model → Higher-signal briefings → Harder-hitting output.**

---

## Four Core Capabilities: Turn Raw Feeds into Compounding Assets

### 1. White-Box Living Taste Model & Nightly Sleep Review
- **Separates "I already know this" from "I don't care"**: Clicking **Known** or **Too Shallow** **never reduces** your affinity for that domain. Instead, it raises the topic's **Depth Floor (`L1 → L4`)**—pushing future briefings straight toward primary benchmarks, source diffs, and boundary conditions.
- **Daytime micro-signals + Nightly Sleep Review**: Rate articles (`High Value / Medium / No Value`), cite evidence in Studio, or query your vault from an IDE. Overnight, Mica's Sleep Review consolidates your behavior, distills preferred/suppressed concepts, refines filtering rules, and spawns gap-filling searches.
- **100% white-box and reversible**: Every overnight change shows which articles drove it. Edit any rule inline, **lock** hard constraints, forget single concepts, or **roll back to any historical revision in one click**.

<p align="center">
  <img src="docs/screenshots/02-taste-sleep.png" alt="Mica White-Box Cognitive Profile and Nightly Sleep Consolidation" width="100%" />
</p>

### 2. Cut 95% Noise: High-Signal Deltas & Conflict Alerts Find You
- **Cross-source clustering with 0-Token pre-gating**: Monitors RSS, Web, arXiv, and GitHub Releases. Deterministic local rules strip routine dependency bumps first; multi-source coverage of the same breakthrough is clustered into one card with an explainable **5-factor score breakdown** and *"Why You"* rationale.
- **Question Probes & Vault Conflict Diff**: Pin unanswered questions as background **Probes** that trigger targeted tracking. When a new paper contradicts an older conclusion stored in your vault, Mica flags it and places **old assumptions side-by-side against new boundary conditions**.

### 3. Dual-Mode AI Technical Reading + Line-Number Anchoring
- **Finish dense papers without losing context**: Launch Mica's streaming **split-pane AI Technical Reader** alongside segmented source passages for live Q&A—or read in **Chrome's Gemini side panel and paste back into Mica** with unified storage and rating.
- **One-click save, anchored to the line**: Saving an item fetches full text and binds key claims to **exact `start_line–end_line` spans**. Every future answer across your vault links directly back to the exact line in the source.

<p align="center">
  <img src="docs/screenshots/03-reading.png" alt="Mica Dual-Mode AI Technical Reading Workbench and Value Rating Bar" width="100%" />
</p>

### 4. Turn Knowledge into Output: Mica Studio, Living Docs & Native MCP
- **From signal to publication (`Mica Studio`)**: A 5-stage pipeline (`Topic → Draft → Independent Audit → Finalize → Publish`) with one-click line-anchored citations, semantic revision diffs, shared figure library, and direct publishing exports.
- **Living Document Guard**: Publishing isn't the end. When upstream evidence invalidates an assumption inside a finalized doc, Mica alerts you to the **exact affected section** and helps draft a revision diff.
- **An external brain for Cursor & Claude**: Built-in read-only **MCP Server (6 primitives)**. Every IDE query and knowledge gap (`mcp_miss`) teaches Mica what to monitor for you next.

<p align="center">
  <img src="docs/screenshots/04-studio.png" alt="Mica Studio Evidence-Backed Workbench and Living Document Conflict Guard" width="100%" />
</p>

---

## Minimalist Local-First Stack: Zero Docker, Zero Lock-In, Zero Data Leaks

| Zero Heavy Dependencies | Physical Privacy Boundary (P01) | Task-Routed Pool · < $0.01/day |
| :--- | :--- | :--- |
| Powered by local **SQLite WAL + SHA-256 object store**. **No Docker, no external vector DB, no Redis.** Runs deterministically even without an LLM key. | `local_only` content stays on-device by default. Sending a private draft to NotebookLM requires confirmation for that revision and request. The global transfer block always takes precedence. | After 0-Token pre-gating, 20 sources/day run at **under $0.01/day**. Route screening, reading, and Studio to cloud or local Ollama models with daily budget caps. |

> **Who is Mica for?** If you just want a cloud notebook or trending news feed, Mica isn't for you. If you are an **engineer, researcher, or technical builder** tired of drowning in papers and losing verified evidence when making real decisions, Mica was built for you.

---

## Up and Running in 3 Steps

Requires **Python 3.12+** and **Node.js 20+**.

```bash
# 1. Clone the repository
git clone https://github.com/sourceastra/mica.git
cd mica

# 2. Install backend dependencies (venv recommended)
pip install -e backend

# 3. Build frontend and launch (bound to http://127.0.0.1:8961 by default)
./deploy.sh
```

Open **`http://127.0.0.1:8961`** (loopback-only by default), describe your role, domains, and target depth in one sentence, and you're live in 60 seconds.

```bash
./deploy.sh status          # Check server status
./deploy.sh stop            # Stop server
./deploy.sh 9000            # Start on a custom port
./deploy.sh --skip-build    # Restart backend without rebuilding frontend
```

---

## Connect to Cursor / Claude (MCP)

Add Mica to your MCP client configuration (also available over HTTP JSON-RPC at `POST /api/v1/mcp`):

```json
{
  "mcpServers": {
    "mica": {
      "command": "python3",
      "args": ["-m", "mica.mcp_server"],
      "cwd": "/path/to/mica/backend"
    }
  }
}
```

---

## License

The open-source portions of this repository — frontend source (`frontend/`), build and packaging scripts, and documentation — are released under the [MIT license](LICENSE).

The backend core (`backend/`) ships as compiled native binaries (.so / .pyd) inside official Mica releases ([Releases](https://github.com/SourceAstra/mica/releases)) and is proprietary: use it only as part of Mica; reverse engineering, standalone redistribution, or use outside Mica is not permitted.

---

If Mica helps cut your information overload and turn daily reading into compounding engineering judgment and published work, consider giving it a **Star ⭐**—Issues and PRs are warmly welcome!
