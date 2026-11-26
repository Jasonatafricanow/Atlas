"""Evidence must name what it supports, and speakers come from source lines (fictional text only)."""
import json
import tempfile
import unittest
from pathlib import Path

from atlas.chat import attribution
from atlas.schema import Document
from atlas.store import Store
from atlas.tasks.validate import accept_items

CHAT = "\n".join([
    "[01-05 09:00] 我: 青柳镇那家书店周末要关门了",
    "[01-05 09:01] 我: 我觉得是租金涨得太快",
    "[01-05 09:02] 阿木: 不一定，客流本来就少",
    "    ↳ 引用 我：我觉得是租金涨得太快",
    "[01-05 09:03] 我(转发): [卡片] 群聊的聊天记录",
    "    | 小桥: 书店下个月转让",
])


def span_of(text, needle):
    start = text.index(needle)
    return [start, start + len(needle)]


class GroundingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name))
        self.store.upsert([Document("chat-1", "synthetic", "2024-01-05T09:00", CHAT, author="mixed",
                                    meta={"ts_end": "2024-01-05T09:03"})])
        self.task = {"documents": [{"id": "chat-1", "ref": "d1"}], "forbidden_terms": []}

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def entity(self, tmp_id, kind, name, line):
        return {"tmp_id": tmp_id, "type": kind, "name": name, "aliases": [],
                "evidence": [{"doc_id": "d1", "lines": [line, line]}]}

    def accept(self, entities, relations=(), statements=()):
        output = {"entities": entities, "relations": list(relations), "statements": list(statements)}
        return accept_items("extract_entities", json.loads(json.dumps(output)), self.task, self.store)

    def test_invented_output_rejected_whole(self):
        # Valid line pointers, names that never appear: the agent did not read the input.
        kept, errors, partial, counts = self.accept([
            self.entity("e1", "person", "李工", 1), self.entity("e2", "place", "南码头泵站", 2),
            self.entity("e3", "event", "夜班检修", 3)])
        self.assertEqual(kept, {})
        self.assertIn("output rejected", errors[0])

    def test_ungrounded_proper_name_dropped_alone(self):
        kept, errors, partial, counts = self.accept([
            self.entity("e1", "place", "青柳镇", 1), self.entity("e2", "person", "阿木", 3),
            self.entity("e3", "person", "老周", 2)])
        self.assertEqual([e["name"] for e in kept["entities"]], ["青柳镇", "阿木"])
        self.assertEqual(counts["dropped"], 1)

    def test_topic_label_and_light_paraphrase_kept(self):
        kept, errors, partial, counts = self.accept([
            self.entity("e1", "topic", "书店经营", 1), self.entity("e2", "place", "青柳镇", 1),
            self.entity("e3", "person", "阿 木", 3)])
        self.assertEqual(counts, {"accepted": 3, "dropped": 0})

    def test_speaker_from_lines(self):
        doc = {"text": CHAT, "author": "mixed", "ts": "2024-01-05T09:00", "meta": {"ts_end": "2024-01-05T09:03"}}
        one = attribution(doc, {"span": span_of(CHAT, "租金涨得太快")})
        self.assertEqual((one["speaker"], one["ts"]), ("我", "2024-01-05T09:01:00"))
        # Two messages by the same speaker: speaker known, time stays the segment's.
        both = attribution(doc, {"span": [0, CHAT.index("租金涨得太快") + 3]})
        self.assertEqual(both["speaker"], "我")
        # A quoted line is someone else's words, never the replier's.
        quoted = attribution(doc, {"span": span_of(CHAT, "引用 我：我觉得")})
        self.assertIsNone(quoted["speaker"])
        # Forwarded record lines belong to the forward, not to the user.
        forwarded = attribution(doc, {"span": span_of(CHAT, "书店下个月转让")})
        self.assertEqual(forwarded["speaker"], "我(转发)")
        # Two speakers: do not guess; "mixed" is never used as a speaker.
        mixed = attribution(doc, {"span": span_of(CHAT, "太快\n[01-05 09:02] 阿木")})
        self.assertIsNone(mixed["speaker"])


if __name__ == "__main__":
    unittest.main()
