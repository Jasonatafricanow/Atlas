# ATLAS — Pipeline Reference, Task Contracts, Milestones & Docker

> Complete technical documentation moved from [README.md](../README.md): core data contracts, private setup sketch, leak safety hook, M1/M2/M6 offline workflows, evidence grounding rules, MR-Mem reader, and Docker deployment.

---

## 1. Core Concepts & Private Repository Pattern

- **Document** (`atlas/schema.py`): the single data contract (`id, source, ts, text, author, channel, tags, meta`).
- **Adapter**: raw export → Documents. Core ships only `jsonl_notes`; chat-app exporters remain private adapters.
- **Store**: `corpus.sqlite` inside `data_dir` (configured via config file or `ATLAS_DATA_DIR`).
- **Lens**: plugin `build(docs) -> JSON view`. All vocabularies, rules, and prompts live in lens config files.
- **LLM**: `atlas.llm.Pipeline(provider, presend=[...])`; default `NullProvider` is offline. Redaction / sensitivity vetoes are optional `PreSend` hooks.
- **Frontend**: `web/index.html`, static, reads generated `data.js`; holds zero data.
- **Corrections**: `data_dir/corrections.jsonl` (`{"correction_id":..,"prop_id":..,"verdict":"wrong","note":..,"observed_at":..}`), rendered directly on cards.

### Private Setup Sketch

```text
my-atlas-private/            # private git repo, never public
  atlas.config.toml          # paths -> D:/atlas-data
  adapters/my_chat_export.py # class MyChatAdapter(atlas.adapters.Adapter)
  lenses/trade_ledger.py     # personal lenses
  lens_configs/*.json        # personal vocabularies
  run_daily.ps1              # python -m atlas all --config atlas.config.toml
```

### Leak Safety

Enable `tools/leak_scan.py` as a pre-commit hook:

```bash
git config core.hooksPath .githooks
```

Put private names in a denylist file outside the repo and point `ATLAS_LEAK_DENYLIST` to it.

---

## 2. Evidence Grounding & Speaker Attribution

A line or span pointer only proves that a source line exists. Extraction output is therefore verified against what the cited lines actually say:

- Names of `person`, `place`, and `instrument` entities (or one of their aliases) must appear in the full lines they cite. Case, character width, and punctuation are ignored and light paraphrases pass; a failing entity is dropped individually. Topics, concepts, and events may use the agent's own short label for the lines.
- When an output has at least 3 entities and more than half of their names are absent from their own citations, the entire output is rejected: the agent did not read the input.
- Statement speakers derive from the `[time] speaker:` prefix of the cited lines. Unprefixed continuation lines inherit the opening line; quoted `↳` lines are never attributed to the replier; multi-speaker spans leave the speaker empty rather than guessed; segment summary authors such as `mixed` are never used as speakers.

Agent runners should read `input.json` and write `output.json` directly. If a CLI's schema-constrained mode answers without reading files, run it through `[runners.cmd]` without the schema flag (see `tests/test_grounding.py`).

---

## 3. M1 — Offline Graph Storage & Task Queue

M1 provides graph storage primitives, auditable supersession, task contracts, and an offline extraction queue.

Synthetic-only acceptance commands (from repository root):

```bash
export ATLAS_DATA_DIR="$PWD/_demo_out/m1-data"
export ATLAS_OUT_DIR="$PWD/_demo_out"
python -m unittest discover -s tests -v
python -m atlas tasks make --kind extract_entities --config examples/atlas.config.example.toml
python -m atlas tasks list --json
# Replace <id> with the ID returned by make/list:
python -m atlas tasks submit <id> --file examples/tasks_demo/extract_entities.good.json
python -m atlas tasks submit <id> --file examples/tasks_demo/extract_entities.bad_evidence.json
python -m atlas graph stats
python tools/leak_scan.py
```

- Valid submissions exit `0` (`accepted`); bad-evidence fixtures exit `1` (`rejected`) with `quote_hash` mismatch details in `errors.json`. Re-submissions preserve prior attempts under `attempts/`.
- Graph statistics stay zero until `tasks merge` commits accepted outputs. Without `--config`, commands require an explicit `ATLAS_DATA_DIR`.
- Workers use `tasks claim <id> --owner demo-worker --lease-seconds 300`, `tasks submit <id> --file output.json --owner demo-worker`, `tasks reap` (reclaims expired leases), and `tasks validate <id>`. Queue mutations hold an exclusive lock.
- Workspaces live under `ATLAS_DATA_DIR/work/<state>/` (`:` encoded as `__` for Windows compatibility). Extract tasks default to 50 docs / 40,000 chars (`[tasks].batch_docs`, `batch_chars`). Evidence spans use exclusive-end Unicode indices and UTF-8 hashes. `[tasks].forbidden_terms` overrides the wording blacklist.

---

## 4. M2 — Extraction, Entity Resolution & Supersession

- `atlas tasks merge <id>` revalidates an accepted extraction or resolution task against the source Store and commits graph changes, aliases, evidence pointers, `ops_log`, and task markers in one SQLite transaction. Re-merging the same `task_id + input_hash` is a strict no-op; changed outputs for an already merged task are refused.
- Extracted nodes carry task-scoped identities; `tasks make --kind resolve_entities --input <file>` packages candidates, existing node summaries, and source documents. Outputs specify `ADD`, `MERGE_INTO` (preserves evidence/aliases, redirects active edges, marks source node `superseded` with `superseded_by`), or `NOOP`.
- Relations can supersede a contradictory predecessor via `supersedes` + `valid_from` (same relation type required); the old edge is retained with `status: superseded`, `valid_to`, and `superseded_by`.

M2 synthetic acceptance check:

```bash
python -m unittest discover -s tests -v
python examples/tasks_demo/m2_acceptance.py
python tools/leak_scan.py
```

Runs strictly on `examples/synthetic_corpus/m2_relations.jsonl` in a fresh temp dir (2 nodes / 1 edge → 4 retained nodes / 2 retained edges, 3 active nodes / 1 active edge).

---

## 5. M6 — Quality Workflow & Clustering

- Partial acceptance retains valid items (`accepted.json`) alongside indexed `errors.json` and `validation.json`.
- Cross-node proposition deduplication folds evidence into existing active claims while respecting user corrections; confidence is capped by source breadth while retaining `raw_confidence`.
- After extraction/merges, `cluster_lens` tasks produce chronological judgment timelines showing speaker, statement, assessed shift, and later evidence-backed outcomes (without inventing shifts when clustering is absent). Sensitive content stays hidden by default. See [docs/AGENT_TASKS.md#m6-quality-contracts](AGENT_TASKS.md#m6-quality-contracts).

---

## 6. Local UI v2, MR-Mem Reader & Docker

- **Local UI v2**: `python -m atlas serve --data-dir <explicit-data-directory>` (see [docs/ui_v2.md](ui_v2.md) and [docs/ui_v2_data_gaps.md](ui_v2_data_gaps.md)).
- **MR-Mem read-only reader**: `python -m atlas serve --backend mrmem --data-dir <directory> --user-id <user> --mrmem-url http://127.0.0.1:8000` (see [docs/mrmem_reader.md](mrmem_reader.md)).
- **Docker** (non-root `atlas` uid `10001`, `/var/lib/atlas`, `HEALTHCHECK` on `/app.html`):

```bash
docker build -t atlas:0.2.0 .
docker run -d --name atlas \
  -p 127.0.0.1:8767:8765 \
  -v atlas-data:/var/lib/atlas \
  -e ATLAS_MRMEM_TOKEN="<token>" \
  -e ATLAS_ALLOWED_HOSTS="127.0.0.1:8767,localhost:8767" \
  -e ATLAS_ALLOWED_ORIGINS="" \
  atlas:0.2.0 \
  --backend mrmem --mrmem-url http://mr-mem:8765 --user-id default
```
