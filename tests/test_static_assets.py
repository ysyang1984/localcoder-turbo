from __future__ import annotations

from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit

from app.webui import UI_DIR, resolve_ui_asset


ROOT = Path(__file__).resolve().parents[1]


class StaticAssetRoutingTest(unittest.TestCase):
    def test_every_ui_asset_referenced_by_index_resolves(self):
        html = (UI_DIR / "index.html").read_text(encoding="utf-8")
        refs = [
            match.group(1)
            for match in re.finditer(r'(?:src|href)="([^"]+)"', html)
            if match.group(1).startswith("/ui/")
        ]
        self.assertGreaterEqual(len(refs), 30)
        missing = []
        for ref in refs:
            path = urlsplit(ref).path
            resolved = resolve_ui_asset(path[4:])
            if resolved is None:
                missing.append(ref)
        self.assertEqual(missing, [])

    def test_codemirror_markdown_mode_does_not_alias_custom_markdown_renderer(self):
        vendor = resolve_ui_asset("vendor/codemirror/mode/markdown/markdown.js")
        custom = resolve_ui_asset("markdown.js")
        self.assertIsNotNone(vendor)
        self.assertIsNotNone(custom)
        self.assertNotEqual(vendor, custom)
        self.assertIn('CodeMirror.defineMode("markdown"', vendor.read_text(encoding="utf-8"))
        self.assertIn("window.MD = window.MD ||", custom.read_text(encoding="utf-8"))

    def test_nested_assets_preserve_their_directories(self):
        js = resolve_ui_asset("vendor/codemirror/lib/codemirror.js")
        css = resolve_ui_asset("vendor/codemirror/lib/codemirror.css")
        self.assertEqual(js, (UI_DIR / "vendor/codemirror/lib/codemirror.js").resolve())
        self.assertEqual(css, (UI_DIR / "vendor/codemirror/lib/codemirror.css").resolve())

    def test_ui_asset_traversal_is_rejected(self):
        for bad in (
            "../webui.py",
            "%2e%2e/webui.py",
            "vendor/../../../webui.py",
            r"vendor\..\..\webui.py",
        ):
            self.assertIsNone(resolve_ui_asset(bad), bad)


if __name__ == "__main__":
    unittest.main()
