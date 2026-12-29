"""MrMemFull pure HTTP export projection + local atlas_precision.sqlite tests."""
from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing

import test_mrmem_reader as fixtures
from atlas.backends.mrmem_full import MrMemFull


class NativeProjectionTests(unittest.TestCase):
    def setUp(self):
        fixtures.ReaderTests.setUp(self)
        self.reader = MrMemFull("fiction-user", self.service, data_dir=self.root)

    def _write_precision(self, rows):
        with closing(sqlite3.connect(self.root / "atlas_precision.sqlite")) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS atlas_source_precision("
                "record_id TEXT PRIMARY KEY, source_date TEXT, precision TEXT, "
                "session_display_name TEXT, source_kind TEXT, sensitive INTEGER DEFAULT 0)"
            )
            db.executemany(
                "INSERT OR REPLACE INTO atlas_source_precision VALUES(?,?,?,?,?,?)",
                rows,
            )
            db.commit()

    def test_scoped_source_version_history_and_forgotten_block(self):
        source = self.reader.sources({})["items"][0]
        self.assertIsNone(source["ts"])
        self.assertEqual(self.reader.raw_evidence({"id": "r", "fingerprint": self.fp})["quote"], "虚构花圃")

        other = MrMemFull("other", self.service, data_dir=self.root)
        with self.assertRaises(KeyError):
            other.raw_evidence({"id": "r", "fingerprint": self.fp})

        # Add a superseded memory + a forgotten memory with an exclusive record
        self.mock_server.add_message(
            record_id="r-old", user_id="fiction-user", session_id="s", content="旧记忆原话", time_given=True, occurred_at="2025-01-01T00:00:00+00:00"
        )
        self.mock_server.add_memory(
            memory_id="m-old", user_id="fiction-user", content="旧记忆", source_record_ids=["r-old"], lifecycle="superseded"
        )
        self.mock_server.add_message(
            record_id="r-secret", user_id="fiction-user", session_id="s", content="已遗忘私密原文", time_given=True, occurred_at="2025-02-01T00:00:00+00:00"
        )
        self.mock_server.add_memory(
            memory_id="m-forgotten", user_id="fiction-user", content="已遗忘记忆", source_record_ids=["r-secret"], forgotten=True
        )

        # catalog only returns active non-forgotten; history returns active + superseded (never forgotten!)
        self.assertEqual(self.reader.catalog({})["total"], 1)
        hist = self.reader.history({})
        self.assertEqual({r["id"] for r in hist["items"]}, {"m", "m-old"})
        self.assertNotIn("m-forgotten", {r["id"] for r in hist["items"]})

        # raw_evidence refuses forgotten record (blocked_records = forgotten_refs - active_refs)
        with self.assertRaises(KeyError):
            self.reader.raw_evidence({"id": "r-secret", "fingerprint": fixtures.sha256_text("已遗忘私密原文")})
        # Fingerprint mismatch on a visible record raises 409 (ValueError)
        with self.assertRaises(ValueError):
            self.reader.raw_evidence({"id": "r", "fingerprint": "wrong-fp"})

    def test_graph_and_products_projected_from_export_api(self):
        # Single memory without segments or relations -> graph unavailable
        self.assertFalse(self.reader.graph({})["available"])

        self.mock_server.add_message(
            record_id="r2", user_id="fiction-user", session_id="s", content="虚构花圃雨水记录", time_given=True, occurred_at="2026-01-05T10:00:00+00:00"
        )
        self.mock_server.add_memory(
            memory_id="m2",
            user_id="fiction-user",
            content="记录雨水收集",
            source_record_ids=["r2"],
            supports_memory_ids=["m"],
        )
        self.mock_server.add_segment(
            user_id="fiction-user",
            thread_id="thread-garden",
            summary="花圃观察与雨水记录",
            last_seq=5,
            member_ids=["m", "m2"],
        )

        graph = self.reader.graph({})
        self.assertTrue(graph["available"])
        self.assertEqual(graph["lines"], ["thread-garden"])
        self.assertEqual(len(graph["nodes"]), 2)
        self.assertEqual(len(graph["edges"]), 1)
        self.assertEqual(graph["edges"][0]["kind"], "supports")

        products = self.reader.products({})
        self.assertEqual(len(products["semantic_relations"]), 1)
        self.assertEqual(products["semantic_relations"][0]["relation"], "supports")
        self.assertEqual(len(products["memory_threads"]), 1)
        self.assertEqual(products["memory_attention"], [])

    def test_local_atlas_precision_sidecar_and_raw_search_pointer(self):
        self._write_precision([("r", "2024-01-01", "day", "fictional session", "legacy_quote_extract", 0)])
        self.assertEqual(self.reader.catalog({})["items"][0]["ts"], "2024-01-01")
        self.assertEqual(self.reader.sources({})["items"][0]["session_display_name"], "fictional session")
        self.assertEqual(self.reader.raw_evidence({"id": "r", "fingerprint": self.fp})["time_precision"], "day")

        self.mock_server.search_hits = [{"id": "raw:r", "content": "fictional readout", "score": 0.9}]
        result = self.reader.search({"q": "fiction"})["items"][0]
        self.assertEqual(result["raw_source"], {"id": "r", "fingerprint": self.fp})
        self.assertEqual(result["ts"], "2024-01-01")

        # Forgotten raw hit must NOT attach raw_source
        self.mock_server.add_message(record_id="r-f", user_id="fiction-user", session_id="s", content="被遗忘原文")
        self.mock_server.add_memory(memory_id="m-f", user_id="fiction-user", content="被遗忘记忆", source_record_ids=["r-f"], forgotten=True)
        self.mock_server.search_hits = [{"id": "raw:r-f", "content": "stale raw hit", "score": 0.5}]
        forgotten_res = self.reader.search({"q": "forgotten"})["items"][0]
        self.assertNotIn("raw_source", forgotten_res)

    def test_sensitive_records_withheld_server_side_by_default(self):
        self.mock_server.add_message(
            record_id="r2", user_id="fiction-user", session_id="s", content="公开观察记录", time_given=True, occurred_at="2026-01-05T10:00:00+00:00"
        )
        self.mock_server.add_memory(
            memory_id="m2", user_id="fiction-user", content="公开记忆", source_record_ids=["r2"], supports_memory_ids=["m"]
        )
        self.mock_server.add_segment(
            user_id="fiction-user", thread_id="thread-sens", summary="含敏感段", last_seq=5, member_ids=["m", "m2"]
        )
        self._write_precision([("r", "2024-01-01", "day", "private session", "legacy_quote_extract", 1)])
        self.mock_server.search_hits = [
            {"id": "raw:r", "content": "sensitive hit", "score": 0.9},
            {"id": "raw:r2", "content": "public hit", "score": 0.8},
        ]

        # Default (sensitive omitted or 0): sensitive memory, segment, relation, source, search hit, evidence withheld
        self.assertEqual([i["id"] for i in self.reader.catalog({})["items"]], ["m2"])
        self.assertEqual(self.reader.catalog({})["total"], 1)
        self.assertEqual([i["id"] for i in self.reader.overview({})["items"]], ["m2"])
        self.assertEqual(self.reader.overview({})["segments"], [])
        self.assertEqual([i["id"] for i in self.reader.history({})["items"]], ["m2"])
        self.assertEqual([i["id"] for i in self.reader.sources({})["items"]], ["r2"])
        self.assertEqual([i["id"] for i in self.reader.search({"q": "hit"})["items"]], ["raw:r2"])
        self.assertEqual(self.reader.products({})["semantic_relations"], [])
        self.assertEqual(self.reader.products({})["memory_threads"], [])
        self.assertFalse(self.reader.graph({})["available"])
        with self.assertRaises(KeyError):
            self.reader.detail({"id": "m"})
        with self.assertRaises(KeyError):
            self.reader.evidence({"id": "m", "index": "0", "fingerprint": self.fp})
        with self.assertRaises(KeyError):
            self.reader.raw_evidence({"id": "r", "fingerprint": self.fp})
        with self.assertRaises(KeyError):
            self.reader.raw_evidence({"id": "r", "fingerprint": "wrong-fp"})

        # Explicit sensitive=1 reveals sensitive records and labels them
        self.assertEqual(self.reader.catalog({"sensitive": "1"})["total"], 2)
        self.assertEqual(len(self.reader.overview({"sensitive": "1"})["segments"]), 1)
        self.assertEqual(len(self.reader.search({"q": "hit", "sensitive": "1"})["items"]), 2)
        self.assertTrue(self.reader.detail({"id": "m", "sensitive": "1"})["sensitive"])
        self.assertTrue(self.reader.evidence({"id": "m", "index": "0", "fingerprint": self.fp, "sensitive": "1"})["sensitive"])
        self.assertTrue(self.reader.raw_evidence({"id": "r", "fingerprint": self.fp, "sensitive": "1"})["sensitive"])
        self.assertTrue(self.reader.graph({"sensitive": "1"})["available"])
        self.assertEqual(len(self.reader.products({"sensitive": "1"})["semantic_relations"]), 1)

    def test_batch_precision_preload_fingerprint_fallback_and_relation_kinds(self):
        import sqlite3 as real_sqlite3
        from unittest.mock import patch

        self.mock_server.add_message(
            record_id="M9.1",
            user_id="fiction-user",
            session_id="s",
            content="指纹回退敏感原文",
            time_given=True,
            occurred_at="2026-05-11T01:30:00+08:00",
        )
        self.mock_server.add_memory(
            memory_id="m-fp",
            user_id="fiction-user",
            content="指纹回退敏感记忆",
            source_record_ids=["M9.1"],
        )
        self.mock_server.memories["m-fp"]["supersedes_memory_ids"] = ["m"]
        self.mock_server.memories["m-fp"]["contradicts_memory_ids"] = ["m"]
        self.mock_server.memories["m"]["contradicts_memory_ids"] = ["m-fp"]

        with closing(real_sqlite3.connect(self.root / "atlas_precision.sqlite")) as db:
            db.execute(
                "CREATE TABLE atlas_source_precision("
                "record_id TEXT PRIMARY KEY, source_date TEXT, precision TEXT, "
                "session_display_name TEXT, source_kind TEXT, sensitive INTEGER DEFAULT 0, "
                "fingerprint TEXT DEFAULT '')"
            )
            # Keyed by legacy request_id:0 while fingerprint matches TrueSpan span M9.1
            db.execute(
                "INSERT INTO atlas_source_precision VALUES(?,?,?,?,?,?,?)",
                (
                    "legacy-req:0",
                    "2026-05-11",
                    "minute",
                    "fp-session",
                    "legacy_quote_extract",
                    1,
                    fixtures.sha256_text("指纹回退敏感原文"),
                ),
            )
            db.commit()

        connect_calls = 0
        orig_connect = real_sqlite3.connect

        def counting_connect(*args, **kwargs):
            nonlocal connect_calls
            connect_calls += 1
            return orig_connect(*args, **kwargs)

        with patch("atlas.backends.mrmem_full.sqlite3.connect", side_effect=counting_connect):
            ov = self.reader.overview({})
        self.assertEqual(connect_calls, 1)
        self.assertTrue(ov["sensitive_filtering"])
        self.assertEqual([x["id"] for x in ov["items"]], ["m"])

        rels = self.reader.products({"sensitive": "1"})["semantic_relations"]
        kinds = [r["relation"] for r in rels]
        self.assertIn("supersedes", kinds)
        self.assertEqual(kinds.count("contradicts"), 1)


if __name__ == "__main__":
    unittest.main()
