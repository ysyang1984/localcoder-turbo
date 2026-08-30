"""회귀 테스트: 대화에 되돌려 보내는 tool_calls의 arguments가 항상 유효한 JSON 오브젝트여야 한다.

실제 증상:
  OVMS가 되돌려받은 arguments에 json.loads를 그대로 돌리기 때문에
  ""(빈 문자열)이나 잘린 JSON이 섞이면 아래 400으로 작업 전체가 죽었다.

  Mediapipe execution failed ... Expecting value: line 1 column 1 (char 0)
"""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.agent import CodingAgent


def sse(obj):
    return f"data: {json.dumps(obj)}\n\n".encode()


def chunk(delta=None, finish=None, usage=None):
    out = {"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]}
    if usage:
        out["usage"] = usage
    return out


class ScriptedLLM(ThreadingHTTPServer):
    """미리 정해 둔 턴을 돌려주고, 받은 요청 바디를 전부 기록하는 가짜 서버."""

    daemon_threads = True

    def __init__(self, turns):
        self.turns = turns
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v3"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        with self.server.lock:
            self.server.requests.append(body)
            idx = len(self.server.requests) - 1

        turn = self.server.turns[min(idx, len(self.server.turns) - 1)]

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        for c in turn:
            self.wfile.write(sse(c))
        self.wfile.write(sse(chunk(usage={"prompt_tokens": 10, "completion_tokens": 5})))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, *a):
        pass


class ToolCallRoundTripTest(unittest.TestCase):
    def _run_agent(self, turns, prompt="테스트"):
        server = ScriptedLLM(turns)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "a.py").write_text("x = 1\n", encoding="utf-8")
                agent = CodingAgent(
                    root=tmp,
                    profile_name="turbo",
                    base_url=server.base_url,
                    model="mock",
                )
                answer = agent.run(prompt)
            return answer, server.requests
        finally:
            server.shutdown()
            server.server_close()

    @staticmethod
    def _echoed_tool_calls(request_body):
        out = []
        for m in request_body["messages"]:
            for tc in m.get("tool_calls") or []:
                out.append(tc["function"])
        return out

    def test_no_arg_tool_call_is_echoed_as_empty_object(self):
        """인자 델타가 한 번도 오지 않는 도구 호출 -> arguments는 ''가 아니라 '{}'."""
        turns = [
            # 1턴: 이름만 오고 arguments 델타가 전혀 없다 (실제 서버에서 관찰된 형태)
            [chunk({"tool_calls": [{"index": 0, "id": "c1",
                                    "function": {"name": "git_status"}}]}),
             chunk(finish="tool_calls")],
            # 2턴: 그냥 답변하고 종료
            [chunk({"content": "끝"}), chunk(finish="stop")],
        ]
        _, requests = self._run_agent(turns)

        self.assertGreaterEqual(len(requests), 2, "2턴째 요청이 있어야 한다")
        fns = self._echoed_tool_calls(requests[1])
        self.assertEqual(len(fns), 1)
        self.assertEqual(fns[0]["name"], "git_status")
        # 핵심: 빈 문자열이면 서버가 400을 낸다.
        self.assertEqual(fns[0]["arguments"], "{}")
        self.assertEqual(json.loads(fns[0]["arguments"]), {})

    def test_every_echoed_argument_is_a_json_object(self):
        """깨진 인자(빈 문자열/널/리스트/잘린 JSON)가 와도 되돌려 보낼 땐 항상 오브젝트."""
        turns = [
            [chunk({"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": "git_status", "arguments": ""}},
                {"index": 1, "id": "c2", "function": {"name": "git_diff", "arguments": "null"}},
                {"index": 2, "id": "c3", "function": {"name": "repo_tree", "arguments": "[1,2]"}},
                {"index": 3, "id": "c4", "function": {"name": "read_file",
                                                      "arguments": '{"path": "a.py"}'}},
            ]}), chunk(finish="tool_calls")],
            [chunk({"content": "끝"}), chunk(finish="stop")],
        ]
        _, requests = self._run_agent(turns)

        fns = self._echoed_tool_calls(requests[1])
        self.assertEqual(len(fns), 4)
        for fn in fns:
            parsed = json.loads(fn["arguments"])  # 여기서 터지면 서버도 터진다
            self.assertIsInstance(parsed, dict, f"{fn['name']} 인자가 오브젝트가 아님")
        self.assertEqual(json.loads(fns[3]["arguments"]), {"path": "a.py"})

    def test_truncated_tool_call_is_dropped_not_echoed(self):
        """max_tokens에 잘린 마지막 도구 호출은 실행/재전송하지 않는다."""
        turns = [
            [chunk({"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": "read_file",
                                                      "arguments": '{"path": "a.py"}'}},
                # 두 번째 호출이 잘렸다: JSON이 닫히지 않았다
                {"index": 1, "id": "c2", "function": {"name": "write_file",
                                                      "arguments": '{"path": "b.py", "content": "def f('}},
            ]}), chunk(finish="length")],
            [chunk({"content": "끝"}), chunk(finish="stop")],
        ]
        _, requests = self._run_agent(turns)

        fns = self._echoed_tool_calls(requests[1])
        self.assertEqual([f["name"] for f in fns], ["read_file"],
                         "잘린 write_file 호출은 버려져야 한다")
        self.assertEqual(json.loads(fns[0]["arguments"]), {"path": "a.py"})

    def test_truncated_plain_response_retries_instead_of_ending(self):
        """도구 호출이 통째로 잘려 나가면 조용히 끝내지 말고 더 작게 재시도시킨다."""
        turns = [
            [chunk({"content": "파일을 쓰겠습니다" * 5}), chunk(finish="length")],
            [chunk({"content": "작게 나눠 완료"}), chunk(finish="stop")],
        ]
        answer, requests = self._run_agent(turns)

        self.assertEqual(answer, "작게 나눠 완료")
        self.assertGreaterEqual(len(requests), 2)
        nudges = [
            m for m in requests[1]["messages"]
            if m["role"] == "user" and "길이 제한으로 잘렸다" in (m.get("content") or "")
        ]
        self.assertEqual(len(nudges), 1, "재시도 안내 메시지가 들어가야 한다")

    def test_deferred_second_write_does_not_echo_large_content(self):
        """두 번째 큰 쓰기는 실행 보류하고 다음 프롬프트에는 경로만 남긴다."""
        turns = [
            [chunk({"tool_calls": [
                {"index": 0, "id": "w1", "function": {
                    "name": "write_file",
                    "arguments": json.dumps({"path": "about.html", "content": "ABOUT"}),
                }},
                {"index": 1, "id": "w2", "function": {
                    "name": "write_file",
                    "arguments": json.dumps({
                        "path": "contact.html",
                        "content": "CONTACT" + ("x" * 10000),
                    }),
                }},
            ]}), chunk(finish="tool_calls")],
            [chunk({"content": "다음 파일은 다음 단계에서 진행"}), chunk(finish="stop")],
        ]
        _, requests = self._run_agent(turns)

        fns = self._echoed_tool_calls(requests[1])
        self.assertEqual(len(fns), 2)
        self.assertIn("content", json.loads(fns[0]["arguments"]))
        self.assertEqual(
            json.loads(fns[1]["arguments"]),
            {"path": "contact.html"},
        )


if __name__ == "__main__":
    unittest.main()
