"""MrMemService / MrMemSearch unified HTTP client contract tests."""
from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from atlas.backends.mrmem_search import MrMemSearch, MrMemService


class SearchTests(unittest.TestCase):
    def test_elastic_search_filters_empty_meta_keeps_tombstone_and_sends_headers(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append(
                    (
                        self.path,
                        self.headers.get("Authorization"),
                        self.headers.get("X-MRMem-Policy-Profile"),
                        body,
                    )
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        {
                            "data": [
                                {"id": "meta:no_recorded_evidence", "content": "empty", "score": 0.0},
                                {"id": "line:second", "content": "semantic match", "score": 2},
                                {"id": "meta:forgotten_tombstone", "content": "forgotten", "score": 1.5},
                                {"id": "line:first", "content": "lexical match", "score": 1},
                            ]
                        }
                    ).encode()
                )

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            client = MrMemService(f"http://127.0.0.1:{server.server_port}", "FICTION_SVC_AUTH")
            try:
                with patch.dict(os.environ, {"FICTION_SVC_AUTH": "auth123"}):
                    result = client.search("fiction-user", "different wording")
                self.assertEqual(
                    [r["id"] for r in result],
                    ["line:second", "meta:forgotten_tombstone", "line:first"],
                )
                self.assertEqual(len(received), 1)
                path, auth, profile, payload = received[0]
                self.assertEqual(path, "/search")
                self.assertEqual(auth, "Bearer auth123")
                self.assertEqual(profile, "production_assistant")
                self.assertEqual(payload["profile"], "elastic")
                self.assertEqual(payload["user_id"], "fiction-user")
                self.assertEqual(payload["top_k"], 100)
            finally:
                server.shutdown()
                thread.join()

        with self.assertRaises(OSError):
            MrMemSearch(client.base_url).search("fiction-user", "query")

    def test_url_allowlist_for_https_loopback_private_and_container_names(self):
        # Rejected: public plaintext HTTP, embedded credentials, query, fragment, numeric IP trick
        for bad in (
            "http://example.com:8765",
            "http://8.8.8.8:8765",
            "http://user:pw" + chr(64) + "127.0.0.1:8765",
            "https://example.com?q=1",
            "https://example.com#frag",
            "http://2130706433:8765",
        ):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                MrMemService(bad)

        # Allowed: HTTPS, loopback, RFC1918, .local, single-label container service names
        for good in (
            "https://mrmem.example.com",
            "http://127.0.0.1:8765",
            "http://localhost:8765",
            "http://[::1]:8765",
            "http://10.0.1.5:8765",
            "http://172.16.0.4:8765",
            "http://192.168.1.10:8765",
            "http://mrmem.local:8765",
            "http://mr-mem-aml:8765",
        ):
            with self.subTest(url=good):
                svc = MrMemService(good)
                self.assertTrue(svc.base_url.startswith(("http://", "https://")))

    def test_dual_token_admin_fallback(self):
        with patch.dict(os.environ, {"ATLAS_MRMEM_TOKEN": "read1", "ATLAS_MRMEM_ADMIN_TOKEN": "adm1"}, clear=False):
            svc = MrMemService("http://127.0.0.1:8765")
            self.assertEqual(svc._resolve_token(), "read1")
            self.assertEqual(svc._resolve_admin_token(), "adm1")
        with patch.dict(
            os.environ,
            {"ATLAS_MRMEM_TOKEN": "read2", "ATLAS_MRMEM_ADMIN_TOKEN": "", "MR_MEM_ADMIN_TOKEN": ""},
            clear=False,
        ):
            svc = MrMemService("http://127.0.0.1:8765")
            self.assertEqual(svc._resolve_admin_token(), "read2")

    def test_stdlib_add_normalizes_request_id_and_iso_timestamps(self):
        import importlib.util
        import subprocess
        import uuid
        from pathlib import Path

        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, body))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "request_id": body["request_id"]}).encode())

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            svc = MrMemService(f"http://127.0.0.1:{server.server_port}", token="tok-add")
            svc._sdk_client = None
            try:
                orig_msg = {
                    "role": "user",
                    "content": "beijing offset timestamp",
                    "timestamp": "2026-12-26T10:30:00+08:00",
                }
                res1 = svc.add(
                    user_id="u1",
                    session_id="s1",
                    messages=[
                        orig_msg,
                        {
                            "role": "assistant",
                            "content": "utc z",
                            "timestamp": "2026-12-26T02:30:00Z",
                        },
                        {"role": "user", "content": "date only", "timestamp": "2026-12-26"},
                        {"role": "user", "content": "blank ts", "timestamp": "   "},
                        {"role": "user", "content": "int ms", "timestamp": 1798252200000},
                    ],
                    request_id=None,
                )
                self.assertTrue(res1["ok"])
                # Caller dictionary must not be mutated in place
                self.assertEqual(orig_msg["timestamp"], "2026-12-26T10:30:00+08:00")
                path1, body1 = received[0]
                self.assertEqual(path1, "/add")
                parsed_uuid = uuid.UUID(body1["request_id"])
                self.assertEqual(str(parsed_uuid), body1["request_id"])
                msgs1 = body1["messages"]
                self.assertEqual(msgs1[0]["timestamp"], 1798252200000)
                self.assertEqual(msgs1[1]["timestamp"], 1798252200000)
                self.assertEqual(msgs1[2]["timestamp"], 1798243200000)
                self.assertNotIn("timestamp", msgs1[3])
                self.assertEqual(msgs1[4]["timestamp"], 1798252200000)

                # Explicit request_id (e.g. import_legacy_archive.py) is preserved verbatim
                svc.call(
                    "add",
                    {
                        "user_id": "u1",
                        "session_id": "legacy-session:1",
                        "request_id": "legacy-abc123:7",
                        "messages": [
                            {
                                "role": "user",
                                "content": "q",
                                "timestamp": "2026-12-26T10:30:00+08:00",
                            }
                        ],
                    },
                )
                self.assertEqual(received[1][1]["request_id"], "legacy-abc123:7")
                self.assertEqual(received[1][1]["messages"][0]["timestamp"], 1798252200000)

                with self.assertRaises(ValueError):
                    svc.add(
                        user_id="u1",
                        session_id="s1",
                        messages=[
                            {"role": "user", "content": "bad", "timestamp": "not-a-timestamp"}
                        ],
                    )
            finally:
                server.shutdown()
                thread.join()

        # Verify scripts/check_ruff_baseline.py fails closed when ruff is missing
        gate_path = Path(__file__).resolve().parents[1] / "scripts" / "check_ruff_baseline.py"
        spec = importlib.util.spec_from_file_location("atlas_ruff_gate_test", gate_path)
        assert spec is not None and spec.loader is not None
        gate_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate_mod)
        fake_missing = subprocess.CompletedProcess(
            args=["python", "-m", "ruff"],
            returncode=1,
            stdout="",
            stderr="No module named ruff\n",
        )
        with patch.object(gate_mod.subprocess, "run", return_value=fake_missing):
            with self.assertRaises(SystemExit) as ctx:
                gate_mod._run_ruff()
            self.assertNotEqual(ctx.exception.code, 0)

    def test_truespan_v41_only_server_fallback_for_add_flush_search_and_export(self):
        """When connected to MR-Mem @ 3ace544 (Gen-1 routes retired -> 404),
        MrMemService transparently bridges onto /v1/memory/*."""
        from atlas.backends.mrmem_full import MrMemFull

        seen_paths: list[str] = []
        blocks: list[dict] = []
        spans: list[dict] = []

        class TrueSpanOnlyHandler(BaseHTTPRequestHandler):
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
                seen_paths.append(self.path)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/v1/memory/add":
                    prop_items = (body.get("inline_proposal") or {}).get("items") or []
                    touched = []
                    for idx, msg in enumerate(body["messages"], start=1):
                        sid = f"M{len(spans) + 1}.1"
                        gid = f"N{len(blocks) + 1}"
                        spans.append(
                            {
                                "span_id": sid,
                                "session_id": body["session_id"],
                                "role": msg.get("role", "user"),
                                "timestamp": "2026-12-26T02:30:00Z",
                                "time_given": "timestamp" in msg,
                                "full_text": msg["content"],
                            }
                        )
                        p_it = prop_items[idx - 1] if idx - 1 < len(prop_items) else {}
                        blocks.append(
                            {
                                "global_id": gid,
                                "session_id": body["session_id"],
                                "text": p_it.get("text") or msg["content"],
                                "timestamp": "2026-12-26T02:30:00Z",
                                "occurred_at_hint": p_it.get("occurred_at_hint"),
                                "standing": bool(p_it.get("standing", False)),
                                "facets": [],
                                "spans": [sid],
                                "after": [f"N{len(blocks)}"] if idx > 1 else [],
                                "updates": [],
                                "updated_by": [],
                                "contradicts": [],
                                "contradicted_by": [],
                            }
                        )
                        touched.append(gid)
                    return self._reply(
                        200,
                        {"status": "committed", "window_id": "W1", "touched_ids": touched},
                    )
                if self.path == "/v1/memory/sleep":
                    return self._reply(200, {"status": "ok", "healthy": True})
                if self.path == "/v1/memory/export_timeline":
                    return self._reply(
                        200,
                        {
                            "engine_mode": "truespan_v41",
                            "blocks": blocks,
                            "spans": spans,
                            "stretches": [
                                {
                                    "stretch_id": "ST_1",
                                    "member_sb_ids": [b["global_id"] for b in blocks],
                                    "session_ids": ["s-ts"],
                                    "stretch_summary": "TrueSpan timeline arc",
                                }
                            ]
                            if blocks
                            else [],
                        },
                    )
                if self.path == "/v1/memory/search":
                    return self._reply(
                        200,
                        {
                            "engine_mode": "truespan_v41",
                            "summaries": [
                                {"global_id": b["global_id"], "text": b["text"], "z_score": 6.5}
                                for b in blocks
                            ],
                            "spans": spans,
                        },
                    )
                return self._reply(404, {"error": "not found"})

        with ThreadingHTTPServer(("127.0.0.1", 0), TrueSpanOnlyHandler) as srv:
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            svc = MrMemService(f"http://127.0.0.1:{srv.server_port}", token="ts-tok")
            svc._sdk_client = None
            try:
                # First call without health() hits 404 on /add once, then switches to TrueSpan
                add_res = svc.add(
                    user_id="u-ts",
                    session_id="s-ts",
                    messages=[
                        {
                            "role": "user",
                            "content": "首条 TrueSpan 原生迁移消息验证导出与检索闭环。",
                            "timestamp": "2026-12-26T10:30:00+08:00",
                        },
                        {
                            "role": "assistant",
                            "content": "第二条链式消息形成关系边与会话演化弧段。",
                            "timestamp": "2026-12-26T10:31:00+08:00",
                        },
                    ],
                )
                self.assertEqual(add_res["touched_ids"], ["N1", "N2"])
                self.assertIn("/v1/memory/add", seen_paths)

                fl = svc.flush(user_id=None)
                self.assertTrue(fl["ok"])

                full = MrMemFull("u-ts", svc)
                ov = full.overview({})
                self.assertEqual(ov["memory_count"], 2)
                self.assertEqual(ov["segment_count"], 1)

                gr = full.graph({})
                self.assertTrue(gr["available"])
                self.assertEqual(len(gr["nodes"]), 2)
                self.assertGreaterEqual(len(gr["edges"]), 1)

                fp0 = ov["items"][0]["evidence"][0]["fingerprint"]
                ev = full.evidence({"id": "N1", "index": "0", "fingerprint": fp0})
                self.assertIn("TrueSpan 原生迁移", ev["quote"])
                with self.assertRaises(ValueError):
                    full.evidence({"id": "N1", "index": "0", "fingerprint": "sha256:stale"})

                sr = full.search({"q": "TrueSpan"})
                self.assertGreaterEqual(len(sr["items"]), 1)
                self.assertIn("N1", sr["items"][0]["memory_ids"])
            finally:
                srv.shutdown()
                th.join()

    def test_truespan_zero_regex_native_governance_pushdown_and_request_cache(self):
        """Verify truespan_add sends zero fake inline_proposal by default, preserves +08:00
        timestamps, forwards structured forgets/updates/contradicts, flushes all seen users,
        pushes sb_ids/max_blocks=2000/include_project_tree=False, and deduplicates per request."""
        from atlas.backends.mrmem_full import MrMemFull

        add_bodies: list[dict] = []
        sleep_users: list[str] = []
        timeline_bodies: list[dict] = []
        blocks = [
            {
                "global_id": "N515",
                "session_id": "s-scale",
                "text": "预算 ¥12,500.50，延迟 45.5ms，成功率 99.9%",
                "timestamp": "2026-05-11T01:30:00+08:00",
                "occurred_at_hint": "2026-05-11",
                "standing": False,
                "facets": [],
                "spans": ["M515.1"],
                "after": ["N514"],
                "updates": ["N510"],
                "updated_by": [],
                "contradicts": ["N512"],
                "contradicted_by": ["N512"],
            },
            {
                "global_id": "N514",
                "session_id": "s-scale",
                "text": "前置观察记录",
                "timestamp": "2026-05-10T20:00:00+08:00",
                "occurred_at_hint": "2026-05-10",
                "standing": False,
                "facets": [],
                "spans": ["M514.1"],
                "after": [],
                "updates": [],
                "updated_by": [],
                "contradicts": [],
                "contradicted_by": [],
            },
            {
                "global_id": "N512",
                "session_id": "s-scale",
                "text": "矛盾对照记录",
                "timestamp": "2026-05-09T20:00:00+08:00",
                "occurred_at_hint": "2026-05-09",
                "standing": False,
                "facets": [],
                "spans": ["M512.1"],
                "after": [],
                "updates": [],
                "updated_by": [],
                "contradicts": ["N515"],
                "contradicted_by": ["N515"],
            },
            {
                "global_id": "N510",
                "session_id": "s-scale",
                "text": "已被取代的旧预算记录",
                "timestamp": "2026-05-08T20:00:00+08:00",
                "occurred_at_hint": "2026-05-08",
                "standing": False,
                "facets": [],
                "spans": ["M514.1"],
                "after": [],
                "updates": [],
                "updated_by": ["N515"],
                "contradicts": [],
                "contradicted_by": [],
            },
        ]
        spans = [
            {
                "span_id": "M515.1",
                "session_id": "s-scale",
                "role": "user",
                "timestamp": "2026-05-11T01:30:00+08:00",
                "time_given": True,
                "full_text": "预算 ¥12,500.50，延迟 45.5ms，成功率 99.9%",
            },
            {
                "span_id": "M514.1",
                "session_id": "s-scale",
                "role": "user",
                "timestamp": "2026-05-10T20:00:00+08:00",
                "time_given": True,
                "full_text": "前置观察记录",
            },
            {
                "span_id": "M512.1",
                "session_id": "s-scale",
                "role": "user",
                "timestamp": "2026-05-09T20:00:00+08:00",
                "time_given": True,
                "full_text": "矛盾对照记录",
            },
        ]

        class Handler(BaseHTTPRequestHandler):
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
                    add_bodies.append(body)
                    return self._reply(
                        200,
                        {
                            "status": "committed",
                            "window_id": "W1",
                            "touched_ids": ["N515"],
                            "span_ids": ["M515.1"],
                            "deduped_existing_span_ids": ["M514.1"],
                        },
                    )
                if self.path == "/v1/memory/sleep":
                    sleep_users.append(body["user_id"])
                    return self._reply(200, {"status": "ok", "healthy": True})
                if self.path == "/v1/memory/export_timeline":
                    timeline_bodies.append(body)
                    wanted = set(body.get("sb_ids") or [])
                    sub = [b for b in blocks if not wanted or b["global_id"] in wanted]
                    return self._reply(
                        200,
                        {
                            "engine_mode": "truespan_v41",
                            "blocks": sub,
                            "spans": spans,
                            "stretches": [],
                        },
                    )
                return self._reply(404, {"error": "not found"})

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv:
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            svc = MrMemService(f"http://127.0.0.1:{srv.server_port}", token="ts-tok")
            svc._sdk_client = None
            try:
                # Lazy /health probe switches straight to /v1/memory/add with zero 404 on /add
                res = svc.add(
                    user_id="user-alpha",
                    session_id="s-scale",
                    messages=[
                        {
                            "role": "user",
                            "content": "预算 ¥12,500.50，延迟 45.5ms，成功率 99.9%",
                            "timestamp": "2026-05-11T01:30:00+08:00",
                        }
                    ],
                )
                self.assertEqual(res["span_ids"], ["M515.1"])
                self.assertEqual(res["deduped_existing_span_ids"], ["M514.1"])
                self.assertNotIn("inline_proposal", add_bodies[0])
                self.assertEqual(
                    add_bodies[0]["messages"][0]["timestamp"], "2026-05-11T01:30:00+08:00"
                )

                # Explicit structured governance fields translate into BodySemanticProposal
                svc.add(
                    user_id="user-beta",
                    session_id="s-gov",
                    messages=[{"role": "user", "content": "forget N512"}],
                    forgets=["N512"],
                )
                gov_item = add_bodies[1]["inline_proposal"]["items"][0]
                self.assertEqual(gov_item["action"], "forgets")
                self.assertEqual(gov_item["forgets"], ["N512"])

                # flush(user_id=None) flushes all tracked users in TrueSpan mode
                fl = svc.flush(user_id=None)
                self.assertTrue(fl["ok"])
                self.assertEqual(set(sleep_users), {"user-alpha", "user-beta"})

                # Detail pushes sb_ids=["N515"], include_project_tree=False, max_blocks=2000
                full = MrMemFull("user-alpha", svc)
                timeline_bodies.clear()
                det = full.detail({"id": "N515"})
                self.assertIn("¥12,500.50", det["text"])
                self.assertTrue(any(b.get("sb_ids") == ["N515"] for b in timeline_bodies))
                self.assertTrue(
                    all(b.get("include_project_tree") is False for b in timeline_bodies)
                )
                self.assertTrue(all(b.get("max_blocks") == 2000 for b in timeline_bodies))

                # Request-scoped ContextVar cache deduplicates export_timeline inside graph()
                timeline_bodies.clear()
                gr = full.graph({})
                self.assertTrue(gr["available"])
                self.assertEqual(len(timeline_bodies), 1)
                edge_kinds = {
                    (e["parent_node_id"], e["child_node_id"], e["kind"]) for e in gr["edges"]
                }
                self.assertIn(("N515", "N514", "supports"), edge_kinds)
                self.assertIn(("N515", "N510", "supersedes"), edge_kinds)
                contradicts_edges = [e for e in gr["edges"] if e["kind"] == "contradicts"]
                self.assertEqual(len(contradicts_edges), 1)
            finally:
                srv.shutdown()
                th.join()


if __name__ == "__main__":
    unittest.main()
