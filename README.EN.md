<h1 align="center">Mica — Your Local-First Personal AI Think Tank</h1>

<p align="center"><b>Let knowledge find you. Turn knowledge into value.</b><br />Feedback While Reading · Overnight Sleep Gains · Smarter Every Day</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-2d6a4f?style=flat-square" alt="MIT" /></a>&nbsp;<img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square" alt="Python 3.12+" />&nbsp;<img src="https://img.shields.io/badge/React-19-20232A?style=flat-square" alt="React 19" />&nbsp;<img src="https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?style=flat-square" alt="SQLite WAL" />&nbsp;<img src="https://img.shields.io/badge/MCP-6%20Primitives-2d6a4f?style=flat-square" alt="MCP Native" />
</p>

<p align="center">
  <b>English</b> · <a href="README.md">简体中文</a>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="#why-not-existing-knowledge-bases-or-local-rag-tools">Compare</a> ·
  <a href="#five-killer-highlights">5 Highlights</a> ·
  <a href="#up-and-running-in-3-steps">3-Step Setup</a> ·
  <a href="#connect-to-cursor--claude-mcp">MCP Setup</a>
</p>

<p align="center">
  <img src="docs/screenshots/mica-hero-en.gif" alt="Mica Quick Product Tour: Filter Noise → Grounded Read → AI Vault → Sleep Gains → Mobile Sync" width="100%" />
  <br />
  <sub>▲ <b>Quick Product Tour</b> · Feedback while reading · Overnight sleep gains · Smarter daily · Seamless mobile sync</sub>
</p>

Most knowledge bases are passive buckets—nothing grows unless you drag it in, and saved articles quietly rot. **Mica runs locally on your machine**: by day, its split-pane AI reader helps you dissect dense papers with line-anchored evidence while every rating feeds your taste model; overnight, **Sleep Review** sharpens your depth floor so tomorrow's briefing surfaces only real breakthroughs—and feeds straight into your writing and IDE.

**Zero Docker · Single-Machine SQLite · Private Files Stay On-Device · < $0.01/day in LLM costs.**

> **Built for**: R&D engineers · architects · independent researchers · technical builders — anyone tracking fast-moving fields who needs every judgment backed by retrievable evidence.

---

## Why Not Existing Knowledge Bases or Local RAG Tools?

Almost every existing tool is a **passive container**—it waits for you to collect, organize, and notice when old notes go stale. Mica connects **noise filtering → grounded reading → overnight evolution → line-anchored vault → writing & IDE** into one self-improving local loop:

| What You May Use Today | What It Does Best | The Unsolved Gap | How Mica Closes the Loop |
| :--- | :--- | :--- | :--- |
| **Local Notes / Reference Managers**<br>(Obsidian / SiYuan / Zotero) | Manual organization, backlinks, long-form notes | **Passive storage**: doesn't filter external noise, dense papers still take hours, and outdated notes stay silent | **Split-pane AI reader + proactive noise filtering + conflict alerts** whenever new evidence breaks old notes |
| **Cloud AI Knowledge Bases**<br>(NotebookLM / Readwise / ima) | Quick cloud summaries, podcasts, web clipping | **Private docs must leave your machine**; summaries detach from source lines; no native local IDE integration | **100% local SQLite privacy boundary**, line-anchored dual-pane reading, native MCP for Cursor & Claude |
| **Self-Hosted RAG Platforms**<br>(AnythingLLM / Dify / RAGFlow) | Team-oriented static document Q&A pipelines | **Heavy setup + static**: requires Docker & vector DBs; never learns from your reading depth over time | **Zero-Docker single-machine setup**; feedback while reading + nightly white-box Sleep Review (`L1 → L4`) |
| **DIY Geek Stacks**<br>(RSS + Scripts + Claude Code / OpenClaw) | Unlimited customizability | **High upkeep, missing product loop**: you have to build gating, line citations, mobile sync, and conflict diffs yourself | **Ready-to-run workbench**: dual-pane reader, 4 IM mobile channels, Mica Studio, and Living Doc Guard |

> **Mica doesn't try to replace your code editor or ad-hoc AI chats**—keep using Chrome's Gemini side panel (paste straight back into Mica at 0 Token) and query your Mica vault from Cursor or Claude over MCP. Mica is the **local intelligence and evidence hub** on your desk.

---

## A Self-Evolving Knowledge Flywheel

```mermaid
flowchart LR
    A["1. Feedback While Reading<br/>Dual-Pane Read · 5-Tier Ratings · Known/Shallow · Keep"] --> B["2. Overnight Sleep Gains<br/>White-Box Consolidation · Concept Tuning · Denoising"]
    B --> C["3. Smarter Every Day<br/>Interest ⊥ Depth Floor (L1→L4) · Lockable · Rollbackable"]
    C --> D["4. Knowledge Creates Value<br/>95% Noise Cut · Conflict Diff · Studio · MCP"]
    D --> A
```

**Feedback while reading → Overnight sleep gains → Smarter every day → Harder-hitting output.**

---

## Five Killer Highlights

### 1. Dual-Pane AI Technical Reader: Source on Left, Deep Breakdown on Right — Plus 0-Token Chrome Gemini Paste-Back
- **End unverified secondhand AI summaries**: Keep the full source on the left (web or segmented text) alongside a structured engineering breakdown on the right—key claims, quantitative tables, trade-offs, and source critique—with every statement **anchored to exact source lines**.
- **Dual-mode, zero wasted tokens**: Stream live Q&A with your local/cloud model, or **read with Chrome's free Gemini side panel and paste back into Mica in one click (0 model tokens!)**—still indexed with line numbers and unified in your vault.
- **Feedback while reading**: Rate right from the reader across 5 tiers (`High Value / Useful / Too Shallow / Known / Not Useful`) and save in one click—every reading session directly trains your personal model.

<p align="center">
  <img src="docs/screenshots/03-reading.png" alt="Mica Dual-Pane AI Technical Reading Workbench with 0-Token Gemini Paste-Back and 5-Tier Ratings" width="100%" />
</p>

### 2. Overnight Sleep Gains & Smarter Every Day: Marking "Known / Too Shallow" Never Lowers Interest
- **Separates "I already know this" from "I don't care"**: Standard feeds punish you for skipping beginner posts. In Mica, clicking **Known** or **Too Shallow** **never reduces topic interest**—it raises your **Depth Floor (`L1 → L4`)** so future briefings go straight to benchmarks, edge cases, and source diffs.
- **Nightly local Sleep Review**: Overnight, Mica audits your daytime ratings, saves, citations, and IDE queries—distilling concept weights, generating zero-token exclusion rules, tuning source queries, and spawning gap searches.
- **100% white-box & reversible**: Inspect every overnight change and the exact articles behind it. Edit inline, **lock** hard rules, forget single concepts, or **roll back to any revision in one click**.

<p align="center">
  <img src="docs/screenshots/02-taste-sleep.png" alt="Mica White-Box Cognitive Profile and Nightly Sleep Consolidation" width="100%" />
</p>

### 3. Cut 95% Noise: High-Signal Deltas & Vault Conflict Alerts Find You
- **Cross-source clustering for 3–5 real breakthroughs a day**: Monitors RSS, Web, arXiv, and GitHub Releases. Deterministic 0-Token gates strip routine bumps first, then cluster multi-source coverage into one card with an explainable **5-factor score breakdown**.
- **Proactive conflict alerts & Living Doc Guard**: When a new paper contradicts a conclusion stored in your vault, Mica flags the conflict side-by-side and alerts you to **the exact affected section in your finalized Studio drafts**. Pin unanswered questions as background **Probes**.

<p align="center">
  <img src="docs/screenshots/01-today.png" alt="Mica Daily Briefing: cross-source synthesis, 5-factor score breakdown, knowledge conflict alert, and question probes" width="100%" />
  <br />
  <sub>148 overnight updates → 3 high-signal cards by morning, flagging a new paper that contradicts a saved vault note and alerting the affected Studio draft.</sub>
</p>

### 4. Zero Inbound Ports, 4 IM Channels on Mobile: Feishu, DingTalk, WeCom & WeChat
- **No cloud relay or port forwarding**: Outbound long connections link **Feishu, DingTalk, WeCom, and WeChat** straight to your home/office machine for daily briefings, quick ratings, and one-tap vault saves.
- **Toss links & PDFs on the go, read existing companions at 0 Token**: Forward links, papers, or snippets anytime—open pages auto-extract, restricted links queue cleanly for desktop capture, existing reading reports stream to your phone at **0 Token**, and public PDFs push both ways for offline reading.
- **Zero-Token remote ops**: Check host health, switch models, and restart services from chat (protected by 60-second confirmation codes), while private local files never leave your machine.

<p align="center">
  <img src="docs/screenshots/mica-mobile-connect.jpg" alt="Mica Seamless Mobile Sync across Feishu, DingTalk, WeCom, and WeChat" width="100%" />
</p>

### 5. Turn Knowledge into Output: Mica Studio + Native MCP for Cursor & Claude
- **Evidence-backed writing (`Mica Studio`)**: A 5-stage pipeline (`Topic → Draft → Independent Audit → Finalize → Publish`) with one-click line-anchored citations, semantic revision diffs, shared figure library, and direct publishing exports.
- **An external brain for Cursor & Claude**: Built-in read-only **MCP Server (6 primitives)** lets your IDE query your verified local vault—and turns every knowledge miss (`mcp_miss`) into a signal for what Mica should track next.

<p align="center">
  <img src="docs/screenshots/04-studio.png" alt="Mica Studio Evidence-Backed Workbench and Living Document Conflict Guard" width="100%" />
</p>

---

## Minimalist Local-First Stack: Zero Docker, Zero Lock-In, Zero Data Leaks

| Zero Heavy Dependencies | Physical Privacy Boundary | Task-Routed Pool · < $0.01/day |
| :--- | :--- | :--- |
| Powered by local **SQLite WAL + SHA-256 object store**. **No Docker, no external vector DB, no Redis.** Runs deterministically even without an LLM key. | `local_only` content stays on-device by default. Sending private items to external services requires explicit per-action confirmation, and the global transfer lock always takes precedence. | After 0-Token pre-gating, 20 sources/day run at **under $0.01/day**. Route screening, reading, and Studio to cloud or local Ollama models with daily budget caps. |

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

Open **`http://127.0.0.1:8961`** (loopback-only by default), add any OpenAI-compatible API key or local Ollama endpoint during onboarding (or skip it to try the local rule engine & 0-Token Chrome Gemini paste-back right away), and you're live in 60 seconds.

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

Mica is 100% open source: backend (`backend/`), frontend (`frontend/`), build and packaging scripts, and documentation are all released under the [MIT License](LICENSE) — free to use, modify, redistribute, and use commercially.

---

If Mica helps cut your information overload and turn daily reading into compounding engineering judgment and published work, consider giving it a **Star ⭐**—Issues and PRs are warmly welcome!
