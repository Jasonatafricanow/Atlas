"""Legacy archive HTTP /add import + local atlas_precision.sqlite tests."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import test_mrmem_reader as fixtures
from atlas.backends.mrmem_full import MrMemFull
from atlas.backends.mrmem_search import MrMemService
from examples.import_legacy_archive import run


class LegacyImportTests(unittest.TestCase):
    def test_http_add_import_writes_local_atlas_precision_sqlite_only(self):
        srv = fixtures.MockMrMemV02Server()
        self.addCleanup(srv.close)
        service = MrMemService(srv.url)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous = "0" * 64
            quotes = []
            for i, (chat, clock) in enumerate(
                [("fictional garden", ""), ("fictional rain", "10:20"), ("fictional garden", "")]
            ):
                text = f"fictional garden record {i}"
                current = hashlib.sha256((previous + "|2024-01-01|" + chat + "|" + text).encode()).hexdigest()
                quotes.append(dict(id=i, q=text, date="2024-01-01", tm=clock, chat=chat, h=current, s=(i == 2)))
                previous = current
            source = root / "archive.json"
            source.write_text(
                json.dumps(
                    dict(
                        meta={},
                        quotes=quotes,
                        ins=dict(cards=[dict(ids=[0, 2], title="fictional insight", body="fictional projection")]),
                    )
                ),
                encoding="utf-8",
            )
            before = source.read_bytes()
            state_dir = root / "atlas-state"
            report = run(source, state_dir, "fiction-user", mrmem_url=srv.url)

            self.assertEqual((report["raw_sources"], report["sessions"]), (3, 2))
            self.assertEqual(report["model_calls"], 0)
            self.assertEqual(report["retained_sensitive"], 1)
            self.assertEqual(report["excluded_sensitive"], 0)
            self.assertEqual(source.read_bytes(), before)
            self.assertTrue((state_dir / "atlas_precision.sqlite").is_file())
            # Zero MR-Mem SQLite files created locally
            self.assertFalse((state_dir / "memory.sqlite").exists())
            self.assertFalse((state_dir / "aml_source.sqlite").exists())

            # Refuses overwrite
            with self.assertRaises(ValueError):
                run(source, state_dir, "fiction-user", mrmem_url=srv.url)

            # Verify HTTP /add payloads: day-precision omitted timestamp (time_given=False), minute-precision included it
            self.assertEqual(len(srv.added_requests), 3)
            self.assertNotIn("timestamp", srv.added_requests[0]["messages"][0])
            self.assertIn("timestamp", srv.added_requests[1]["messages"][0])
            self.assertEqual(srv.added_requests[0]["session_id"], srv.added_requests[2]["session_id"])
            self.assertNotEqual(srv.added_requests[0]["session_id"], srv.added_requests[1]["session_id"])

            # Expose imported messages through a memory so MrMemFull.sources() projects them with local precision
            rec_ids = [f"{r['request_id']}:0" for r in srv.added_requests]
            srv.add_memory(
                memory_id="m-imported",
                user_id="fiction-user",
                content="fictional insight projection",
                source_record_ids=rec_ids,
            )
            reader = MrMemFull("fiction-user", service, data_dir=state_dir)
            default_rows = reader.sources({})["items"]
            self.assertEqual(len(default_rows), 2)
            self.assertFalse(any(r["sensitive"] for r in default_rows))
            rows = reader.sources({"sensitive": "1"})["items"]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["session_id"], rows[2]["session_id"])
            self.assertNotEqual(rows[0]["session_id"], rows[1]["session_id"])
            self.assertEqual(rows[0]["ts"], "2024-01-01")
            self.assertEqual(rows[0]["time_precision"], "day")
            self.assertEqual(rows[1]["time_precision"], "minute")
            self.assertEqual(rows[0]["source_kind"], "legacy_quote_extract")
            self.assertTrue(rows[2]["sensitive"])

    def test_truespan_import_preserves_numbers_plus08_dates_and_span_id_precision(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        add_payloads: list[dict] = []
        spans: list[dict] = []
        blocks: list[dict] = []

        class TrueSpanHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, code: int, payload: dict):
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/health":
                    return self._reply(200, {"status": "ok", "engine_mode": "truespan_v41"})
                return self._reply(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/v1/memory/add":
                    add_payloads.append(body)
                    msg = body["messages"][0]
                    sid = f"M{len(spans) + 1}.1"
                    gid = f"N{len(blocks) + 1}"
                    item = body["inline_proposal"]["items"][0]
                    spans.append(
                        {
                            "span_id": sid,
                            "session_id": body["session_id"],
                            "role": msg.get("role", "user"),
                            "timestamp": msg.get("timestamp") or "2026-05-11T00:00:00+08:00",
                            "time_given": "timestamp" in msg,
                            "full_text": msg["content"],
                        }
                    )
                    blocks.append(
                        {
                            "global_id": gid,
                            "session_id": body["session_id"],
                            "text": item["text"],
                            "timestamp": msg.get("timestamp") or "2026-05-11T00:00:00+08:00",
                            "occurred_at_hint": item.get("occurred_at_hint"),
                            "standing": False,
                            "facets": [],
                            "spans": [sid],
                            "after": [],
                            "updates": [],
                            "updated_by": [],
                            "contradicts": [],
                            "contradicted_by": [],
                        }
                    )
                    return self._reply(
                        200,
                        {
                            "status": "committed",
                            "window_id": f"W{len(blocks)}",
                            "touched_ids": [gid],
                            "span_ids": [sid],
                            "deduped_existing_span_ids": [],
                        },
                    )
                if self.path == "/v1/memory/export_timeline":
                    return self._reply(
                        200,
                        {
                            "engine_mode": "truespan_v41",
                            "blocks": blocks,
                            "spans": spans,
                            "stretches": [],
                        },
                    )
                if self.path == "/v1/memory/search":
                    return self._reply(
                        200,
                        {
                            "engine_mode": "truespan_v41",
                            "summaries": [
                                {"global_id": b["global_id"], "text": b["text"], "z_score": 5.0}
                                for b in blocks
                            ],
                            "spans": spans,
                        },
                    )
                return self._reply(404, {"error": "not found"})

        with ThreadingHTTPServer(("127.0.0.1", 0), TrueSpanHandler) as srv:
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            ts_url = f"http://127.0.0.1:{srv.server_port}"
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    raw_rows = [
                        ("metrics", "01:30", "预算 ¥12,500.50，延迟 45.5ms，可用率 99.9%", False),
                        ("private", "02:15", "PRIVATE_MEDICAL_SECRET_9912", True),
                    ]
                    prev = "0" * 64
                    quotes = []
                    for idx, (chat, tm, txt, sens) in enumerate(raw_rows):
                        cur = hashlib.sha256(f"{prev}|2026-05-11|{chat}|{txt}".encode()).hexdigest()
                        quotes.append(
                            dict(id=idx, q=txt, date="2026-05-11", tm=tm, chat=chat, h=cur, s=sens)
                        )
                        prev = cur
                    arch = root / "archive.json"
                    arch.write_text(json.dumps(dict(meta={}, quotes=quotes)), encoding="utf-8")
                    state_dir = root / "state"

                    rep = run(arch, state_dir, "ts-user", mrmem_url=ts_url)
                    self.assertEqual(rep["raw_sources"], 2)
                    # 1) +08:00 01:30 keeps local date 2026-05-11 (no backward UTC day shift!)
                    self.assertEqual(
                        add_payloads[0]["inline_proposal"]["items"][0]["occurred_at_hint"],
                        "2026-05-11",
                    )
                    self.assertEqual(
                        add_payloads[0]["messages"][0]["timestamp"],
                        "2026-05-11T01:30:00+08:00",
                    )
                    # 2) Numbers, currency, decimals, and % are preserved 100% verbatim
                    self.assertEqual(
                        add_payloads[0]["inline_proposal"]["items"][0]["text"],
                        "预算 ¥12,500.50，延迟 45.5ms，可用率 99.9%",
                    )

                    reader = MrMemFull("ts-user", MrMemService(ts_url), data_dir=state_dir)
                    self.assertEqual([x["id"] for x in reader.catalog({})["items"]], ["N1"])
                    search_ids = [x["id"] for x in reader.search({"q": "x"})["items"]]
                    self.assertEqual(search_ids, ["N1"])
                    with self.assertRaises(KeyError):
                        reader.detail({"id": "N2"})
                    self.assertTrue(reader.detail({"id": "N2", "sensitive": "1"})["sensitive"])
            finally:
                srv.shutdown()
                th.join()


if __name__ == "__main__":
    unittest.main()
