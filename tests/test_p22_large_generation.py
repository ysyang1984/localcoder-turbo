from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from app.agent import CodingAgent
from app.client import OpenAICompatibleClient, StreamUnsupported, LLMHardTimeout
from app.tools import ToolResult


class ContinuationClient:
    model = "fake-coder"

    def __init__(self):
        self.calls = 0

    def chat_stream_required(self, messages, tools, temperature, max_tokens, on_delta=None, on_status=None, should_stop=None):
        self.calls += 1
        if self.calls == 1:
            text = "<html><body>" + ("A" * 1200)
            if on_delta:
                on_delta(text)
            return {"content": text}, {"finish_reason": "length", "elapsed_sec": 0.01}
        text = ("B" * 800) + "</body></html>"
        if on_delta:
            on_delta(text)
        return {"content": text}, {"finish_reason": "stop", "elapsed_sec": 0.01}




class TimeoutThenContinueClient:
    model = "fake-coder"

    def __init__(self):
        self.calls = 0
        self.max_tokens_seen = []

    def chat_stream_required(self, messages, tools, temperature, max_tokens, on_delta=None, on_status=None, should_stop=None):
        self.calls += 1
        self.max_tokens_seen.append(max_tokens)
        if self.calls == 1:
            partial = "<html><body><main>" + ("X" * 1400)
            if on_delta:
                on_delta(partial)
            raise LLMHardTimeout("synthetic chunk timeout")
        tail = ("Y" * 500) + "</main></body></html>"
        if on_delta:
            on_delta(tail)
        return {"content": tail}, {"finish_reason": "stop", "elapsed_sec": 0.01}


class CaptureChunkClient:
    model = "fake-coder"

    def __init__(self):
        self.max_tokens_seen = []

    def chat_stream_required(self, messages, tools, temperature, max_tokens, on_delta=None, on_status=None, should_stop=None):
        self.max_tokens_seen.append(max_tokens)
        text = "<html>ok</html>"
        if on_delta:
            on_delta(text)
        return {"content": text}, {"finish_reason": "stop", "elapsed_sec": 0.01}


class RetryClient:
    model = "fake-coder"


class FakeResponse:
    def __init__(self, lines):
        self.lines = lines
        self.headers = {"Content-Type": "text/event-stream"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self.lines)

    def close(self):
        pass


class LargeGenerationRegressionTest(unittest.TestCase):
    def test_generate_file_continues_after_length_instead_of_restarting(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td)
            client = ContinuationClient()
            agent.client = client
            result = agent._generate_file({"path": "dashboard.html", "instructions": "large dashboard"})
            self.assertTrue(result.ok, result.output)
            self.assertEqual(client.calls, 2)
            content = (Path(td) / "dashboard.html").read_text(encoding="utf-8")
            self.assertTrue(content.startswith("<html><body>"))
            self.assertTrue(content.endswith("</body></html>"))
            self.assertIn("A" * 100, content)
            self.assertIn("B" * 100, content)

    def test_generate_file_uses_small_chunks_even_when_recovery_limit_is_8192(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td, recovery_max_tokens=8192)
            client = CaptureChunkClient()
            agent.client = client
            result = agent._generate_file({"path": "dashboard.html", "instructions": "large dashboard"})
            self.assertTrue(result.ok, result.output)
            self.assertEqual(client.max_tokens_seen, [agent.FILE_GENERATION_CHUNK_TOKENS])
            self.assertLessEqual(client.max_tokens_seen[0], 1280)

    def test_generate_file_salvages_streamed_text_after_chunk_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td, recovery_max_tokens=8192)
            client = TimeoutThenContinueClient()
            agent.client = client
            result = agent._generate_file({"path": "dashboard.html", "instructions": "large dashboard"})
            self.assertTrue(result.ok, result.output)
            self.assertEqual(client.calls, 2)
            self.assertTrue(all(x <= 1280 for x in client.max_tokens_seen))
            content = (Path(td) / "dashboard.html").read_text(encoding="utf-8")
            self.assertTrue(content.startswith("<html><body><main>"))
            self.assertTrue(content.endswith("</main></body></html>"))
            self.assertIn("X" * 100, content)
            self.assertIn("Y" * 100, content)

    def test_failed_generate_file_same_signature_gets_one_real_retry(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td)
            calls = []

            def fake_generate(args):
                calls.append(dict(args))
                if len(calls) == 1:
                    return ToolResult(False, "temporary generation failure")
                return ToolResult(True, "생성 완료: dashboard.html")

            agent._generate_file = fake_generate  # type: ignore[method-assign]
            parsed = [("x1", "generate_file", {"path": "dashboard.html", "instructions": "dashboard"})]
            first, _ = agent._execute_tools(parsed)
            second, _ = agent._execute_tools(parsed)
            third, _ = agent._execute_tools(parsed)

            self.assertFalse(first[0].ok)
            self.assertTrue(second[0].ok)
            self.assertTrue(third[0].ok)
            self.assertEqual(len(calls), 2)
            self.assertIn("idempotent", third[0].output)

    def test_terminal_generate_failure_is_not_restarted_from_zero(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td)
            calls = []

            def fake_generate(args):
                calls.append(dict(args))
                return ToolResult(False, "파일 생성 총 시간이 900초를 초과했습니다.")

            agent._generate_file = fake_generate  # type: ignore[method-assign]
            parsed = [("x1", "generate_file", {"path": "dashboard.html", "instructions": "dashboard"})]
            first, _ = agent._execute_tools(parsed)
            second, _ = agent._execute_tools(parsed)
            self.assertFalse(first[0].ok)
            self.assertFalse(second[0].ok)
            self.assertEqual(len(calls), 1)
            self.assertIn("처음부터 재실행하지 않습니다", second[0].output)

    def test_tools_empty_stream_does_not_use_long_tool_socket_budget(self):
        client = OpenAICompatibleClient(
            "http://127.0.0.1:8000/v3",
            "fake",
            timeout=90,
            idle_timeout=90,
            hard_timeout=180,
        )
        captured = {}
        chunk = {
            "choices": [{"delta": {"content": "ok"}, "finish_reason": None}],
        }
        lines = [
            ("data: " + json.dumps(chunk) + "\n").encode(),
            b"data: [DONE]\n",
        ]

        def fake_urlopen(req, timeout):
            captured["timeout"] = timeout
            return FakeResponse(lines)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            msg, meta = client._chat_stream(
                [{"role": "user", "content": "make file"}],
                [],
                0.0,
                8192,
                None,
                None,
                None,
            )
        self.assertEqual(msg["content"], "ok")
        self.assertLessEqual(captured["timeout"], 91)
        self.assertGreater(client._tool_budget(8192), 1000)

    def test_stream_required_never_silently_falls_back(self):
        client = OpenAICompatibleClient("http://127.0.0.1:8000/v3", "fake")
        with mock.patch.object(client, "_chat_stream", side_effect=StreamUnsupported("no sse")):
            with self.assertRaises(StreamUnsupported):
                client.chat_stream_required(
                    [{"role": "user", "content": "x"}],
                    [],
                    0.0,
                    100,
                )


if __name__ == "__main__":
    unittest.main()
