from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]


class DeploymentPathsTests(unittest.TestCase):
    def test_installed_paths_can_be_external(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td) / "data"
            models = Path(td) / "big models"
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT)
            env["LOCALCODER_DATA_DIR"] = str(data)
            env["LOCALCODER_MODELS_DIR"] = str(models)
            code = "import json; from app.paths import snapshot; print(json.dumps(snapshot()))"
            p = subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, text=True, check=True)
            d = json.loads(p.stdout)
            self.assertEqual(d["mode"], "installed")
            self.assertEqual(Path(d["data_root"]), data.resolve())
            self.assertEqual(Path(d["models_root"]), models.resolve())

    def test_source_mode_keeps_legacy_runtime_compatibility(self):
        env = dict(os.environ)
        env.pop("LOCALCODER_DATA_DIR", None)
        env.pop("LOCALCODER_MODELS_DIR", None)
        env.pop("LOCALCODER_PORTABLE", None)
        env["PYTHONPATH"] = str(ROOT)
        code = "from app.paths import deployment_mode, DATA_ROOT, APP_ROOT; print(deployment_mode()); print(DATA_ROOT); print(APP_ROOT/'runtime')"
        p = subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, text=True, check=True)
        lines = p.stdout.strip().splitlines()
        self.assertEqual(lines[0], "source")
        self.assertEqual(Path(lines[1]), Path(lines[2]))


class BackupRestoreTests(unittest.TestCase):
    def test_backup_excludes_models_and_restores_settings(self):
        import app.backup_restore as br
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "data"
            backups = root / "backups"
            root.mkdir(parents=True)
            (root / "product-settings.json").write_text('{"x":1}', encoding="utf-8")
            (root / "chats").mkdir(); (root / "chats" / "a.json").write_text("chat", encoding="utf-8")
            (root / "models").mkdir(); (root / "models" / "huge.bin").write_bytes(b"MODEL")
            old_root, old_backups = br.DATA_ROOT, br.BACKUPS_ROOT
            try:
                br.DATA_ROOT, br.BACKUPS_ROOT = root, backups
                made = br.create_backup()
                with zipfile.ZipFile(made["path"]) as zf:
                    names = set(zf.namelist())
                self.assertIn("data/product-settings.json", names)
                self.assertIn("data/chats/a.json", names)
                self.assertNotIn("data/models/huge.bin", names)
                (root / "product-settings.json").write_text('{"x":9}', encoding="utf-8")
                restored = br.restore_backup(made["path"], confirm=True)
                self.assertGreater(restored["restored_files"], 0)
                self.assertEqual((root / "product-settings.json").read_text(encoding="utf-8"), '{"x":1}')
            finally:
                br.DATA_ROOT, br.BACKUPS_ROOT = old_root, old_backups

    def test_restore_rejects_traversal(self):
        import app.backup_restore as br
        with tempfile.TemporaryDirectory() as td:
            z = Path(td) / "bad.zip"
            with zipfile.ZipFile(z, "w") as f:
                f.writestr("backup-manifest.json", "{}")
                f.writestr("data/../../evil.txt", "x")
            with self.assertRaises(RuntimeError):
                br.restore_backup(z, confirm=True)


class DeploymentPackagingTests(unittest.TestCase):
    def test_deployment_scripts_exist_and_update_has_rollback(self):
        names = [
            "INSTALL-LOCALCODER.ps1", "UNINSTALL-LOCALCODER.ps1", "FIRST-RUN-SETUP.ps1",
            "BUILD-PORTABLE.ps1", "BACKUP-LOCALCODER.ps1", "RESTORE-LOCALCODER.ps1",
            "UPDATE-LOCALCODER.ps1", "ACCEPTANCE-CLEAN-PC.ps1",
        ]
        for name in names:
            self.assertTrue((ROOT / "deployment" / name).is_file(), name)
        update = (ROOT / "deployment" / "UPDATE-LOCALCODER.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("자동 롤백", update)
        self.assertIn("compileall", update)

    def test_webui_has_deployment_endpoints_and_first_run_ui(self):
        web = (ROOT / "app" / "webui.py").read_text(encoding="utf-8")
        html = (ROOT / "app" / "ui" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "app" / "ui" / "p4features.js").read_text(encoding="utf-8")
        for route in ["/api/deployment/status", "/api/deployment/first-run", "/api/deployment/backup", "/api/deployment/restore"]:
            self.assertIn(route, web)
        self.assertIn('data-settings-tab="deployment"', html)
        self.assertIn("refreshDeployment", js)


if __name__ == "__main__":
    unittest.main()
