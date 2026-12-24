# ATLAS core

[![leak-scan](https://github.com/Jasonatafricanow/Atlas/actions/workflows/leak-scan.yml/badge.svg?branch=main)](https://github.com/Jasonatafricanow/Atlas/actions/workflows/leak-scan.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3-3776AB?logo=python&logoColor=white)
![Data](https://img.shields.io/badge/personal%20data-none%20in%20repo-2e7d4f)

LLM reading guide: [llms.txt](llms.txt)

**Turn a personal text archive into an evidence-gated map of how your judgments evolved over time — where every claim links directly to the exact source line, and hallucinated citations are rejected automatically.**

<p align="center">
  <img src="docs/images/atlas-demo.gif" width="880" alt="ATLAS full multi-lens live demo: editorial overview, Theme River SVG, dark force-directed cognitive graph, early-vs-recent consistency, SHA-256 hash-chained evidence vault, and Sealed Folio with margin notes">
</p>
<p align="center"><sub>Live capture of the full multi-lens Atlas UI (<code>original.html</code> + <code>folio.html</code>) running on 100% fictional engineering notes: Review &amp; Theme River, dark force-directed Cognitive Graph, Early-vs-Recent Consistency, SHA-256 Evidence Vault, and Sealed Folio margin annotations — zero personal data.</sub></p>

---

## Why ATLAS

| Pain Point in AI Note Summarizers | What ATLAS Enforces |
| :--- | :--- |
| **LLM summaries hallucinate people, quotes, and shifts** | **Evidence or it does not merge.** Every record must carry a verified Unicode span + UTF-8 `quote_hash`, and named entities must appear in the exact lines they cite — fabricated outputs are rejected, never silently "repaired". |
| **Updating a belief erases what you used to think** | **Auditable supersession & turning points.** Contradicted edges and merged entities stay retained with `status: superseded` and `valid_to` so you can trace *how* your thinking shifted. |
| **Tightly coupled to one LLM vendor or API** | **Offline agent-friendly task queue.** Extraction, entity resolution, and clustering run as lease-locked tasks (`tasks claim` / `submit` / `merge`) that any local or cloud worker can fulfill idempotently. |
| **Risk of leaking private notes in public code** | **Data-free by construction.** Zero personal data, adapters, or default data paths ship in this repo; `tools/leak_scan.py` guards commits and every GitHub push. |
| **Static summaries can't inspect live memory stores** | **Multi-lens paper UI + Sealed Folio + native `MR-Mem` reader.** Browse Theme Rivers, dark force-directed co-occurrence graphs, SHA-256 Sealed Folios (`--archive-file` / `--folio-file`), or live [`MR-Mem`](https://github.com/Jasonatafricanow/MR-Mem) streams with on-demand source verification. |

---

## 30-Second Quickstart

Run the completely offline fictional demo or inspect a local graph in UI v2:

```bash
python -m atlas all --config examples/atlas.config.example.toml   # fictional offline demo -> _demo_out/index.html
python -m atlas serve --data-dir <explicit-data-directory>         # local read-only UI v2
```

Verify offline unit tests, M2 acceptance, and leak scanner:

```bash
python -m unittest discover -s tests -v
python examples/tasks_demo/m2_acceptance.py
python tools/leak_scan.py
```

<details>
<summary><strong>Connect to a Live MR-Mem Store or Run via Docker</strong></summary>

```bash
# Read-only MR-Mem backend
python -m atlas serve --backend mrmem --data-dir <dir> --user-id default --mrmem-url http://127.0.0.1:8000

# Non-root Docker container (port 8767 -> 8765)
docker build -t atlas:0.2.0 .
docker run -d --name atlas -p 127.0.0.1:8767:8765 -v atlas-data:/var/lib/atlas \
  -e ATLAS_MRMEM_TOKEN="<token>" -e ATLAS_ALLOWED_HOSTS="127.0.0.1:8767,localhost:8767" \
  atlas:0.2.0 --backend mrmem --mrmem-url http://mr-mem:8765 --user-id default
```

Full M1/M2/M6 pipeline commands and container flags: [docs/PIPELINE_AND_MILESTONES.md](docs/PIPELINE_AND_MILESTONES.md).

</details>

---

<a id="evidence-grounding-and-speaker-attribution"></a>
## Core Guarantees

- **Strict Evidence Grounding**: `person`, `place`, and `instrument` names (or aliases) must appear in the exact source lines cited. If an extraction output has ≥ 3 entities and more than half are missing from their own citations, the entire batch is rejected outright (`tests/test_grounding.py`).
- **Speaker Attribution Without Guessing**: Speakers derive strictly from `[time] speaker:` prefixes; quoted `↳` lines are never misattributed to the replier, and multi-speaker spans stay blank rather than guessed.
- **Transactional Idempotent Merges**: `atlas tasks merge <id>` revalidates against the source corpus and commits nodes, edges, aliases, evidence pointers, and `ops_log` in one SQLite transaction.

---

## Documentation

| Document | Contents |
| :--- | :--- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | One-page module map, data contracts, and known pitfalls |
| [docs/PIPELINE_AND_MILESTONES.md](docs/PIPELINE_AND_MILESTONES.md) | Core concepts, private-repo pattern, M1/M2/M6 offline pipeline commands, evidence grounding rules, and Docker setup |
| [docs/AGENT_TASKS.md](docs/AGENT_TASKS.md) | Task contracts, schemas, confidence calibration, and M6 quality gates |
| [docs/ORIGINAL_MRMEM.md](docs/ORIGINAL_MRMEM.md) | Full multi-lens Atlas (`original.html`), immutable Sealed Folio (`folio.html`), and live `MR-Mem` runtime integration |
| [docs/ui_v2.md](docs/ui_v2.md) & [docs/ui_v2_data_gaps.md](docs/ui_v2_data_gaps.md) | Lightweight SQLite UI v2 (`app.html`) usage and honest data-gap notes |
| [docs/mrmem_reader.md](docs/mrmem_reader.md) | Read-only `MR-Mem` AML store reader guide |

---

## Companion Suite (Full-Stack Deployment)

Part of a modular 7-repository personal agent suite (`--profile insights` in [Agent-WorkBench](https://github.com/Jasonatafricanow/Agent-WorkBench) `deploy/compose.stack.yaml`):

- **Core stack**: [Agent-WorkBench](https://github.com/Jasonatafricanow/Agent-WorkBench) · [Mind-Runtime](https://github.com/Jasonatafricanow/Mind-Runtime) · [MR-Mem](https://github.com/Jasonatafricanow/MR-Mem)
- **Insights (`--profile insights`)**: [facetide-mcp](https://github.com/Jasonatafricanow/facetide-mcp) · **[Atlas](https://github.com/Jasonatafricanow/Atlas)**
- **Health (`--profile health`)**: [Statebar-mcp](https://github.com/Jasonatafricanow/Statebar-mcp) · [Nutrition-Tracker-MCP](https://github.com/Jasonatafricanow/Nutrition-Tracker-MCP)

MIT License — see [LICENSE](LICENSE).
