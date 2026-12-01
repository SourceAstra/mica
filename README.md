<p align="center">
  <img src="frontend/public/icon.svg" alt="Mica logo" width="72">
</p>

<h1 align="center">Mica</h1>

<p align="center"><strong>Your personal AI think tank.</strong><br>
Discover continuously. Read deeply. Turn knowledge into useful work.</p>

<p align="center">
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="#getting-started">Get started</a> ·
  <a href="#how-mica-works">How it works</a> ·
  <a href="#project-status">Project status</a>
</p>

Mica is a self-hosted knowledge workspace for people who need to keep up with a technical field. It brings together source discovery, AI-assisted reading, a personal library, research chat, and a writing studio in one place.

Follow the sources you care about, investigate a paper before saving it, bring your own material into the library, and use that context to develop research notes or drafts.

> **Early-stage software (v0.1).** Mica is under active development. Check important claims against the original material, and review the privacy and backup boundaries below before using it with sensitive data.

## How Mica works

### 1. Discover what matters

Configure sources such as RSS/Atom feeds, webpages, arXiv, and GitHub Releases. Mica can collect updates on a schedule, show collection status, and use your interests and feedback to help surface relevant material.

Source recommendations are suggestions: a source needs to be added, sampled, and enabled before it participates in collection.

### 2. Read before you keep

Open a discovery item in the reading workspace to examine available source text alongside an AI-assisted technical reading. Mica can retrieve arXiv PDFs and extract webpage text where available; when only an excerpt is available, the reading is based on that smaller scope.

Reading reports can be reused after an item is saved when the source version, output language, and processing version match. Generated explanations and citations still need human review.

### 3. Build a library that reflects your interests

Save useful material, import local documents, organize your library, and keep notes. A configurable preference profile and periodic review use feedback to inform future discovery; you can inspect and adjust the profile.

### 4. Research and create

Search and chat with materials in your library, then use Studio for research notes, comparisons, decision records, briefings, and drafts. Knowledge pages can link back to source revisions and excerpts; Studio offers version history, review, and impact notifications.

Mica also exposes a read-only MCP interface for compatible AI tools and supports configurable model providers, including OpenAI-compatible, Anthropic, and Ollama protocols.

## Getting started

### Prerequisites

- Linux with Bash, `curl`, `flock`, `pgrep`, and `readlink`. The bundled deployment script is designed around a local Linux process.
- Python 3.12 or newer, including `venv` and `pip`.
- Node.js 20 and npm for the frontend.
- Optional: `pdftotext` from Poppler for extracting text from PDFs.
- A model or search provider configured in the app for AI-assisted and online features. Provider access and costs depend on your own configuration.

Other operating systems and clean installations have not yet been verified as part of this documentation update.

### Install and start

```bash
git clone https://github.com/SourceAstra/mica.git
cd mica

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./backend

./deploy.sh
```

The script installs frontend dependencies when needed, builds the frontend, and starts the backend. Open **http://127.0.0.1:8961**, complete the profile setup, then configure a model and the sources you want to follow.

```bash
./deploy.sh status   # Check the local health endpoint
./deploy.sh stop     # Stop the local process
```

The server is restricted to the local machine. Responsive layouts do not by themselves expose it to other devices on your network.

### Development

With the Python environment activated, run the backend from the repository root:

```bash
python -m uvicorn mica.main:app --app-dir backend --host 127.0.0.1 --port 8961 --no-proxy-headers --no-access-log
```

In a separate terminal:

```bash
cd frontend
npm ci
npm run dev
```

## Data, models, and privacy

- Mica stores its workspace database and content-addressed objects under `workspace-data/`. The directory can contain private material; do not commit or share it.
- AI and search features may send queries or input material to the provider you configure. Review the provider, the data involved, and the execution boundary before use. A model marked as a private boundary is a configuration choice, not independent proof of isolation.
- Source excerpts, AI-generated readings, chat citations, and draft outputs are aids for research, not guarantees of accuracy or permission to republish.
- Built-in backup covers the SQLite snapshot and CAS objects. It does **not** include every workspace file, such as standalone figures, exports, or `.secrets.json`. Keep separate copies of anything you need and verify restores before relying on them.

## MCP and maintenance

After installing the backend, start the local MCP server with:

```bash
python -m mica.mcp_server
```

The server exposes six read-only knowledge tools over stdio. The local HTTP API also offers a JSON-RPC endpoint at `POST /api/v1/mcp`. Client and transport compatibility should be verified for your environment.

For the backup and GC commands, see [the maintenance section in the design document](docs/Mica_V4.5_Final_Design.md#31-存储生命周期容量治理与安全-gc) and the implementations in [backup.py](backend/mica/backup.py) and [gc.py](backend/mica/gc.py).

## Project status

Mica combines implemented application code with a longer-term design. The [V4.5 design document](docs/Mica_V4.5_Final_Design.md) describes product goals and planned contracts; it should not be read as proof that every feature, integration, or quality gate is complete.

Current priorities include source and citation reliability, safe handling of private context, recovery of all user assets, and clearer delivery and error states.

## Contributing

Issues and pull requests are welcome. For a useful report, include your operating system, Python and Node versions, what you expected, what happened, and the smallest relevant steps to reproduce.

Please remove API keys, private documents, personal data, and sensitive log content before sharing an issue or screenshot. See [GitHub Issues](https://github.com/SourceAstra/mica/issues).

## License

Mica's source code is available under the [Apache License 2.0](LICENSE). Third-party dependencies and media may have their own license or attribution requirements.
