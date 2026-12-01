# mica

**Your Personal AI Think Tank**

**Make Knowledge Matter.**

Let knowledge find you. Turn knowledge into value.

| [Discover what matters](#discover-what-changed) | [Understand what changed](#read-deeply-before-you-save) | [Make informed decisions](#stop-re-running-deep-research-every-morning) | [Create lasting work](#turn-research-into-something-you-can-use) |
| :--- | :--- | :--- | :--- |
| 主动发现知识 | 持续理解变化 | 辅助专业判断 | 创造专业成果 |

Open Source · Self-Hosted · Evidence-Backed

Independent Core · Open Ecosystem

[Quick Start](#getting-started) · [Browse the design showcase](docs/assets/03-today.png) · [简体中文](README.zh-CN.md)

## Stop re-running Deep Research every morning

Say you’re deciding whether to upgrade an inference runtime. You need to know what changed since your last review, which results apply to your hardware, and what your team still needs to test. The answer should still be useful the next time a release lands.

With mica, follow the project’s releases and relevant papers. When something looks worth your time, open the technical reading alongside the available source and check the mechanism, benchmark conditions, and limits. Save it to your library and reuse the reading report when the source and report version match. Then bring in your own test notes and use Studio to build a decision memo with three sections: what the upstream evidence supports, what you observed, and what you still need to measure.

*Illustrative workflow. The [Today showcase](docs/assets/03-today.png) is a design preview.*

## How mica works in the source

The diagram follows the public implementation. Start with one source, read an item, and carry what you learned into your library and Studio.

```mermaid
flowchart LR
    A["Configured source"] --> B["Discover"]
    B --> C["Technical reading"]
    C --> D["Saved item and report"]
    D -->|Use as reference| E["Studio draft and revisions"]
    C --> F["Reading feedback"]
    F --> G["Preference profile"]
    F --> H["Scheduled sleep review"]
    G --> B
    H --> I["Follow-up searches"]
    I --> B
```

### Discover what changed

In **Discover**, start a collection and check the candidates and collection status. The backend reads configured sources and records candidate rows and source run status. [Discover UI](frontend/src/workspace/DiscoverView.tsx#L40) · [Collect endpoint](backend/mica/api/sources.py#L128) · [Source and candidate storage](backend/mica/knowledge/sources.py#L732)

### Let feedback shape the next discovery

The **preference profile** helps screen incoming material. When enabled, **sleep review** reads feedback on public articles and stores follow-up queries for later collection. The scheduler wires these as distinct jobs. [Profile UI](frontend/src/workspace/TasteModelDrawer.tsx#L14) · [Feedback to profile](backend/mica/knowledge/taste.py#L251) · [Scheduler](backend/mica/main.py#L334) · [Review and query storage](backend/mica/knowledge/sleep_review.py#L92)

### Read deeply before you save

**Technical reading** shows source passages alongside the report. The streaming endpoint uses a report cache keyed by source ID, language, and processor version. Saving a candidate links the library item back to the reading source, so opening the matching report can reuse it. [Reader UI](frontend/src/workspace/TechnicalReading.tsx#L181) · [Stream endpoint](backend/mica/api/reading_reports.py#L311) · [Save and link](backend/mica/api/sources.py#L290) · [Reading source relation](backend/mica/knowledge/reading_sources.py#L199) · [Report cache](backend/mica/knowledge/reading_reports.py#L163)

### Turn research into something you can use

**Studio** keeps drafts and revisions so you can build a decision memo from source material and your own notes, then revisit it. The API exposes drafting, revision history, comparison, audit, and finalization. [Studio UI](frontend/src/workspace/StudioWorkbench.tsx#L127) · [Studio routes](backend/mica/api/studio.py#L1506) · [Draft revision storage](backend/mica/knowledge/workspace.py#L1385) · [Finalization](backend/mica/knowledge/studio.py#L643)

## Getting started

### Prerequisites

- Linux with Bash, `curl`, `flock`, `pgrep`, and `readlink`. The bundled deployment script is designed around a local Linux process.
- Python 3.12 or newer, including `venv` and `pip`.
- Node.js 20 and npm for the frontend.
- Optional: `pdftotext` from Poppler for extracting text from PDFs.
- A model or search provider configured in the app for AI-assisted and online features. Provider access and costs depend on your own configuration.

This quick start targets Linux.

### Install and start

```bash
git clone https://github.com/SourceAstra/mica.git
cd mica

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ./backend

./deploy.sh
```

The script installs frontend dependencies when needed, builds the frontend, and starts the backend. Open **http://127.0.0.1:8961** and complete the profile setup.

For your first session, pick a question you are already working on. Add a relevant RSS feed, run a sample collection and enable the source, then open a discovery in the reading workspace. Configure a model for AI-assisted reading, and save one item you expect to cite again.

```bash
./deploy.sh status   # Check the local health endpoint
./deploy.sh stop     # Stop the local process
```

The server listens on the local machine's loopback address.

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
