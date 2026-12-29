"""Import preserved legacy archive sources over MR-Mem HTTP (/v1/memory/add or /add).

Display-only precision metadata (atlas_source_precision) is stored exclusively
in Atlas's own ``<atlas_state_dir>/atlas_precision.sqlite``, never inside
MR-Mem's internal SQLite stores.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _build_archive_preservation_proposal(
    quote_text: str,
    chat_title: str,
    occurred_date: str,
) -> dict[str, Any]:
    """Build a zero-LLM, zero-numeric-tampering archive proposal for static quote preservation."""
    flat = " ".join((quote_text or "").replace("```", " ").split())
    if len(flat) > 320:
        flat = flat[:319].rstrip() + "…"
    if len(flat) < 14:
        use_zh = _has_cjk(flat) or _has_cjk(chat_title)
        flat = (
            f"历史归档原话（{chat_title}）：{flat}"
            if use_zh
            else f"Archived quote ({chat_title}): {flat}"
        )
        if len(flat) < 14:
            flat = f"{flat} (verbatim)"
    return {
        "v": 1,
        "items": [
            {
                "action": "new",
                "anchors": ["user"],
                "standing": False,
                "text": flat[:330],
                "occurred_at_hint": occurred_date,
            }
        ],
    }


def run(
    archive_file,
    atlas_state_dir,
    user_id,
    *,
    mrmem_url=None,
    token_env=None,
    service=None,
):
    from atlas.archive import Archive
    from atlas.backends.mrmem_search import MrMemService, span_fingerprint
    from atlas.tasks.guard import FilterCounter, redact

    if service is None:
        if not mrmem_url:
            raise ValueError("mrmem_url or service is required to import messages over HTTP /add")
        service = MrMemService(mrmem_url, token_env)

    archive = Archive(archive_file)
    if not archive.verify()["valid"]:
        raise ValueError("legacy chain invalid")
    destination = Path(atlas_state_dir)
    if destination.exists():
        raise ValueError("destination already exists; refusing overwrite")

    data = archive.read()
    rows = [
        r for r in data["quotes"]
        if redact(archive.text(r), FilterCounter()) == archive.text(r)
    ]
    source_hash = hashlib.sha256(Path(archive_file).read_bytes()).hexdigest()
    request_id = "legacy-" + source_hash[:20]

    destination.mkdir(parents=True)
    precision_db = destination / "atlas_precision.sqlite"
    with closing(sqlite3.connect(precision_db)) as db:
        db.execute(
            "CREATE TABLE atlas_source_precision("
            "record_id TEXT PRIMARY KEY, source_date TEXT NOT NULL, precision TEXT NOT NULL, "
            "legacy_id INTEGER NOT NULL, session_display_name TEXT NOT NULL, "
            "source_kind TEXT NOT NULL, sensitive INTEGER NOT NULL DEFAULT 0, "
            "fingerprint TEXT)"
        )
        db.execute(
            "CREATE INDEX idx_atlas_source_precision_fp ON atlas_source_precision(fingerprint)"
        )
        for row in rows:
            rid = f"{request_id}:{row['id']}"
            session = "legacy-session:" + hashlib.sha256(row["chat"].encode()).hexdigest()[:24]
            precision = "minute" if row.get("tm") else "day"
            quote_text = archive.text(row)
            msg: dict[str, Any] = {"role": "user", "content": quote_text}
            if precision == "minute":
                # Legacy source explicitly documents Beijing wall-clock timestamps;
                # preserve the original +08:00 calendar date via datetime.fromisoformat.
                ts_iso = f"{row['date']}T{row['tm']}:00+08:00"
                occurred_date = datetime.fromisoformat(ts_iso).date().isoformat()
                msg["timestamp"] = ts_iso
            else:
                occurred_date = date.fromisoformat(str(row["date"]).strip()).isoformat()

            proposal = _build_archive_preservation_proposal(
                quote_text,
                str(row["chat"]),
                occurred_date,
            )
            add_resp = service.add(
                user_id=user_id,
                session_id=session,
                request_id=rid,
                messages=[msg],
                inline_proposal=proposal,
                source_kind="user_authored",
                occurred_at_hint=occurred_date,
            )
            fp = span_fingerprint(session, "user", quote_text)
            ts_span_ids: list[str] = []
            if isinstance(add_resp, dict):
                for key in ("span_ids", "deduped_existing_span_ids"):
                    for sid in add_resp.get(key) or ():
                        s_clean = str(sid or "").strip()
                        if s_clean and s_clean not in ts_span_ids:
                            ts_span_ids.append(s_clean)
            record_keys = ts_span_ids if ts_span_ids else [f"{rid}:0"]
            is_sens = int(bool(row.get("s")))
            for rec_key in record_keys:
                db.execute(
                    "INSERT INTO atlas_source_precision VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(record_id) DO UPDATE SET "
                    "sensitive = MAX(atlas_source_precision.sensitive, excluded.sensitive), "
                    "fingerprint = COALESCE(excluded.fingerprint, atlas_source_precision.fingerprint)",
                    (
                        rec_key,
                        occurred_date,
                        precision,
                        row["id"],
                        row["chat"],
                        "legacy_quote_extract",
                        is_sens,
                        fp,
                    ),
                )
        db.commit()

    report = dict(
        source_archive_sha256=source_hash,
        user_id=user_id,
        raw_sources=len(rows),
        sessions=len({r["chat"] for r in rows}),
        source_kind="legacy_quote_extract",
        excluded_sensitive=0,
        retained_sensitive=sum(bool(r.get("s")) for r in rows),
        credential_messages_blocked=len(data["quotes"]) - len(rows),
        preserved_projections=0,
        skipped_projections=len(data.get("ins", {}).get("cards", [])),
        model_calls=0,
        inferred_lines=0,
        inferred_threads=0,
        original_sources_modified=False,
        precision_store=str(precision_db),
        transport="http:/add",
        known_at_semantics="native import commit time; historical compile time is unknown",
    )
    (destination / "import-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-file", required=True)
    parser.add_argument(
        "--out-dir", required=True, help="Atlas local state dir for atlas_precision.sqlite"
    )
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--mrmem-url", required=True, help="MR-Mem HTTP(S) service root")
    parser.add_argument("--mrmem-token-env", help="Env var holding the MR-Mem bearer token")
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.archive_file,
                args.out_dir,
                args.user_id,
                mrmem_url=args.mrmem_url,
                token_env=args.mrmem_token_env,
            ),
            ensure_ascii=True,
        )
    )
