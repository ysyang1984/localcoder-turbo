"""터미널 프로세스 관리와 툴체인(파이썬 환경/실행/Docker) 테스트."""

import sys
import tempfile
import time
import unittest
from pathlib import Path

from app import toolchain as tc
from app.procs import IS_WINDOWS, MAX_BUFFER_CHARS, ProcessManager, Session, quote


def wait_until(check, timeout=30.0, step=0.15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(step)
    return False


class QuoteTest(unittest.TestCase):
    def test_paths_with_spaces_are_quoted(self):
        q = quote(r"C:\my folder\app.py")
        self.assertIn("my folder", q)
        if IS_WINDOWS:
            self.assertTrue(q.startswith('"') and q.endswith('"'))
        else:
            # POSIX에서는 shlex.quote가 작은따옴표를 사용한다.
            self.assertTrue(q.startswith("'") and q.endswith("'"))


class RunCommandTest(unittest.TestCase):
    def test_can_run_only_known_types(self):
        self.assertTrue(tc.can_run("a.py"))
        self.assertTrue(tc.can_run("a.JS"))
        self.assertFalse(tc.can_run("README.md"))
        self.assertFalse(tc.can_run("data.csv"))

    def test_python_command_uses_selected_interpreter(self):
        cmd = tc.run_file_command("src/app.py", r"C:\venv\Scripts\python.exe")
        self.assertIn("python.exe", cmd)
        self.assertIn("src/app.py", cmd)
        self.assertIn("-u", cmd)          # 출력 버퍼링 없이 실행해야 실시간으로 보인다

    def test_python_argv_skips_the_shell(self):
        argv = tc.run_file_argv("src/app.py", r"C:\venv\Scripts\python.exe")
        self.assertEqual(argv[0], r"C:\venv\Scripts\python.exe")
        self.assertEqual(argv[1], "-u")
        self.assertEqual(argv[-1], "src/app.py")
        self.assertIsNone(tc.run_file_argv("a.ps1"))

    def test_unknown_extension_raises(self):
        with self.assertRaises(ValueError):
            tc.run_file_command("notes.md")

    def test_other_languages(self):
        self.assertIn("node", tc.run_file_command("a.js"))
        self.assertIn("bash", tc.run_file_command("a.sh"))


class VenvCommandTest(unittest.TestCase):
    def test_creates_installs_pip_and_requirements(self):
        cmd = tc.create_venv_command(r"C:\Python312\python.exe", ".venv")
        self.assertIn("-m venv", cmd)
        self.assertIn("pip install --upgrade pip", cmd)
        self.assertIn("requirements.txt", cmd)

    def test_venv_python_path(self):
        p = tc.venv_python(Path("/proj/.venv"))
        self.assertIn("python", p.name.lower())


class DockerCommandTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_compose_actions(self):
        self.assertIn("up --build", tc.docker_command("up", self.root))
        self.assertIn("up -d", tc.docker_command("up-d", self.root))
        self.assertIn("down", tc.docker_command("down", self.root))
        self.assertIn("logs -f", tc.docker_command("logs", self.root))

    def test_service_scoped_action(self):
        self.assertTrue(tc.docker_command("up", self.root, "web").endswith(" web"))

    def test_image_run_uses_env_file_when_present(self):
        self.assertNotIn("--env-file", tc.docker_command("image-run", self.root, image="x"))
        (self.root / ".env").write_text("A=1", encoding="utf-8")
        self.assertIn("--env-file .env", tc.docker_command("image-run", self.root, image="x"))

    def test_unknown_action_raises(self):
        with self.assertRaises(ValueError):
            tc.docker_command("nope", self.root)

    def test_find_compose_file(self):
        self.assertEqual(tc.find_compose_file(self.root), "")
        (self.root / "docker-compose.yml").write_text("services: {}", encoding="utf-8")
        self.assertEqual(tc.find_compose_file(self.root), "docker-compose.yml")

    def test_docker_info_without_any_docker_files(self):
        info = tc.docker_info(self.root)
        self.assertFalse(info["dockerfile"])
        self.assertEqual(info["compose_file"], "")
        self.assertIn("없습니다", info["message"])


class PythonEnvTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_fake_venv(self, name=".venv", version="3.12.7"):
        d = self.root / name
        (d / ("Scripts" if IS_WINDOWS else "bin")).mkdir(parents=True)
        tc.venv_python(d).write_text("", encoding="utf-8")
        (d / "pyvenv.cfg").write_text(f"version = {version}\n", encoding="utf-8")
        return d

    def test_finds_project_venv_and_reads_version(self):
        self._make_fake_venv()
        found = tc.find_project_venvs(self.root)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["label"], ".venv")
        self.assertEqual(found[0]["version"], "3.12.7")
        self.assertEqual(found[0]["kind"], "venv")

    def test_project_venv_comes_before_system(self):
        self._make_fake_venv()
        data = tc.python_environments(self.root)
        self.assertEqual(data["envs"][0]["kind"], "venv")
        self.assertEqual(data["active"]["kind"], "venv")

    def test_selection_is_reflected(self):
        self._make_fake_venv()
        target = str(tc.venv_python(self.root / ".venv"))
        data = tc.python_environments(self.root, target)
        self.assertTrue(data["active"]["selected"])
        self.assertEqual(data["active"]["path"], target)

    def test_requirements_flag(self):
        self.assertFalse(tc.python_environments(self.root)["has_requirements"])
        (self.root / "requirements.txt").write_text("flask", encoding="utf-8")
        self.assertTrue(tc.python_environments(self.root)["has_requirements"])


class ProcessTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pm = ProcessManager()

    def tearDown(self):
        self.pm.close_all()
        self._tmp.cleanup()

    def test_python_input_reaches_the_process(self):
        """F5로 띄운 파이썬의 input()은 stdin 파이프로 들어와야 한다."""
        script = self.root / "ask.py"
        script.write_text(
            "import sys\n"
            "print('PROMPT', flush=True)\n"
            "line = sys.stdin.readline()\n"
            "print('GOT:' + line, end='', flush=True)\n",
            encoding="utf-8",
        )
        s = self.pm.run_argv(
            self.root,
            [sys.executable, "-u", str(script)],
            "ask",
        )
        self.assertTrue(wait_until(lambda: "PROMPT" in s.read_from(0)[0], timeout=15))
        self.assertTrue(s.send_input("hello"))
        self.assertTrue(wait_until(lambda: "GOT:hello" in s.read_from(0)[0], timeout=15))
        self.assertTrue(wait_until(lambda: not s.is_running(), timeout=15))
        self.assertEqual(s.exit_code, 0)

    def test_task_runs_and_reports_exit_code(self):
        s = self.pm.run_task(self.root, "echo TASK-OK", "t")
        self.assertTrue(wait_until(lambda: not s.is_running()))
        text, _ = s.read_from(0)
        self.assertIn("TASK-OK", text)
        self.assertEqual(s.exit_code, 0)

    def test_task_failure_exit_code(self):
        cmd = "exit 3" if IS_WINDOWS else "exit 3"
        s = self.pm.run_task(self.root, cmd, "fail")
        self.assertTrue(wait_until(lambda: not s.is_running()))
        self.assertEqual(s.exit_code, 3)

    def test_shell_keeps_state_between_commands(self):
        s = self.pm.open_shell(self.root)
        self.assertTrue(wait_until(lambda: s.is_running(), timeout=10))
        time.sleep(0.8)

        set_cmd = "$LCT = 'kept'" if IS_WINDOWS else "LCT=kept"
        s.send_command(set_cmd)
        self.assertTrue(wait_until(lambda: not s.info()["busy"]))

        echo_cmd = "echo $LCT" if IS_WINDOWS else "echo $LCT"
        s.send_command(echo_cmd)
        self.assertTrue(wait_until(lambda: not s.info()["busy"]))

        text, _ = s.read_from(0)
        self.assertIn("kept", text)

    def test_sentinel_never_reaches_the_screen(self):
        s = self.pm.open_shell(self.root)
        self.assertTrue(wait_until(lambda: s.is_running(), timeout=10))
        time.sleep(0.8)
        s.send_command("echo visible")
        self.assertTrue(wait_until(lambda: not s.info()["busy"]))
        text, _ = s.read_from(0)
        self.assertIn("visible", text)
        self.assertNotIn("__LCT_DONE__", text)

    def test_read_from_offset_returns_only_new_output(self):
        s = self.pm.run_task(self.root, "echo one; echo two", "t")
        self.assertTrue(wait_until(lambda: not s.is_running()))
        _, seq = s.read_from(0)
        rest, _ = s.read_from(seq)
        self.assertEqual(rest, "")

    def test_kill_stops_a_long_command(self):
        cmd = "Start-Sleep -Seconds 60" if IS_WINDOWS else "sleep 60"
        s = self.pm.run_task(self.root, cmd, "sleeper")
        self.assertTrue(wait_until(lambda: s.is_running(), timeout=10))
        s.kill()
        self.assertTrue(wait_until(lambda: not s.is_running(), timeout=20))

    def test_buffer_is_capped(self):
        s = Session.__new__(Session)          # 프로세스 없이 버퍼 로직만 검사
        s.lock = __import__("threading").Lock()
        s.updated = __import__("threading").Event()
        s.chunks, s.seq, s.dropped = [], 0, 0
        for _ in range(200):
            Session._append(s, "x" * 5000)
        total = sum(len(c) for c in s.chunks)
        self.assertLessEqual(total, MAX_BUFFER_CHARS + 5000)
        self.assertGreater(s.dropped, 0)

    def test_close_removes_session(self):
        s = self.pm.open_shell(self.root)
        self.assertIsNotNone(self.pm.get(s.id))
        self.pm.close(s.id)
        self.assertIsNone(self.pm.get(s.id))

    def test_bad_command_does_not_crash_manager(self):
        s = Session("task", ["definitely-not-a-real-binary-xyz"], self.root, "bad")
        self.assertIsNone(s.proc)
        self.assertTrue(s.error)
        text, _ = s.read_from(0)
        self.assertIn("실행 실패", text)


if __name__ == "__main__":
    unittest.main()
