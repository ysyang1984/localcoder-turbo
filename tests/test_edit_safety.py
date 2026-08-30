"""파일 편집 안전장치 회귀 테스트.

실제로 겪은 사고:
  모델이 원본을 읽지도 않고 write_file로 HTML 전체를 다시 써서
  3,461자 페이지가 1,863자로 줄고 nav/hero/features/FAQ/footer가 통째로 사라졌다.

그리고 그 다음 문제:
  read_file은 "  12 | <div>" 처럼 줄번호를 붙여 보여 주는데, 모델이 그 출력을
  그대로 replace_text의 old_text로 넘겨 매번 "찾지 못했습니다"로 실패했다.
  겉보기에는 "에이전트가 작업을 반영하지 못한다"로 나타난다.
"""

import tempfile
import unittest
from pathlib import Path

from app.tools import RepoTools


ORIGINAL = (
    '<div class="navbar">nav</div>\n'
    '<div class="hero">\n'
    '  <h1>Title</h1>\n'
    '</div>\n'
    '<div class="footer">foot</div>\n'
)


class WriteGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "page.html").write_text(ORIGINAL, encoding="utf-8")
        self.tools = RepoTools(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_blind_overwrite_of_existing_file_is_blocked(self):
        r = self.tools.tool_write_file("page.html", "<p>completely different</p>")
        self.assertFalse(r.ok)
        self.assertIn("덮어쓰기 차단", r.output)
        self.assertIn("read_file", r.output)
        # 원본이 그대로여야 한다.
        self.assertEqual((self.root / "page.html").read_text(encoding="utf-8"), ORIGINAL)

    def test_overwrite_allowed_after_reading(self):
        self.assertTrue(self.tools.tool_read_file("page.html").ok)
        r = self.tools.tool_write_file("page.html", "<p>new</p>\n")
        self.assertTrue(r.ok, r.output)
        self.assertEqual((self.root / "page.html").read_text(encoding="utf-8"), "<p>new</p>\n")

    def test_creating_a_new_file_is_never_blocked(self):
        r = self.tools.tool_write_file("styles.css", "body { margin: 0; }\n")
        self.assertTrue(r.ok, r.output)
        self.assertTrue((self.root / "styles.css").is_file())

    def test_second_overwrite_after_write_is_allowed(self):
        self.assertTrue(self.tools.tool_write_file("new.txt", "a\n").ok)
        # 방금 쓴 파일은 내용을 아는 상태이므로 다시 쓸 수 있어야 한다.
        self.assertTrue(self.tools.tool_write_file("new.txt", "b\n").ok)

    def test_guard_is_per_file(self):
        (self.root / "other.html").write_text("<p>other</p>\n", encoding="utf-8")
        self.tools.tool_read_file("page.html")
        # page.html 을 읽었다고 other.html 까지 열리면 안 된다.
        r = self.tools.tool_write_file("other.html", "<p>x</p>")
        self.assertFalse(r.ok)
        self.assertIn("덮어쓰기 차단", r.output)

    BIG = '<div>line</div>\n' * 60          # 크기 가드가 걸릴 만큼 큰 원본

    def test_massive_shrink_of_existing_file_is_blocked(self):
        """'꾸며 줘' 요청에 모델이 원본을 버리고 통째로 다시 쓰는 사고를 막는다."""
        (self.root / "page.html").write_text(self.BIG, encoding="utf-8")
        self.tools.tool_read_file("page.html")      # 읽기 가드는 통과시킨다

        r = self.tools.tool_write_file("page.html", "<p>bootstrap rewrite</p>")
        self.assertFalse(r.ok)
        self.assertIn("전체 재작성 차단", r.output)
        self.assertIn("replace_text", r.output)
        self.assertEqual((self.root / "page.html").read_text(encoding="utf-8"), self.BIG)

    def test_explicit_full_rewrite_is_allowed(self):
        (self.root / "page.html").write_text(self.BIG, encoding="utf-8")
        self.tools.tool_read_file("page.html")

        r = self.tools.tool_write_file("page.html", "<p>intended</p>\n", full_rewrite=True)
        self.assertTrue(r.ok, r.output)
        self.assertEqual(
            (self.root / "page.html").read_text(encoding="utf-8"), "<p>intended</p>\n")

    def test_growing_or_similar_size_rewrite_is_allowed(self):
        (self.root / "page.html").write_text(self.BIG, encoding="utf-8")
        self.tools.tool_read_file("page.html")
        # 스타일을 덧붙여 오히려 늘어나는 경우는 막지 않는다.
        r = self.tools.tool_write_file("page.html", self.BIG + "<style>body{}</style>\n")
        self.assertTrue(r.ok, r.output)

    def test_small_files_are_not_size_guarded(self):
        (self.root / "tiny.txt").write_text("hello\n", encoding="utf-8")
        self.tools.tool_read_file("tiny.txt")
        self.assertTrue(self.tools.tool_write_file("tiny.txt", "hi\n").ok)


class ReferencedAssetGuardTest(unittest.TestCase):
    """이미 참조되고 있는 파일을 추측으로 만들지 못하게 한다.

    styles.css를 HTML보다 먼저 쓰면 실제 class와 안 맞는 선택자가 나와
    "파일은 생겼는데 화면은 그대로"인 상태가 된다.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "page.html").write_text(
            '<link rel="stylesheet" href="styles.css">\n'
            '<div class="hero">x</div>\n',
            encoding="utf-8",
        )
        self.tools = RepoTools(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_creating_a_referenced_asset_before_reading_is_blocked(self):
        r = self.tools.tool_write_file("styles.css", ".guess { color: red; }")
        self.assertFalse(r.ok)
        self.assertIn("참조 확인 필요", r.output)
        self.assertIn("page.html", r.output)
        self.assertFalse((self.root / "styles.css").exists())

    def test_allowed_after_reading_the_consumer(self):
        self.tools.tool_read_file("page.html")
        r = self.tools.tool_write_file("styles.css", ".hero { color: red; }")
        self.assertTrue(r.ok, r.output)
        self.assertTrue((self.root / "styles.css").is_file())

    def test_unreferenced_new_file_is_not_blocked(self):
        r = self.tools.tool_write_file("brand-new.js", "console.log(1)")
        self.assertTrue(r.ok, r.output)

    def test_non_asset_extensions_skip_the_scan(self):
        # 문서/소스는 참조 검사 대상이 아니다(오탐과 스캔 비용 방지).
        r = self.tools.tool_write_file("NOTES.md", "# notes")
        self.assertTrue(r.ok, r.output)


class ReplaceTextMatchingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "page.html").write_text(ORIGINAL, encoding="utf-8")
        self.tools = RepoTools(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def _content(self) -> str:
        return (self.root / "page.html").read_text(encoding="utf-8")

    def test_exact_match_still_works(self):
        r = self.tools.tool_replace_text("page.html", "<h1>Title</h1>", "<h1>New</h1>")
        self.assertTrue(r.ok, r.output)
        self.assertIn("<h1>New</h1>", self._content())

    def test_line_number_prefix_from_read_file_is_tolerated(self):
        """모델이 read_file 출력을 그대로 복사해도 교체가 되어야 한다."""
        pasted = "     3 |   <h1>Title</h1>"
        r = self.tools.tool_replace_text("page.html", pasted, "  <h1>New</h1>")
        self.assertTrue(r.ok, r.output)
        self.assertIn("<h1>New</h1>", self._content())
        self.assertNotIn("Title", self._content())

    def test_multiline_with_prefixes(self):
        pasted = '  2 | <div class="hero">\n  3 |   <h1>Title</h1>\n  4 | </div>'
        r = self.tools.tool_replace_text("page.html", pasted, "<section>hero</section>")
        self.assertTrue(r.ok, r.output)
        self.assertIn("<section>hero</section>", self._content())
        self.assertIn('class="navbar"', self._content())   # 나머지는 보존

    def test_trailing_whitespace_difference_is_tolerated(self):
        r = self.tools.tool_replace_text("page.html", "  <h1>Title</h1>   ", "  <h1>New</h1>")
        self.assertTrue(r.ok, r.output)
        self.assertIn("<h1>New</h1>", self._content())

    def test_crlf_old_text_matches_lf_file(self):
        r = self.tools.tool_replace_text(
            "page.html", '<div class="hero">\r\n  <h1>Title</h1>', "<div>x</div>")
        self.assertTrue(r.ok, r.output)

    def test_missing_text_reports_actionable_hint(self):
        r = self.tools.tool_replace_text("page.html", "<span>nope</span>", "x")
        self.assertFalse(r.ok)
        self.assertIn("첫 줄조차 파일에 없습니다", r.output)
        self.assertEqual(self._content(), ORIGINAL)

    def test_partial_mismatch_points_at_the_real_line(self):
        r = self.tools.tool_replace_text(
            "page.html", '<div class="hero">\n  <h2>Wrong</h2>', "x")
        self.assertFalse(r.ok)
        self.assertIn("2번째 줄", r.output)
        self.assertEqual(self._content(), ORIGINAL)

    def test_prefix_confusion_is_named_in_the_error(self):
        r = self.tools.tool_replace_text("page.html", "  9 | <p>ghost</p>", "x")
        self.assertFalse(r.ok)
        self.assertIn("줄번호 접두사", r.output)

    def test_ambiguous_match_still_refuses(self):
        (self.root / "dup.txt").write_text("same\nsame\n", encoding="utf-8")
        r = self.tools.tool_replace_text("dup.txt", "same", "other")
        self.assertFalse(r.ok)
        self.assertIn("2회 발견", r.output)


if __name__ == "__main__":
    unittest.main()
