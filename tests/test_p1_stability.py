import json
import os
import shlex
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app.agent import CodingAgent
from app.chat import llm_history_from_turns
from app.client import LLMCancelled, OpenAICompatibleClient
from app.context import build as build_context
from app.models import ModelSwitchCancelled, OvmsController, get_spec
from app.tools import RepoTools, ToolResult


def sse(obj):
    return f"data: {json.dumps(obj)}\n\n".encode()


def chunk(delta=None, finish=None, usage=None):
    out = {"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}
    if usage:
        out["usage"] = usage
    return out


class ScriptedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, turns):
        self.turns = turns
        self.requests = []
        self.req_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), Handler)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/v3"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n).decode())
        with self.server.req_lock:
            self.server.requests.append(body)
            idx = len(self.server.requests) - 1
        turn = self.server.turns[min(idx, len(self.server.turns) - 1)]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for item in turn:
            self.wfile.write(sse(item))
            self.wfile.flush()
        self.wfile.write(sse(chunk(usage={"prompt_tokens": 20, "completion_tokens": 8})))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *args):
        pass


def tool_call(call_id, name, args):
    return chunk({
        "tool_calls": [{
            "index": 0,
            "id": call_id,
            "function": {"name": name, "arguments": json.dumps(args)},
        }]
    })


class ModelGenerationTest(unittest.TestCase):
    def test_qwen38_has_separate_sampling_policy(self):
        q = get_spec("qwen38")
        c = get_spec("coder")
        self.assertNotEqual(q.generation_kwargs, c.generation_kwargs)
        self.assertEqual(q.max_tokens, 1536)
        self.assertEqual(q.recovery_max_tokens, 2048)
        self.assertEqual(q.history_turns, 3)
        self.assertEqual(q.history_chars, 10000)
        self.assertLess(q.ref_context_chars, c.ref_context_chars)

        client = OpenAICompatibleClient(
            "http://127.0.0.1:1/v3",
            q.api_name,
            generation_kwargs=q.generation_kwargs,
        )
        payload = client._payload([], [], 0.05, q.max_tokens, False)
        self.assertEqual(payload["temperature"], 0.70)
        self.assertEqual(payload["top_p"], 0.80)
        self.assertEqual(payload["presence_penalty"], 1.20)


class ContextBudgetTest(unittest.TestCase):
    def test_history_uses_latest_turns_and_char_budget(self):
        turns = [
            {"prompt": f"P{i}-" + ("p" * 4000), "answer": f"A{i}-" + ("a" * 4000)}
            for i in range(10)
        ]
        hist = llm_history_from_turns(turns, max_turns=4, max_chars=14000)
        self.assertLessEqual(len(hist), 8)
        self.assertLessEqual(sum(len(m["content"]) for m in hist), 14000)
        self.assertTrue(any("P9-" in m["content"] for m in hist))

    def test_reference_context_accepts_model_specific_budget(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.py").write_text("x" * 20000, encoding="utf-8")
            built = build_context(
                root,
                [{"path": "a.py", "kind": "file"}],
                max_total_chars=5000,
                max_ref_chars=4500,
            )
            self.assertTrue(built["used"])
            self.assertLess(len(built["text"]), 6500)
            self.assertIn("길이 제한", built["text"])


class WorkChunkPolicyTest(unittest.TestCase):
    def test_profile_policy_is_injected_before_first_model_call(self):
        with tempfile.TemporaryDirectory() as td:
            turbo = CodingAgent(td, profile_name="turbo")
            deep = CodingAgent(td, profile_name="deep")

            turbo_prompt = turbo.messages[0]["content"]
            deep_prompt = deep.messages[0]["content"]
            self.assertIn("generate_file/create_file/rewrite_file/write_pptx는 한 응답에 하나", turbo_prompt)
            self.assertIn("최대 2개", turbo_prompt)
            self.assertIn("최대 4개", deep_prompt)

    def test_multiple_large_writes_are_split_and_deferred_call_is_retryable(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td, profile_name="turbo")
            second = {"path": "contact.html", "content": "CONTACT\n"}
            parsed = [
                ("w1", "write_file", {"path": "about.html", "content": "ABOUT\n"}),
                ("w2", "write_file", second),
            ]

            results, _ = agent._execute_tools(parsed)
            self.assertTrue(results[0].ok)
            self.assertFalse(results[1].ok)
            self.assertIn("chunk deferred", results[1].output)
            self.assertTrue(Path(td, "about.html").exists())
            self.assertFalse(Path(td, "contact.html").exists())

            retried, _ = agent._execute_tools([("w2-retry", "write_file", second)])
            self.assertTrue(retried[0].ok, "보류 호출은 중복으로 기록되면 안 됨")
            self.assertEqual(Path(td, "contact.html").read_text(encoding="utf-8"), "CONTACT\n")

    def test_turbo_allows_two_short_replacements_and_defers_third(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ("a.txt", "b.txt", "c.txt"):
                (root / name).write_text("OLD", encoding="utf-8")
            agent = CodingAgent(td, profile_name="turbo")
            parsed = [
                (
                    f"r{idx}",
                    "replace_text",
                    {"path": name, "old_text": "OLD", "new_text": "NEW"},
                )
                for idx, name in enumerate(("a.txt", "b.txt", "c.txt"), 1)
            ]

            results, _ = agent._execute_tools(parsed)
            self.assertEqual([r.ok for r in results], [True, True, False])
            self.assertEqual((root / "a.txt").read_text(encoding="utf-8"), "NEW")
            self.assertEqual((root / "b.txt").read_text(encoding="utf-8"), "NEW")
            self.assertEqual((root / "c.txt").read_text(encoding="utf-8"), "OLD")

    def test_first_truncation_keeps_token_limit_then_repeated_truncation_grows(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td, profile_name="turbo", model_max_tokens=2048)
            self.assertEqual(agent._next_recovery_tokens(2048, 1), 2048)
            self.assertEqual(agent._next_recovery_tokens(2048, 2), 3072)

    def test_deferred_large_write_is_compacted_in_conversation_history(self):
        huge = {"path": "contact.html", "content": "x" * 10000}
        compact = CodingAgent._history_tool_args(1, "write_file", huge, {0})
        self.assertEqual(compact, {"path": "contact.html"})
        self.assertNotIn("content", compact)


class DuplicateToolGuardTest(unittest.TestCase):
    def _server(self, turns):
        server = ScriptedServer(turns)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_read_only_duplicate_uses_agent_cache_and_loop_breaker(self):
        same = {"path": "", "depth": 2, "max_entries": 100}
        server = self._server([
            [tool_call("t1", "repo_tree", same), chunk(finish="tool_calls")],
            [tool_call("t2", "repo_tree", same), chunk(finish="tool_calls")],
            [tool_call("t3", "repo_tree", same), chunk(finish="tool_calls")],
            [chunk({"content": "완료"}), chunk(finish="stop")],
        ])
        events = []
        with tempfile.TemporaryDirectory() as td:
            Path(td, "a.py").write_text("x=1\n", encoding="utf-8")
            agent = CodingAgent(td, base_url=server.base_url, event=events.append)
            original = agent.tools.tool_repo_tree
            with patch.object(agent.tools, "tool_repo_tree", wraps=original) as mocked:
                answer = agent.run("구조 확인")
            self.assertEqual(answer, "완료")
            self.assertEqual(mocked.call_count, 1, "동일 repo_tree를 실제로 반복 실행하면 안 됨")
            self.assertTrue(any(e.get("type") == "warning" and "캐시" in e.get("message", "") for e in events))
            self.assertTrue(any(e.get("type") == "warning" and "반복 Tool" in e.get("message", "") for e in events))

    def test_agent_state_tracks_modified_file(self):
        server = self._server([
            [tool_call("w1", "write_file", {"path": "p1.txt", "content": "P1_OK\n"}), chunk(finish="tool_calls")],
            [chunk({"content": "완료"}), chunk(finish="stop")],
        ])
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td, base_url=server.base_url)
            self.assertEqual(agent.run("p1.txt 생성"), "완료")
            snap = agent.state.snapshot()
            self.assertIn("p1.txt", snap["files_modified"])
            self.assertIn("write_file", snap["completed_steps"])
            self.assertEqual(Path(td, "p1.txt").read_text(encoding="utf-8").strip(), "P1_OK")


class CancelTest(unittest.TestCase):
    def test_non_stream_llm_cancel_returns_without_waiting_for_worker(self):
        stop = threading.Event()
        client = OpenAICompatibleClient(
            "http://127.0.0.1:1/v3",
            "fake",
            stream=False,
            hard_timeout=10,
        )

        def slow_post(*args, **kwargs):
            time.sleep(5)
            return {"choices": [{"message": {"content": "late"}, "finish_reason": "stop"}]}

        client._post = slow_post
        timer = threading.Timer(0.25, stop.set)
        timer.start()
        started = time.monotonic()
        with self.assertRaises(LLMCancelled):
            client.chat([{"role": "user", "content": "x"}], [], 0.0, 64, should_stop=stop.is_set)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_run_command_kills_process_tree_on_cancel(self):
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as td:
            tools = RepoTools(td, should_stop=stop.is_set)
            slow_test = Path(td) / "test_sleep_cancel.py"
            slow_test.write_text(
                "import time\ndef test_sleep():\n    time.sleep(10)\n",
                encoding="utf-8",
            )
            exe = str(Path(sys.executable))
            if sys.platform.startswith("win"):
                # PowerShell에서 따옴표로 감싼 exe 경로는 호출 연산자 &가 필요하다.
                cmd = f'& "{exe}" -m pytest test_sleep_cancel.py -q'
            else:
                cmd = f'{shlex.quote(exe)} -m pytest test_sleep_cancel.py -q'
            box = {}

            def runner():
                box["result"] = tools.tool_run_command(cmd, timeout=20)

            # 이 테스트의 목적은 command allowlist가 아니라 프로세스 트리 취소다.
            # PowerShell의 &가 정책에 의해 거부되지 않도록 테스트에서만 명시 해제한다.
            with patch.dict(os.environ, {"LOCALCODER_ALLOW_UNSAFE_COMMANDS": "1"}):
                t = threading.Thread(target=runner)
                t.start()
                time.sleep(0.30)
                stop.set()
                t.join(3)
            self.assertFalse(t.is_alive(), "cancel 후 명령 프로세스가 계속 살아 있으면 안 됨")
            self.assertFalse(box["result"].ok)
            self.assertIn("cancelled", box["result"].output)

    def test_model_switch_gate_wait_can_be_cancelled(self):
        controller = OvmsController()
        controller.served_spec = lambda: get_spec("coder")
        controller._ensure_gate.acquire()
        stop = threading.Event()
        timer = threading.Timer(0.25, stop.set)
        timer.start()
        try:
            started = time.monotonic()
            with patch("app.models.ovms_runtime_ready", return_value=True):
                with self.assertRaises(ModelSwitchCancelled):
                    controller.ensure("qwen38", timeout=10, should_stop=stop.is_set)
            self.assertLess(time.monotonic() - started, 1.5)
            status = controller.status_payload()
            self.assertFalse(status["switching"])
            self.assertIn("취소", status["message"])
        finally:
            controller._ensure_gate.release()


class AgentStateUnitTest(unittest.TestCase):
    def test_test_command_is_recorded(self):
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td)
            agent._record_tool_state(
                "run_command",
                {"command": "python -m pytest tests/test_x.py"},
                ToolResult(True, "ok"),
            )
            self.assertEqual(agent.state.tests_executed, ["python -m pytest tests/test_x.py"])


if __name__ == "__main__":
    unittest.main()
