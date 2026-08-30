"""터미널/프로세스 실행 관리.

두 가지 세션 종류를 같은 방식으로 다룬다.

- shell : 계속 살아 있는 셸(Ctrl+` 터미널). 명령을 stdin으로 밀어 넣고,
          끝나는 시점은 sentinel 줄로 판별한다.
- task  : 한 번 실행하고 끝나는 명령(파이썬 실행, docker build 등).
          자체적으로 종료되므로 종료 코드가 그대로 나온다.

표준 라이브러리만 쓴다. Windows에 ConPTY를 붙이려면 외부 패키지가 필요하므로
여기서는 파이프를 쓴다(대화형 프롬프트는 버퍼링될 수 있다).
"""

from __future__ import annotations

import codecs
import os
import shlex
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any


IS_WINDOWS = os.name == "nt"

# 세션 하나가 보관하는 최대 출력량(넘으면 앞에서 버린다).
MAX_BUFFER_CHARS = 400_000
# 동시에 열어 둘 수 있는 세션 수.
MAX_SESSIONS = 8

# 셸 세션에서 명령이 끝났음을 알리는 표식.
SENTINEL = "__LCT_DONE__"

# 셸을 띄운 직후 넣는 초기화(한글 깨짐 방지 + 프롬프트 소음 제거).
_PS_INIT = (
    "$ProgressPreference='SilentlyContinue';"
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "$OutputEncoding=[Text.Encoding]::UTF8;"
)


def shell_argv() -> list[str]:
    if IS_WINDOWS:
        return ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", "-"]
    return ["/bin/bash", "-i"]


def quote(path: str) -> str:
    """실행할 명령에 경로를 안전하게 끼워 넣는다."""
    if IS_WINDOWS:
        return '"' + str(path).replace('"', '`"') + '"'
    return shlex.quote(str(path))


class Session:
    def __init__(
        self,
        kind: str,
        argv: list[str],
        cwd: Path,
        title: str,
        env: dict[str, str] | None = None,
    ) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind                    # "shell" | "task"
        self.title = title
        self.cwd = str(cwd)
        self.created = time.time()

        self.lock = threading.Lock()
        self.updated = threading.Event()
        self.chunks: list[str] = []         # 순서대로 쌓이는 출력 조각
        self.seq = 0                        # 지금까지 만든 조각 수
        self.dropped = 0                    # 버퍼가 넘쳐 버린 조각 수
        self.exit_code: int | None = None
        self.busy = kind == "task"          # 명령 실행 중인지
        self.error = ""

        full_env = os.environ.copy()
        if env:
            full_env.update(env)

        creationflags = 0
        popen_kwargs: dict[str, Any] = {}
        if IS_WINDOWS:
            # 콘솔 창이 뜨지 않게 하고, 프로세스 그룹을 만들어 트리째 종료할 수 있게 한다.
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            # kill()에서 자식 프로세스 그룹만 종료하도록 부모(웹서버)와 분리한다.
            popen_kwargs["start_new_session"] = True

        try:
            self.proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                env=full_env,
                creationflags=creationflags,
                **popen_kwargs,
            )
        except (OSError, ValueError) as exc:
            self.proc = None
            self.exit_code = -1
            self.busy = False
            self.error = f"실행할 수 없습니다: {exc}"
            self._append(f"[실행 실패] {exc}\n")
            return

        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._waiter, daemon=True).start()

        if kind == "shell":
            self._write_raw(_PS_INIT + "\n" if IS_WINDOWS else "")

    # ── 출력 ────────────────────────────────────────────────
    def _append(self, text: str) -> None:
        if not text:
            return
        with self.lock:
            self.chunks.append(text)
            self.seq += 1
            total = sum(len(c) for c in self.chunks)
            while total > MAX_BUFFER_CHARS and len(self.chunks) > 1:
                total -= len(self.chunks.pop(0))
                self.dropped += 1
        self.updated.set()

    def _reader(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        stream = self.proc.stdout
        try:
            while True:
                raw = stream.read(2048)
                if not raw:
                    break
                text = decoder.decode(raw)
                if not text:
                    continue
                if self.kind == "shell" and SENTINEL in text:
                    text = self._consume_sentinel(text)
                self._append(text)
        except (OSError, ValueError):
            pass
        finally:
            tail = decoder.decode(b"", final=True)
            if tail:
                self._append(tail)
            self.updated.set()

    def _consume_sentinel(self, text: str) -> str:
        """sentinel 줄을 출력에서 걷어 내고 종료 코드를 기록한다."""
        out_lines = []
        for line in text.split("\n"):
            if SENTINEL in line:
                digits = "".join(ch for ch in line.split(SENTINEL, 1)[1] if ch.isdigit())
                with self.lock:
                    self.exit_code = int(digits) if digits else 0
                    self.busy = False
                continue
            out_lines.append(line)
        return "\n".join(out_lines)

    def _waiter(self) -> None:
        try:
            code = self.proc.wait()
        except Exception:
            code = -1
        with self.lock:
            self.exit_code = code
            self.busy = False
        self.close_pipes()
        self.updated.set()

    # ── 입력 ────────────────────────────────────────────────
    def _write_raw(self, data: str) -> bool:
        if not self.proc or not self.proc.stdin:
            return False
        try:
            self.proc.stdin.write(data.encode("utf-8", errors="replace"))
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def send_command(self, command: str) -> bool:
        """셸 세션에 명령 한 줄을 보내고 종료 표식을 함께 넣는다."""
        if self.kind != "shell":
            payload = command if command.endswith("\n") else command + "\n"
            return self._write_raw(payload)
        with self.lock:
            self.busy = True
            self.exit_code = None
        # 입력한 명령을 화면에도 남긴다(파이프라서 에코가 없다).
        self._append(f"\n\x1b[36m> {command}\x1b[0m\n")
        marker = (
            f'Write-Host "{SENTINEL}$LASTEXITCODE"'
            if IS_WINDOWS
            else f'echo "{SENTINEL}$?"'
        )
        return self._write_raw(f"{command}\n{marker}\n")

    def send_input(self, data: str) -> bool:
        """실행 중인 프로그램의 stdin으로 한 줄을 보낸다.

        파이프에는 에코가 없으므로 보낸 내용을 화면 버퍼에도 남긴다.
        input()은 줄바꿈까지 읽으므로 끝에 개행이 없으면 붙인다.
        """
        if data is None:
            return False
        if not data.endswith("\n"):
            data += "\n"
        ok = self._write_raw(data)
        if ok:
            self._append(data)
        return ok

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def close_pipes(self) -> None:
        """stdin/stdout 핸들을 정리한다(세션을 많이 열고 닫아도 새지 않게)."""
        if not self.proc:
            return
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                if stream and not stream.closed:
                    stream.close()
            except (OSError, ValueError):
                pass

    def kill(self) -> None:
        if not self.proc:
            return
        if self.proc.poll() is not None:
            self.close_pipes()
            return
        try:
            if IS_WINDOWS:
                # 자식까지 함께 정리한다(python -m venv, docker build 등).
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self._append("\n[중지됨]\n")
        self.updated.set()

    # ── 조회 ────────────────────────────────────────────────
    def read_from(self, offset: int) -> tuple[str, int]:
        """offset(누적 조각 번호) 이후의 출력을 모아 돌려준다."""
        with self.lock:
            first = self.seq - len(self.chunks)
            start = max(0, offset - first)
            text = "".join(self.chunks[start:])
            return text, self.seq

    def info(self) -> dict[str, Any]:
        with self.lock:
            return {
                "id": self.id,
                "kind": self.kind,
                "title": self.title,
                "cwd": self.cwd,
                "running": self.is_running(),
                "busy": self.busy,
                "exit_code": self.exit_code,
                "seq": self.seq,
                "error": self.error,
                "created": self.created,
            }


class ProcessManager:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()

    def _prune(self) -> None:
        """끝난 세션이 쌓이면 오래된 것부터 정리한다."""
        with self.lock:
            if len(self.sessions) <= MAX_SESSIONS:
                return
            done = [s for s in self.sessions.values() if not s.is_running()]
            done.sort(key=lambda s: s.created)
            for s in done[: len(self.sessions) - MAX_SESSIONS]:
                self.sessions.pop(s.id, None)

    def open_shell(self, cwd: Path, title: str = "터미널") -> Session:
        session = Session("shell", shell_argv(), cwd, title)
        with self.lock:
            self.sessions[session.id] = session
        self._prune()
        return session

    def run_task(
        self,
        cwd: Path,
        command: str,
        title: str,
        env: dict[str, str] | None = None,
    ) -> Session:
        """명령 한 줄을 셸을 통해 실행하는 일회성 세션."""
        if IS_WINDOWS:
            argv = ["powershell.exe", "-NoLogo", "-NoProfile", "-Command",
                    _PS_INIT + command]
        else:
            argv = ["/bin/bash", "-lc", command]
        session = Session("task", argv, cwd, title, env)
        session._append(f"\x1b[36m> {command}\x1b[0m\n")
        with self.lock:
            self.sessions[session.id] = session
        self._prune()
        return session

    def run_argv(
        self,
        cwd: Path,
        argv: list[str],
        title: str,
        display: str | None = None,
        env: dict[str, str] | None = None,
    ) -> Session:
        """실행 파일을 직접 띄운다. stdin이 그 프로세스에 연결되어 input()이 동작한다."""
        merged = {
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        }
        if env:
            merged.update(env)
        session = Session("task", argv, cwd, title, merged)
        shown = display or " ".join(argv)
        session._append(f"\x1b[36m> {shown}\x1b[0m\n")
        with self.lock:
            self.sessions[session.id] = session
        self._prune()
        return session

    def get(self, session_id: str) -> Session | None:
        with self.lock:
            return self.sessions.get(session_id)

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            items = list(self.sessions.values())
        return [s.info() for s in sorted(items, key=lambda s: s.created)]

    def close(self, session_id: str) -> bool:
        session = self.get(session_id)
        if not session:
            return False
        session.kill()
        session.close_pipes()
        with self.lock:
            self.sessions.pop(session_id, None)
        return True

    def close_all(self) -> None:
        for session_id in list(self.sessions):
            self.close(session_id)
