"""LocalCoder Turbo WebUI 런처.

WebUI 서버를 켜고 끄고, 켤 때 포트를 바꾸기 위한 작은 창.
최소화하면 트레이로 숨고, 트레이 아이콘 우클릭으로 제어한다.
기존 app/ 코드는 건드리지 않고 `python -m app.webui` 를 자식 프로세스로만 띄운다.

빌드:
    python launcher/build_launcher.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
import urllib.error
import urllib.request
import webbrowser

# 트레이는 선택 기능이다. 없으면 최소화가 평소처럼 동작하고 나머지는 그대로 쓴다.
try:
    import pystray
    from PIL import Image, ImageDraw
    TRAY_OK = True
except ImportError:  # pragma: no cover - 환경에 따라 없을 수 있다
    pystray = None
    TRAY_OK = False


APP_NAME = "LocalCoder Turbo 런처"
DEFAULT_PORT = 8765
SETTINGS_NAME = "launcher-settings.json"
POLL_SEC = 2.0
# /api/status 는 내부에서 OVMS 를 1.5초까지 기다린다. 그보다 짧게 잡으면
# 클라이언트가 먼저 소켓을 끊어 서버 콘솔에 WinError 10053 트레이스백이 쌓인다.
PROBE_TIMEOUT = 6.0
START_WAIT_SEC = 90.0


def project_root() -> Path:
    """app/ 패키지가 있는 프로젝트 루트를 찾는다.

    - 개발 중에는 이 파일의 부모의 부모.
    - PyInstaller 로 묶인 exe 는 exe 가 놓인 폴더부터 위로 올라가며 찾는다.
      (보통 프로젝트 루트나 launcher/ 안에 둔다)
    """
    if getattr(sys, "frozen", False):
        start = Path(sys.executable).resolve().parent
    else:
        start = Path(__file__).resolve().parent.parent
    for candidate in (start, *start.parents):
        if (candidate / "app" / "webui.py").is_file():
            return candidate
    return start


ROOT = project_root()


def find_python() -> str:
    """webui 를 실행할 파이썬. exe 로 묶였을 때는 시스템 파이썬을 찾아야 한다."""
    if not getattr(sys, "frozen", False):
        return sys.executable
    env = os.environ.get("LOCALCODER_PYTHON", "").strip()
    if env and Path(env).is_file():
        return env
    for name in ("python.exe", "py.exe"):
        for base in (
            Path(sys.base_prefix),
            Path("C:/Python314"), Path("C:/Python313"), Path("C:/Python312"),
        ):
            candidate = base / name
            if candidate.is_file():
                return str(candidate)
    # PATH 에서 찾는다.
    from shutil import which
    return which("python") or which("py") or "python"


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def probe_status(port: int, timeout: float = PROBE_TIMEOUT) -> dict | None:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/status", timeout=timeout
        ) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None


def make_tray_image(running: bool):
    """트레이 아이콘. 실행 중이면 초록, 정지면 회색 원."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fill = (26, 127, 55, 255) if running else (122, 122, 122, 255)
    d.ellipse((6, 6, size - 6, size - 6), fill=fill)
    # 가운데 'L' 자 홈을 파서 정지/실행을 색 말고도 구분되게 한다.
    d.rectangle((26, 20, 32, 40), fill=(255, 255, 255, 255))
    d.rectangle((26, 34, 44, 40), fill=(255, 255, 255, 255))
    return img


class Launcher:
    def __init__(self, master: tk.Tk) -> None:
        self.master = master
        self.proc: subprocess.Popen | None = None
        self.reader: threading.Thread | None = None
        self.lines: queue.Queue[str] = queue.Queue()
        self._calls: queue.Queue = queue.Queue()   # 작업 스레드 -> 메인 스레드
        self.settings_path = ROOT / "runtime" / SETTINGS_NAME
        self.stopping = False
        self.tray = None
        self.tray_thread: threading.Thread | None = None
        self.hidden = False
        self._tray_running = False   # 아이콘/메뉴에 반영된 마지막 상태
        self._quitting = False
        self._quit_pending = False   # 서버 종료를 기다렸다가 닫는 중
        # 트레이 스레드에서 tkinter 변수(StringVar)를 읽으면
        # "main thread is not in main loop" 로 그 스레드가 죽는다.
        # 메뉴 라벨에 쓸 값은 메인 스레드에서 평범한 속성으로 복사해 둔다.
        self._port_cache = DEFAULT_PORT
        self._after_ids: list[str] = []
        self.busy = False
        # 상태 조회는 최대 몇 초씩 걸린다. UI 스레드에서 하면 창이 얼어붙으므로
        # 전용 스레드가 주기적으로 채워 두고 화면은 그 값만 읽는다.
        self._status: dict | None = None
        self._status_lock = threading.Lock()

        master.title(APP_NAME)
        master.geometry("640x460")
        master.minsize(560, 400)

        self._build_ui()
        self._load_settings()
        self._start_tray()
        self._status_thread = threading.Thread(target=self._status_worker, daemon=True)
        self._status_thread.start()
        self._tick()
        self._drain()
        master.protocol("WM_DELETE_WINDOW", self.on_close)
        # 최소화(Iconify)를 가로채 트레이로 숨긴다.
        master.bind("<Unmap>", self._on_unmap)

    # ── UI ────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        pad = {"padx": 10, "pady": 6}

        top = ttk.Frame(self.master)
        top.pack(fill="x", **pad)

        ttk.Label(top, text="WebUI 포트").pack(side="left")
        self.port_var = tk.StringVar(value=str(DEFAULT_PORT))
        self.port_entry = ttk.Entry(top, textvariable=self.port_var, width=8)
        self.port_entry.pack(side="left", padx=(6, 14))

        self.start_btn = ttk.Button(top, text="서버 시작", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(top, text="서버 중지", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        self.open_btn = ttk.Button(top, text="브라우저 열기", command=self.open_browser,
                                   state="disabled")
        self.open_btn.pack(side="left")

        info = ttk.Frame(self.master)
        info.pack(fill="x", **pad)
        self.state_var = tk.StringVar(value="● 정지됨")
        self.state_lbl = ttk.Label(info, textvariable=self.state_var, font=("Segoe UI", 10, "bold"))
        self.state_lbl.pack(side="left")
        self.detail_var = tk.StringVar(value="")
        ttk.Label(info, textvariable=self.detail_var, foreground="#555").pack(
            side="left", padx=10)

        urlrow = ttk.Frame(self.master)
        urlrow.pack(fill="x", padx=10)
        self.url_var = tk.StringVar(value="")
        ttk.Label(urlrow, textvariable=self.url_var, foreground="#0a58ca").pack(side="left")

        # 시작/중지 진행바. 평소에는 숨겨 두고 작업 중에만 보인다.
        busyrow = ttk.Frame(self.master)
        busyrow.pack(fill="x", padx=10, pady=(6, 0))
        self.progress = ttk.Progressbar(busyrow, mode="indeterminate", length=200)
        self.busy_var = tk.StringVar(value="")
        ttk.Label(busyrow, textvariable=self.busy_var, foreground="#b26a00").pack(side="left")

        ttk.Separator(self.master).pack(fill="x", pady=(8, 0))
        ttk.Label(self.master, text="서버 로그").pack(anchor="w", padx=10, pady=(6, 0))

        box = ttk.Frame(self.master)
        box.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        self.log = tk.Text(box, wrap="none", height=12, font=("Consolas", 9),
                           background="#1e1e1e", foreground="#d4d4d4", insertbackground="#d4d4d4")
        bar = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=bar.set, state="disabled")
        self.log.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")

        bottom = ttk.Frame(self.master)
        bottom.pack(fill="x", padx=10, pady=(0, 10))
        hint = "최소화하면 트레이로 숨습니다 (트레이 아이콘 우클릭 = 메뉴)" if TRAY_OK else ""
        ttk.Label(bottom, text=hint, foreground="#777").pack(side="left")
        ttk.Button(bottom, text="로그 지우기", command=self.clear_log).pack(side="right")
        ttk.Button(bottom, text="트레이로 숨기기", command=self.minimize_to_tray).pack(
            side="right", padx=6)

    def write(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # ── 설정 ──────────────────────────────────────────────────────
    def _load_settings(self) -> None:
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8-sig"))
            port = int(data.get("port") or DEFAULT_PORT)
            if 1024 <= port <= 65535:
                self.port_var.set(str(port))
        except (OSError, ValueError, TypeError):
            pass

    def _save_settings(self) -> None:
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            self.settings_path.write_text(
                json.dumps({"port": self.read_port(DEFAULT_PORT)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def read_port(self, fallback: int | None = None) -> int:
        raw = (self.port_var.get() or "").strip()
        try:
            port = int(raw)
        except ValueError:
            if fallback is not None:
                return fallback
            raise ValueError("포트는 숫자여야 합니다.")
        if not 1024 <= port <= 65535:
            if fallback is not None:
                return fallback
            raise ValueError("포트는 1024~65535 범위여야 합니다.")
        return port

    # ── 진행 표시 ─────────────────────────────────────────────────
    def _set_busy(self, busy: bool, text: str = "") -> None:
        """시작/중지처럼 시간이 걸리는 동작 중에 진행바를 돌린다."""
        self.busy = busy
        try:
            if busy:
                self.busy_var.set(text or "처리 중…")
                self.progress.pack(side="left", fill="x", expand=True, padx=(0, 10))
                self.progress.start(12)
            else:
                self.progress.stop()
                self.progress.pack_forget()
                self.busy_var.set("")
        except tk.TclError:
            pass
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        running = self._running()
        try:
            self.start_btn.configure(state="disabled" if (self.busy or running) else "normal")
            self.stop_btn.configure(state="normal" if (running and not self.busy) else "disabled")
            self.port_entry.configure(state="disabled" if (self.busy or running) else "normal")
            if not running:
                self.open_btn.configure(state="disabled")
        except tk.TclError:
            pass

    # ── 서버 제어 ─────────────────────────────────────────────────
    # 포트 점검·프로세스 종료는 수 초에서 수십 초가 걸린다. UI 스레드에서 하면
    # 창이 그대로 얼어붙으므로 전부 작업 스레드로 넘기고 진행바를 띄운다.
    def start(self) -> None:
        if self.busy or self._running():
            return
        try:
            port = self.read_port()
        except ValueError as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return
        if not (ROOT / "app" / "webui.py").is_file():
            messagebox.showerror(
                APP_NAME,
                f"app\\webui.py 를 찾지 못했습니다.\n런처를 프로젝트 폴더 안에 두세요.\n\n현재: {ROOT}",
            )
            return

        self._set_busy(True, f"포트 {port} 에서 서버를 시작하는 중…")
        threading.Thread(target=self._start_worker, args=(port,), daemon=True).start()

    def _start_worker(self, port: int) -> None:
        if port_in_use(port):
            already = probe_status(port) is not None
            msg = (
                f"포트 {port} 에서 WebUI 가 이미 실행 중입니다.\n"
                "다른 포트를 쓰거나 기존 서버를 먼저 종료하세요."
                if already else f"포트 {port} 를 다른 프로그램이 쓰고 있습니다."
            )
            self._ui(lambda: self._start_failed(msg, warn=already))
            return

        python = find_python()
        cmd = [python, "-u", "-m", "app.webui", "--port", str(port), "--no-browser"]
        self.lines.put(f"$ {' '.join(cmd)}")
        creation = 0
        if os.name == "nt":
            creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) | \
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(ROOT),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=creation,
            )
        except OSError as exc:
            self._ui(lambda: self._start_failed(f"실행 실패: {exc}\n\n파이썬: {python}"))
            return

        self.proc = proc
        self.stopping = False
        self.reader = threading.Thread(target=self._read_output, daemon=True)
        self.reader.start()

        # 응답할 때까지 기다리되, 그 동안에도 창은 계속 움직인다.
        deadline = time.monotonic() + START_WAIT_SEC
        while time.monotonic() < deadline and not self._quitting:
            if proc.poll() is not None:
                self._ui(lambda: self._start_failed(
                    "서버가 시작 직후 종료됐습니다. 아래 로그를 확인하세요."))
                return
            info = probe_status(port, timeout=PROBE_TIMEOUT)
            if info is not None:
                # 폴링 스레드의 다음 주기를 기다리지 않고 바로 반영한다.
                with self._status_lock:
                    self._status = info
                break
            time.sleep(0.5)
        self._ui(lambda: self._start_done(port))

    def _start_done(self, port: int) -> None:
        self._save_settings()
        self._set_busy(False)

    def _start_failed(self, message: str, warn: bool = False) -> None:
        self.proc = None
        self._set_busy(False)
        self.write(f"[시작 실패] {message}")
        (messagebox.showwarning if warn else messagebox.showerror)(APP_NAME, message)

    def _read_output(self) -> None:
        proc = self.proc
        if not proc or not proc.stdout:
            return
        for line in proc.stdout:
            self.lines.put(line)
        self.lines.put("[서버 프로세스가 종료됐습니다]")

    def stop(self) -> None:
        if self.busy:
            return
        proc = self.proc
        if not proc or proc.poll() is not None:
            self._after_stop()
            return
        self.stopping = True
        self._set_busy(True, "서버를 종료하는 중…")
        self.write("서버를 종료합니다…")
        threading.Thread(target=self._stop_worker, args=(proc,), daemon=True).start()

    def _stop_worker(self, proc: subprocess.Popen, then_quit: bool = False) -> None:
        try:
            # 자식(미리보기 서버 등)까지 확실히 정리한다.
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True, timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                proc.terminate()
            proc.wait(timeout=10)
        except (subprocess.SubprocessError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
        self._ui(self._after_stop)
        if then_quit:
            self._ui(self._finish_quit)

    def _after_stop(self) -> None:
        self.proc = None
        self.stopping = False
        with self._status_lock:   # 멈춘 뒤 옛 상태가 남아 보이지 않게 한다
            self._status = None
        self._set_busy(False)

    def open_browser(self) -> None:
        try:
            webbrowser.open(f"http://127.0.0.1:{self.read_port(DEFAULT_PORT)}")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, f"브라우저를 열지 못했습니다: {exc}")

    # ── 트레이 ────────────────────────────────────────────────────
    def _running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def _start_tray(self) -> None:
        if not TRAY_OK:
            return
        menu = pystray.Menu(
            pystray.MenuItem("창 열기", self._tray_show, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _: f"서버 시작  (포트 {self._port_cache})",
                self._tray_start,
                enabled=lambda _: not self._running(),
            ),
            pystray.MenuItem(
                "서버 중지", self._tray_stop, enabled=lambda _: self._running()
            ),
            pystray.MenuItem(
                "브라우저 열기", self._tray_open, enabled=lambda _: self._running()
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("종료", self._tray_quit),
        )
        try:
            self.tray = pystray.Icon(
                "localcoder", make_tray_image(False), APP_NAME, menu
            )
            self.tray_thread = threading.Thread(target=self.tray.run, daemon=True)
            self.tray_thread.start()
        except Exception as exc:  # noqa: BLE001 - 트레이는 없어도 동작해야 한다
            self.tray = None
            self.write(f"[트레이 사용 불가: {exc}]")

    def _ui(self, fn) -> None:
        """다른 스레드에서 UI 를 만지려 할 때 메인 스레드로 넘긴다.

        tkinter 의 after() 는 스레드 안전하지 않다. 작업 스레드에서 부르면
        예약은 되는데 콜백이 실행되지 않아 진행바가 영영 안 멈춘다.
        그래서 큐에 넣고 메인 스레드의 _drain 이 꺼내 실행한다.
        """
        self._calls.put(fn)

    def _tray_show(self, *_a) -> None:
        self._ui(self.show_window)

    def _tray_start(self, *_a) -> None:
        self._ui(self.start)

    def _tray_stop(self, *_a) -> None:
        self._ui(self.stop)

    def _tray_open(self, *_a) -> None:
        self._ui(self.open_browser)

    def _tray_quit(self, *_a) -> None:
        self._ui(self.quit_app)

    def _refresh_tray(self, running: bool, detail: str = "") -> None:
        if not self.tray or running == self._tray_running:
            # 상태가 그대로면 아이콘을 다시 그리지 않는다(깜박임 방지).
            if self.tray and detail:
                try:
                    self.tray.title = detail[:127]
                except Exception:  # noqa: BLE001
                    pass
            return
        self._tray_running = running
        try:
            self.tray.icon = make_tray_image(running)
            self.tray.title = (detail or APP_NAME)[:127]
            self.tray.update_menu()
        except Exception:  # noqa: BLE001
            pass

    def _on_unmap(self, event) -> None:
        # 최소화될 때만 트레이로 숨긴다. 다른 위젯의 Unmap 은 무시한다.
        if event.widget is not self.master or not self.tray or self.hidden:
            return
        if self.master.state() == "iconic":
            self.master.after(10, self.hide_to_tray)

    def hide_to_tray(self) -> None:
        if not self.tray or self.hidden:
            return
        self.hidden = True
        self.master.withdraw()

    def minimize_to_tray(self) -> None:
        """버튼으로 직접 숨길 때. 트레이가 없으면 그냥 최소화한다."""
        if self.tray:
            self.hide_to_tray()
        else:
            self.master.iconify()

    def show_window(self) -> None:
        self.hidden = False
        try:
            self.master.deiconify()
            self.master.state("normal")
            self.master.lift()
            self.master.focus_force()
        except tk.TclError:
            pass

    def quit_app(self) -> None:
        """트레이 '종료' 및 창 닫기에서 공통으로 쓰는 완전 종료.

        서버 종료는 작업 스레드가 하므로, 끝나기 전에 destroy 하면 데몬 스레드가
        함께 죽어 서버가 고아로 남는다(포트를 계속 물고 있게 된다).
        그래서 종료가 끝난 뒤 _finish_quit 로 이어서 닫는다.
        """
        if self._quitting or self._quit_pending:
            return
        proc = self.proc
        if proc and proc.poll() is None:
            self.show_window()
            if not messagebox.askyesno(
                APP_NAME, "서버가 실행 중입니다. 종료하고 프로그램을 닫을까요?"
            ):
                return
            self._quit_pending = True
            self.stopping = True
            self._set_busy(True, "서버를 종료하고 프로그램을 닫는 중…")
            threading.Thread(
                target=self._stop_worker, args=(proc, True), daemon=True
            ).start()
            return
        self._finish_quit()

    def _finish_quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._quit_pending = False
        # Progressbar 는 start() 하면 자체 after 루프를 돌린다. 멈추지 않고
        # destroy 하면 "application has been destroyed" 가 뜬다.
        try:
            self.progress.stop()
        except tk.TclError:
            pass
        # 예약된 after 콜백이 destroy 뒤에 깨어나 TclError 를 내지 않게 한다.
        for aid in self._after_ids:
            try:
                self.master.after_cancel(aid)
            except (tk.TclError, ValueError):
                pass
        self._after_ids.clear()
        self._save_settings()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.master.destroy()
        except tk.TclError:
            pass

    # ── 주기 갱신 ─────────────────────────────────────────────────
    def _drain(self) -> None:
        if self._quitting:
            return
        # 작업 스레드가 넘긴 UI 작업을 메인 스레드에서 실행한다.
        while True:
            try:
                fn = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                return
            except Exception as exc:  # noqa: BLE001
                self.lines.put(f"[UI 작업 오류] {type(exc).__name__}: {exc}")
        try:
            while True:
                self.write(self.lines.get_nowait())
        except queue.Empty:
            pass
        except tk.TclError:      # 종료 직후 위젯이 사라진 경우
            return
        if self._quitting:
            return
        self._after_ids.append(self.master.after(120, self._drain))

    def _tick(self) -> None:
        if self._quitting:
            return
        # 트레이 스레드가 안전하게 읽을 수 있도록 메인 스레드에서 복사해 둔다.
        self._port_cache = self.read_port(self._port_cache)
        running = bool(self.proc and self.proc.poll() is None)
        if not running and self.proc is not None and not self.stopping:
            self._after_stop()
            running = False

        if running:
            port = self._port_cache
            with self._status_lock:      # 워커 스레드가 채워 둔 값만 읽는다
                info = self._status
            if info is None:
                self.state_var.set("◐ 시작하는 중")
                self.state_lbl.configure(foreground="#b26a00")
                self.detail_var.set("WebUI 응답 대기")
                self.url_var.set("")
                self.open_btn.configure(state="disabled")
            else:
                self.state_var.set("● 실행 중")
                self.state_lbl.configure(foreground="#1a7f37")
                model = info.get("message") or info.get("loaded_label") or ""
                self.detail_var.set(f"추론 서버: {model}")
                preview = info.get("preview_port")
                url = f"http://127.0.0.1:{port}"
                self.url_var.set(url + (f"   ·   미리보기 포트 {preview}" if preview else ""))
                if not self.busy:
                    self.open_btn.configure(state="normal")
            self._refresh_tray(True, f"{APP_NAME} · 실행 중 (포트 {port})")
        else:
            self.state_var.set("● 정지됨")
            self.state_lbl.configure(foreground="#8a8a8a")
            self.detail_var.set("")
            self.url_var.set("")
            self._refresh_tray(False, f"{APP_NAME} · 정지됨")

        # 진행바가 도는 동안에도 화면이 부드럽게 갱신되도록 주기를 짧게 잡는다.
        self._after_ids.append(self.master.after(400, self._tick))

    def _status_worker(self) -> None:
        """상태 조회 전용 스레드. 여기서만 네트워크를 기다린다."""
        while not self._quitting:
            info = None
            try:
                if self._running():
                    info = probe_status(self._port_cache)
            except Exception:  # noqa: BLE001 - 폴링은 어떤 이유로도 죽으면 안 된다
                info = None
            with self._status_lock:
                self._status = info
            time.sleep(POLL_SEC)

    def on_close(self) -> None:
        self.quit_app()


def selftest() -> int:
    """`--selftest` 로 실행하면 진단만 파일에 남기고 끝난다.

    exe 는 콘솔 없이 뜨기 때문에, 빌드된 결과에서 트레이가 실제로 살아 있는지
    확인할 방법이 필요하다.
    """
    info = {
        "frozen": bool(getattr(sys, "frozen", False)),
        "exe": sys.executable,
        "project_root": str(ROOT),
        "app_webui_found": (ROOT / "app" / "webui.py").is_file(),
        "python_for_server": find_python(),
        "tray_import_ok": TRAY_OK,
        "tray_backend": "",
        "tray_icon_ok": False,
        "error": "",
    }
    if TRAY_OK:
        try:
            info["tray_backend"] = type(pystray.Icon("t", make_tray_image(True))).__module__
            info["tray_icon_ok"] = True
        except Exception as exc:  # noqa: BLE001
            info["error"] = f"{type(exc).__name__}: {exc}"
    out = ROOT / "runtime" / "launcher-selftest.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return 0 if (info["tray_import_ok"] and info["app_webui_found"]) else 1


def main() -> None:
    if "--selftest" in sys.argv[1:]:
        raise SystemExit(selftest())
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    Launcher(root)
    root.mainloop()


if __name__ == "__main__":
    main()
