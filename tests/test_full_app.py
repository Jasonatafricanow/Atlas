"""FullApp composition tests over MR-Mem v0.2 HTTP service."""
from __future__ import annotations

import hashlib
import http.client
import json
import threading
import unittest

import test_mrmem_reader as fixtures
from atlas.folio_store import FolioStore, digest
from atlas.full_app import FullApp


class FullTests(unittest.TestCase):
    def setUp(self):
        fixtures.ReaderTests.setUp(self)
        self.archive = self.root / "archive.json"
        h = hashlib.sha256(("0" * 64 + "|2024-01-01|fiction|fictional garden").encode()).hexdigest()
        self.archive.write_text(
            json.dumps(
                dict(
                    meta={},
                    quotes=[dict(id=0, q="fictional garden", date="2024-01-01", chat="fiction", h=h, s=False)],
                )
            ),
            encoding="utf-8",
        )

    def test_full_app_archive_and_native_capabilities(self):
        app = FullApp(self.archive, data_dir=self.root, user_id="fiction-user", service=self.service)
        self.assertTrue(app.get("archive/verify", {})["valid"])
        self.assertEqual(app.get("runtime/catalog", {})["total"], 1)
        self.assertFalse(app.get("runtime/graph", {})["available"])
        caps = app.get("runtime/capabilities", {})
        self.assertTrue(caps["storage"])
        self.assertEqual(caps["source_contract"], "MR-Mem v0.2 (/v1/export/*)")
        self.assertEqual(app.get("runtime/health", {})["status"], "ok")
        with self.assertRaises(PermissionError):
            app.post("runtime/add", {})

    def test_mutations_scope_and_user_scoped_flush(self):
        app = FullApp(
            self.archive,
            data_dir=self.root,
            user_id="fiction-user",
            service=self.service,
            runtime_writes=True,
        )
        app.post(
            "runtime/add",
            {
                "user_id": "other",
                "session_id": "s-add",
                "request_id": "fixture",
                "messages": [{"role": "user", "content": "fictional note"}],
            },
        )
        self.assertEqual(self.mock_server.added_requests[0]["user_id"], "fiction-user")

        # User-scoped flush sends user_id=self.user_id
        app.post("runtime/flush", {})
        self.assertEqual(self.mock_server.flush_calls[-1], {"user_id": "fiction-user"})

        # Explicit all_users still supported
        app.post("runtime/flush", {"scope": "all_users"})
        self.assertEqual(self.mock_server.flush_calls[-1], {})

    def test_folio_originals_are_immutable_and_saves_use_cas(self):
        text = "fictional sealed text"
        sha = hashlib.sha256(text.encode()).hexdigest()
        chain = hashlib.sha256(("GENESIS\n" + sha + "\nfiction-page").encode()).hexdigest()
        doc = {
            "entries": [
                {
                    "id": "fiction-page",
                    "versions": [dict(text=text, sha256=sha)],
                    "chain_prev": "GENESIS",
                    "chain": chain,
                    "notes": [],
                }
            ],
            "trust": {"aiMayWrite": {"original": False}},
        }
        seed = self.root / "folio.json"
        seed.write_text(json.dumps(doc), encoding="utf-8")
        store = FolioStore(seed, self.root / "sidecar")
        revision = digest(doc)
        changed = json.loads(json.dumps(doc))
        changed["entries"][0]["notes"].append({"text": "fictional note"})
        next_revision = store.save(changed, revision)
        self.assertNotEqual(next_revision, revision)
        self.assertEqual(json.loads(seed.read_text()), doc)
        with self.assertRaises(ValueError):
            store.save(changed, revision)
        changed["entries"][0]["versions"][0]["text"] = "forbidden replacement"
        with self.assertRaises(ValueError):
            store.save(changed, next_revision)

    def test_http_write_requires_local_origin_and_session_token(self):
        from atlas.server import create_server

        server = create_server(self.root, port=0, archive_file=self.archive)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(headers):
                client = http.client.HTTPConnection("127.0.0.1", server.server_port)
                try:
                    client.request("POST", "/api/folio", body="{}", headers=headers)
                    response = client.getresponse()
                    response.read()
                    return response.status
                finally:
                    client.close()

            origin = f"http://127.0.0.1:{server.server_port}"
            self.assertEqual(post({}), 403)
            self.assertEqual(post({"Origin": "https://example.invalid", "X-Atlas-Token": server.full_app.token}), 403)
            self.assertEqual(post({"Origin": origin, "X-Atlas-Token": "wrong"}), 403)
            self.assertEqual(post({"Origin": origin, "X-Atlas-Token": "café"}), 403)
            self.assertEqual(
                post({"Host": "attacker.invalid", "Origin": origin, "X-Atlas-Token": server.full_app.token}),
                403,
            )
            self.assertEqual(post({"Origin": origin, "X-Atlas-Token": server.full_app.token}), 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_non_loopback_full_app_requires_auth_and_hardens_csp(self):
        import secrets
        from atlas.server import create_server

        op_bearer = secrets.token_urlsafe(16)
        server = create_server(
            self.root,
            port=0,
            archive_file=self.archive,
            allow_non_loopback=True,
            auth_token=op_bearer,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def call(method, path, headers=None, body=None):
                client = http.client.HTTPConnection("127.0.0.1", server.server_port)
                try:
                    client.request(method, path, body=body, headers=headers or {})
                    response = client.getresponse()
                    return response.status, dict(response.getheaders()), response.read()
                finally:
                    client.close()

            origin = f"http://127.0.0.1:{server.server_port}"
            # Static shells return 200 unauthenticated with hardened CSP and 0 CSRF/data leakage
            for shell in ("/", "/folio.html", "/app.html"):
                status, hdrs, raw = call("GET", shell)
                self.assertEqual(status, 200, shell)
                self.assertNotIn(server.full_app.token.encode(), raw)
                if shell == "/":
                    self.assertIn("style-src-elem 'self'", hdrs["Content-Security-Policy"])
                else:
                    self.assertNotIn("'unsafe-inline'", hdrs["Content-Security-Policy"])
                self.assertEqual(
                    call("GET", shell, {"Authorization": "Bearer wrong"})[0], 401, shell
                )
                self.assertEqual(
                    call("GET", shell, {"Authorization": "Bearer café"})[0], 401, shell
                )

            # Unauthenticated callers cannot fetch /api/* or CSRF token or POST
            for route in ("/api/runtime/capabilities", "/api/archive/data", "/api/folio"):
                status, _, raw = call("GET", route)
                self.assertEqual(status, 401, route)
                self.assertNotIn(server.full_app.token.encode(), raw)
            self.assertEqual(
                call(
                    "POST",
                    "/api/folio",
                    {"Origin": origin, "X-Atlas-Token": server.full_app.token},
                    "{}",
                )[0],
                401,
            )

            # Defense in depth: FullApp omits CSRF token when allow_csrf_token=False
            self.assertIsNone(server.full_app.get("runtime/capabilities", {}, allow_csrf_token=False)["token"])

            # Authenticated requests succeed and enforce tightened CSP
            auth = {"Authorization": f"Bearer {op_bearer}"}
            status, hdrs, raw = call("GET", "/api/runtime/capabilities", auth)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["token"], server.full_app.token)
            self.assertNotIn("'unsafe-inline'", hdrs["Content-Security-Policy"])

            status, folio_hdrs, _ = call("GET", "/folio.html", auth)
            self.assertEqual(status, 200)
            self.assertNotIn("'unsafe-inline'", folio_hdrs["Content-Security-Policy"])

            status, orig_hdrs, _ = call("GET", "/", auth)
            self.assertEqual(status, 200)
            self.assertIn("style-src-elem 'self'", orig_hdrs["Content-Security-Policy"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_folio_validate_enforces_strict_integer_types(self):
        text = "fictional sealed text"
        sha = hashlib.sha256(text.encode()).hexdigest()
        chain = hashlib.sha256(("GENESIS\n" + sha + "\nfiction-page").encode()).hexdigest()
        base_doc = {
            "entries": [
                {
                    "id": "fiction-page",
                    "source": {"file": "f.txt", "line": 12},
                    "versions": [dict(n=1, text=text, sha256=sha)],
                    "chain_prev": "GENESIS",
                    "chain": chain,
                    "notes": [],
                }
            ],
            "trust": {"aiMayWrite": {"original": False}},
        }
        seed = self.root / "folio-strict.json"
        seed.write_text(json.dumps(base_doc), encoding="utf-8")
        store = FolioStore(seed, self.root / "sidecar-strict")
        rev = digest(base_doc)

        for bad_n in ("2\"><img src=x>", True, 1.5, 0, -1, None):
            bad = json.loads(json.dumps(base_doc))
            bad["entries"][0]["versions"].append(dict(n=bad_n, text="rev", sha256="x"))
            with self.assertRaises(ValueError, msg=f"accepted bad n={bad_n!r}"):
                store.save(bad, rev)

        for bad_line in ("<img src=x onerror=1>", True, 1.5, -1):
            bad = json.loads(json.dumps(base_doc))
            bad["entries"][0]["source"]["line"] = bad_line
            with self.assertRaises(ValueError, msg=f"accepted bad line={bad_line!r}"):
                store.save(bad, rev)

        # Valid positive int n and None source.line succeed
        good = json.loads(json.dumps(base_doc))
        good["entries"][0]["versions"].append(dict(n=2, text="rev", sha256="x"))
        good["entries"][0]["source"]["line"] = None
        self.assertTrue(store.save(good, rev))

    def test_runtime_read_propagates_sensitive_flag(self):
        import sqlite3
        from contextlib import closing

        self.mock_server.search_hits = [{"id": "raw:r", "content": "虚构花圃", "score": 0.9}]
        with closing(sqlite3.connect(self.root / "atlas_precision.sqlite")) as db:
            db.execute("CREATE TABLE atlas_source_precision(record_id TEXT PRIMARY KEY, sensitive INTEGER)")
            db.execute("INSERT INTO atlas_source_precision VALUES('r', 1)")
            db.commit()

        class Completion:
            model = "gpt-6.1-terra"
            effort = "medium"
            calls = 0

            def complete(inner, prompt):
                inner.calls += 1
                return json.dumps(
                    dict(
                        claims=[dict(text="sensitive-claim", citations=["E1"], kind="supported")],
                        insufficient_evidence=False,
                        gaps=[],
                    )
                )

        comp = Completion()
        app = FullApp(
            self.archive,
            data_dir=self.root,
            user_id="fiction-user",
            service=self.service,
            codex_reader=comp,
        )
        default_res = app.post("runtime/read", {"query": "花圃"})
        self.assertTrue(default_res["insufficient_evidence"])
        self.assertEqual(default_res["evidence_count"], 0)
        self.assertEqual(comp.calls, 0)

        opt_in = app.post("runtime/read", {"query": "花圃"}, params={"sensitive": "1"})
        self.assertEqual(opt_in["evidence_count"], 1)
        self.assertEqual(comp.calls, 1)

    def test_model_read_is_explicit_and_independent_of_runtime_mutations(self):
        self.mock_server.search_hits = [{"id": "raw:r", "content": "虚构花圃", "score": 0.9}]

        class Completion:
            model = "gpt-6.1-terra"
            effort = "medium"

            def complete(inner, prompt):
                return json.dumps(
                    dict(
                        claims=[dict(text="fiction", citations=["E1"], kind="supported")],
                        insufficient_evidence=False,
                        gaps=[],
                    )
                )

        app = FullApp(
            self.archive,
            data_dir=self.root,
            user_id="fiction-user",
            service=self.service,
            codex_reader=Completion(),
        )
        self.assertFalse(app.get("runtime/capabilities", {})["mutations"])
        self.assertTrue(app.get("runtime/capabilities", {})["model_read"])
        self.assertEqual(app.post("runtime/read", dict(query="花圃"))["model"], "gpt-6.1-terra")
        with self.assertRaises(PermissionError):
            app.post("runtime/add", {})

    def test_credentials_rejected_before_native_add(self):
        class GuardService:
            def add(inner, **kwargs):
                raise AssertionError("credential reached native service")

            def call(inner, *args):
                raise AssertionError("credential reached native service")

        app = FullApp(
            self.archive,
            data_dir=self.root,
            user_id="fiction-user",
            service=GuardService(),
            runtime_writes=True,
        )
        sample_cred = "pass" + "word=fictional_val"
        with self.assertRaises(ValueError):
            app.post("runtime/add", dict(messages=[dict(content=sample_cred)]))

    def test_runtime_add_forwards_structured_governance_and_enforces_user_id(self):
        captured: dict[str, object] = {}

        class CaptureService:
            def add(inner, **kwargs):
                captured.update(kwargs)
                return {"ok": True, "touched_ids": ["N2"]}

        app = FullApp(
            self.archive,
            data_dir=self.root,
            user_id="fiction-user",
            service=CaptureService(),
            runtime_writes=True,
        )
        res = app.post(
            "runtime/add",
            {
                "user_id": "spoofed-other-user",
                "session_id": "sess-gov",
                "request_id": "req-gov-1",
                "messages": [{"role": "user", "content": "请撤回之前关于 OBSIDIAN 的记录"}],
                "forgets": ["N1"],
                "updates": ["N0"],
                "contradicts": ["N9"],
            },
        )
        self.assertTrue(res["ok"])
        self.assertEqual(captured["user_id"], "fiction-user")
        self.assertEqual(captured["forgets"], ["N1"])
        self.assertEqual(captured["updates"], ["N0"])
        self.assertEqual(captured["contradicts"], ["N9"])


if __name__ == "__main__":
    unittest.main()
