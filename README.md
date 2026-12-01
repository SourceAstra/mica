# mica

**Your Personal AI Think Tank**

**Make Knowledge Matter.**

Let knowledge find you. Turn knowledge into value.

| [Discover what matters](#discover-what-matters) | [Read alongside the source](#read-alongside-the-source) | [Build a library you can reuse](#build-a-library-you-can-reuse) | [Turn research into useful work](#turn-research-into-useful-work) |
| :--- | :--- | :--- | :--- |
| Follow papers and releases | Check claims, conditions, and limits | Return to saved sources and readings | Write a memo, a comparison, or an article |

The [**preference profile and sleep review**](#preference-profile-and-sleep-review) bring reading feedback into the next round of discovery. The profile helps rank what comes in. With sleep review enabled, feedback on public articles can also lead to follow-up searches.

Open Source · Self-Hosted · Evidence-Backed

Independent Core · Open Ecosystem

[Quick Start](#getting-started) · [See the examples](#see-what-mica-helps-you-keep) · [简体中文](README.zh-CN.md)

## See what mica helps you keep

Follow a real change in mica itself. Commit **b3fab36** changed when discovery screening runs. The examples below show how the same source can become a discovery brief, a reading note, and an upgrade memo.

[![Discovery brief on mica's screening schedule](docs/product-samples/discover.png)](docs/product-samples/discover.png)

*Chinese-language samples based on public source code. The cards are prepared examples of the workflow.* [View the change](https://github.com/SourceAstra/mica/commit/b3fab3662a2658098ccb6a889e2db224d93e9a4f)

| Read the source | Carry it into an upgrade memo |
| :--- | :--- |
| [![Reading note with two source lines and the conclusion they support](docs/product-samples/reading.png)](docs/product-samples/reading.png) | [![Upgrade memo with facts, advice, and follow-up checks](docs/product-samples/studio.png)](docs/product-samples/studio.png) |
| The screening code checks that the job is enabled and that its scheduled window is due. [Open the source](https://github.com/SourceAstra/mica/blob/b3fab3662a2658098ccb6a889e2db224d93e9a4f/backend/mica/knowledge/discovery.py#L377-L390) | Set screening after collection if you want to see results the same day, then check the run times and remaining candidates. [Manual processing](https://github.com/SourceAstra/mica/blob/b3fab3662a2658098ccb6a889e2db224d93e9a4f/backend/mica/knowledge/discovery.py#L392-L397) |

[Try it with one of your sources](#getting-started) · [Download source ZIP](https://github.com/SourceAstra/mica/archive/refs/heads/master.zip)

## How mica works in the source

The diagram follows the public implementation. Start with one source, read an item, and carry what you learned into your library and Studio.

<details>
<summary>View the code flow</summary>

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

</details>

### Discover what matters

In **Discover**, start a collection and check the candidates and collection status. The backend reads configured sources and records candidate rows and source run status. [Discover UI](frontend/src/workspace/DiscoverView.tsx#L40) · [Collect endpoint](backend/mica/api/sources.py#L128) · [Source and candidate storage](backend/mica/knowledge/sources.py#L732)

### Preference profile and sleep review

The **preference profile** helps screen incoming material. When enabled, **sleep review** reads feedback on public articles and stores follow-up queries for later collection. The scheduler wires these as distinct jobs. [Profile UI](frontend/src/workspace/TasteModelDrawer.tsx#L97) · [Feedback to profile](backend/mica/knowledge/taste.py#L807) · [Scheduler](backend/mica/main.py#L334) · [Review and query storage](backend/mica/knowledge/sleep_review.py#L297)

### Read alongside the source

Open **AI-assisted reading** to compare the report with the available source. See what the author claims, under what conditions the results hold, and what questions remain. Reading coverage depends on the material available. [Reading workspace](frontend/src/workspace/TechnicalReading.tsx#L470) · [Streaming endpoint](backend/mica/api/reading_reports.py#L462)

### Build a library you can reuse

Keep useful material in your **library** alongside local documents and notes. Saving an item links it to the captured source version. Come back to a saved report when the source version, language, and processor version match, or use research chat to find material and revisit its sources. [Library UI](frontend/src/workspace/LibraryView.tsx#L45) · [Save and link](backend/mica/api/sources.py#L367) · [Report reuse](backend/mica/knowledge/reading_reports.py#L317) · [Research chat references](backend/mica/knowledge/chat.py#L430)

### Turn research into useful work

**Studio** keeps drafts and revisions so you can build a decision memo from source material and your own notes, then revisit it. The API exposes drafting, revision history, comparison, audit, and finalization. [Studio UI](frontend/src/workspace/StudioWorkbench.tsx#L154) · [Studio routes](backend/mica/api/studio.py#L1754) · [Draft revision storage](backend/mica/knowledge/workspace.py) · [Finalization](backend/mica/knowledge/studio.py#L643)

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
