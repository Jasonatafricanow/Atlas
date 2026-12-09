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
        with patch.dict(os.environ, {"ATLAS_MRMEM_TOKEN": "read2", "ATLAS_MRMEM_ADMIN_TOKEN": "", "MR_MEM_ADMIN_TOKEN": ""}, clear=False):
            svc = MrMemService("http://127.0.0.1:8765")
            self.assertEqual(svc._resolve_admin_token(), "read2")


if __name__ == "__main__":
    unittest.main()
