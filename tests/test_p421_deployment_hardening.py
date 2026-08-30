from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEP = ROOT / "deployment"


def text(name: str) -> str:
    return (DEP / name).read_text(encoding="utf-8-sig")


class DeploymentCopyPolicyTests(unittest.TestCase):
    def test_projects_runtime_state_and_reparse_points_are_excluded(self):
        common = text("DEPLOYMENT-COMMON.ps1")
        self.assertIn("'projects'", common)
        self.assertIn("Test-LocalCoderReparsePoint", common)
        self.assertIn("[System.IO.FileAttributes]::ReparsePoint", common)
        # Runtime is allow-listed to binary runtimes only, not mutable JSON state.
        self.assertIn("@('ovms','ovms_2026.4')", common)
        self.assertNotIn("webui-state.json", common)

        install = text("INSTALL-LOCALCODER.ps1")
        portable = text("BUILD-PORTABLE.ps1")
        self.assertIn("Copy-LocalCoderProgramFiles", install)
        self.assertIn("Copy-LocalCoderProgramFiles", portable)
        self.assertIn("--root \"$InstallDir\"", install)
        self.assertIn("py -3.12 -c \"import sys\"", install)
        self.assertIn("--root \"%~dp0\"", portable)
        self.assertIn("py -3.12 -c \"import sys\"", portable)

    def test_portable_models_go_to_data_not_runtime(self):
        common = text("DEPLOYMENT-COMMON.ps1")
        self.assertIn("data\\models", common)
        self.assertNotIn("DestinationRoot 'runtime\\models'", common)


class FirstRunContractTests(unittest.TestCase):
    def test_first_run_fails_on_missing_mandatory_dependencies(self):
        script = text("FIRST-RUN-SETUP.ps1")
        self.assertIn("First Run 실패", script)
        self.assertIn("exit 2", script)
        self.assertIn("Python 3.12+", script)
        self.assertIn("Coder OVMS runtime", script)
        # Success is printed only after the mandatory blocker branch.
        self.assertLess(script.index("exit 2"), script.index("First Run 필수 의존성 확인 완료"))

    def test_installer_propagates_first_run_failure(self):
        install = text("INSTALL-LOCALCODER.ps1")
        self.assertIn("FIRST-RUN-SETUP.ps1", install)
        # Installer itself is ErrorActionPreference=Stop and does not print completion
        # until after the first-run invocation.
        self.assertLess(install.index("FIRST-RUN-SETUP.ps1') -InstallRecommended"), install.index("설치 완료"))
        portable = text("BUILD-PORTABLE.ps1")
        self.assertIn("if errorlevel 1 exit /b %errorlevel%", portable)


class UninstallContractTests(unittest.TestCase):
    def test_uninstall_uses_pid_file_and_process_tree_kill(self):
        script = text("UNINSTALL-LOCALCODER.ps1")
        self.assertIn("webui.pid", script)
        self.assertIn("recordRoot -eq $InstallDir", script)
        self.assertIn("app\\.webui", script)
        self.assertIn("taskkill.exe /PID", script)
        self.assertIn("/T /F", script)
        self.assertIn("20", script)  # retry window for delayed rmdir

    def test_webui_pid_file_lifecycle(self):
        # Real WebUI smoke: installed data root receives webui.pid and graceful
        # shutdown removes it. No model server is started.
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            work = td / "work"
            data = td / "data"
            work.mkdir()
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT)
            env["LOCALCODER_DATA_DIR"] = str(data)
            env["LOCALCODER_MODELS_DIR"] = str(data / "models")
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            # Windows has no SIGINT delivery to another process. Ctrl+Break is the
            # only console signal that can be sent, and it requires the child to own
            # its own process group.
            popen_kwargs: dict = {}
            if os.name == "nt":
                popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            proc = subprocess.Popen(
                [sys.executable, "-m", "app.webui", "--root", str(work), "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                **popen_kwargs,
            )
            pid_path = data / "webui.pid"
            try:
                deadline = time.time() + 15
                while time.time() < deadline and not pid_path.exists():
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=2)
                        self.fail(f"webui exited early: {out}\n{err}")
                    time.sleep(0.1)
                self.assertTrue(pid_path.exists(), "webui.pid was not created")
                rec = json.loads(pid_path.read_text(encoding="utf-8"))
                self.assertEqual(rec["pid"], proc.pid)
                self.assertEqual(rec["ui_port"], port)
            finally:
                if proc.poll() is None:
                    interrupt = signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT
                    proc.send_signal(interrupt)
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill(); proc.wait(timeout=5)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()
            # A graceful console interrupt must clean the PID record.
            self.assertFalse(pid_path.exists())


if __name__ == "__main__":
    unittest.main()
