import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app.agent import CodingAgent
from app.client import OpenAICompatibleClient
from app.models import OvmsController, get_spec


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
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), Handler)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/v3"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n).decode())
        with self.server.lock:
            self.server.requests.append(body)
            idx = len(self.server.requests) - 1
        turn = self.server.turns[min(idx, len(self.server.turns) - 1)]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for item in turn:
            self.wfile.write(sse(item))
            self.wfile.flush()
        self.wfile.write(sse(chunk(usage={"prompt_tokens": 12, "completion_tokens": 7})))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *args):
        pass


class Qwen38StreamTest(unittest.TestCase):
    def _server(self, turns):
        server = ScriptedServer(turns)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_reasoning_content_counts_as_real_stream(self):
        server = self._server([
            [
                chunk({"reasoning_content": "내부 판단 중"}),
                chunk({"content": "OK"}),
                chunk(finish="stop"),
            ]
        ])
        client = OpenAICompatibleClient(server.base_url, "Qwen3.8-27B")
        message, meta = client.chat(
            [{"role": "user", "content": "OK만"}], [], 0.0, 128
        )
        self.assertEqual(message["content"], "OK")
        self.assertGreater(meta["reasoning_chars"], 0)
        self.assertEqual(len(server.requests), 1, "reasoning 스트림 때문에 non-stream 재요청하면 안 됨")

    def test_qwen38_reasoning_then_write_file_tool_succeeds(self):
        server = self._server([
            [
                chunk({"reasoning_content": "파일 도구를 고른다"}),
                chunk({"tool_calls": [{
                    "index": 0,
                    "id": "w1",
                    "function": {
                        "name": "write_file",
                        "arguments": '{"path":"qwen38_smoke.txt","content":"QWEN38_OK\\n"}',
                    },
                }]}),
                chunk(finish="tool_calls"),
            ],
            [chunk({"content": "완료"}), chunk(finish="stop")],
        ])
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(
                td,
                base_url=server.base_url,
                model="Qwen3.8-27B",
                model_max_tokens=3072,
                chat_template_kwargs={"enable_thinking": False, "reasoning_effort": "low"},
            )
            answer = agent.run("qwen38_smoke.txt에 QWEN38_OK를 써")
            self.assertEqual(answer, "완료")
            self.assertEqual(
                (Path(td) / "qwen38_smoke.txt").read_text(encoding="utf-8").strip(),
                "QWEN38_OK",
            )


class ModelSwitchRaceTest(unittest.TestCase):
    def test_latest_target_is_actually_launched_after_inflight_switch(self):
        controller = OvmsController()
        coder = get_spec("coder")
        qwen38 = get_spec("qwen38")
        # 실제 증상과 동일하게 시작 시 Coder가 떠 있다.
        state = {"served": coder, "source": coder.source}
        launches = []
        results = {}

        controller.served_spec = lambda: state["served"]

        def fake_launch(spec, force):
            launches.append(spec.id)
            # 첫 전환이 gate를 점유한 사이 두 번째 요청이 들어오게 한다.
            time.sleep(0.10)
            state["source"] = spec.source
            state["served"] = spec

        controller._launch = fake_launch

        def run(name, target):
            results[name] = controller.ensure(target, timeout=3)

        with patch("app.models.ovms_runtime_ready", return_value=True), \
             patch("app.models.ovms_source_from_cmdline", side_effect=lambda: state["source"]), \
             patch("app.models.probe_model_inference", return_value=(True, "OK")):
            t1 = threading.Thread(target=run, args=("first", "qwen38"))
            t1.start()
            time.sleep(0.02)
            t2 = threading.Thread(target=run, args=("latest", "coder"))
            t2.start()
            t1.join(3)
            t2.join(3)

        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        self.assertEqual(launches, ["qwen38", "coder"])
        self.assertEqual(state["served"].id, "coder")
        self.assertFalse(results["first"]["current"], "오래된 전환이 최신 상태가 되면 안 됨")
        self.assertTrue(results["latest"]["current"])
        status = controller.status_payload()
        self.assertEqual(status["target_id"], "coder")
        self.assertEqual(status["loaded_id"], "coder")


if __name__ == "__main__":
    unittest.main()


class PrefillBudgetTest(unittest.TestCase):
    """프리필 대기 시간은 프롬프트 길이에 비례해야 한다.

    실측(Arc 140V, Qwen3-Coder-30B-A3B INT4): 80,000자 참조를 붙이면
    첫 토큰까지 97.4초가 걸린다. 고정 90초 소켓 타임아웃으로 재면
    정상 프리필이 LLMStalledError 로 잘려 나간다.
    """

    def _client(self, **kw):
        return OpenAICompatibleClient("http://127.0.0.1:1", "m", **kw)

    def _msgs(self, n):
        return [{"role": "user", "content": "x" * n}]

    def test_small_prompt_keeps_default_budget(self):
        c = self._client(timeout=90, idle_timeout=90)
        self.assertEqual(c._prefill_budget(self._msgs(0)), 90.0)

    def test_budget_grows_with_prompt(self):
        c = self._client(timeout=90, idle_timeout=90)
        small = c._prefill_budget(self._msgs(2_000))
        big = c._prefill_budget(self._msgs(80_000))
        self.assertGreater(big, small)
        # 실측 97.4초에 넉넉한 여유가 있어야 한다.
        self.assertGreater(big, 97.4 * 1.5)

    def test_budget_never_below_configured_timeouts(self):
        c = self._client(timeout=30, idle_timeout=120)
        self.assertGreaterEqual(c._prefill_budget(self._msgs(0)), 120.0)

    def test_prompt_chars_counts_all_shapes(self):
        c = self._client()
        msgs = [
            {"role": "user", "content": "abc"},
            {"role": "user", "content": [{"type": "text", "text": "de"}]},
            {"role": "assistant", "content": None,
             "tool_calls": [{"function": {"name": "f", "arguments": "12345"}}]},
        ]
        self.assertEqual(c._prompt_chars(msgs), 3 + 2 + 5)


class ToolCallBudgetTest(unittest.TestCase):
    """도구 호출 인자 생성 구간의 침묵은 정상이다.

    실측(OVMS 2026.3 + tool_parser qwen3coder): write_file 로 200줄짜리
    HTML 을 쓰게 하면 도구 델타 1개(5.3초) 뒤 310초 동안 SSE 가 한 줄도
    오지 않고 완료된다. 파서가 인자를 전부 버퍼링하기 때문이다.
    고정 idle 90초로 재면 큰 파일 쓰기가 항상 LLMStalledError 가 된다.
    """

    def _client(self, **kw):
        return OpenAICompatibleClient("http://127.0.0.1:1", "m", **kw)

    def test_tool_budget_covers_measured_stall(self):
        c = self._client(idle_timeout=90)
        # turbo 프로필의 max_tokens
        self.assertGreater(c._tool_budget(2048), 310.0)

    def test_tool_budget_scales_with_max_tokens(self):
        c = self._client(idle_timeout=90)
        self.assertGreater(c._tool_budget(4096), c._tool_budget(2048))

    def test_tool_budget_never_below_idle_timeout(self):
        c = self._client(idle_timeout=120)
        self.assertGreaterEqual(c._tool_budget(0), 120.0)
