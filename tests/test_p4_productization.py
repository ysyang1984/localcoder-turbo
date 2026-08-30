from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app.product_settings import ProductSettings
from app import vector_index
from app import github_integration, update_manager


class ProductSettingsTest(unittest.TestCase):
    def test_persistence_validation_and_runtime_embedding_env(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "settings.json"
            st = ProductSettings(path)
            saved = st.update({
                "autocomplete": {"debounce_ms": 20, "enabled": False},
                "embedding": {"enabled": True, "base_url": "http://127.0.0.1:11434/v1/", "model": "embed-test", "api_key": "secret"},
                "vector_index": {"max_files": 999999, "max_chunks_per_file": 0},
            })
            self.assertEqual(saved["autocomplete"]["debounce_ms"], 250)
            self.assertFalse(saved["autocomplete"]["enabled"])
            self.assertEqual(saved["embedding"]["base_url"], "http://127.0.0.1:11434/v1")
            self.assertEqual(saved["vector_index"]["max_files"], 20000)
            self.assertEqual(saved["vector_index"]["max_chunks_per_file"], 1)
            self.assertEqual(os.environ.get("LOCALCODER_EMBEDDING_MODEL"), "embed-test")
            reloaded = ProductSettings(path)
            snap = reloaded.snapshot()
            self.assertEqual(snap["embedding"]["api_key"], "••••••••")
            self.assertTrue(snap["embedding"]["api_key_set"])
            reloaded.update({"embedding": {"enabled": False}})
            self.assertNotIn("LOCALCODER_EMBEDDING_BASE_URL", os.environ)


class VectorIndexTest(unittest.TestCase):
    @staticmethod
    def fake_embed(texts):
        rows = []
        for text in texts:
            low = text.lower()
            if "authentication" in low or "auth" in low or "token" in low:
                rows.append([1.0, 0.0])
            else:
                rows.append([0.0, 1.0])
        return rows

    def test_incremental_build_and_vector_search(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as idx:
            root = Path(td)
            (root / "auth.py").write_text("class AuthenticationService:\n    def validate_token(self): return True\n", encoding="utf-8")
            (root / "math.py").write_text("def add(a,b): return a+b\n", encoding="utf-8")
            with patch.object(vector_index, "INDEX_DIR", Path(idx)), \
                 patch("app.vector_index.embedding_config", return_value=("http://fake/v1", "fake-embed", "unused")), \
                 patch("app.vector_index.embed_texts", side_effect=self.fake_embed):
                first = vector_index.build(root, max_files=100, max_chunks_per_file=2)
                self.assertTrue(first["ready"])
                self.assertGreaterEqual(first["files"], 2)
                second = vector_index.build(root, max_files=100, max_chunks_per_file=2)
                self.assertEqual(second["built_chunks"], 0)
                self.assertGreaterEqual(second["skipped_files"], 2)
                result = vector_index.search(root, "authentication token", limit=5)
                self.assertEqual(result["search_mode"], "vector")
                self.assertEqual(result["items"][0]["path"], "auth.py")
                vector_index.clear(root)
                self.assertFalse(vector_index.status(root)["ready"])


class GithubIntegrationTest(unittest.TestCase):
    def _git(self, root: Path, *args: str):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)

    def test_status_detects_github_remote_without_gh(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._git(root, "init")
            self._git(root, "remote", "add", "origin", "git@github.com:example/demo.git")
            with patch("app.github_integration.shutil.which", return_value=None):
                st = github_integration.status(root)
            self.assertTrue(st["git"])
            self.assertEqual(st["github_repo"], "example/demo")
            self.assertFalse(st["ready"])


class UpdateManagerTest(unittest.TestCase):
    def test_zip_install_status(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vf = root / "VERSION"; vf.write_text("9.9.9\n", encoding="utf-8")
            with patch.object(update_manager, "PACKAGE_ROOT", root), patch.object(update_manager, "VERSION_FILE", vf):
                st = update_manager.status()
            self.assertEqual(st["version"], "9.9.9")
            self.assertEqual(st["install_type"], "zip")
            self.assertFalse(st["update_available"])


class P4UiStaticTest(unittest.TestCase):
    def test_settings_center_and_product_routes_are_wired(self):
        base = Path(__file__).resolve().parents[1]
        html = (base / "app/ui/index.html").read_text(encoding="utf-8")
        js = (base / "app/ui/p4features.js").read_text(encoding="utf-8")
        web = (base / "app/webui.py").read_text(encoding="utf-8")
        self.assertIn('id="settingsOverlay"', html)
        self.assertIn('<option value="vector">Vector Index</option>', html)
        self.assertIn('/api/product/settings', js)
        self.assertIn('/api/vector/index', js)
        self.assertIn('/api/github/pr', js)
        self.assertIn('/api/update/status', js)
        self.assertIn('path == "/api/product/settings"', web)
        self.assertIn('path == "/api/vector/status"', web)
        self.assertIn('mode == "vector"', web)


if __name__ == "__main__":
    unittest.main()
