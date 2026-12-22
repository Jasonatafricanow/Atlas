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


if __name__ == "__main__":
    unittest.main()
