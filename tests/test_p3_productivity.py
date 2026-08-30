from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app.agent import CodingAgent
from app.autocomplete import CompletionRequest, complete
from app.checkpoints import create_checkpoint, list_checkpoints, rollback_checkpoint
from app.test_selector import suggest_tests


class _FakeCompletionClient:
    def __init__(self, *args, **kwargs):
        self.chat_template_kwargs = {}

    def chat_stream_required(self, **kwargs):
        return ({"content": "```python\nreturn value + 1\n```"}, {"completion_tokens": 5, "elapsed_sec": .1})


class AutocompleteTest(unittest.TestCase):
    def test_completion_is_code_only_and_path_is_guarded(self):
        with tempfile.TemporaryDirectory() as td, patch("app.autocomplete.OpenAICompatibleClient", _FakeCompletionClient):
            root = Path(td)
            (root / "a.py").write_text("def f(value):\n    ", encoding="utf-8")
            out = complete(
                root,
                CompletionRequest("a.py", "def f(value):\n    ", "", "python"),
                base_url="http://127.0.0.1:8000/v3",
                model="fake",
            )
            self.assertEqual(out["text"], "return value + 1")
            with self.assertRaises(ValueError):
                complete(root, CompletionRequest("../x.py", "x", ""), base_url="x", model="x")


class PlanModeTest(unittest.TestCase):
    def test_plan_mode_blocks_mutation_even_if_model_calls_write_tool(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "a.txt"
            f.write_text("original", encoding="utf-8")
            agent = CodingAgent(root, plan_only=True)
            replies = iter([
                ({"tool_calls": [{"id": "1", "function": {"name": "replace_text", "arguments": '{"path":"a.txt","old_text":"original","new_text":"changed"}'}}]}, {"finish_reason": "tool_calls"}),
                ({"content": "1. a.txt를 확인한다. 2. 필요한 경우 수정한다."}, {"finish_reason": "stop"}),
            ])

            def fake_chat(**kwargs):
                message, meta = next(replies)
                meta = {"elapsed_sec": 0.01, **meta}
                return message, meta

            agent.client.chat = fake_chat
            answer = agent.run("a.txt를 changed로 수정해줘")
            self.assertIn("a.txt", answer)
            self.assertEqual(f.read_text(encoding="utf-8"), "original")
            self.assertEqual(agent.state.intent, "plan")


class GitCheckpointTest(unittest.TestCase):
    def _git(self, root: Path, *args: str) -> str:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
        return p.stdout.strip()

    def test_checkpoint_restores_tracked_and_removes_new_untracked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._git(root, "init")
            self._git(root, "config", "user.email", "test@example.com")
            self._git(root, "config", "user.name", "Test")
            (root / "a.txt").write_text("base", encoding="utf-8")
            self._git(root, "add", "a.txt")
            self._git(root, "commit", "-m", "base")
            (root / "a.txt").write_text("checkpoint", encoding="utf-8")
            (root / "u.txt").write_text("keep", encoding="utf-8")
            cp = create_checkpoint(root, "before-agent")
            self.assertTrue(list_checkpoints(root))

            (root / "a.txt").write_text("later", encoding="utf-8")
            (root / "u.txt").write_text("changed", encoding="utf-8")
            (root / "new.txt").write_text("remove", encoding="utf-8")
            rollback_checkpoint(root, cp["id"])
            self.assertEqual((root / "a.txt").read_text(encoding="utf-8"), "checkpoint")
            self.assertEqual((root / "u.txt").read_text(encoding="utf-8"), "keep")
            self.assertFalse((root / "new.txt").exists())


class TestSelectorTest(unittest.TestCase):
    def test_python_prefers_matching_test(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app").mkdir(); (root / "tests").mkdir()
            (root / "app" / "foo.py").write_text("x=1", encoding="utf-8")
            (root / "tests" / "test_foo.py").write_text("def test_x(): pass", encoding="utf-8")
            items = suggest_tests(root, ["app/foo.py"])
            self.assertTrue(items)
            self.assertIn("pytest", items[0]["command"])
            self.assertIn("tests/test_foo.py", items[0]["command"])

    def test_changed_test_file_is_selected_directly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "tests").mkdir()
            (root / "tests" / "test_api.py").write_text("def test_x(): pass", encoding="utf-8")
            items = suggest_tests(root, ["tests/test_api.py"])
            self.assertIn("tests/test_api.py", items[0]["command"])

    def test_javascript_reads_package_scripts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "package.json").write_text('{"scripts":{"test":"vitest"}}', encoding="utf-8")
            items = suggest_tests(root, ["src/a.ts"])
            self.assertEqual(items[0]["command"], "npm test")


class P3UiStaticTest(unittest.TestCase):
    def test_ui_has_p3_controls(self):
        base = Path(__file__).resolve().parents[1] / "app" / "ui"
        html = (base / "index.html").read_text(encoding="utf-8")
        js = (base / "p3features.js").read_text(encoding="utf-8")
        self.assertIn('/ui/codemirror_editor.js?v=1.9.0', html)
        self.assertIn('code.showGhost', js)
        self.assertIn('id="planBtn"', html)
        self.assertIn('id="applyPlanBtn"', html)
        self.assertIn('id="sbCheckpoint"', html)
        self.assertIn("/api/autocomplete", js)
        self.assertIn("/api/git/checkpoints", js)
        self.assertIn('e.key === "Tab"', js)
        self.assertIn("manual: !!force", js)
        self.assertIn("lastPlan.refs", js)


if __name__ == "__main__":
    unittest.main()
