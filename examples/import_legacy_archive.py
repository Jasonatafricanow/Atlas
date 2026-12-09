"""Import preserved legacy archive sources over MR-Mem v0.2 HTTP /add.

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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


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
    from atlas.backends.mrmem_search import MrMemService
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
            "source_kind TEXT NOT NULL, sensitive INTEGER NOT NULL DEFAULT 0)"
        )
        for row in rows:
            rid = f"{request_id}:{row['id']}"
            session = "legacy-session:" + hashlib.sha256(row["chat"].encode()).hexdigest()[:24]
            precision = "minute" if row.get("tm") else "day"
            msg = {"role": "user", "content": archive.text(row)}
            if precision == "minute":
                # Legacy source explicitly documents Beijing wall-clock timestamps.
                msg["timestamp"] = f"{row['date']}T{row['tm']}:00+08:00"
            service.add(
                user_id=user_id,
                session_id=session,
                request_id=rid,
                messages=[msg],
            )
            record = f"{rid}:0"
            db.execute(
                "INSERT INTO atlas_source_precision VALUES(?,?,?,?,?,?,?)",
                (
                    record,
                    row["date"],
                    precision,
                    row["id"],
                    row["chat"],
                    "legacy_quote_extract",
                    int(bool(row.get("s"))),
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
    parser.add_argument("--out-dir", required=True, help="Atlas local state dir for atlas_precision.sqlite")
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--mrmem-url", required=True, help="MR-Mem v0.2 HTTP(S) service root")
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
