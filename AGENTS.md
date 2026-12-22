# ATLAS Contributor & Agent Instructions

Authority order: current source code -> executable tests & `pyproject.toml` -> [ARCHITECTURE.md](ARCHITECTURE.md) & [docs/AGENT_TASKS.md](docs/AGENT_TASKS.md) -> historical milestone briefs.

## Core Architecture & Packaging Invariants

- **Single UI shell**: `web/app.html` served by `atlas/server.py` is the canonical read-only local UI (`original.html`/`folio.html`/`mrmem.html` are bounded secondary views). Do not introduce competing UI shells or writable UI endpoints.
- **No `experiments/` coupling**: Production `atlas/` modules and `tests/` must never import from `experiments/`.
- **Wheel-bundling invariant**: `pyproject.toml` must keep `atlas/schemas/*.json`, `atlas/schemas/digest/*.json`, `atlas/templates/*.txt`, and `web -> atlas/_web` bundled so the CI clean-wheel cold-start gate passes outside the repo tree.
- **Evidence & precedence**: Preserve `{doc_id, span, quote_hash}` pointers and `corrections.jsonl` precedence; bad evidence is rejected, never repaired, and empty graphs never fabricate records.

## Privacy & Offline Safety

- **Zero personal data**: Use fictional fixtures and the local fake agent only. Never read real user data, real `ATLAS_DATA_DIR`, or commit credentials, `.env`, or `.sqlite` files. No paid API calls.
- **Leak-scan lock**: Never weaken `tools/leak_scan.py` or bypass `.githooks`. Run `python tools/leak_scan.py` before committing.

## Information Density & Anti-Entropy Ratchets

- **Untrusted boundaries**: HTTP (`atlas/server.py`, `atlas/backends/mrmem*.py`), subprocess runners (`atlas/tasks/runners.py`, `atlas/codex_cli.py`), SQLite stores (`atlas/store.py`, `atlas/graph/store.py`, `atlas/folio_store.py`, `atlas/backends/atlas_sqlite.py`), and task/digest JSON manifests (`atlas/tasks/queue.py`, `atlas/tasks/validate.py`, `atlas/backends/digests.py`). Parse and validate once at the boundary; keep core domain free of blind `except Exception` swallows and defensive `getattr` armor.
- **Static ratchet**: `scripts/check_ruff_baseline.py` enforces monotonic ceilings for `E, F, I, UP, B, BLE001, C901` (`atlas/`, `tests/`, `tools/`, `scripts/`) plus `SLF001` (`atlas/`). Existing debt may only shrink; `F821` is forbidden.
- **No internal private mocks**: Prefer real SQLite stores and boundary fakes over patching private `_methods` on core modules.
- **Net-LOC discipline**: Bugfixes and refactors must review `Net LOC` (prefer shrinking or neutral diff); new features must minimize abstraction layers and keep core domain zero-swallow.
