from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CodeMirrorEditorCoreTest(unittest.TestCase):
    def test_editor_markup_uses_codemirror_not_textarea_overlay_stack(self):
        html = (ROOT / "app/ui/index.html").read_text(encoding="utf-8")
        self.assertIn('/ui/vendor/codemirror/lib/codemirror.css?v=5.58.3', html)
        self.assertIn('/ui/vendor/codemirror/lib/codemirror.js?v=5.58.3', html)
        self.assertIn('/ui/codemirror_editor.js?v=1.9.0', html)
        self.assertNotIn('/ui/editor_selection.js', html)
        # highlight.js는 Markdown preview 용도로만 유지되며 편집기 DOM에는 연결되지 않는다.
        self.assertIn('/ui/highlight.js?v=1.9.0', html)
        self.assertNotIn('id="highlightCode"', html)
        self.assertNotIn('id="autocompleteGhost"', html)
        self.assertNotIn('<div class="gutter" id="gutter">', html)
        self.assertIn('class="code-area codemirror-area"', html)

    def test_occurrences_are_codemirror_document_marks(self):
        adapter = (ROOT / "app/ui/codemirror_editor.js").read_text(encoding="utf-8")
        css = (ROOT / "app/ui/style.css").read_text(encoding="utf-8")
        self.assertIn('cm.markText(', adapter)
        self.assertIn('className: "cm-lct-occurrence"', adapter)
        self.assertIn('.cm-lct-occurrence', css)
        # 구형 픽셀/DOM range 오버레이 경로를 다시 쓰지 않는다.
        self.assertNotIn('CSS.highlights.set', adapter)
        self.assertNotIn('rangesForMatches', adapter)
        self.assertNotIn('selection-active', adapter)

    def test_codemirror_adapter_preserves_textarea_compatibility_api(self):
        adapter = (ROOT / "app/ui/codemirror_editor.js").read_text(encoding="utf-8")
        for token in (
            'get value()', 'set value(v)', 'get selectionStart()', 'get selectionEnd()',
            'setSelectionRange(', 'setRangeText(', 'addEventListener,', 'dispatchEvent(ev)',
            'setLanguage(lang, path)', 'showGhost,', 'clearGhost,',
        ):
            self.assertIn(token, adapter)
        app = (ROOT / "app/ui/app.js").read_text(encoding="utf-8")
        self.assertIn('window.LCTCodeMirror.create(rawCode', app)
        self.assertIn('code.setLanguage(t.lang, t.path)', app)

    def test_ai_completion_uses_codemirror_ghost_when_available(self):
        p3 = (ROOT / "app/ui/p3features.js").read_text(encoding="utf-8")
        self.assertIn('code.showGhost', p3)
        self.assertIn('code.clearGhost', p3)
        self.assertIn('code.setRangeText', p3)

    def test_vendored_codemirror_is_offline_and_mit_licensed(self):
        vendor = ROOT / "app/ui/vendor/codemirror"
        self.assertTrue((vendor / "lib/codemirror.js").exists())
        self.assertTrue((vendor / "lib/codemirror.css").exists())
        info = (vendor / "VERSION.txt").read_text(encoding="utf-8")
        self.assertIn("CodeMirror 5.58.3", info)
        self.assertIn("MIT", info)
        for mode in (
            "javascript", "python", "xml", "css", "htmlmixed", "markdown",
            "shell", "powershell", "clike", "go", "rust", "ruby", "sql",
            "yaml", "toml", "properties", "dockerfile", "jsx",
        ):
            self.assertTrue((vendor / "mode" / mode / f"{mode}.js").exists(), mode)

    def test_ui_assets_are_not_stored_by_browser_cache(self):
        webui = (ROOT / "app/webui.py").read_text(encoding="utf-8")
        self.assertIn('self.send_header("Cache-Control", "no-store")', webui)
        html = (ROOT / "app/ui/index.html").read_text(encoding="utf-8")
        self.assertIn('/ui/style.css?v=1.9.0', html)
        self.assertIn('/ui/app.js?v=1.9.0', html)


if __name__ == "__main__":
    unittest.main()
