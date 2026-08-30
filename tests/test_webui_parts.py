"""웹 UI 폴더 탐색과 스트리밍 클라이언트에 대한 테스트."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.client import OpenAICompatibleClient, StreamUnsupported
from app.fsbrowse import WebUIState, browse, describe, validate_root


class FsBrowseTest(unittest.TestCase):
    def test_browse_lists_subdirs_and_marks_projects(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "plain").mkdir()
            (base / "proj").mkdir()
            (base / "proj" / "package.json").write_text("{}", encoding="utf-8")
            (base / ".hidden").mkdir()
            (base / "a_file.txt").write_text("x", encoding="utf-8")

            result = browse(str(base))
            names = [e["name"] for e in result["entries"]]

            self.assertIn("plain", names)
            self.assertIn("proj", names)
            self.assertNotIn(".hidden", names)  # 기본적으로 숨김 폴더는 제외
            self.assertNotIn("a_file.txt", names)  # 파일은 제외

            by_name = {e["name"]: e for e in result["entries"]}
            self.assertTrue(by_name["proj"]["is_project"])
            self.assertEqual(by_name["proj"]["marker"], "package.json")
            self.assertFalse(by_name["plain"]["is_project"])

    def test_browse_show_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".hidden").mkdir()
            names = [e["name"] for e in browse(tmp, show_hidden=True)["entries"]]
            self.assertIn(".hidden", names)

    def test_browse_root_returns_drives(self):
        result = browse("")
        self.assertTrue(result["drives"])
        self.assertEqual(result["path"], "")

    def test_validate_root_rejects_missing_and_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(validate_root(tmp), Path(tmp).resolve())
            with self.assertRaises(ValueError):
                validate_root(str(Path(tmp) / "nope"))
            f = Path(tmp) / "f.txt"
            f.write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                validate_root(str(f))

    def test_describe_reports_missing_folder(self):
        info = describe(Path("C:/definitely/not/here"))
        self.assertFalse(info["exists"])

    def test_state_remembers_and_forgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "state.json"
            # 계약이 두 층이다. 어느 쪽도 구분자를 하드코딩하지 않고 계약에서 끌어온다.
            #   저장 : _norm 이 Windows 경로를 C:/... 로 정규화해 보관한다.
            #   표시 : snapshot()은 describe(Path(...)) 를 거치므로 OS 표기를 따른다.
            a, b = WebUIState._norm(r"C:\a"), WebUIState._norm(r"C:\b")
            a_shown, b_shown = describe(Path(a))["path"], describe(Path(b))["path"]
            state = WebUIState(store)
            state.remember(r"C:\a", "turbo")
            state.remember(r"C:\b", "deep")
            state.remember(r"C:\a", "turbo")  # 재선택 시 맨 앞으로

            snap = state.snapshot()
            self.assertEqual([r["path"] for r in snap["recent"]], [a_shown, b_shown])
            self.assertEqual(snap["last_root"], a)
            self.assertEqual(snap["last_profile"], "turbo")

            # 디스크에 저장되는 형태는 정규화된 계약 그대로여야 한다.
            saved = json.loads(store.read_text(encoding="utf-8"))
            self.assertEqual(saved["recent"], [a, b])
            self.assertEqual(saved["last_root"], a)

            # 디스크에서 다시 읽어도 유지되어야 한다.
            self.assertEqual(
                [r["path"] for r in WebUIState(store).snapshot()["recent"]],
                [a_shown, b_shown],
            )

            # UI가 돌려보내는 정규화된 경로로도 삭제되어야 한다.
            state.forget(a)
            self.assertEqual([r["path"] for r in state.snapshot()["recent"]], [b_shown])

    def test_server_ports_are_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "state.json"
            state = WebUIState(store)
            self.assertEqual(state.server_settings(), {"ovms_port": 8000, "ui_port": 8765})
            state.set_server_settings(ovms_port=8123, ui_port=8877)
            self.assertEqual(
                WebUIState(store).server_settings(),
                {"ovms_port": 8123, "ui_port": 8877},
            )


class _FakeResponse:
    """urlopen 응답 흉내. 컨텍스트를 빠져나가도 닫지 않는다.

    (dunder는 인스턴스가 아니라 타입에서 찾으므로 실제 클래스가 필요하다.)
    """

    def __init__(self, body: bytes, content_type: str) -> None:
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self._buf)

    def read(self, *a):
        return self._buf.read(*a)


def _sse(chunks):
    """SSE 응답을 흉내 내는 파일 객체를 만든다."""
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return _FakeResponse(body.encode("utf-8"), "text/event-stream")


def _chunk(delta, usage=None):
    out = {"choices": [{"index": 0, "delta": delta}]}
    if usage:
        out["usage"] = usage
    return out


class StreamingClientTest(unittest.TestCase):
    def _run(self, chunks):
        client = OpenAICompatibleClient("http://x/v3", "m")
        seen = []
        with mock.patch("urllib.request.urlopen", return_value=_sse(chunks)):
            message, meta = client.chat([], [], 0.0, 128, on_delta=seen.append)
        return message, meta, seen

    def test_content_streams_incrementally(self):
        message, meta, seen = self._run(
            [
                _chunk({"content": "안녕"}),
                _chunk({"content": "하세요"}),
                _chunk({}, usage={"prompt_tokens": 10, "completion_tokens": 2}),
            ]
        )
        self.assertEqual(message["content"], "안녕하세요")
        self.assertEqual(seen, ["안녕", "하세요"])
        self.assertEqual(meta["prompt_tokens"], 10)
        self.assertIsNotNone(meta["ttft_sec"])

    def test_tool_call_name_split_across_chunks(self):
        message, _, _ = self._run(
            [
                _chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c1",
                                "function": {"name": "read_", "arguments": ""},
                            }
                        ]
                    }
                ),
                _chunk({"tool_calls": [{"index": 0, "function": {"name": "file"}}]}),
                _chunk(
                    {"tool_calls": [{"index": 0, "function": {"arguments": '{"pa'}}]}
                ),
                _chunk(
                    {"tool_calls": [{"index": 0, "function": {"arguments": 'th":"a"}'}}]}
                ),
            ]
        )
        call = message["tool_calls"][0]
        self.assertEqual(call["id"], "c1")
        self.assertEqual(call["function"]["name"], "read_file")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"path": "a"})

    def test_tool_call_name_repeated_is_not_duplicated(self):
        message, _, _ = self._run(
            [
                _chunk(
                    {
                        "tool_calls": [
                            {"index": 0, "id": "c1", "function": {"name": "read_file"}}
                        ]
                    }
                ),
                _chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {"name": "read_file", "arguments": "{}"},
                            }
                        ]
                    }
                ),
            ]
        )
        self.assertEqual(message["tool_calls"][0]["function"]["name"], "read_file")

    def test_parallel_tool_calls_keep_their_index(self):
        message, _, _ = self._run(
            [
                _chunk(
                    {
                        "tool_calls": [
                            {"index": 0, "id": "a", "function": {"name": "search_code"}},
                            {"index": 1, "id": "b", "function": {"name": "read_file"}},
                        ]
                    }
                ),
                _chunk(
                    {
                        "tool_calls": [
                            {"index": 1, "function": {"arguments": '{"path":"x"}'}},
                            {"index": 0, "function": {"arguments": '{"query":"y"}'}},
                        ]
                    }
                ),
            ]
        )
        calls = message["tool_calls"]
        self.assertEqual([c["function"]["name"] for c in calls], ["search_code", "read_file"])
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"query": "y"})
        self.assertEqual(json.loads(calls[1]["function"]["arguments"]), {"path": "x"})

    def test_falls_back_when_server_does_not_stream(self):
        """서버가 SSE 대신 일반 JSON을 주면 non-stream 경로로 자동 폴백한다."""
        body = json.dumps(
            {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            }
        ).encode()

        client = OpenAICompatibleClient("http://x/v3", "m")
        # 스트리밍 시도와 폴백 요청은 각각 새 응답을 받는다.
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=lambda *a, **k: _FakeResponse(body, "application/json"),
        ):
            message, meta = client.chat([], [], 0.0, 32)

        self.assertEqual(message["content"], "ok")
        self.assertFalse(client.stream)  # 이후 요청은 바로 non-stream 으로 간다
        self.assertIsNone(meta["ttft_sec"])


if __name__ == "__main__":
    unittest.main()
