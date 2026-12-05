# ATLAS architecture (one-page map)

A short map for someone about to change the code: how the `atlas` modules depend on each other, the
contracts LLM workers and data backends rely on, and the mistakes already made once. Task contracts are
in [docs/AGENT_TASKS.md](docs/AGENT_TASKS.md); contributor rules are in [AGENTS.md](AGENTS.md).

Checked against `main` on 2026-12-05.

## 1. Core module dependencies

Standard library only (optional `jsonschema`). The repository holds no personal data and no default data
paths; everything runtime lives under an explicit `ATLAS_DATA_DIR`. Arrows mean "imports".

```mermaid
flowchart TB
  CLI["cli.py<br/>all · serve · seed · tasks · graph · profile"] --> ST & TASKS & GRAPH & SRV & ENT["entities/"] & PROF["profile.py"]
  ST["store.py<br/>corpus.sqlite"] --> SCH["schema.py<br/>Document contract"]
  AD["adapters/<br/>jsonl_notes"] --> SCH
  TASKS["tasks/<br/>queue, validate, guard, evidence,<br/>merge, runners, lines"] --> GRAPH & PROF & CHAT["chat.py"]
  GRAPH["graph/<br/>models, store, confidence"] --> LENS["lenses/<br/>judgment_lines, timeline"] --> CHAT
  SRV["server.py<br/>read-only local UI"] --> FA["full_app.py"] & BE
  FA --> BE & TASKS
  BE["backends/<br/>atlas_sqlite, mrmem*"] <--> WD["web_data.py"]
  BE --> TASKS
  SRV -.->|"static"| WEB["web/<br/>html + js, no data"]
```

| Part | Owns |
|---|---|
| [`schema.py`](atlas/schema.py) | The only data contract: `Document(id, source, ts, text, author, channel, tags, meta)` |
| [`adapters/`](atlas/adapters) | Raw export → Documents. Core ships only `jsonl_notes`; chat-app exporters are private |
| [`tasks/`](atlas/tasks) | Offline task queue for LLM workers: make, claim (lease), submit, validate, merge |
| [`graph/`](atlas/graph) | Entities, relations, statements, propositions; confidence capped by source breadth |
| [`lenses/`](atlas/lenses) | `build(docs) -> JSON view` plugins (judgment lines, timeline) |
| [`backends/`](atlas/backends) | Read sources for the UI: ATLAS's own SQLite, or a running MR-Mem service (read-only) |
| [`server.py`](atlas/server.py), [`web/`](web) | Local read-only UI; the frontend holds no data |
| [`tools/leak_scan.py`](tools/leak_scan.py) | Pre-commit and CI scan against a private denylist |

`backends` ↔ `web_data` import each other.

## 2. Interface contracts

**Task queue.** Work lives in `ATLAS_DATA_DIR/work/{pending,claimed,submitted,accepted,rejected}/<task_id>/`
with envelope, input, output schema and instructions. Kinds: `extract_entities`, `resolve_entities`,
`gen_propositions`, `cluster_lens` (and `verify`, schema only).

| Rule | Behaviour |
|---|---|
| Claim/submit | `tasks claim --owner`; submit with the same owner. Only accepted outputs merge. |
| Idempotency | Merges are idempotent by task identity + input hash; superseded history is kept. |
| Evidence | `{doc_id, lines:[start,end]}` or an exact quote ≤ 60 chars, converted to `{doc_id, span, quote_hash}` (first 12 hex chars of SHA-256 over the source span). |
| Precedence | User corrections (`corrections.jsonl`) beat agent output; a rejected or suppressed proposition cannot be revived by an agent. |
| Partial output | Valid items are kept from a partly invalid output; errors are listed per index. |

**MR-Mem backend.** `atlas serve --backend mrmem --data-dir <dir> --user-id <u> --mrmem-url <url>` reads
a running MR-Mem service and its stores; it never writes ([docs/mrmem_reader.md](docs/mrmem_reader.md)).

## 3. Pitfalls already hit

| What went wrong | Fix | Guard now |
|---|---|---|
| A valid span pointer only proved the line exists. Agents answered from the schema alone with well-formed but invented records whose names never appeared in the cited lines. | Names of people, places and instruments must appear in their cited lines; if more than half of an output's entities fail, the whole output is rejected ([README](README.md#evidence-grounding-and-speaker-attribution)). | [`tests/test_grounding.py`](tests/test_grounding.py) |
| A CLI's schema-constrained mode returned output without reading the input files. | Run such CLIs through `[runners.cmd]` without the schema flag; the runner reads `input.json` and writes `output.json` itself. | [`tests/test_runners.py`](tests/test_runners.py) |
| Speakers were guessed: quoted reply lines were attributed to the replier, and a segment author such as `mixed` was used as a speaker. | Speaker comes only from the `[time] speaker:` prefix of cited lines; several speakers leave it empty. | `tests/test_grounding.py` |
| Agent CLIs wrapped the JSON or appended text after it. | `extract_json` keeps the first object. | [`tests/test_trailing_json.py`](tests/test_trailing_json.py) |
| One weakly supported claim could show high confidence. | Confidence capped by source breadth; original kept as `raw_confidence`. | [`tests/test_quality.py`](tests/test_quality.py) |

## 4. Rules a change must keep

- No personal data, default data paths, credentials or runtime databases in the repository; never weaken
  `tools/leak_scan.py` or bypass the pre-commit hook.
- Bad evidence is rejected, never repaired; nothing is invented for an empty graph.
- Tests use fictional fixtures and the local fake agent only; no paid API calls.
- The UI and the MR-Mem backend are read-only.
