from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from app.agent import CodingAgent
from app.client import OpenAICompatibleClient
from app.tools import RepoTools, SMALL_WRITE_MAX_CHARS
from app.webui import AgentBusyError, Job, State, make_preview_handler
from http.server import ThreadingHTTPServer


class FakeFileClient:
    model = "fake-coder"

    def chat(self, messages, tools, temperature, max_tokens, on_delta=None, on_status=None, should_stop=None):
        self.last_tools = tools
        self.last_messages = messages
        text = "<!doctype html>\n<html><body><h1>OK</h1><pre>" + ("x" * 1200) + "</pre></body></html>\n"
        if on_status:
            on_status({"phase": "content", "elapsed_sec": 0.01, "idle_sec": 0.0})
        if on_delta:
            on_delta(text[:20])
            on_delta(text[20:])
        return {"content": text}, {
            "finish_reason": "stop",
            "elapsed_sec": 0.02,
            "ttft_sec": 0.01,
            "completion_tokens": 20,
            "tok_per_sec": 1000.0,
        }


class FakeAgentClient:
    model = "fake-coder"

    def __init__(self):
        self.agent_calls = 0
        self.file_calls = 0

    def chat(self, messages, tools, temperature, max_tokens, on_delta=None, on_status=None, should_stop=None):
        if not tools:
            self.file_calls += 1
            text = "<!doctype html>\n<html><body>" + ("T" * 1800) + "</body></html>\n"
            if on_delta:
                for i in range(0, len(text), 300):
                    on_delta(text[i:i+300])
            return {"content": text}, {"finish_reason": "stop", "elapsed_sec": 0.1}
        self.agent_calls += 1
        if self.agent_calls == 1:
            return {
                "content": None,
                "tool_calls": [{
                    "id": "g1", "type": "function",
                    "function": {
                        "name": "generate_file",
                        "arguments": json.dumps({"path": "game.html", "instructions": "single-file tetris"}),
                    },
                }],
            }, {"finish_reason": "tool_calls", "elapsed_sec": 0.01}
        return {"content": "완료"}, {"finish_reason": "stop", "elapsed_sec": 0.01}


class LargeFileGenerationTest(unittest.TestCase):
    def test_payload_without_tools_omits_tool_parser_fields(self):
        client = OpenAICompatibleClient("http://127.0.0.1:1/v3", "fake")
        payload = client._payload([{"role": "user", "content": "x"}], [], 0.0, 100, True)
        self.assertNotIn("tools", payload)
        self.assertNotIn("tool_choice", payload)

    def test_generate_file_uses_content_stream_and_commits(self):
        with tempfile.TemporaryDirectory() as td:
            events = []
            agent = CodingAgent(td, event=events.append)
            fake = FakeFileClient()
            agent.client = fake
            result = agent._generate_file({"path": "demo.html", "instructions": "simple html"})
            self.assertTrue(result.ok, result.output)
            self.assertEqual(fake.last_tools, [])
            self.assertIn("<h1>OK</h1>", (Path(td) / "demo.html").read_text(encoding="utf-8"))
            self.assertTrue(any(e.get("type") == "file_generation_progress" for e in events))
            self.assertTrue(any(e.get("type") == "tool_end" and e.get("ok") for e in events))

    def test_agent_roundtrip_keeps_large_body_out_of_tool_arguments(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td)
            fake = FakeAgentClient()
            agent.client = fake
            answer = agent.run("새 HTML 게임 파일을 만들어줘")
            self.assertEqual(answer, "완료")
            self.assertEqual(fake.file_calls, 1)
            self.assertTrue((Path(td) / "game.html").exists())
            # assistant tool-call history에는 본문이 아니라 짧은 instructions만 남는다.
            tool_msgs = [m for m in agent.messages if m.get("tool_calls")]
            self.assertEqual(len(tool_msgs), 1)
            args = tool_msgs[0]["tool_calls"][0]["function"]["arguments"]
            self.assertLess(len(args), 200)
            self.assertNotIn("<!doctype html>", args)

    def test_large_write_file_is_rejected_in_favor_of_generate_file(self):
        with tempfile.TemporaryDirectory() as td:
            tools = RepoTools(td)
            result = tools.tool_write_file("big.html", "x" * (SMALL_WRITE_MAX_CHARS + 1))
            self.assertFalse(result.ok)
            self.assertIn("generate_file", result.output)
            self.assertFalse((Path(td) / "big.html").exists())


class CommandPolicyTest(unittest.TestCase):
    def test_safe_validation_commands_are_allowed(self):
        with tempfile.TemporaryDirectory() as td:
            tools = RepoTools(td)
            self.assertIsNone(tools._command_policy_error("git status --short"))
            self.assertIsNone(tools._command_policy_error("python -m pytest tests -q"))

    def test_arbitrary_shell_and_outside_paths_are_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            tools = RepoTools(td)
            self.assertIsNotNone(tools._command_policy_error('python -c "open(\'x\',\'w\').write(\'1\')"'))
            self.assertIsNotNone(tools._command_policy_error("cat /tmp/secret.txt"))
            self.assertIsNotNone(tools._command_policy_error("git status && echo hacked"))

    def test_unsafe_override_is_explicit(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"LOCALCODER_ALLOW_UNSAFE_COMMANDS": "1"}):
            tools = RepoTools(td)
            self.assertIsNone(tools._command_policy_error('python -c "print(1)"'))


class AgentConcurrencyTest(unittest.TestCase):
    def _state(self, td: str) -> State:
        root = Path(td)
        with mock.patch("app.webui.STATE_PATH", root / "state.json"), \
             mock.patch("app.webui.CHAT_DIR", root / "chats"), \
             mock.patch("app.webui.METRICS_PATH", root / "metrics.json"):
            return State(root, "http://127.0.0.1:1/v3", "fake", stream=True)

    def test_running_job_blocks_second_job_and_root_change(self):
        with tempfile.TemporaryDirectory() as td:
            state = self._state(td)
            state.jobs["running"] = Job(id="running", root=td)
            with self.assertRaises(AgentBusyError):
                state.create(td, "x", "turbo")
            with self.assertRaises(AgentBusyError):
                state.set_root(td, "turbo")


class PreviewIsolationTest(unittest.TestCase):
    def test_preview_server_is_read_only_and_has_no_api(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "page.html").write_text("<h1>preview</h1>", encoding="utf-8")
            state = type("PreviewState", (), {"root": root})()
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_preview_handler(state))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                with urllib.request.urlopen(origin + "/preview/page.html", timeout=2) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn(b"preview", resp.read())
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(origin + "/api/status", timeout=2)
                self.assertEqual(cm.exception.code, 404)
                req = urllib.request.Request(origin + "/api/files/delete", data=b"{}", method="POST")
                with self.assertRaises(urllib.error.HTTPError) as cm2:
                    urllib.request.urlopen(req, timeout=2)
                self.assertEqual(cm2.exception.code, 405)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
