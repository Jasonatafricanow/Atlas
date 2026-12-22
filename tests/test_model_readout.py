"""ModelReadout tests over HTTP MR-Mem v0.2 export API (no direct SQLite)."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_mrmem_reader as fixtures
from atlas.backends.mrmem_full import MrMemFull
from atlas.codex_cli import CodexCli
from atlas.model_readout import ModelReadout


class ModelReadTests(unittest.TestCase):
    def setUp(self):
        fixtures.ReaderTests.setUp(self)
        self.mock_server.search_hits = [{"id": "raw:r", "content": "虚构花圃", "score": 0.9}]
        self.reader = MrMemFull("fiction-user", self.service, data_dir=self.root)

        class Completion:
            model = "gpt-6.1-terra"
            effort = "medium"
            calls = 0

            def complete(inner, prompt):
                inner.calls += 1
                return json.dumps(
                    dict(
                        claims=[dict(text="虚构花圃", citations=["E1"], kind="supported")],
                        insufficient_evidence=False,
                        gaps=[],
                    )
                )

        self.completion = Completion()
        self.readout = ModelReadout(self.reader, self.completion)

    def test_source_citations_and_unknown_time(self):
        result = self.readout.read("虚构花圃")
        self.assertEqual(result["claims"][0]["citations"], ["E1"])
        self.assertIsNone(result["evidence"][0]["time"])
        self.assertEqual(result["evidence"][0]["ref"]["fingerprint"], self.fp)
        self.assertEqual(result["model"], "gpt-6.1-terra")

    def test_invalid_citation_and_post_model_source_change_rejected(self):
        self.completion.complete = lambda prompt: json.dumps(
            dict(
                claims=[dict(text="unsupported", citations=["E999"], kind="supported")],
                insufficient_evidence=False,
                gaps=[],
            )
        )
        with self.assertRaises(OSError):
            self.readout.read("fiction")

        # Simulate upstream source content revision during slow model invocation
        def changed(prompt):
            self.mock_server.messages["r"]["content"] = "changed"
            self.mock_server.messages["r"]["fingerprint"] = fixtures.sha256_text("changed")
            return json.dumps(
                dict(
                    claims=[dict(text="fiction", citations=["E1"], kind="supported")],
                    insufficient_evidence=False,
                    gaps=[],
                )
            )

        self.completion.complete = changed
        with self.assertRaises(ValueError):
            self.readout.read("fiction")

    def test_forgotten_record_blocked_from_model_readout(self):
        self.mock_server.add_message(
            record_id="r-forgotten", user_id="fiction-user", session_id="s", content="被遗忘的原话"
        )
        self.mock_server.add_memory(
            memory_id="m-forgotten",
            user_id="fiction-user",
            content="被遗忘的记忆",
            source_record_ids=["r-forgotten"],
            forgotten=True,
        )
        self.mock_server.search_hits = [
            {"id": "raw:r-forgotten", "content": "leaked hit", "score": 0.9},
            {"id": "line:m-forgotten", "content": "leaked line", "score": 0.8},
        ]
        result = self.readout.read("被遗忘")
        self.assertTrue(result["insufficient_evidence"])
        self.assertEqual(result["evidence_count"], 0)
        self.assertEqual(self.completion.calls, 0)

    def test_no_evidence_never_calls_model(self):
        self.mock_server.search_hits = []
        result = self.readout.read("fiction")
        self.assertTrue(result["insufficient_evidence"])
        self.assertEqual(self.completion.calls, 0)

    def test_cli_arguments_unicode_and_cache(self):
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            Path(args[args.index("-o") + 1]).write_text('{"answer":"虚构花圃"}', encoding="utf8")
            return subprocess.CompletedProcess(args, 0, '{"type":"turn.completed","usage":{"output_tokens":4}}', "")

        with patch("atlas.codex_cli.shutil.which", return_value="codex"), patch(
            "atlas.codex_cli.subprocess.run", side_effect=run
        ):
            client = CodexCli(self.root / "cache")
            self.assertEqual(client.complete("虚构证据 🌿"), client.complete("虚构证据 🌿"))
            self.assertEqual(len(calls), 1)
            args, kwargs = calls[0]
            self.assertIn("gpt-6.1-terra", args)
            self.assertIn('model_reasoning_effort="medium"', args)
            self.assertIn("read-only", args)
            self.assertIn("--ignore-user-config", args)
            self.assertIn("虚构证据 🌿", kwargs["input"])
            self.assertNotIn("shell", kwargs)
            self.assertIn("shell_tool", args)
            self.assertIn("view_image", args)

    def test_compiler_transport_preserves_native_stop_marker(self):
        def run(args, **kwargs):
            Path(args[args.index("-o") + 1]).write_text("ANALYSIS: fictional\nJSON: []\nSTOP: 1", encoding="utf8")
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch("atlas.codex_cli.shutil.which", return_value="codex"), patch(
            "atlas.codex_cli.subprocess.run", side_effect=run
        ):
            self.assertTrue(
                CodexCli(self.root / "native-cache").complete("fictional native protocol").endswith("STOP: 1")
            )

    def test_private_evidence_is_withheld_by_default_and_labeled_when_opted_in(self):
        with closing(sqlite3.connect(self.root / "atlas_precision.sqlite")) as db:
            db.execute("CREATE TABLE atlas_source_precision(record_id TEXT PRIMARY KEY, sensitive INTEGER)")
            db.execute("INSERT INTO atlas_source_precision VALUES('r', 1)")
            db.commit()
        hidden = self.readout.read("fiction")
        self.assertEqual(self.completion.calls, 0)
        self.assertTrue(hidden["insufficient_evidence"])
        self.assertEqual(hidden["evidence_count"], 0)
        self.assertEqual(self.reader.search({"q": "fiction"})["items"], [])

        result = self.readout.read("fiction", sensitive=True)
        self.assertEqual(self.completion.calls, 1)
        self.assertTrue(result["evidence"][0]["sensitive"])
        self.assertTrue(result["claims"][0]["sensitive"])
        self.assertTrue(result["gaps_sensitive"])
        self.assertTrue(self.reader.search({"q": "fiction", "sensitive": "1"})["items"][0]["sensitive"])

    def test_credentials_never_reach_model(self):
        sample_cred = "pass" + "word=fictional_val"
        with self.assertRaises(ValueError):
            self.readout.read(sample_cred)
        self.assertEqual(self.completion.calls, 0)


if __name__ == "__main__":
    unittest.main()
