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
            self.assertEqual(post({"Origin": origin, "X-Atlas-Token": server.full_app.token}), 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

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


if __name__ == "__main__":
    unittest.main()
