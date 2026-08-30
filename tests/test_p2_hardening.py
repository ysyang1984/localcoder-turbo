import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest

from app.agent import CodingAgent
from app.chat import llm_history_from_turns
from app.context import build as build_context
from app.repoindex import get_repo_index, invalidate_repo_index
from app.task_intent import TaskIntent, classify_task_intent
from app.tools import RepoTools


class RepoIndexTest(unittest.TestCase):
    def test_index_is_reused_then_invalidated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("print(1)\n", encoding="utf-8")
            a = get_repo_index(root, {".git"}, max_files=1000)
            b = get_repo_index(root, {".git"}, max_files=1000)
            self.assertIs(a, b)
            invalidate_repo_index(root)
            c = get_repo_index(root, {".git"}, max_files=1000)
            self.assertIsNot(a, c)

    def test_folder_context_obeys_hard_total_budget(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for i in range(60):
                p = root / "src" / f"mod{i}.py"
                p.parent.mkdir(exist_ok=True)
                p.write_text((f"# module {i}\n" + "x = 1\n" * 120), encoding="utf-8")
            result = build_context(root, [{"path": "src", "kind": "dir"}], max_total_chars=4000)
            self.assertLessEqual(result["chars"], 4000)
            self.assertIn("구성:", result["text"])


class VerifiedHistoryTest(unittest.TestCase):
    def test_verified_state_replaces_freeform_assistant_claims(self):
        turns = [{
            "prompt": "styles.css 만들어줘",
            "answer": "없는 파일까지 모두 완벽하게 만들었습니다.",
            "verified": {
                "intent": "mutation",
                "files_modified": ["styles.css"],
                "tests_executed": ["python -m pytest -q"],
                "completed_steps": ["write_file:styles.css"],
            },
        }]
        hist = llm_history_from_turns(turns, max_turns=4, max_chars=4000)
        self.assertEqual(hist[0]["role"], "user")
        self.assertEqual(hist[1]["role"], "assistant")
        self.assertIn("[검증된 작업 상태]", hist[1]["content"])
        self.assertIn("styles.css", hist[1]["content"])
        self.assertNotIn("완벽하게", hist[1]["content"])


class IntentTest(unittest.TestCase):
    def test_intent_classification(self):
        self.assertEqual(classify_task_intent("코드 문제점을 분석해줘"), TaskIntent.READ_ONLY)
        self.assertEqual(classify_task_intent("수정 요지가 있는지 알려줘"), TaskIntent.READ_ONLY)
        self.assertEqual(classify_task_intent("index.html 수정해줘"), TaskIntent.MUTATION)
        self.assertEqual(classify_task_intent("pytest 테스트 실행해줘"), TaskIntent.EXECUTION)
        self.assertEqual(classify_task_intent("파일은 절대 수정하지 마. 문제점만 분석해줘"), TaskIntent.READ_ONLY)
        self.assertEqual(classify_task_intent("do not modify files; just analyze the code"), TaskIntent.READ_ONLY)
        self.assertEqual(classify_task_intent("기존 파일은 수정하지 말고 새 파일 만들어줘"), TaskIntent.MUTATION)

    def test_read_only_answer_with_update_word_does_not_trigger_mutation_nudge(self):
        with tempfile.TemporaryDirectory() as td:
            events = []
            agent = CodingAgent(td, event=events.append)
            calls = {"n": 0}

            def fake_chat(**kwargs):
                calls["n"] += 1
                return ({"content": "업데이트된 구조를 분석했습니다.", "tool_calls": []}, {"finish_reason": "stop", "elapsed_sec": 0.01})

            agent.client.chat = fake_chat
            answer = agent.run("업데이트된 코드의 수정 요지가 있는지 분석해줘")
            self.assertIn("분석했습니다", answer)
            self.assertEqual(calls["n"], 1)
            self.assertEqual(agent.state.intent, TaskIntent.READ_ONLY.value)
            self.assertFalse(any(e.get("type") == "recovery" and e.get("kind") == "noop" for e in events))


class RunCommandDiffTrackingTest(unittest.TestCase):
    def test_run_command_records_modified_and_created_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "a.txt"
            target.write_text("before\n", encoding="utf-8")
            tools = RepoTools(root)
            old = os.environ.get("LOCALCODER_ALLOW_UNSAFE_COMMANDS")
            os.environ["LOCALCODER_ALLOW_UNSAFE_COMMANDS"] = "1"
            try:
                # formatter/codegen 처럼 외부 명령이 파일을 고치는 상황을 흉내낸다.
                # 코드를 스크립트 파일로 빼야 셸별 인용 규칙에 걸리지 않는다.
                # (shlex.quote 는 POSIX 전용이라 PowerShell 에서는 ParserError 가 난다)
                script = root / "codegen.py"
                script.write_text(
                    "from pathlib import Path\n"
                    "Path('a.txt').write_text('after\\n', encoding='utf-8')\n"
                    "Path('b.txt').write_text('new\\n', encoding='utf-8')\n",
                    encoding="utf-8",
                )
                if os.name == "nt":
                    # PowerShell 은 따옴표로 시작하는 줄을 명령이 아니라 문자열로 본다.
                    # 호출 연산자 & 가 없으면 첫 인자에서 ParserError 로 죽는다.
                    cmd = f'& "{sys.executable}" codegen.py'
                else:
                    cmd = f"{shlex.quote(sys.executable)} codegen.py"
                result = tools.tool_run_command(cmd, timeout=20)
            finally:
                if old is None:
                    os.environ.pop("LOCALCODER_ALLOW_UNSAFE_COMMANDS", None)
                else:
                    os.environ["LOCALCODER_ALLOW_UNSAFE_COMMANDS"] = old
            self.assertTrue(result.ok, result.output)
            changes = tools.changed_files()
            self.assertIn("a.txt", changes)
            self.assertIn("b.txt", changes)
            self.assertEqual(changes["a.txt"]["before"], "before\n")
            self.assertEqual(changes["a.txt"]["after"], "after\n")
            self.assertEqual(changes["b.txt"]["kind"], "created")


class UiModuleSplitTest(unittest.TestCase):
    def test_devtools_is_split_from_main_bundle(self):
        base = Path(__file__).resolve().parents[1] / "app" / "ui"
        index = (base / "index.html").read_text(encoding="utf-8")
        app = (base / "app.js").read_text(encoding="utf-8")
        devtools = (base / "devtools.js").read_text(encoding="utf-8")
        self.assertIn('/ui/devtools.js', index)
        self.assertLess(len(app.splitlines()), 2600)
        self.assertIn("LocalCoderDevtools", devtools)
        self.assertNotIn("function renderDockerSheet()", app)


if __name__ == "__main__":
    unittest.main()
