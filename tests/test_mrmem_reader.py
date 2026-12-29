"""MR-Mem v0.2 HTTP export & reader contract tests (zero direct SQLite access)."""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from atlas.backends.mrmem_reader import MrMemReader
from atlas.backends.mrmem_search import MrMemService


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class MockMrMemV02Server:
    """Contract-faithful local HTTP server for MR-Mem v0.2 (/v1/export/*, /search, /add, /admin/flush)."""

    def __init__(self, *, required_auth: str | None = None) -> None:
        self.required_auth = required_auth
        self.messages: dict[str, dict[str, Any]] = {}
        self.memories: dict[str, dict[str, Any]] = {}
        self.segments: list[dict[str, Any]] = []
        self.forgotten_ids: set[str] = set()
        self.search_hits: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.added_requests: list[dict[str, Any]] = []
        self.flush_calls: list[dict[str, Any]] = []
        self.redirect_to: str | None = None
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, payload: dict[str, Any], extra: dict[str, str] | None = None):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _check_auth(self) -> bool:
                if parent.required_auth is None:
                    return True
                if self.headers.get("Authorization") != f"Bearer {parent.required_auth}":
                    self._send(401, {"error": "unauthorized"})
                    return False
                return True

            def do_GET(self):
                if parent.redirect_to:
                    self._send(302, {"error": "redirect"}, extra={"Location": parent.redirect_to})
                    return
                parent.requests.append({"method": "GET", "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                if self.path == "/health":
                    self._send(200, {"status": "ok", "version": "0.2.0"})
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self):
                if parent.redirect_to:
                    self._send(302, {"error": "redirect"}, extra={"Location": parent.redirect_to})
                    return
                if not self._check_auth():
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                headers = {k.lower(): v for k, v in self.headers.items()}
                parent.requests.append({"method": "POST", "path": self.path, "headers": headers, "body": body})
                policy = headers.get("x-mrmem-policy-profile", "production_assistant")

                if self.path == "/v1/export/memories":
                    self._send(200, parent._handle_export_memories(body, policy))
                    return
                if self.path == "/v1/export/segments":
                    self._send(200, parent._handle_export_segments(body, policy))
                    return
                if self.path == "/v1/export/evidence":
                    self._send(200, parent._handle_export_evidence(body, policy))
                    return
                if self.path == "/search":
                    self._send(200, {"data": list(parent.search_hits)})
                    return
                if self.path == "/add":
                    parent.added_requests.append(body)
                    req_id = body.get("request_id") or f"req-{len(parent.added_requests)}"
                    uid = body["user_id"]
                    sid = body["session_id"]
                    for idx, msg in enumerate(body.get("messages", [])):
                        rid = f"{req_id}:{idx}"
                        ts = msg.get("timestamp")
                        parent.add_message(
                            record_id=rid,
                            user_id=uid,
                            session_id=sid,
                            content=msg["content"],
                            role=msg.get("role", "user"),
                            occurred_at=ts if isinstance(ts, str) else None,
                            time_given=ts is not None,
                        )
                    self._send(
                        200,
                        {"success": True, "request_id": req_id, "user_id": uid, "session_id": sid},
                    )
                    return
                if self.path == "/admin/flush":
                    parent.flush_calls.append(body)
                    self._send(200, {"success": True, "flushed": True, "user_id": body.get("user_id")})
                    return
                self._send(404, {"error": "not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def add_message(
        self,
        *,
        record_id: str,
        user_id: str,
        session_id: str,
        content: str,
        role: str = "user",
        speaker: str | None = None,
        occurred_at: str | None = None,
        time_given: bool = False,
        fingerprint: str | None = None,
    ) -> dict[str, Any]:
        msg = {
            "record_id": record_id,
            "user_id": user_id,
            "session_id": session_id,
            "content": content,
            "role": role,
            "speaker": speaker or role,
            "occurred_at": occurred_at,
            "time_given": bool(time_given),
            "fingerprint": fingerprint or sha256_text(content),
        }
        self.messages[record_id] = msg
        return msg

    def add_memory(
        self,
        *,
        memory_id: str,
        user_id: str,
        content: str,
        source_record_ids: list[str],
        lifecycle: str = "active",
        known_at: str = "2026-01-01T00:00:00+00:00",
        compiler_version: str = "v0.2",
        attributes: dict[str, Any] | None = None,
        supports_memory_ids: list[str] | None = None,
        contradicts_memory_ids: list[str] | None = None,
        forgotten: bool = False,
    ) -> dict[str, Any]:
        refs = []
        for rid in source_record_ids:
            msg = self.messages[rid]
            refs.append(
                {
                    "record_id": rid,
                    "session_id": msg["session_id"],
                    "fingerprint": msg["fingerprint"],
                }
            )
        mem = {
            "memory_id": memory_id,
            "user_id": user_id,
            "content": content,
            "lifecycle": lifecycle,
            "known_at": known_at,
            "compiler_version": compiler_version,
            "attributes": dict(attributes or {}),
            "supports_memory_ids": list(supports_memory_ids or []),
            "contradicts_memory_ids": list(contradicts_memory_ids or []),
            "source_refs": refs,
        }
        self.memories[memory_id] = mem
        if forgotten:
            self.forgotten_ids.add(memory_id)
        return mem

    def add_segment(self, *, user_id: str, thread_id: str, summary: str, last_seq: int, member_ids: list[str], window_id: str = "w1") -> None:
        self.segments.append(
            {
                "user_id": user_id,
                "thread_id": thread_id,
                "window_id": window_id,
                "last_seq": last_seq,
                "summary": summary,
                "member_ids": list(member_ids),
            }
        )

    def _verify_memory(self, mem: dict[str, Any]) -> tuple[bool, list[dict[str, Any]], str | None]:
        verified_refs = []
        given_times = []
        for ref in mem["source_refs"]:
            msg = self.messages.get(ref["record_id"])
            if msg is None or msg["user_id"] != mem["user_id"] or msg["session_id"] != ref["session_id"]:
                return False, [], None
            if sha256_text(msg["content"]) != ref["fingerprint"] or msg["fingerprint"] != ref["fingerprint"]:
                return False, [], None
            tg = bool(msg["time_given"])
            ref_occ = msg["occurred_at"] if tg else None
            if tg and ref_occ:
                given_times.append(ref_occ)
            verified_refs.append(
                {
                    "record_id": ref["record_id"],
                    "session_id": ref["session_id"],
                    "fingerprint": ref["fingerprint"],
                    "occurred_at": ref_occ,
                    "time_given": tg,
                }
            )
        return True, verified_refs, (min(given_times) if given_times else None)

    def _visible_segments(self, user_id: str, policy: str) -> list[dict[str, Any]]:
        allowed = set()
        for mid, mem in self.memories.items():
            if mem["user_id"] != user_id:
                continue
            if policy == "production_assistant" and mid in self.forgotten_ids:
                continue
            ok, _, _ = self._verify_memory(mem)
            if ok:
                allowed.add(mid)
        out = []
        for seg in self.segments:
            if seg["user_id"] != user_id or not seg["summary"].strip() or not seg["member_ids"]:
                continue
            if not all(mid in allowed for mid in seg["member_ids"]):
                continue
            out.append(
                {
                    "thread_id": seg["thread_id"],
                    "window_id": seg["window_id"],
                    "last_seq": seg["last_seq"],
                    "summary": seg["summary"],
                    "member_ids": list(seg["member_ids"]),
                }
            )
        out.sort(key=lambda item: (-item["last_seq"], item["thread_id"]))
        return out

    def _handle_export_memories(self, body: dict[str, Any], policy: str) -> dict[str, Any]:
        uid = body["user_id"]
        active_only = body.get("active_only", True)
        include_segments = body.get("include_segments", False)
        mem_ids = set(body["memory_ids"]) if body.get("memory_ids") is not None else None
        offset = int(body.get("offset", 0))
        limit = int(body.get("limit", 50))
        segs_by_mem: dict[str, list[dict[str, Any]]] = {}
        if include_segments:
            for seg in self._visible_segments(uid, policy):
                for mid in seg["member_ids"]:
                    segs_by_mem.setdefault(mid, []).append(seg)

        items = []
        for mid, mem in self.memories.items():
            if mem["user_id"] != uid:
                continue
            if mem_ids is not None and mid not in mem_ids:
                continue
            if policy == "production_assistant" and mid in self.forgotten_ids:
                continue
            if active_only and mem["lifecycle"] != "active":
                continue
            ok, refs, occurred_at = self._verify_memory(mem)
            if not ok:
                continue
            items.append(
                {
                    "memory_id": mid,
                    "content": mem["content"],
                    "lifecycle": mem["lifecycle"],
                    "occurred_at": occurred_at,
                    "known_at": mem["known_at"],
                    "compiler_version": mem["compiler_version"],
                    "attributes": dict(mem["attributes"]),
                    "supports_memory_ids": list(mem["supports_memory_ids"]),
                    "supersedes_memory_ids": list(mem.get("supersedes_memory_ids") or []),
                    "contradicts_memory_ids": list(mem["contradicts_memory_ids"]),
                    "source_refs": refs,
                    "segments": segs_by_mem.get(mid, []) if include_segments else [],
                }
            )
        items.sort(key=lambda item: (item["occurred_at"] is None, item["occurred_at"] or "", item["memory_id"]))
        return {
            "user_id": uid,
            "as_of": "2026-12-09T00:00:00+00:00",
            "policy_profile": policy,
            "total": len(items),
            "offset": offset,
            "limit": limit,
            "data": items[offset : offset + limit],
        }

    def _handle_export_segments(self, body: dict[str, Any], policy: str) -> dict[str, Any]:
        uid = body["user_id"]
        offset = int(body.get("offset", 0))
        limit = int(body.get("limit", 50))
        segs = self._visible_segments(uid, policy)
        return {
            "user_id": uid,
            "as_of": "2026-12-09T00:00:00+00:00",
            "policy_profile": policy,
            "total": len(segs),
            "offset": offset,
            "limit": limit,
            "data": segs[offset : offset + limit],
        }

    def _handle_export_evidence(self, body: dict[str, Any], policy: str) -> dict[str, Any]:
        uid = body["user_id"]
        blocked_records: set[str] = set()
        if policy == "production_assistant" and self.forgotten_ids:
            forgotten_refs = set()
            active_refs = set()
            for mid, mem in self.memories.items():
                if mem["user_id"] != uid:
                    continue
                if mid in self.forgotten_ids:
                    for ref in mem["source_refs"]:
                        forgotten_refs.add(ref["record_id"])
                elif mem["lifecycle"] == "active":
                    for ref in mem["source_refs"]:
                        active_refs.add(ref["record_id"])
            blocked_records = forgotten_refs - active_refs

        targets: list[tuple[str, str | None]] = []
        if "record_ids" in body:
            fps = body.get("expected_fingerprints") or {}
            for rid in body["record_ids"]:
                targets.append((rid, fps.get(rid)))
        else:
            mid = body["memory_id"]
            idx = int(body["ref_index"])
            exp_fp = body.get("expected_fingerprint")
            mem = self.memories.get(mid)
            if (
                mem is not None
                and mem["user_id"] == uid
                and not (policy == "production_assistant" and mid in self.forgotten_ids)
                and 0 <= idx < len(mem["source_refs"])
            ):
                ref = mem["source_refs"][idx]
                if exp_fp is None or exp_fp == ref["fingerprint"]:
                    targets.append((ref["record_id"], exp_fp or ref["fingerprint"]))

        data = []
        for rid, exp_fp in targets:
            if rid in blocked_records:
                continue
            msg = self.messages.get(rid)
            if msg is None or msg["user_id"] != uid:
                continue
            actual = sha256_text(msg["content"])
            if actual != msg["fingerprint"]:
                continue
            if exp_fp is not None and actual != exp_fp:
                continue
            data.append(
                {
                    "record_id": msg["record_id"],
                    "session_id": msg["session_id"],
                    "role": msg["role"],
                    "speaker": msg["speaker"],
                    "content": msg["content"],
                    "occurred_at": msg["occurred_at"] if msg["time_given"] else None,
                    "time_given": bool(msg["time_given"]),
                    "fingerprint": msg["fingerprint"],
                    "verification": "source_fingerprint_matched",
                }
            )
        return {
            "user_id": uid,
            "as_of": "2026-12-09T00:00:00+00:00",
            "policy_profile": policy,
            "total": len(data),
            "data": data,
        }


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mock_server = MockMrMemV02Server()
        self.addCleanup(self.mock_server.close)
        self.fp = sha256_text("虚构花圃")
        self.mock_server.add_message(
            record_id="r",
            user_id="fiction-user",
            session_id="s",
            content="虚构花圃",
            role="user",
            occurred_at="2000-01-01T00:00:00+00:00",
            time_given=False,
        )
        self.mock_server.add_memory(
            memory_id="m",
            user_id="fiction-user",
            content="讨论虚构花圃",
            source_record_ids=["r"],
        )
        self.service = MrMemService(self.mock_server.url)
        self.reader = MrMemReader("fiction-user", self.service)

    def test_constructor_requires_service_and_supports_legacy_positional(self):
        with self.assertRaisesRegex(ValueError, "active MR-Mem HTTP service"):
            MrMemReader("fiction-user", None)
        with self.assertRaisesRegex(ValueError, "active MR-Mem HTTP service"):
            MrMemReader(self.root, "fiction-user")
        legacy = MrMemReader(self.root, "fiction-user", self.service)
        self.assertEqual(legacy.user_id, "fiction-user")
        self.assertEqual(legacy.data_dir, self.root.resolve())

    def test_overview_detail_evidence_and_unknown_time(self):
        overview = self.reader.overview({})
        self.assertEqual(overview["backend"], "mrmem")
        self.assertEqual(overview["memory_count"], 1)
        self.assertIsNone(overview["items"][0]["ts"])
        self.assertNotIn("quote", overview["items"][0])

        detail = self.reader.detail({"id": "m"})
        self.assertEqual(detail["segments"], [])
        self.assertIsNone(detail["ts"])

        ev = self.reader.evidence({"id": "m", "index": "0", "fingerprint": self.fp})
        self.assertEqual(ev["quote"], "虚构花圃")
        self.assertIsNone(ev["ts"])
        self.assertEqual(ev["verification"], "source_fingerprint_matched")

    def test_isolation_invalidation_and_forgotten_pruning(self):
        other = MrMemReader("another-user", self.service)
        self.assertEqual(other.overview({})["memory_count"], 0)
        with self.assertRaises(KeyError):
            other.detail({"id": "m"})
        with self.assertRaises(KeyError):
            other.evidence({"id": "m", "index": "0", "fingerprint": self.fp})

        # Fingerprint mismatch raises 409 (ValueError)
        with self.assertRaises(ValueError):
            self.reader.evidence({"id": "m", "index": "0", "fingerprint": "stale"})
        # Index out of bounds raises 409 (ValueError)
        with self.assertRaises(ValueError):
            self.reader.evidence({"id": "m", "index": "9", "fingerprint": self.fp})

        # Forgotten memory disappears from overview, detail, and evidence
        self.mock_server.add_message(
            record_id="r-gone",
            user_id="fiction-user",
            session_id="s",
            content="被遗忘的原话",
            time_given=True,
            occurred_at="2026-02-01T00:00:00+00:00",
        )
        self.mock_server.add_memory(
            memory_id="m-gone",
            user_id="fiction-user",
            content="被遗忘的记忆",
            source_record_ids=["r-gone"],
            forgotten=True,
        )
        self.assertEqual([i["id"] for i in self.reader.overview({})["items"]], ["m"])
        with self.assertRaises(KeyError):
            self.reader.detail({"id": "m-gone"})
        with self.assertRaises(KeyError):
            self.reader.evidence({"id": "m-gone", "index": "0", "fingerprint": sha256_text("被遗忘的原话")})

        # Tampered message content fails SHA-256 verification
        self.mock_server.messages["r"]["content"] = "改变的虚构文本"
        self.assertEqual(self.reader.overview({})["memory_count"], 0)
        with self.assertRaises(KeyError):
            self.reader.evidence({"id": "m", "index": "0", "fingerprint": self.fp})

    def test_http_server_without_data_dir_or_sqlite(self):
        from atlas.server import create_server

        with create_server(None, port=0, mrmem_user="fiction-user", mrmem_url=self.mock_server.url) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                for route in (
                    "/",
                    "/api/home",
                    "/api/detail?id=m",
                    f"/api/evidence?id=m&index=0&fingerprint={self.fp}",
                ):
                    with urllib.request.urlopen(base + route) as resp:
                        self.assertEqual(resp.status, 200)
                with urllib.request.urlopen(base + "/api/home") as resp:
                    self.assertEqual(json.load(resp)["backend"], "mrmem")
            finally:
                server.shutdown()
                thread.join()

    def test_segment_and_elastic_search_prefixes(self):
        self.mock_server.add_segment(
            user_id="fiction-user",
            thread_id="t1",
            summary="虚构成熟段",
            last_seq=2,
            member_ids=["m"],
        )
        self.assertEqual(self.reader.detail({"id": "m"})["segments"][0]["summary"], "虚构成熟段")
        self.assertEqual(self.reader.overview({})["segment_count"], 1)

        # Elastic profile search hits: line, stretch, conflict, thread, raw, meta:no_recorded_evidence, meta:forgotten_tombstone
        self.mock_server.search_hits = [
            {"id": "meta:no_recorded_evidence", "content": "empty sentinel", "score": 0.0},
            {"id": "meta:forgotten_tombstone", "content": "forgotten notice", "score": 0.1},
            {"id": "line:m", "content": "line hit", "score": 0.9},
            {"id": "stretch:m", "content": "stretch hit", "score": 0.8},
            {"id": "conflict:m", "content": "conflict hit", "score": 0.7},
            {"id": "thread:t1", "content": "thread hit", "score": 0.6},
            {"id": "raw:r", "content": "raw hit", "score": 0.5},
        ]
        res = self.reader.search({"q": "花圃"})
        self.assertEqual(res["search_mode"], "mrmem_runtime")
        ids = [i["id"] for i in res["items"]]
        self.assertNotIn("meta:no_recorded_evidence", ids)
        self.assertEqual(
            ids,
            ["meta:forgotten_tombstone", "line:m", "stretch:m", "conflict:m", "thread:t1", "raw:r"],
        )
        self.assertEqual(res["items"][0]["memory_ids"], [])
        for item in res["items"][1:]:
            self.assertEqual(item["memory_ids"], ["m"])

        # Segment with a missing/forgotten member is automatically pruned by server
        self.mock_server.segments[0]["member_ids"].append("missing")
        self.assertEqual(self.reader.detail({"id": "m"})["segments"], [])
        self.assertEqual(self.reader.overview({})["segment_count"], 0)


if __name__ == "__main__":
    unittest.main()
