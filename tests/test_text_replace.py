from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from app.text_search import replace_project_text


class ProjectTextReplaceTest(unittest.TestCase):
    def test_dry_run_then_apply_preserves_bom_and_crlf(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = root / "a.txt"
            b = root / "b.py"
            a.write_bytes(b"\xef\xbb\xbfhello world\r\nhello again\r\n")
            b.write_text("print('hello')\n# HELLO\n", encoding="utf-8")

            preview = replace_project_text(root, "hello", "hi", case_sensitive=False, apply=False)
            self.assertFalse(preview["applied"])
            self.assertEqual(preview["file_count"], 2)
            self.assertEqual(preview["occurrences"], 4)
            self.assertIn(b"hello world", a.read_bytes())

            done = replace_project_text(root, "hello", "hi", case_sensitive=False, apply=True)
            self.assertTrue(done["applied"])
            self.assertEqual(done["occurrences"], 4)
            raw = a.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertIn(b"\r\n", raw)
            self.assertNotIn(b"hello", raw.lower())
            self.assertNotIn("hello", b.read_text(encoding="utf-8").lower())

    def test_case_sensitive(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / "x.txt"
            p.write_text("foo Foo FOO foo", encoding="utf-8")
            done = replace_project_text(root, "foo", "bar", case_sensitive=True, apply=True)
            self.assertEqual(done["occurrences"], 2)
            self.assertEqual(p.read_text(encoding="utf-8"), "bar Foo FOO bar")


if __name__ == "__main__":
    unittest.main()
