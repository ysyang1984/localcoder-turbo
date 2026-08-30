import tempfile
from pathlib import Path
import unittest

from app.tools import RepoTools


class RepoToolsTest(unittest.TestCase):
    def test_read_replace_and_guard(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / "a.py"
            p.write_text("x = 1\nprint(x)\n", encoding="utf-8")
            tools = RepoTools(root)

            out = tools.tool_read_file("a.py", 1, 2)
            self.assertTrue(out.ok)
            self.assertIn("x = 1", out.output)

            out = tools.tool_replace_text("a.py", "x = 1", "x = 2")
            self.assertTrue(out.ok)
            self.assertIn("x = 2", p.read_text(encoding="utf-8"))

            with self.assertRaises(ValueError):
                tools._resolve("../outside.txt")

    def test_replace_preserves_bom_and_crlf(self):
        from app.tools import BOM

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / "hello.ps1"
            p.write_bytes(BOM + "Write-Host 1\r\nWrite-Host 2\r\n".encode("utf-8"))
            tools = RepoTools(root)
            out = tools.tool_replace_text("hello.ps1", "Write-Host 2", "Write-Host 3")
            self.assertTrue(out.ok)
            raw = p.read_bytes()
            self.assertTrue(raw.startswith(BOM))
            self.assertIn(b"\r\n", raw)
            self.assertNotIn(b"Write-Host 2", raw)
            self.assertIn("Write-Host 3".encode("utf-8"), raw)

    def test_write_new_file_keeps_crlf_if_given(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tools = RepoTools(root)
            out = tools.tool_write_file("a.bat", "echo 1\r\necho 2\r\n")
            self.assertTrue(out.ok)
            raw = (root / "a.bat").read_bytes()
            self.assertIn(b"\r\n", raw)
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))

    def test_write_pptx_stays_in_root_and_opens(self):
        import zipfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tools = RepoTools(root)
            out = tools.tool_write_pptx(
                "decks/demo.pptx",
                title="데모",
                slides_json='[{"title":"소개","bullets":["하나","둘"]},{"title":"끝","body":"감사합니다"}]',
            )
            self.assertTrue(out.ok, out.output)
            p = root / "decks" / "demo.pptx"
            self.assertTrue(p.is_file())
            with zipfile.ZipFile(p) as zf:
                names = set(zf.namelist())
            self.assertIn("ppt/slides/slide1.xml", names)
            self.assertIn("ppt/slides/slide2.xml", names)
            self.assertIn("[Content_Types].xml", names)
            xml = zipfile.ZipFile(p).read("ppt/slides/slide1.xml").decode("utf-8")
            self.assertIn("소개", xml)

            bad = tools.tool_write_pptx("notes.txt", title="x")
            self.assertFalse(bad.ok)

    def test_search_web_empty_query(self):
        with tempfile.TemporaryDirectory() as td:
            tools = RepoTools(td)
            out = tools.tool_search_web("  ")
            self.assertFalse(out.ok)

    def test_dangerous_command(self):
        with tempfile.TemporaryDirectory() as td:
            tools = RepoTools(td)
            self.assertIsNotNone(tools._is_dangerous_command("shutdown /s /t 0"))
            self.assertIsNone(tools._is_dangerous_command("git status"))


if __name__ == "__main__":
    unittest.main()
