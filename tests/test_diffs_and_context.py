"""diff 계산과 에이전트 참조 컨텍스트 테스트."""

import tempfile
import unittest
from pathlib import Path

from app import context as ctx
from app.diffs import MAX_DIFF_LINES, diff_lines, summarize


class DiffTest(unittest.TestCase):
    def test_single_line_change(self):
        d = diff_lines("a\nb\nc\n", "a\nB\nc\n")
        kinds = [l["t"] for l in d["lines"]]
        self.assertEqual(kinds, ["ctx", "del", "add", "ctx"])
        self.assertEqual(d["added"], 1)
        self.assertEqual(d["removed"], 1)
        self.assertFalse(d["identical"])

    def test_identical_text(self):
        d = diff_lines("same\ntext\n", "same\ntext\n")
        self.assertTrue(d["identical"])
        self.assertEqual(d["added"], 0)
        self.assertEqual(d["removed"], 0)

    def test_created_and_deleted(self):
        created = diff_lines(None, "x\ny\n")
        self.assertEqual([l["t"] for l in created["lines"]], ["add", "add"])
        self.assertEqual(created["added"], 2)

        deleted = diff_lines("x\ny\n", None)
        self.assertEqual([l["t"] for l in deleted["lines"]], ["del", "del"])
        self.assertEqual(deleted["removed"], 2)

    def test_trailing_newline_not_counted_as_line(self):
        # 관례대로 파일 끝 개행은 줄로 세지 않는다.
        self.assertEqual(summarize(None, "a\nb\n"), {"added": 2, "removed": 0})
        self.assertEqual(summarize(None, "a\nb"), {"added": 2, "removed": 0})

    def test_far_apart_changes_collapse_context(self):
        a = "\n".join(str(i) for i in range(60))
        b = a.replace("0", "ZERO", 1).replace("59", "FIFTYNINE")
        d = diff_lines(a, b)
        self.assertIn("gap", [l["t"] for l in d["lines"]])
        # 60줄짜리인데 문맥만 남아 훨씬 짧아야 한다.
        self.assertLess(len(d["lines"]), 25)

    def test_line_numbers_track_both_sides(self):
        d = diff_lines("a\nb\nc\n", "a\nx\nb\nc\n")
        add = [l for l in d["lines"] if l["t"] == "add"][0]
        self.assertIsNone(add["a"])
        self.assertEqual(add["b"], 2)
        last_ctx = [l for l in d["lines"] if l["t"] == "ctx"][-1]
        self.assertEqual(last_ctx["a"], 3)
        self.assertEqual(last_ctx["b"], 4)

    def test_bom_not_shown_in_diff(self):
        d = diff_lines("﻿def f():\n    pass\n", "﻿def f():\n    return 1\n")
        self.assertTrue(all(not l["s"].startswith("﻿") for l in d["lines"]))

    def test_huge_diff_is_truncated(self):
        a = "\n".join(f"old{i}" for i in range(MAX_DIFF_LINES))
        b = "\n".join(f"new{i}" for i in range(MAX_DIFF_LINES))
        d = diff_lines(a, b)
        self.assertTrue(d["truncated"])
        self.assertLessEqual(len(d["lines"]), MAX_DIFF_LINES)


class ContextTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text(
            "line1\nline2\nline3\nline4\n", encoding="utf-8")
        (self.root / "README.md").write_text("# 제목\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_empty_refs_produce_no_context(self):
        out = ctx.build(self.root, [])
        self.assertEqual(out["text"], "")
        self.assertEqual(out["used"], [])

    def test_file_ref_includes_content(self):
        out = ctx.build(self.root, [{"path": "src/app.py", "kind": "file"}])
        self.assertIn("src/app.py", out["text"])
        self.assertIn("line1", out["text"])
        self.assertIn("line4", out["text"])
        self.assertEqual(out["used"][0]["kind"], "file")

    def test_selection_ref_includes_only_those_lines(self):
        out = ctx.build(
            self.root, [{"path": "src/app.py", "kind": "selection", "start": 2, "end": 3}])
        self.assertIn("line2", out["text"])
        self.assertIn("line3", out["text"])
        self.assertNotIn("line1", out["text"])
        self.assertNotIn("line4", out["text"])
        self.assertEqual(out["used"][0]["kind"], "selection")

    def test_dir_ref_gives_structure_and_key_file_excerpts(self):
        """폴더 참조는 구조 + 대표 파일 발췌를 준다.

        예전에는 파일 이름만 넣었는데, 그러면 모델이 코드를 한 줄도 못 보고
        "문서 저장소"라고 요약해 버렸다. 대표 코드 파일 앞부분을 함께 넣는다.
        """
        out = ctx.build(self.root, [{"path": "src", "kind": "dir"}])
        self.assertIn("app.py", out["text"])          # 구조
        self.assertIn("line1", out["text"])           # 대표 파일 내용
        self.assertIn("핵심 파일 발췌", out["text"])
        self.assertEqual(out["used"][0]["kind"], "dir")

    def test_dir_ref_still_respects_total_budget(self):
        big = self.root / "big"
        big.mkdir()
        for i in range(30):
            (big / f"m{i}.py").write_text("z" * 30_000, encoding="utf-8")
        out = ctx.build(self.root, [{"path": "big", "kind": "dir"}])
        self.assertLessEqual(out["chars"], ctx.MAX_TOTAL_CHARS + 3000)

    def test_escape_and_missing_refs_are_ignored(self):
        out = ctx.build(self.root, [
            {"path": "../secret.txt", "kind": "file"},
            {"path": "nope.py", "kind": "file"},
        ])
        self.assertEqual(out["text"], "")

    def test_large_file_is_truncated_with_notice(self):
        big = "x" * (ctx.MAX_REF_CHARS + 5000)
        (self.root / "big.txt").write_text(big, encoding="utf-8")
        out = ctx.build(self.root, [{"path": "big.txt", "kind": "file"}])
        self.assertTrue(out["used"][0]["truncated"])
        self.assertIn("잘렸습니다", out["text"])
        self.assertLess(len(out["text"]), ctx.MAX_REF_CHARS + 2000)

    def test_total_budget_is_capped(self):
        for i in range(12):
            (self.root / f"f{i}.txt").write_text("y" * 20_000, encoding="utf-8")
        refs = [{"path": f"f{i}.txt", "kind": "file"} for i in range(12)]
        out = ctx.build(self.root, refs)
        self.assertLessEqual(out["chars"], ctx.MAX_TOTAL_CHARS + 3000)
        self.assertLess(len(out["used"]), 12)

    def test_binary_file_body_is_not_inlined(self):
        (self.root / "b.bin").write_bytes(b"\x00\x01\x02binary")
        out = ctx.build(self.root, [{"path": "b.bin", "kind": "file"}])
        self.assertIn("바이너리", out["text"])

    def test_describe_ref_reports_kind_and_missing(self):
        self.assertEqual(ctx.describe_ref(self.root, "src")["kind"], "dir")
        self.assertEqual(ctx.describe_ref(self.root, "src/app.py")["kind"], "file")
        self.assertFalse(ctx.describe_ref(self.root, "nope.py")["exists"])
        self.assertFalse(ctx.describe_ref(self.root, "../outside")["exists"])



class LargeRepoContextTest(unittest.TestCase):
    """큰 저장소에서 구조가 잘려 사라지지 않아야 한다.

    실제 사고: 3,843개 파일 저장소를 참조시켰더니 깊이 우선 탐색이 예산을
    .agents/.github 에서 다 써버려 apps/ packages/ contracts/ 가 목록에
    아예 나오지 않았고, 모델이 "문서·CI 저장소"라고 잘못 요약했다.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # 알파벳순으로 앞선 폴더에 파일을 잔뜩 넣어 예산을 소진시킨다.
        noisy = self.root / "proj" / ".agents" / "skills"
        noisy.mkdir(parents=True)
        for i in range(300):
            (noisy / f"skill{i:03d}.md").write_text("x", encoding="utf-8")
        # 뒤쪽에 있는 진짜 소스 폴더
        for pkg in ("apps", "packages", "contracts"):
            d = self.root / "proj" / pkg / "src"
            d.mkdir(parents=True)
            for i in range(5):
                (d / f"mod{i}.py").write_text("print(1)\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_top_level_dirs_are_never_hidden(self):
        out = ctx.build(self.root, [{"path": "proj", "kind": "dir"}])
        for pkg in ("apps/", "packages/", "contracts/"):
            self.assertIn(pkg, out["text"], f"{pkg} 가 구조에서 빠졌다")

    def test_profile_reports_language_mix(self):
        out = ctx.build(self.root, [{"path": "proj", "kind": "dir"}])
        self.assertIn("구성:", out["text"])
        self.assertIn(".py", out["text"])
        self.assertIn(".md", out["text"])

    def test_profile_reports_file_count(self):
        out = ctx.build(self.root, [{"path": "proj", "kind": "dir"}])
        self.assertIn("파일 315개", out["text"])

    def test_dir_ref_tells_model_to_read_code(self):
        out = ctx.build(self.root, [{"path": "proj", "kind": "dir"}])
        self.assertIn("read_file", out["text"])

if __name__ == "__main__":
    unittest.main()
