from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from app.text_search import search_text

ROOT = Path(__file__).resolve().parents[1]


class EditorProductivityTest(unittest.TestCase):
    def test_project_exact_text_search(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "alpha.py").write_text(
                "def greet():\n    token = 'NeedleValue'\n    return token\n", encoding="utf-8"
            )
            (root / "src" / "beta.js").write_text(
                "const x = 'needlevalue';\n", encoding="utf-8"
            )
            d = search_text(root, "NeedleValue", case_sensitive=False, limit=20)
            self.assertGreaterEqual(len(d["hits"]), 2)
            paths = {h["path"] for h in d["hits"]}
            self.assertIn("src/alpha.py", paths)
            self.assertIn("src/beta.js", paths)

            exact = search_text(root, "NeedleValue", case_sensitive=True, limit=20)
            self.assertEqual([h["path"] for h in exact["hits"]], ["src/alpha.py"])

    def test_editor_tools_are_loaded_and_ui_contract_exists(self):
        html = (ROOT / "app/ui/index.html").read_text(encoding="utf-8")
        js = (ROOT / "app/ui/editor_tools.js").read_text(encoding="utf-8")
        app = (ROOT / "app/ui/app.js").read_text(encoding="utf-8")
        css = (ROOT / "app/ui/style.css").read_text(encoding="utf-8")

        self.assertIn('/ui/editor_tools.js?v=1.9.0', html)
        for element_id in (
            "textSearch", "textSearchInput", "textSearchResults", "focusBtn", "focusExit",
            "textReplaceToggle", "textReplaceInput", "replaceOnce", "replaceCurrentAll",
            "replaceOpenAll", "replaceProjectAll", "trafficClose", "trafficMinimize", "trafficFocus"
        ):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn('/api/text/search', js)
        self.assertIn('/api/text/replace', js)
        self.assertIn('/api/diff/compare', js)
        self.assertIn('replaceCurrentAll', js)
        self.assertIn('replaceOpenAll', js)
        self.assertIn('replaceProjectAll', js)
        self.assertIn('trafficClose', js)
        self.assertIn('trafficMinimize', js)
        self.assertIn('trafficFocus', js)
        self.assertIn('mod && !e.shiftKey && e.key.toLowerCase() === "f"', js)
        self.assertIn('LocalCoderEditorTools.init', app)
        self.assertIn('label: "복사"', app)
        self.assertIn('label: "붙여넣기"', app)
        self.assertIn('label: "현재 파일과 Diff"', app)
        self.assertIn('.window.editor-focus .titlebar', css)
        self.assertIn('.window.editor-aux-minimized .body', css)

    def test_codemirror_adapter_supports_productivity_actions(self):
        js = (ROOT / "app/ui/codemirror_editor.js").read_text(encoding="utf-8")
        self.assertIn('replaceSelection(text)', js)
        self.assertIn('revealRange(start, end)', js)


if __name__ == "__main__":
    unittest.main()
