import tempfile
import unittest
from pathlib import Path

from app.chat import ChatStore, llm_history_from_turns, transcript_from_events


class TranscriptTest(unittest.TestCase):
    def test_user_and_streamed_answer(self):
        items = transcript_from_events(
            [
                {"type": "llm_delta", "text": "안녕"},
                {"type": "llm_delta", "text": "하세요"},
                {"type": "agent_end", "answer": "안녕하세요"},
            ],
            "hi",
            "Coder · 빠름",
        )
        self.assertEqual(items[0], {"type": "user", "text": "hi"})
        ai = [i for i in items if i["type"] == "ai"]
        self.assertEqual(len(ai), 1)
        self.assertIn("안녕", ai[0]["text"])
        self.assertEqual(ai[0]["who"], "Coder · 빠름")

    def test_tools_are_grouped(self):
        items = transcript_from_events(
            [
                {"type": "tool_start", "tool": "read_file", "args": {"path": "a.py"}},
                {"type": "tool_end", "tool": "read_file", "ok": True},
                {"type": "llm_delta", "text": "고쳤습니다"},
                {"type": "agent_end", "answer": "고쳤습니다"},
            ],
            "고쳐",
            "Coder · 빠름",
        )
        kinds = [i["type"] for i in items]
        self.assertEqual(kinds, ["user", "steps", "ai"])
        self.assertEqual(items[1]["steps"][0]["name"], "read_file")
        self.assertEqual(items[1]["steps"][0]["icon"], "✓")


class ChatStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ChatStore(self.tmp.name)
        self.root = Path(self.tmp.name) / "proj"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_and_history(self):
        self.store.append_turn(
            self.root, "하나", "답1",
            [{"type": "user", "text": "하나"}, {"type": "ai", "text": "답1", "who": "모델"}],
            model="coder",
        )
        self.store.append_turn(
            self.root, "둘", "답2",
            [{"type": "user", "text": "둘"}, {"type": "ai", "text": "답2", "who": "모델"}],
            model="coder",
        )
        snap = self.store.snapshot(self.root)
        self.assertEqual(len(snap["items"]), 4)
        hist = self.store.history(self.root)
        self.assertEqual(
            hist,
            [
                {"role": "user", "content": "하나"},
                {"role": "assistant", "content": "답1"},
                {"role": "user", "content": "둘"},
                {"role": "assistant", "content": "답2"},
            ],
        )

        again = ChatStore(self.tmp.name)
        self.assertEqual(len(again.snapshot(self.root)["items"]), 4)

    def test_clear(self):
        self.store.append_turn(self.root, "x", "y", [{"type": "user", "text": "x"}])
        self.store.clear(self.root)
        self.assertEqual(self.store.snapshot(self.root)["items"], [])
        self.assertEqual(self.store.history(self.root), [])

    def test_history_caps_turns(self):
        turns = [{"prompt": f"p{i}", "answer": f"a{i}"} for i in range(20)]
        hist = llm_history_from_turns(turns)
        self.assertEqual(len(hist), 16)  # 8 turns * 2
        self.assertEqual(hist[0]["content"], "p12")


if __name__ == "__main__":
    unittest.main()
