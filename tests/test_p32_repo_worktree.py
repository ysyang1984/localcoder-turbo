from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest

from app.repo_search import search_repo
from app.worktrees import WorktreeConflictError, WorktreeManager


class RepoSearchTest(unittest.TestCase):
    def test_symbols_manifests_and_content_are_ranked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "service.py").write_text(
                "class PaymentService:\n    def calculate_total(self, items):\n        return sum(items)\n",
                encoding="utf-8",
            )
            (root / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
            out = search_repo(root, "PaymentService")
            self.assertGreaterEqual(out["indexed_files"], 2)
            self.assertTrue(any(x["kind"] == "class" and x["name"] == "PaymentService" for x in out["items"]))
            self.assertTrue(any(x["path"] == "src/service.py" for x in out["items"]))

            manifest = search_repo(root, "pyproject")
            self.assertEqual(manifest["items"][0]["path"], "pyproject.toml")


class WorktreeAgentTest(unittest.TestCase):
    def _git(self, root: Path, *args: str) -> str:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
        return p.stdout.strip()

    def _repo(self, td: str) -> Path:
        root = Path(td) / "repo"
        root.mkdir()
        self._git(root, "init")
        self._git(root, "config", "user.email", "test@example.com")
        self._git(root, "config", "user.name", "Test")
        (root / "tracked.txt").write_text("base\n", encoding="utf-8")
        self._git(root, "add", "tracked.txt")
        self._git(root, "commit", "-m", "base")
        (root / "untracked.txt").write_text("user-state\n", encoding="utf-8")
        return root

    def test_worktree_keeps_main_clean_until_apply_and_restores_untracked_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._repo(td)
            mgr = WorktreeManager(Path(td) / "runtime" / "worktrees")
            wt = mgr.create(root, "agent")
            work = Path(wt["path"])
            self.assertEqual((work / "untracked.txt").read_text(encoding="utf-8"), "user-state\n")

            (work / "tracked.txt").write_text("agent-change\n", encoding="utf-8")
            (work / "untracked.txt").write_text("agent-untracked-change\n", encoding="utf-8")
            (work / "new.txt").write_text("new\n", encoding="utf-8")
            ready = mgr.finalize(wt["id"])
            self.assertEqual(ready["status"], "ready")
            self.assertEqual((root / "tracked.txt").read_text(encoding="utf-8"), "base\n")
            self.assertEqual((root / "untracked.txt").read_text(encoding="utf-8"), "user-state\n")
            self.assertFalse((root / "new.txt").exists())

            applied = mgr.apply(wt["id"])
            self.assertEqual(applied["status"], "applied")
            self.assertEqual((root / "tracked.txt").read_text(encoding="utf-8"), "agent-change\n")
            self.assertEqual((root / "untracked.txt").read_text(encoding="utf-8"), "agent-untracked-change\n")
            self.assertEqual((root / "new.txt").read_text(encoding="utf-8"), "new\n")
            # 실제 branch/index는 건드리지 않는다. tracked는 working tree modification으로 남는다.
            self.assertIn("M tracked.txt", self._git(root, "status", "--short"))

    def test_apply_rejects_when_main_changed_after_worktree_started(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._repo(td)
            mgr = WorktreeManager(Path(td) / "runtime" / "worktrees")
            wt = mgr.create(root, "agent")
            work = Path(wt["path"])
            (work / "tracked.txt").write_text("agent\n", encoding="utf-8")
            mgr.finalize(wt["id"])

            (root / "tracked.txt").write_text("user-new-change\n", encoding="utf-8")
            with self.assertRaises(WorktreeConflictError):
                mgr.apply(wt["id"])
            self.assertEqual((root / "tracked.txt").read_text(encoding="utf-8"), "user-new-change\n")
            mgr.discard(wt["id"])


    def test_apply_preserves_git_index_and_propagates_deletion(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._repo(td)
            (root / "delete-me.txt").write_text("delete\n", encoding="utf-8")
            self._git(root, "add", "delete-me.txt")
            self._git(root, "commit", "-m", "add delete target")
            # 사용자가 staged 변경을 보유한 상태도 Worktree snapshot에 포함되지만 실제 index는 유지돼야 한다.
            (root / "tracked.txt").write_text("staged-user\n", encoding="utf-8")
            self._git(root, "add", "tracked.txt")
            index_before = self._git(root, "diff", "--cached", "--", "tracked.txt")

            mgr = WorktreeManager(Path(td) / "runtime" / "worktrees")
            wt = mgr.create(root, "agent")
            work = Path(wt["path"])
            (work / "delete-me.txt").unlink()
            (work / "tracked.txt").write_text("agent-final\n", encoding="utf-8")
            mgr.finalize(wt["id"])
            mgr.apply(wt["id"])

            self.assertFalse((root / "delete-me.txt").exists())
            self.assertEqual((root / "tracked.txt").read_text(encoding="utf-8"), "agent-final\n")
            index_after = self._git(root, "diff", "--cached", "--", "tracked.txt")
            self.assertEqual(index_before, index_after)


    def test_worktree_storage_falls_back_outside_project_when_runtime_is_inside_repo(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._repo(td)
            storage = root / "runtime" / "worktrees"
            mgr = WorktreeManager(storage)
            wt = mgr.create(root, "self-repo")
            work = Path(wt["path"]).resolve()
            with self.assertRaises(ValueError):
                work.relative_to(root.resolve())
            mgr.discard(wt["id"])

    def test_discard_leaves_main_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._repo(td)
            mgr = WorktreeManager(Path(td) / "runtime" / "worktrees")
            wt = mgr.create(root, "agent")
            work = Path(wt["path"])
            (work / "tracked.txt").write_text("throw-away\n", encoding="utf-8")
            mgr.finalize(wt["id"])
            result = mgr.discard(wt["id"])
            self.assertEqual(result["status"], "discarded")
            self.assertEqual((root / "tracked.txt").read_text(encoding="utf-8"), "base\n")
            self.assertFalse(Path(wt["path"]).exists())


class P32UiStaticTest(unittest.TestCase):
    def test_p32_controls_and_endpoints_are_wired(self):
        base = Path(__file__).resolve().parents[1]
        html = (base / "app" / "ui" / "index.html").read_text(encoding="utf-8")
        js = (base / "app" / "ui" / "p32features.js").read_text(encoding="utf-8")
        web = (base / "app" / "webui.py").read_text(encoding="utf-8")
        self.assertIn('id="sbRepoSearch"', html)
        self.assertIn('id="worktreeToggle"', html)
        self.assertIn('id="worktreeReview"', html)
        self.assertIn('/api/repo/search', js)
        self.assertIn('/api/worktrees', js)
        self.assertIn('Ctrl+Shift+F', html)
        self.assertIn('isolate_worktree=bool(data.get("worktree"))', web)


if __name__ == "__main__":
    unittest.main()
