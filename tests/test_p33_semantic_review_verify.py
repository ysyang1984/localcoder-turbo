from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app.semantic_search import hybrid_search
from app.verification import verify_with_repair
from app.worktrees import WorktreeManager, WorktreeReviewRequiredError


class SemanticSearchTest(unittest.TestCase):
    def test_korean_semantic_lite_finds_english_auth_code(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "zzz_auth_service.py").write_text(
                "class AuthService:\n"
                "    def validate_token(self, token):\n"
                "        return bool(token)\n",
                encoding="utf-8",
            )
            (root / "src" / "math_utils.py").write_text(
                "def calculate_total(values):\n    return sum(values)\n",
                encoding="utf-8",
            )
            out = hybrid_search(str(root), "로그인 인증 토큰", mode="hybrid")
            self.assertEqual(out["search_mode"], "semantic-lite")
            self.assertTrue(out["items"])
            self.assertEqual(out["items"][0]["path"], "src/zzz_auth_service.py")

    def test_optional_embedding_rerank_is_used_when_configured(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "alpha.py").write_text("def apple_handler():\n    pass\n", encoding="utf-8")
            (root / "beta.py").write_text("def banana_handler():\n    pass\n", encoding="utf-8")
            def fake_embed(texts):
                # query와 beta를 같은 방향으로 만들어 beta가 임베딩 재랭킹에서 우선한다.
                vecs = []
                for i, text in enumerate(texts):
                    if i == 0 or "banana" in text:
                        vecs.append([1.0, 0.0])
                    else:
                        vecs.append([0.0, 1.0])
                return vecs
            with patch.dict("os.environ", {"LOCALCODER_EMBEDDING_BASE_URL": "http://127.0.0.1:1/v1"}), \
                 patch("app.semantic_search._embed_openai", side_effect=fake_embed):
                out = hybrid_search(str(root), "handler", mode="semantic", limit=20)
            self.assertTrue(out["embedding_used"])
            self.assertEqual(out["search_mode"], "embedding")
            self.assertEqual(out["items"][0]["path"], "beta.py")

    def test_embedding_failure_falls_back_without_breaking_search(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "auth.py").write_text("class AuthService:\n    pass\n", encoding="utf-8")
            with patch.dict("os.environ", {"LOCALCODER_EMBEDDING_BASE_URL": "http://127.0.0.1:1/v1"}), \
                 patch("app.semantic_search._embed_openai", side_effect=RuntimeError("offline")):
                out = hybrid_search(str(root), "인증", mode="hybrid")
            self.assertFalse(out["embedding_used"])
            self.assertEqual(out["search_mode"], "semantic-lite")
            self.assertIn("embedding_error", out)
            self.assertTrue(out["items"])



class WorktreeReviewTest(unittest.TestCase):
    def _git(self, root: Path, *args: str) -> str:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
        return p.stdout.strip()

    def test_high_risk_change_requires_review_ack(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"; root.mkdir()
            self._git(root, "init")
            self._git(root, "config", "user.email", "test@example.com")
            self._git(root, "config", "user.name", "Test")
            (root / "README.md").write_text("base\n", encoding="utf-8")
            self._git(root, "add", "README.md"); self._git(root, "commit", "-m", "base")
            mgr = WorktreeManager(Path(td) / "wts")
            wt = mgr.create(root, "risk")
            work = Path(wt["path"])
            (work / "auth").mkdir()
            (work / "auth" / "security.py").write_text("ALLOW_ALL = False\n", encoding="utf-8")
            mgr.finalize(wt["id"])
            review = mgr.review(wt["id"])
            self.assertTrue(review["requires_ack"])
            self.assertGreaterEqual(review["counts"]["high"], 1)
            self.assertEqual(review["files"][0]["path"], "auth/security.py")
            with self.assertRaises(WorktreeReviewRequiredError):
                mgr.apply(wt["id"])
            result = mgr.apply(wt["id"], ack_risk=True)
            self.assertEqual(result["status"], "applied")
            self.assertTrue((root / "auth" / "security.py").exists())


class DummyState:
    def __init__(self):
        self.files_modified = {"src/demo.py"}
        self.tests_executed = []
        self.goal = "original goal"


class DummyResult:
    def __init__(self, ok, output):
        self.ok = ok; self.output = output


class DummyTools:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
    def execute(self, name, args):
        self.calls.append((name, args))
        ok = self.outcomes.pop(0)
        return DummyResult(ok, "PASS" if ok else "AssertionError: expected 2 got 3")


class DummyAgent:
    def __init__(self, root, outcomes):
        self.root = Path(root)
        self.state = DummyState()
        self.tools = DummyTools(outcomes)
        self.repairs = []
    def run(self, prompt, context=""):
        self.repairs.append(prompt)
        self.state.goal = prompt
        return "fixed"


class AutoVerifyTest(unittest.TestCase):
    def test_worktree_mode_repairs_then_retests(self):
        with tempfile.TemporaryDirectory() as td:
            agent = DummyAgent(td, [False, True])
            events = []
            with patch("app.verification.suggest_tests", return_value=[{"command":"python -m pytest -q", "reason":"test"}]):
                out = verify_with_repair(agent, "fix bug", events.append, repair_enabled=True)
            self.assertEqual(out["status"], "passed")
            self.assertEqual(out["repair_rounds"], 1)
            self.assertEqual(len(agent.repairs), 1)
            self.assertEqual(agent.state.goal, "original goal")
            self.assertEqual(len(agent.tools.calls), 2)

    def test_main_mode_reports_failure_without_auto_repair(self):
        with tempfile.TemporaryDirectory() as td:
            agent = DummyAgent(td, [False])
            with patch("app.verification.suggest_tests", return_value=[{"command":"python -m pytest -q", "reason":"test"}]):
                out = verify_with_repair(agent, "fix bug", lambda e: None, repair_enabled=False)
            self.assertEqual(out["status"], "failed")
            self.assertEqual(agent.repairs, [])


class P33UiStaticTest(unittest.TestCase):
    def test_controls_and_routes_are_wired(self):
        base = Path(__file__).resolve().parents[1]
        html = (base / "app/ui/index.html").read_text(encoding="utf-8")
        p32 = (base / "app/ui/p32features.js").read_text(encoding="utf-8")
        p33 = (base / "app/ui/p33features.js").read_text(encoding="utf-8")
        web = (base / "app/webui.py").read_text(encoding="utf-8")
        self.assertIn('id="repoSearchMode"', html)
        self.assertIn('id="autoVerifyToggle"', html)
        self.assertIn('id="worktreeReviewBtn"', html)
        self.assertIn('/review`', p32)
        self.assertIn('autoVerify', p33)
        self.assertIn('mode = arg("mode", "hybrid")', web)
        self.assertIn('mode == "vector"', web)
        self.assertIn('auto_verify=bool(data.get("auto_verify"))', web)


if __name__ == "__main__":
    unittest.main()
