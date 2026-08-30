from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from app.client import LLMCancelled, OpenAICompatibleClient
from app.files import FileConflictError, read_file, write_file
from app.tools import RepoTools
from app.webui import State


class OptimisticLockingTest(unittest.TestCase):
    def test_stale_editor_revision_is_rejected_and_force_is_explicit(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "index.html"
            target.write_text("old\n", encoding="utf-8")
            opened = read_file(root, "index.html")

            target.write_text("agent-change\n", encoding="utf-8")
            with self.assertRaises(FileConflictError):
                write_file(
                    root, "index.html", "user-change\n",
                    expected_revision=opened["revision"],
                )
            self.assertEqual(target.read_text(encoding="utf-8"), "agent-change\n")

            saved = write_file(
                root, "index.html", "user-change\n",
                expected_revision=opened["revision"], force=True,
            )
            self.assertIn("revision", saved)
            self.assertEqual(target.read_text(encoding="utf-8"), "user-change\n")


class WorkspaceIsolationTest(unittest.TestCase):
    def _state(self, base: Path, default_root: Path) -> State:
        with mock.patch("app.webui.STATE_PATH", base / "state.json"), \
             mock.patch("app.webui.CHAT_DIR", base / "chats"), \
             mock.patch("app.webui.METRICS_PATH", base / "metrics.json"):
            return State(default_root, "http://127.0.0.1:1/v3", "fake", stream=True)

    def test_browser_workspaces_keep_independent_roots(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            a = base / "a"; b = base / "b"
            a.mkdir(); b.mkdir()
            state = self._state(base, a)
            state.set_root(str(a), "turbo", "tab-a")
            state.set_root(str(b), "turbo", "tab-b")
            self.assertEqual(state.workspace_root("tab-a"), a.resolve())
            self.assertEqual(state.workspace_root("tab-b"), b.resolve())
            self.assertNotEqual(state.workspace_root("tab-a"), state.workspace_root("tab-b"))

    def test_first_access_pins_workspace_before_other_tab_changes_root(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            a = base / "a"; b = base / "b"
            a.mkdir(); b.mkdir()
            state = self._state(base, a)
            self.assertEqual(state.workspace_root("tab-a"), a.resolve())
            state.set_root(str(b), "turbo", "tab-b")
            self.assertEqual(state.workspace_root("tab-a"), a.resolve())
            self.assertEqual(state.workspace_root("tab-b"), b.resolve())

    def test_invalid_workspace_id_falls_back_to_default_key(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td); a = base / "a"; a.mkdir()
            state = self._state(base, a)
            self.assertEqual(state.normalize_workspace_id("../../evil"), "default")


class ToolRoleSeparationTest(unittest.TestCase):
    def test_schema_exposes_create_and_rewrite_not_legacy_write(self):
        with tempfile.TemporaryDirectory() as td:
            tools = RepoTools(td)
            names = [x["function"]["name"] for x in tools.tool_specs()]
            self.assertIn("create_file", names)
            self.assertIn("rewrite_file", names)
            self.assertIn("generate_file", names)
            self.assertNotIn("write_file", names)

    def test_rewrite_requires_read_and_reason(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.txt").write_text("original\n", encoding="utf-8")
            tools = RepoTools(root)
            blocked = tools.tool_rewrite_file("a.txt", "new\n", "전체 구조 교체")
            self.assertFalse(blocked.ok)
            tools.tool_read_file("a.txt", 1, 20)
            short_reason = tools.tool_rewrite_file("a.txt", "new\n", "짧음")
            self.assertFalse(short_reason.ok)
            ok = tools.tool_rewrite_file("a.txt", "new\n", "파일 전체 포맷을 의도적으로 교체")
            self.assertTrue(ok.ok)

    def test_create_refuses_existing_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.txt").write_text("x", encoding="utf-8")
            tools = RepoTools(root)
            self.assertFalse(tools.tool_create_file("a.txt", "y").ok)


class HTTPFallbackPolicyTest(unittest.TestCase):
    def test_generic_http_400_is_not_stream_unsupported(self):
        self.assertFalse(OpenAICompatibleClient._stream_http_is_unsupported(400, '{"error":"invalid tool arguments"}'))
        self.assertTrue(OpenAICompatibleClient._stream_http_is_unsupported(400, "stream is not supported"))
        self.assertTrue(OpenAICompatibleClient._stream_http_is_unsupported(405, "method not allowed"))

    def test_nonstream_cancel_returns_quickly_with_real_socket(self):
        class SlowHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                time.sleep(3.0)
                body = b'{"choices":[{"message":{"content":"late"},"finish_reason":"stop"}]}'
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body)
                except OSError:
                    pass
            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stop = threading.Event()
        client = OpenAICompatibleClient(
            f"http://127.0.0.1:{server.server_address[1]}/v3",
            "fake", stream=False, hard_timeout=10,
        )
        timer = threading.Timer(0.2, stop.set); timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(LLMCancelled):
                client.chat([{"role": "user", "content": "x"}], [], 0.0, 64, should_stop=stop.is_set)
            self.assertLess(time.monotonic() - started, 1.5)
        finally:
            server.shutdown(); server.server_close()


if __name__ == "__main__":
    unittest.main()
