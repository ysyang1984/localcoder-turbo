import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from app.agent import CodingAgent
from app.models import MODELS, OvmsController, get_spec
from app.preview_server import make_preview_handler
from app.task_intent import TaskIntent, classify_task_intent
from app.tools import RepoTools


class ReadOnlyPolicyTest(unittest.TestCase):
    def test_read_only_hides_and_blocks_mutation_tools(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "index.html"
            target.write_text("<h1>before</h1>\n", encoding="utf-8")
            tools = RepoTools(root)
            tools.set_access_mode(TaskIntent.READ_ONLY.value)
            names = {x["function"]["name"] for x in tools.tool_specs()}
            self.assertIn("read_file", names)
            self.assertNotIn("replace_text", names)
            self.assertNotIn("create_file", names)
            self.assertNotIn("run_command", names)
            denied = tools.execute("replace_text", {
                "path": "index.html", "old_text": "before", "new_text": "after"
            })
            self.assertFalse(denied.ok)
            self.assertIn("READ_ONLY", denied.output)
            self.assertEqual(target.read_text(encoding="utf-8"), "<h1>before</h1>\n")

    def test_agent_blocks_hallucinated_write_in_read_only_request(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "a.txt"
            target.write_text("SAFE\n", encoding="utf-8")
            agent = CodingAgent(root)
            calls = {"n": 0}

            def fake_chat(**kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    # LLM이 schema에 없는 쓰기 도구를 억지로 만들어도 실행 계층에서 막혀야 한다.
                    return ({
                        "content": None,
                        "tool_calls": [{
                            "id": "bad-write",
                            "type": "function",
                            "function": {
                                "name": "replace_text",
                                "arguments": json.dumps({
                                    "path": "a.txt", "old_text": "SAFE", "new_text": "BROKEN"
                                }),
                            },
                        }],
                    }, {"finish_reason": "tool_calls", "elapsed_sec": 0.01})
                return ({"content": "파일을 변경하지 않고 분석했습니다.", "tool_calls": []}, {
                    "finish_reason": "stop", "elapsed_sec": 0.01
                })

            agent.client.chat = fake_chat
            answer = agent.run("파일은 절대 건드리지 말고 문제점만 분석해줘")
            self.assertIn("변경하지 않고", answer)
            self.assertEqual(target.read_text(encoding="utf-8"), "SAFE\n")
            self.assertEqual(agent.state.intent, TaskIntent.READ_ONLY.value)
            self.assertEqual(agent.state.files_modified, set())

    def test_write_phrasing_is_still_mutation(self):
        self.assertEqual(classify_task_intent("ok.txt에 OK를 써"), TaskIntent.MUTATION)
        self.assertEqual(classify_task_intent("p1.txt 생성"), TaskIntent.MUTATION)


class PreviewCspTest(unittest.TestCase):
    def test_inline_html_is_allowed_but_network_api_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "demo.html").write_text(
                "<style>body{color:red}</style><script>window.previewOk=1</script>",
                encoding="utf-8",
            )

            class State:
                def workspace_root(self, _workspace_id):
                    return root

            server = ThreadingHTTPServer(("127.0.0.1", 0), make_preview_handler(State()))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/w/default/preview/demo.html"
                with urllib.request.urlopen(url, timeout=3) as resp:
                    csp = resp.headers.get("Content-Security-Policy") or ""
                    body = resp.read().decode("utf-8")
                self.assertIn("style-src 'self' 'unsafe-inline'", csp)
                self.assertIn("script-src 'self' 'unsafe-inline'", csp)
                self.assertIn("connect-src 'none'", csp)
                self.assertIn("object-src 'none'", csp)
                self.assertIn("window.previewOk=1", body)
            finally:
                server.shutdown()
                server.server_close()


class ModelRuntimeAndRollbackTest(unittest.TestCase):
    def test_model_catalog_uses_separate_runtimes_and_caches(self):
        self.assertEqual(MODELS["coder"].ovms_runtime, "ovms")
        self.assertEqual(MODELS["qwen38"].ovms_runtime, "ovms_2026.4")
        self.assertNotEqual(MODELS["coder"].cache_namespace, MODELS["qwen38"].cache_namespace)

    def test_missing_target_runtime_fails_before_current_model_is_stopped(self):
        controller = OvmsController()
        coder = get_spec("coder")
        controller.served_spec = lambda: coder
        launched = []
        controller._launch = lambda spec, force: launched.append((spec.id, force))
        with patch("app.models.ovms_runtime_ready", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "runtime"):
                controller.ensure("qwen38", timeout=2)
        self.assertEqual(launched, [])

    def test_failed_qwen38_switch_rolls_back_to_coder(self):
        controller = OvmsController()
        coder = get_spec("coder")
        qwen38 = get_spec("qwen38")
        served_calls = iter([coder, coder])
        controller.served_spec = lambda: next(served_calls)
        launches = []

        def fake_launch(spec, force):
            launches.append((spec.id, force))
            if spec.id == "qwen38":
                raise RuntimeError("qwen38 load failed")

        controller._launch = fake_launch
        controller._wait_until = lambda spec, timeout, generation, should_stop=None: {
            "ok": True, "id": spec.id, "switched": True
        }
        with patch("app.models.ovms_runtime_ready", return_value=True), \
             patch("app.models.ovms_source_from_cmdline", return_value=coder.source):
            with self.assertRaisesRegex(RuntimeError, "자동 복구 완료"):
                controller.ensure("qwen38", timeout=10)

        self.assertEqual([x[0] for x in launches], ["qwen38", "coder"])
        self.assertFalse(controller.switching)
        self.assertEqual(controller.target_id, "")
        self.assertIn("자동 복구 완료", controller.message)
        self.assertIn("qwen38 load failed", controller.last_error)


class DiffIgnoreTest(unittest.TestCase):
    def test_pytest_cache_noise_is_not_recorded(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tools = RepoTools(root)
            old = os.environ.get("LOCALCODER_ALLOW_UNSAFE_COMMANDS")
            os.environ["LOCALCODER_ALLOW_UNSAFE_COMMANDS"] = "1"
            try:
                script = root / "make_diff_noise.py"
                script.write_text(
                    "from pathlib import Path\n"
                    "Path('.pytest_cache').mkdir(exist_ok=True)\n"
                    "Path('.pytest_cache/noise.txt').write_text('noise')\n"
                    "Path('real.txt').write_text('real')\n",
                    encoding="utf-8",
                )
                if sys.platform.startswith("win"):
                    cmd = f'& "{sys.executable}" "{script.name}"'
                else:
                    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(script.name)}"
                result = tools.tool_run_command(cmd, timeout=20)
            finally:
                if old is None:
                    os.environ.pop("LOCALCODER_ALLOW_UNSAFE_COMMANDS", None)
                else:
                    os.environ["LOCALCODER_ALLOW_UNSAFE_COMMANDS"] = old
            self.assertTrue(result.ok, result.output)
            changes = tools.changed_files()
            self.assertIn("real.txt", changes)
            self.assertFalse(any(path.startswith(".pytest_cache/") for path in changes))


if __name__ == "__main__":
    unittest.main()
