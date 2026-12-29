from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sqlite3
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mr_mem_aml.config import RuntimeConfig
from mr_mem_aml.server import build_server
from mr_mem_aml.truespan.runtime_modes import local_ngram_encode
from mr_mem_aml.truespan.tenant_pool import TenantTrueSpanPool

from atlas.backends.mrmem_search import span_fingerprint
from atlas.server import create_server

parser = argparse.ArgumentParser()
parser.add_argument("--out-dir", type=Path, required=True)
base = parser.parse_args().out_dir
base.mkdir(exist_ok=True)
rows = []
prev = "0" * 64
for i, (date, text, dim) in enumerate(
    [
        ("2024-01-01", "虚构园丁计划先试种蓝色花朵。", "试种计划"),
        ("2024-02-02", "虚构园丁观察雨水收集的效果。", "观察记录"),
        ("2024-03-03", "虚构园丁决定继续记录，再考虑扩大规模。", "试种计划"),
    ]
):
    h = hashlib.sha256((prev + "|" + date + "|虚构会话|" + text).encode()).hexdigest()
    rows.append(
        dict(
            id=i,
            q=text,
            date=date,
            tm="",
            chat="虚构会话",
            dim=dim,
            h=h,
            s=False,
            e=0,
            c=["花圃"],
            hs=["c:花圃"],
            kw={"c:花圃": ["花朵"]},
            hw=[],
            m=[],
            iv=5,
            st=False,
            de=True,
            t=False,
        )
    )
    prev = h
archive = dict(
    meta=dict(
        built="2024-03-03",
        src_mtime="2024-03-03",
        concepts=["花圃"],
        stats=dict(kept=3, excluded_private=0, unverified_dropped=0),
    ),
    quotes=rows,
    ins=dict(
        headline="虚构花圃的观察与试种",
        headline_src="虚构笔记",
        lede=[["只展示虚构样例，用于界面与后端验收。", "虚构来源"]],
        cards=[],
        dimdesc={},
        hubsum={},
    ),
    por=dict(secs=[], skipped=[], stat=dict(items=0, quotes=0, verified=0)),
)
(base / "archive.json").write_text(json.dumps(archive, ensure_ascii=False), encoding="utf-8")
text = "虚构园丁决定先试种，再记录结果。"
sha = hashlib.sha256(text.encode()).hexdigest()
identifier = "fiction-page"
chain = hashlib.sha256(("GENESIS\n" + sha + "\n" + identifier).encode()).hexdigest()
folio = dict(
    format="folio-sealed-v1",
    title="虚构原文册",
    bound="2024-03-03",
    genesis="GENESIS",
    trust=dict(aiMayRead=True, aiMayWrite=dict(original=False)),
    audit=[],
    meta=dict(pages=1, chars=len(text), bound="2024-03-03", note="虚构样例"),
    entries=[
        dict(
            id=identifier,
            diary_date="2024-03-03",
            spoken_at="2024-03-03 10:00",
            time_precision="minute",
            time_note="",
            title="虚构试种",
            topic="试种",
            status="live",
            tombstone_at=None,
            cut=[],
            text_note="",
            source=dict(file="fiction.txt", line=1, author="虚构园丁", kind="verbatim"),
            versions=[
                dict(
                    n=1,
                    role="original",
                    origin="verbatim",
                    author="虚构园丁",
                    text=text,
                    sha256=sha,
                    at="2024-03-03 10:00",
                    note="",
                )
            ],
            annotations=[],
            chain_prev="GENESIS",
            chain=chain,
        )
    ],
)
(base / "folio.json").write_text(json.dumps(folio, ensure_ascii=False), encoding="utf-8")

token_env = "ATLAS_DEMO_MRMEM_TOKEN"
os.environ[token_env] = secrets.token_urlsafe(24)
cfg = RuntimeConfig(
    data_dir=base / "native",
    compiler={"type": "command", "argv": ["unused"]},
    host="127.0.0.1",
    port=0,
    auth_token_env=token_env,
    admin_token_env=token_env,
    tenant_isolation="per_user",
)
pool = TenantTrueSpanPool(
    data_dir=cfg.data_dir,
    tenant_isolation="per_user",
    encode_fn=local_ngram_encode,
    encoder_id="local-char-word-ngram-v1",
    vector_dim=512,
    add_fallback_mode="deterministic",
    sleep_llm_fn=None,
    decision_filter=None,
)
backend = build_server(cfg, truespan_service=pool)
threading.Thread(target=backend.serve_forever, daemon=True).start()
pool.add(
    dict(
        request_id="fiction-request",
        user_id="fiction-user",
        session_id="fiction-session",
        messages=[
            dict(
                role="user",
                content="Fictional garden has blue flowers.",
                timestamp="2024-01-01T00:00:00Z",
            )
        ],
    )
)
priv_text = "Fictional private observation."
priv_res = pool.add(
    dict(
        request_id="fiction-private",
        user_id="fiction-user",
        session_id="fiction-private-session",
        messages=[
            dict(
                role="user",
                content=priv_text,
                timestamp="2024-01-02T00:00:00Z",
            )
        ],
    )
)

# Store optional display precision metadata in Atlas's own local directory, never MR-Mem's SQLite.
atlas_state = base / "state"
atlas_state.mkdir(parents=True, exist_ok=True)
priv_fp = span_fingerprint("fiction-private-session", "user", priv_text)
priv_sids = list(priv_res.get("span_ids") or ["M2.1"])
with sqlite3.connect(atlas_state / "atlas_precision.sqlite") as display_db:
    display_db.execute(
        "CREATE TABLE IF NOT EXISTS atlas_source_precision("
        "record_id TEXT PRIMARY KEY, sensitive INTEGER, fingerprint TEXT)"
    )
    for sid in priv_sids:
        display_db.execute(
            "INSERT OR REPLACE INTO atlas_source_precision VALUES(?, 1, ?)",
            (sid, priv_fp),
        )
display_db.close()


class FakeReading:
    model = "gpt-6.1-terra"
    effort = "medium"

    def complete(self, prompt):
        return json.dumps(
            dict(
                claims=[
                    dict(
                        text=(
                            "fiction-private-claim"
                            if '"question": "private"' in prompt
                            else "虚构花圃的原文证据。"
                        ),
                        citations=["E1"],
                        kind="supported",
                    )
                ],
                insufficient_evidence=False,
                gaps=[],
            )
        )


ui = create_server(
    atlas_state,
    port=0,
    mrmem_user="fiction-user",
    mrmem_url=f"http://127.0.0.1:{backend.server_port}",
    mrmem_token_env=token_env,
    archive_file=base / "archive.json",
    folio_file=base / "folio.json",
    state_dir=atlas_state,
    runtime_writes=True,
    codex_reader=FakeReading(),
)
(base / "ready.json").write_text(
    json.dumps(
        dict(
            ui=f"http://127.0.0.1:{ui.server_port}",
            native=f"http://127.0.0.1:{backend.server_port}",
        )
    ),
    encoding="utf-8",
)
print("SYNTHETIC FULL APP READY", flush=True)
try:
    ui.serve_forever()
finally:
    ui.server_close()
    backend.shutdown()
    backend.server_close()
    pool.close()
