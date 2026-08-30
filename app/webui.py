from __future__ import annotations

import argparse
import base64
import binascii
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import signal
import socket
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from typing import Any
from urllib.parse import urlparse, parse_qs, unquote

from .agent import CodingAgent
from .autocomplete import CompletionRequest, complete as autocomplete_complete
from .checkpoints import (
    CheckpointError, create_checkpoint, delete_checkpoint, is_git_repo,
    list_checkpoints, rollback_checkpoint,
)
from . import context as context_builder
from .chat import ChatStore, transcript_from_events
from .config import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    DEFAULT_MODEL_MODE,
    DEFAULT_PROFILE,
    PROFILES,
)
from .metrics import ModelMetricsStore
from .preview_server import make_preview_handler
from .task_intent import TaskIntent, classify_task_intent
from .test_selector import suggest_tests
from .repo_search import search_repo
from .semantic_search import hybrid_search
from .text_search import search_text, replace_project_text
from .verification import verify_with_repair
from .worktrees import (
    WorktreeConflictError, WorktreeError, WorktreeManager, WorktreeReviewRequiredError,
)
from .models import (
    MODES,
    ModelSwitchCancelled,
    OvmsController,
    get_spec,
    ovms_source_from_cmdline,
    public_catalog,
    route,
    spec_by_api_name,
)
from .diffs import diff_lines, summarize
from .files import (
    FileConflictError,
    create_entry,
    delete_entry,
    duplicate_entry,
    index_files,
    list_dir,
    read_file,
    rename_entry,
    stat_file,
    safe_join,
    upload_file,
    write_file,
)
from .fsbrowse import WebUIState, browse, describe, validate_root
from .procs import ProcessManager
from .product_settings import ProductSettings
from .product_health import model_inventory, embedding_health
from . import vector_index
from . import github_integration
from . import update_manager
from . import toolchain
from .paths import (STATE_PATH, MODELS_ROOT as MODELS_DIR, CHATS_ROOT as CHAT_DIR, METRICS_PATH, WORKTREES_ROOT as WORKTREE_DIR, PRODUCT_SETTINGS_PATH, WEBUI_PID_PATH, snapshot as path_snapshot)
from . import deployment
from . import backup_restore


PACKAGE_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = Path(__file__).resolve().parent / "ui"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}

# 미리보기로 내보낼 수 있는 최대 크기.
MAX_PREVIEW_BYTES = 32 * 1024 * 1024


def resolve_ui_asset(name: str) -> Path | None:
    """Resolve one /ui asset without allowing escape from app/ui.

    Nested vendor paths must be preserved. Returning None means the request is
    invalid or the file does not exist.
    """
    rel = unquote(str(name or "")).replace("\\", "/").lstrip("/")
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    ui_root = UI_DIR.resolve()
    path = (ui_root.joinpath(*parts)).resolve()
    try:
        path.relative_to(ui_root)
    except ValueError:
        return None
    return path if path.is_file() else None


class AgentBusyError(RuntimeError):
    """단일 OVMS/32GB 환경에서 동시에 두 Agent 작업을 시작하려 할 때."""


@dataclass
class Job:
    id: str
    root: str
    workspace_id: str = ""
    status: str = "running"
    events: list[dict[str, Any]] = field(default_factory=list)
    answer: str = ""
    error: str = ""
    cancelled: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event)
    created: float = field(default_factory=time.time)
    updated: threading.Event = field(default_factory=threading.Event)
    refs: list[dict[str, Any]] = field(default_factory=list)
    model_id: str = ""
    run_mode: str = "apply"
    checkpoint_id: str = ""
    isolated: bool = False
    worktree_id: str = ""
    worktree_path: str = ""
    auto_verify: bool = False
    started_mono: float = field(default_factory=time.perf_counter)
    llm_started_mono: float | None = None
    llm_phase: str = ""
    # 이 작업이 바꾼 파일들(diff 표시에 쓴다)
    changes: dict[str, dict[str, Any]] = field(default_factory=dict)


class ServerStatus:
    """OVMS 준비 상태와 모델 다운로드 진행 상황을 가볍게 폴링한다."""

    def __init__(self, base_url: str, model: str) -> None:
        parsed = urlparse(base_url)
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.model = model
        self.lock = threading.Lock()
        self.cached: dict[str, Any] = {}
        self.cached_at = 0.0

    def _download_progress(self) -> str:
        try:
            parts = list(MODELS_DIR.rglob("*lfs_part"))
        except OSError:
            return ""
        if not parts:
            return ""
        total = sum(p.stat().st_size for p in parts if p.exists())
        return f"모델 내려받는 중 {total / 1024 ** 3:.1f} GB"

    def probe(self) -> dict[str, Any]:
        now = time.time()
        with self.lock:
            if self.cached and now - self.cached_at < 2.0:
                return self.cached

        result: dict[str, Any]
        try:
            req = urllib.request.Request(f"{self.origin}/v1/models", method="GET")
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            names = [m.get("id") or m.get("name") for m in (data.get("data") or [])]
            names = [n for n in names if n]
            if names:
                result = {
                    "state": "ready",
                    "message": "준비됨 · " + ", ".join(names[:2]),
                    "models": names,
                }
            else:
                progress = self._download_progress()
                result = {
                    "state": "loading",
                    "message": progress or "모델 로드 중",
                    "models": [],
                }
        except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError):
            progress = self._download_progress()
            result = {
                "state": "loading" if progress else "down",
                "message": progress or f"추론 서버 응답 없음 ({self.origin})",
                "models": [],
            }

        result["model"] = self.model
        with self.lock:
            self.cached = result
            self.cached_at = now
        return result

    def set_port(self, port: int) -> None:
        with self.lock:
            self.origin = f"http://127.0.0.1:{int(port)}"
            self.cached = {}
            self.cached_at = 0.0


class State:
    def __init__(
        self,
        default_root: Path,
        base_url: str,
        model: str,
        stream: bool,
    ) -> None:
        self.root = default_root
        self.base_url = base_url
        self.model = model
        self.stream = stream
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self.workspace_roots: dict[str, Path] = {}
        self.job_gate = threading.Lock()
        self.autocomplete_gate = threading.Lock()
        self.ui = WebUIState(STATE_PATH)
        self.status = ServerStatus(base_url, model)
        self.procs = ProcessManager()
        self.chats = ChatStore(CHAT_DIR)
        self.metrics = ModelMetricsStore(METRICS_PATH)
        self.worktrees = WorktreeManager(WORKTREE_DIR)
        self.settings = ProductSettings(PRODUCT_SETTINGS_PATH)
        self.vector_builds: dict[str, dict[str, Any]] = {}
        self.vector_lock = threading.Lock()
        self.embedding_job: dict[str, Any] = {}
        self.embedding_lock = threading.Lock()
        parsed = urlparse(base_url)
        ovms_port = parsed.port or 8000
        self.ovms = OvmsController(port=ovms_port, base_url=base_url)
        self.ui_port = 8765
        self.preview_port = 8766
        self.httpd: ThreadingHTTPServer | None = None
        self.preview_httpd: ThreadingHTTPServer | None = None
        snap = self.ui.snapshot()
        self.model_mode = snap.get("last_model") or DEFAULT_MODEL_MODE
        if self.model_mode not in MODES:
            self.model_mode = "auto"
        self.ui.remember(str(default_root))

    def embedding_status(self) -> dict[str, Any]:
        payload = embedding_health(self.settings)
        with self.embedding_lock:
            payload["setup"] = dict(self.embedding_job)
        return payload

    def start_embedding_setup(self) -> dict[str, Any]:
        script = PACKAGE_ROOT / "SETUP-EMBEDDING.ps1"
        if not script.is_file():
            raise RuntimeError(f"Embedding 설치 스크립트가 없습니다: {script}")
        with self.embedding_lock:
            if self.embedding_job.get("state") == "running":
                return dict(self.embedding_job)
            self.embedding_job = {"state": "running", "message": "embeddinggemma 준비 중", "started": time.time()}

        def worker() -> None:
            try:
                proc = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Persist"],
                    cwd=PACKAGE_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
                )
                if proc.returncode != 0:
                    raise RuntimeError(((proc.stdout or "") + (proc.stderr or ""))[-2000:] or "Embedding 설치 실패")
                self.settings.update({"embedding": {
                    "enabled": True, "base_url": "http://127.0.0.1:11434/v1",
                    "model": "embeddinggemma:300m-qat-q4_0",
                }})
                with self.embedding_lock:
                    self.embedding_job = {"state": "done", "message": "embeddinggemma 준비 완료", "finished": time.time()}
            except Exception as exc:
                with self.embedding_lock:
                    self.embedding_job = {"state": "error", "message": str(exc), "finished": time.time()}

        threading.Thread(target=worker, name="embedding-setup", daemon=True).start()
        return dict(self.embedding_job)

    def vector_status(self, root: Path) -> dict[str, Any]:
        key = str(root.resolve())
        base = vector_index.status(root)
        with self.vector_lock:
            job = dict(self.vector_builds.get(key) or {})
        base["build"] = job
        return base

    def start_vector_build(self, root: Path) -> dict[str, Any]:
        key = str(root.resolve())
        cfg = self.settings.section("vector_index")
        if not cfg.get("enabled", True):
            raise RuntimeError("Persistent Vector Index가 설정에서 비활성화되어 있습니다.")
        emb = embedding_health(self.settings, timeout=5.0)
        if emb.get("state") != "ready":
            raise RuntimeError("Vector Index 빌드에는 정상 Embedding endpoint가 필요합니다: " + str(emb.get("message") or ""))
        with self.vector_lock:
            current = self.vector_builds.get(key) or {}
            if current.get("state") == "running":
                return dict(current)
            job = {"state": "running", "done": 0, "total": 0, "message": "인덱스 준비 중", "started": time.time()}
            self.vector_builds[key] = job

        def progress(info: dict[str, Any]) -> None:
            with self.vector_lock:
                if key in self.vector_builds:
                    self.vector_builds[key].update(info)
                    self.vector_builds[key]["message"] = f"Embedding {info.get('done',0)}/{info.get('total',0)}"

        def worker() -> None:
            try:
                result = vector_index.build(
                    root,
                    max_files=int(cfg.get("max_files") or 4000),
                    max_file_bytes=int(cfg.get("max_file_bytes") or 196608),
                    max_chunks_per_file=int(cfg.get("max_chunks_per_file") or 4),
                    progress=progress,
                )
                with self.vector_lock:
                    self.vector_builds[key] = {"state": "done", "message": "완료", "result": result, "finished": time.time()}
            except Exception as exc:
                with self.vector_lock:
                    self.vector_builds[key] = {"state": "error", "message": str(exc), "finished": time.time()}

        threading.Thread(target=worker, name="vector-index-build", daemon=True).start()
        return dict(job)

    @staticmethod
    def validate_port(value: Any) -> int:
        try:
            port = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("포트는 숫자여야 합니다.") from exc
        if not 1024 <= port <= 65535:
            raise ValueError("포트는 1024~65535 범위여야 합니다.")
        return port

    def set_ovms_port(self, value: Any) -> int:
        if self.agent_busy():
            raise AgentBusyError("에이전트 작업 중에는 추론 서버 포트를 바꿀 수 없습니다.")
        port = self.validate_port(value)
        with self.lock:
            self.base_url = f"http://127.0.0.1:{port}/v3"
        self.ovms.set_port(port)
        self.status.set_port(port)
        self.ui.set_server_settings(ovms_port=port)
        return port

    def open_browser(self) -> str:
        url = f"http://127.0.0.1:{self.ui_port}"
        if not webbrowser.open(url):
            raise RuntimeError("기본 브라우저를 열지 못했습니다.")
        return url

    def restart_ui(self, port: Any = None, open_browser: bool = False) -> dict[str, Any]:
        """OVMS는 유지하고 Python/HTML/JS 코드 서버만 새 프로세스로 교체한다."""
        new_port = self.validate_port(port if port is not None else self.ui_port)
        self.ui.set_server_settings(ui_port=new_port)
        args = [
            sys.executable,
            "-m",
            "app.webui",
            "--root",
            str(self.root),
            "--host",
            "127.0.0.1",
            "--port",
            str(new_port),
            "--preview-port",
            str(new_port + 1),
            "--base-url",
            self.base_url,
            "--restart-wait-pid",
            str(os.getpid()),
        ]
        if not open_browser:
            args.append("--no-browser")
        flags = 0
        if os.name == "nt":
            flags = (
                subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_BREAKAWAY_FROM_JOB
            )
        try:
            child = subprocess.Popen(
                args,
                cwd=str(PACKAGE_ROOT),
                creationflags=flags,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError:
            # 일반 PowerShell/명령 프롬프트처럼 Job Object가 없는 실행 환경은
            # BREAKAWAY를 거부할 수 있으므로 표준 분리 플래그만으로 재시도한다.
            fallback_flags = 0
            if os.name == "nt":
                fallback_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            child = subprocess.Popen(
                args,
                cwd=str(PACKAGE_ROOT),
                creationflags=fallback_flags,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        if self.httpd is not None:
            def stop_current_ui() -> None:
                self.httpd.shutdown()
                self.httpd.server_close()
                if self.preview_httpd is not None:
                    try:
                        self.preview_httpd.shutdown()
                        self.preview_httpd.server_close()
                    except OSError:
                        pass

            threading.Timer(0.35, stop_current_ui).start()
        return {
            "ok": True,
            "restarting": True,
            "port": new_port,
            "url": f"http://127.0.0.1:{new_port}",
            "pid": child.pid,
        }

    @staticmethod
    def normalize_workspace_id(value: str | None) -> str:
        raw = (value or "").strip()
        if not raw:
            return "default"
        if len(raw) > 80 or not all(ch.isalnum() or ch in "-_" for ch in raw):
            return "default"
        return raw

    def workspace_root(self, workspace_id: str | None) -> Path:
        key = self.normalize_workspace_id(workspace_id)
        with self.lock:
            # 브라우저 탭이 처음 API를 호출하는 순간 현재 root를 캡처한다.
            # 이후 다른 탭이 작업 폴더를 바꿔도 이 탭의 root는 흔들리지 않는다.
            if key not in self.workspace_roots:
                self.workspace_roots[key] = self.root
            return self.workspace_roots[key]

    def set_root(self, raw: str, profile: str | None, workspace_id: str | None = None) -> Path:
        if self.agent_busy():
            raise AgentBusyError("에이전트 작업 중에는 작업 폴더를 바꿀 수 없습니다.")
        path = validate_root(raw)
        key = self.normalize_workspace_id(workspace_id)
        with self.lock:
            self.workspace_roots[key] = path
            # 마지막 활성 폴더는 다음 서버 재시작의 기본값으로만 유지한다.
            self.root = path
        self.ui.remember(str(path), profile, self.model_mode)
        return path

    def create(
        self,
        root: str,
        prompt: str,
        profile: str,
        refs: list[dict[str, Any]] | None = None,
        model_mode: str | None = None,
        workspace_id: str | None = None,
        run_mode: str = "apply",
        isolate_worktree: bool = False,
        auto_verify: bool = False,
    ) -> Job:
        if not self.job_gate.acquire(blocking=False):
            raise AgentBusyError("다른 에이전트 작업 시작 요청을 처리 중입니다.")
        try:
            if self.has_running_job():
                raise AgentBusyError("32GB 단일 모델 환경에서는 에이전트 작업을 한 번에 하나만 실행할 수 있습니다.")
            return self._create_locked(root, prompt, profile, refs, model_mode, workspace_id, run_mode, isolate_worktree, auto_verify)
        finally:
            self.job_gate.release()

    def _create_locked(
        self,
        root: str,
        prompt: str,
        profile: str,
        refs: list[dict[str, Any]] | None = None,
        model_mode: str | None = None,
        workspace_id: str | None = None,
        run_mode: str = "apply",
        isolate_worktree: bool = False,
        auto_verify: bool = False,
    ) -> Job:
        project = validate_root(root)
        run_mode = (run_mode or "apply").strip().lower()
        if run_mode not in {"apply", "plan"}:
            raise ValueError("run_mode은 apply 또는 plan이어야 합니다.")
        isolate_worktree = bool(isolate_worktree and run_mode == "apply")
        if isolate_worktree and not is_git_repo(project):
            raise ValueError("Worktree Agent는 Git 저장소 최상위 폴더에서만 사용할 수 있습니다.")
        if profile not in PROFILES:
            raise ValueError(f"프로필 오류: {profile}")
        mode = (model_mode or self.model_mode or "auto").strip().lower()
        if mode not in MODES:
            raise ValueError(f"모델 모드 오류: {mode}")
        self.model_mode = mode
        self.ui.set_model(mode)

        # Auto는 32GB에서 모델을 갈아끼우지 않는다. 받기/로드 중에 죽이면
        # HuggingFace가 0%부터 다시 받는다. 전환은 드롭다운에서만.
        if mode == "auto":
            served = self.ovms.served_spec()
            launching = spec_by_api_name(ovms_source_from_cmdline())
            pick = served or launching or get_spec("coder")
            decision = {
                "id": pick.id,
                "mode": "auto",
                "reason": (
                    f"Auto는 지금 올라간 모델({pick.short})을 유지합니다. "
                    "Coder/Qwen3.8로 바꾸려면 드롭다운에서 고르세요."
                ),
                "label": pick.label,
            }
            spec = pick
        else:
            decision = route(prompt, mode, refs or [])
            spec = get_spec(decision["id"])
        built = context_builder.build(
            project,
            refs or [],
            max_total_chars=spec.ref_context_chars,
        )
        history = self.chats.history(
            project,
            max_turns=spec.history_turns,
            max_chars=spec.history_chars,
        )
        job = Job(
            id=uuid.uuid4().hex, root=str(project),
            workspace_id=self.normalize_workspace_id(workspace_id),
            model_id=spec.id, run_mode=run_mode, isolated=isolate_worktree,
            auto_verify=bool(auto_verify and run_mode == "apply"),
        )
        job.refs = built["used"]
        with self.lock:
            # 오래된 작업은 정리해 메모리를 낮게 유지한다.
            if len(self.jobs) > 20:
                for old in sorted(self.jobs.values(), key=lambda j: j.created)[:10]:
                    if old.status != "running":
                        self.jobs.pop(old.id, None)
            self.jobs[job.id] = job

        def emit(event: dict[str, Any]) -> None:
            extra: dict[str, Any] | None = None
            if event.get("type") == "llm_end":
                try:
                    perf = self.metrics.record_llm(spec.id, event)
                    extra = {"type": "model_metrics", "metrics": perf}
                except Exception:
                    extra = None
            with self.lock:
                if event.get("type") == "llm_start":
                    job.llm_started_mono = time.perf_counter()
                    job.llm_phase = "waiting"
                elif event.get("type") == "llm_status":
                    job.llm_phase = str(event.get("phase") or "waiting")
                elif event.get("type") in ("llm_end", "llm_abort", "agent_end"):
                    job.llm_started_mono = None
                    job.llm_phase = ""
                if len(job.events) < 6000:
                    job.events.append(event)
                    if extra is not None and len(job.events) < 6000:
                        job.events.append(extra)
            job.updated.set()

        def worker() -> None:
            agent = None
            run_project = project
            try:
                # Worktree 기준점은 Job 시작 즉시 고정한다. 모델 로딩 중 사용자가 메인 폴더를
                # 편집해도 격리 Agent는 요청 시점 snapshot으로 작업하고 Apply 때 충돌 검증한다.
                if isolate_worktree:
                    wt = self.worktrees.create(project, prompt[:80] or "agent")
                    job.worktree_id = str(wt.get("id") or "")
                    job.worktree_path = str(wt.get("path") or "")
                    run_project = Path(job.worktree_path)
                    emit({
                        "type": "worktree_started",
                        "id": job.worktree_id,
                        "path": job.worktree_path,
                        "message": "격리 Worktree에서 작업합니다. 메인 폴더는 Apply 전까지 변경하지 않습니다.",
                    })

                emit(
                    {
                        "type": "model_switch",
                        "message": f"{spec.short} · {decision['reason']}",
                        "model_id": spec.id,
                    }
                )
                served = self.ovms.served_spec()
                if served is None or served.id != spec.id:
                    emit(
                        {
                            "type": "model_switch",
                            "message": (
                                f"{spec.label}을(를) 올립니다. "
                                "32GB에서는 한 모델만 상주합니다. "
                                "처음이면 다운로드에 시간이 걸릴 수 있습니다."
                            ),
                            "model_id": spec.id,
                        }
                    )
                    switch_result = self.ovms.ensure(
                        spec.id,
                        should_stop=job.cancel_event.is_set,
                    )
                    if switch_result.get("current", True):
                        with self.lock:
                            self.model = spec.api_name
                        self.status.model = spec.api_name
                if self.should_job_stop(job):
                    raise ModelSwitchCancelled("사용자가 작업을 중단했습니다.")

                # Apply + 실제 변경 요청이면 현재 working tree를 숨은 Git ref에 자동 체크포인트한다.
                # 실제 index/branch HEAD는 건드리지 않으므로 사용자의 staged 상태를 오염시키지 않는다.
                if (
                    not isolate_worktree
                    and run_mode == "apply"
                    and classify_task_intent(prompt) is TaskIntent.MUTATION
                    and is_git_repo(project)
                ):
                    try:
                        cp = create_checkpoint(project, "agent-before-apply")
                        job.checkpoint_id = str(cp.get("id") or "")
                        emit({"type": "checkpoint_created", "checkpoint": cp})
                    except Exception as cp_exc:
                        emit({"type": "warning", "message": f"Git 체크포인트 생성 건너뜀: {cp_exc}"})

                agent = CodingAgent(
                    root=run_project,
                    profile_name=profile,
                    base_url=self.base_url,
                    model=spec.api_name,
                    event=emit,
                    should_stop=job.cancel_event.is_set,
                    stream=self.stream,
                    history=history,
                    chat_template_kwargs=spec.chat_template_kwargs,
                    model_max_tokens=spec.max_tokens,
                    recovery_max_tokens=spec.recovery_max_tokens,
                    generation_kwargs=spec.generation_kwargs,
                    plan_only=(run_mode == "plan"),
                )
                answer = agent.run(prompt, built["text"])
                if run_mode == "plan" and not job.cancelled:
                    emit({"type": "plan_ready", "prompt": prompt, "answer": answer, "refs": list(job.refs)})
                elif agent.state.files_modified and not job.cancelled:
                    suggestions = suggest_tests(run_project, sorted(agent.state.files_modified))
                    if suggestions:
                        emit({"type": "test_suggestions", "items": suggestions})
                    if job.auto_verify:
                        verification = verify_with_repair(
                            agent, prompt, emit,
                            repair_enabled=bool(isolate_worktree),
                        )
                        if verification.get("answer"):
                            answer = str(verification["answer"])
                        if verification.get("status") == "failed":
                            reports = verification.get("reports") or []
                            last = reports[-1] if reports else {}
                            failed = last.get("failed") or {}
                            cmd = str(failed.get("command") or "자동 검증")
                            answer = (answer.rstrip() + f"\n\n[자동 검증 실패] {cmd} — 변경은 보존했으며 결과 로그를 확인하세요.").strip()
                        emit({
                            "type": "verification_summary",
                            "status": verification.get("status"),
                            "repair_rounds": verification.get("repair_rounds", 0),
                            "worktree_repair": bool(isolate_worktree),
                        })

                if isolate_worktree and not job.cancelled:
                    wt_ready = self.worktrees.finalize(job.worktree_id)
                    emit({
                        "type": "worktree_ready",
                        **wt_ready,
                        "message": "격리 작업이 끝났습니다. Diff를 검토한 뒤 Apply 또는 폐기하세요.",
                    })
                with self.lock:
                    job.answer = answer
                    job.status = "cancelled" if job.cancelled else "done"
            except ModelSwitchCancelled as exc:
                emit({"type": "warning", "message": str(exc)})
                with self.lock:
                    job.answer = "사용자가 작업을 중단했습니다."
                    job.status = "cancelled"
            except Exception as exc:
                emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
                with self.lock:
                    job.error = f"{type(exc).__name__}: {exc}"
                    job.status = "error"
            finally:
                if isolate_worktree and job.worktree_id and job.status in {"error", "cancelled"}:
                    try:
                        self.worktrees.discard(job.worktree_id)
                        emit({"type": "worktree_discarded", "id": job.worktree_id, "message": "실패/취소된 격리 Worktree를 정리했습니다."})
                    except Exception:
                        pass
                try:
                    if agent is not None:
                        with self.lock:
                            job.changes = agent.tools.changed_files()
                except Exception:
                    pass
                try:
                    items = transcript_from_events(
                        list(job.events), prompt, spec.short
                    )
                    verified = agent.state.snapshot() if agent is not None else {"last_error": job.error}
                    verified["job_status"] = job.status
                    self.chats.append_turn(
                        project,
                        prompt,
                        job.answer,
                        items,
                        model=spec.id,
                        profile=profile,
                        verified=verified,
                    )
                except Exception:
                    pass
                try:
                    elapsed = max(0.0, time.perf_counter() - job.started_mono)
                    perf = self.metrics.record_job(spec.id, elapsed, job.status)
                    with self.lock:
                        if len(job.events) < 6000:
                            job.events.append(
                                {
                                    "type": "model_metrics",
                                    "metrics": perf,
                                    "job_elapsed_sec": round(elapsed, 2),
                                }
                            )
                except Exception:
                    pass
                job.updated.set()

        threading.Thread(target=worker, daemon=True).start()
        return job

    @staticmethod
    def should_job_stop(job: Job) -> bool:
        return bool(job.cancelled or job.cancel_event.is_set())

    def has_running_job(self) -> bool:
        with self.lock:
            return any(j.status == "running" and not j.cancelled for j in self.jobs.values())

    def agent_busy(self) -> bool:
        return self.job_gate.locked() or self.has_running_job()



def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LocalCoderTurbo/3.0"

        # SSE를 위해 HTTP/1.0을 유지한다(길이를 모르는 응답을 연결 종료로 끝냄).
        protocol_version = "HTTP/1.0"

        def _workspace_id(self) -> str:
            return state.normalize_workspace_id(self.headers.get("X-LocalCoder-Workspace"))

        def _root(self) -> Path:
            return state.workspace_root(self._workspace_id())

        # ---------------- 응답 헬퍼 ----------------
        def _json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _asset(self, name: str) -> None:
            """app/ui 아래의 정적 파일을 중첩 디렉터리까지 안전하게 제공한다.

            CodeMirror처럼 ``vendor/codemirror/lib/codemirror.js`` 형태의 자산은
            하위 경로를 보존해야 한다. 과거 ``Path(name).name`` 구현은 마지막
            파일명만 남겨 vendor 자산을 404로 만들었고, ``markdown.js``처럼
            이름이 겹치는 파일은 엉뚱한 최상위 자산을 반환하기도 했다.
            """
            path = resolve_ui_asset(name)
            if path is None:
                self._json(404, {"error": "asset not found"})
                return
            raw = path.read_bytes()
            ctype = CONTENT_TYPES.get(
                path.suffix.lower(),
                mimetypes.guess_type(str(path))[0] or "application/octet-stream",
            )
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            # 로컬 UI 패치는 새로고침 즉시 반영한다. 오래된 JS/CSS가 선택/편집 UX를
            # 계속 유지하는 일을 막기 위해 정적 UI는 저장 캐시를 사용하지 않는다.
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _preview(self, quoted_rel: str) -> None:
            """작업 폴더의 파일을 원본 그대로 제공한다(HTML/이미지 미리보기용).

            /preview/<상대경로> 형태라 페이지 안의 상대 경로(./style.css 등)가
            그대로 프로젝트 안에서 해석된다.
            """
            rel = unquote(quoted_rel)
            try:
                target = safe_join(self._root(), rel)
            except ValueError as exc:
                self._json(403, {"error": str(exc)})
                return
            if not target.is_file():
                self._json(404, {"error": f"파일이 없습니다: {rel}"})
                return
            if target.stat().st_size > MAX_PREVIEW_BYTES:
                self._json(413, {"error": "미리보기에는 너무 큰 파일입니다."})
                return

            ctype = (
                CONTENT_TYPES.get(target.suffix.lower())
                or mimetypes.guess_type(target.name)[0]
                or "application/octet-stream"
            )
            raw = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            # 미리보기 문서가 상위 페이지를 건드리지 못하게 한다.
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _term_stream(self, session_id: str, offset: int) -> None:
            """터미널 출력을 SSE로 흘려보낸다."""
            session = state.procs.get(session_id)
            if not session:
                self._json(404, {"error": "터미널 세션이 없습니다."})
                return

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            sent = offset
            try:
                while True:
                    session.updated.clear()
                    text, seq = session.read_from(sent)
                    if text:
                        payload = json.dumps({"text": text, "seq": seq}, ensure_ascii=False)
                        self.wfile.write(f"event: out\ndata: {payload}\n\n".encode())
                        self.wfile.flush()
                        sent = seq

                    info = session.info()
                    if not info["running"]:
                        # 남은 출력을 마저 보낸 뒤 종료를 알린다.
                        text, seq = session.read_from(sent)
                        if text:
                            payload = json.dumps({"text": text, "seq": seq}, ensure_ascii=False)
                            self.wfile.write(f"event: out\ndata: {payload}\n\n".encode())
                        done = json.dumps(info, ensure_ascii=False)
                        self.wfile.write(f"event: end\ndata: {done}\n\n".encode())
                        self.wfile.flush()
                        return

                    if not session.updated.wait(timeout=10.0):
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if not length:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        # ---------------- GET ----------------
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            arg = lambda k, d="": (query.get(k) or [d])[0]  # noqa: E731

            try:
                if path == "/" or path == "/index.html":
                    self._asset("index.html")
                    return

                if path.startswith("/ui/"):
                    self._asset(path[4:])
                    return

                if path == "/api/status":
                    payload = dict(state.status.probe())
                    controller = state.ovms.status_payload()
                    controller_message = str(controller.pop("message", "") or "")
                    payload.update(controller)
                    if controller_message:
                        payload["message"] = controller_message
                    payload["stream"] = state.stream
                    payload["root"] = str(self._root())
                    payload["model_mode"] = state.model_mode
                    payload["ovms_port"] = state.ovms.port
                    payload["ui_port"] = state.ui_port
                    payload["preview_port"] = state.preview_port
                    payload["ui_pid"] = os.getpid()
                    if payload.get("loaded_api"):
                        payload["model"] = payload["loaded_api"]
                    self._json(200, payload)
                    return

                if path == "/api/root":
                    snap = state.ui.snapshot()
                    self._json(
                        200,
                        {
                            "root": describe(self._root()),
                            "recent": snap["recent"],
                            "profile": snap["last_profile"] or DEFAULT_PROFILE,
                            "model": snap.get("last_model") or DEFAULT_MODEL_MODE,
                        },
                    )
                    return

                if path == "/api/chat":
                    self._json(200, state.chats.snapshot(self._root()))
                    return

                if path == "/api/models":
                    payload = state.ovms.status_payload()
                    payload["mode"] = state.model_mode
                    payload["catalog"] = public_catalog()
                    self._json(200, payload)
                    return

                if path == "/api/product/settings":
                    self._json(200, {"settings": state.settings.snapshot(), "version": update_manager.current_version()})
                    return

                if path == "/api/product/models":
                    self._json(200, model_inventory(state.ovms))
                    return

                if path == "/api/product/embedding":
                    self._json(200, state.embedding_status())
                    return

                if path == "/api/vector/status":
                    self._json(200, state.vector_status(self._root()))
                    return

                if path == "/api/github/status":
                    self._json(200, github_integration.status(self._root()))
                    return

                if path == "/api/update/status":
                    self._json(200, update_manager.status(check_remote=arg("remote", "0") == "1"))
                    return

                if path == "/api/deployment/status":
                    self._json(200, deployment.diagnostic())
                    return

                if path == "/api/fs/list":
                    self._json(200, browse(arg("path"), arg("hidden", "0") == "1"))
                    return

                if path == "/api/files/tree":
                    self._json(200, list_dir(self._root(), arg("path")))
                    return

                if path == "/api/files/index":
                    self._json(200, index_files(self._root()))
                    return

                if path == "/api/repo/search":
                    mode = arg("mode", "hybrid")
                    if mode == "vector":
                        self._json(200, vector_index.search(str(self._root()), arg("q"), limit=int(arg("limit", "60") or 60)))
                    else:
                        self._json(200, hybrid_search(str(self._root()), arg("q"), limit=int(arg("limit", "60") or 60), mode=mode))
                    return

                if path == "/api/text/search":
                    self._json(200, search_text(
                        self._root(),
                        arg("q"),
                        case_sensitive=arg("case", "0") == "1",
                        limit=int(arg("limit", "200") or 200),
                    ))
                    return

                if path == "/api/worktrees":
                    self._json(200, {"git": is_git_repo(self._root()), "items": state.worktrees.list(self._root())})
                    return

                if path.startswith("/api/worktrees/") and path.endswith("/review"):
                    worktree_id = path.split("/")[3]
                    self._json(200, state.worktrees.review(worktree_id))
                    return

                if path.startswith("/api/worktrees/") and path.endswith("/diff"):
                    worktree_id = path.split("/")[3]
                    self._json(200, state.worktrees.diff(worktree_id))
                    return

                if path == "/api/files/read":
                    self._json(200, read_file(self._root(), arg("path")))
                    return

                if path == "/api/files/stat":
                    self._json(200, stat_file(self._root(), arg("path")))
                    return

                if path == "/api/python":
                    self._json(
                        200,
                        toolchain.python_environments(
                            self._root(), state.ui.python_of(str(self._root()))
                        ),
                    )
                    return

                if path == "/api/docker":
                    self._json(200, toolchain.docker_info(self._root()))
                    return

                if path == "/api/term":
                    self._json(200, {"sessions": state.procs.list()})
                    return

                if path.startswith("/api/term/") and path.endswith("/stream"):
                    self._term_stream(path.split("/")[3], int(arg("from", "0") or 0))
                    return

                if path == "/api/session":
                    session = state.ui.session_of(str(self._root()))
                    # 그 사이 사라진 파일은 복원 목록에서 뺀다.
                    alive = [
                        t for t in session["tabs"]
                        if stat_file(self._root(), t).get("exists")
                    ]
                    self._json(
                        200,
                        {
                            "tabs": alive,
                            "active": session["active"] if session["active"] in alive else "",
                        },
                    )
                    return

                if path == "/api/git/checkpoints":
                    self._json(200, {"git": is_git_repo(self._root()), "items": list_checkpoints(self._root()) if is_git_repo(self._root()) else []})
                    return

                if path == "/api/metrics/models":
                    self._json(200, state.metrics.snapshot())
                    return

                if path.startswith("/api/jobs/") and path.endswith("/changes"):
                    job_id = path.split("/")[3]
                    with state.lock:
                        job = state.jobs.get(job_id)
                        changes = dict(job.changes) if job else None
                    if changes is None:
                        self._json(404, {"error": "job not found"})
                        return
                    items = []
                    for rel, c in sorted(changes.items()):
                        stats = summarize(c.get("before"), c.get("after"))
                        items.append({"path": rel, "kind": c.get("kind"), **stats})
                    self._json(200, {"files": items})
                    return

                if path.startswith("/api/jobs/") and path.endswith("/diff"):
                    job_id = path.split("/")[3]
                    rel = arg("path")
                    with state.lock:
                        job = state.jobs.get(job_id)
                        change = dict(job.changes.get(rel, {})) if job else None
                    if not change:
                        self._json(404, {"error": "변경 기록이 없습니다."})
                        return
                    payload = diff_lines(change.get("before"), change.get("after"))
                    payload["path"] = rel
                    payload["kind"] = change.get("kind")
                    self._json(200, payload)
                    return

                if path.startswith("/api/jobs/") and path.endswith("/stream"):
                    self._stream(path.split("/")[3])
                    return

                if path.startswith("/api/jobs/"):
                    job_id = path.rsplit("/", 1)[-1]
                    with state.lock:
                        job = state.jobs.get(job_id)
                        if not job:
                            self._json(404, {"error": "job not found"})
                            return
                        self._json(
                            200,
                            {
                                "id": job.id,
                                "status": job.status,
                                "events": list(job.events),
                                "answer": job.answer,
                                "error": job.error,
                                "run_mode": job.run_mode,
                                "checkpoint_id": job.checkpoint_id,
                                "isolated": job.isolated,
                                "worktree_id": job.worktree_id,
                            },
                        )
                    return

                self._json(404, {"error": "not found"})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001 - UI에 원인을 그대로 보여준다.
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

        def _stream(self, job_id: str) -> None:
            with state.lock:
                job = state.jobs.get(job_id)
            if not job:
                self._json(404, {"error": "job not found"})
                return

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            sent = 0
            try:
                while True:
                    job.updated.clear()
                    with state.lock:
                        pending = job.events[sent:]
                        sent += len(pending)
                        status = job.status
                        answer = job.answer
                        error = job.error

                    for event in pending:
                        payload = json.dumps(event, ensure_ascii=False)
                        self.wfile.write(f"event: evt\ndata: {payload}\n\n".encode())
                    if pending:
                        self.wfile.flush()

                    if status != "running":
                        done = json.dumps(
                            {"status": status, "answer": answer, "error": error, "worktree_id": job.worktree_id},
                            ensure_ascii=False,
                        )
                        self.wfile.write(f"event: end\ndata: {done}\n\n".encode())
                        self.wfile.flush()
                        return

                    if not job.updated.wait(timeout=1.0):
                        # 브라우저 setInterval이 절전/렌더링 스케줄링으로 늦어져도
                        # 모델 대기 시간이 0초에 멈추지 않도록 서버 시간을 보낸다.
                        with state.lock:
                            llm_started = job.llm_started_mono
                            llm_phase = job.llm_phase or "waiting"
                            job_elapsed = time.perf_counter() - job.started_mono
                        tick = {
                            "job_elapsed_sec": round(max(0.0, job_elapsed), 2),
                            "llm_elapsed_sec": (
                                round(max(0.0, time.perf_counter() - llm_started), 2)
                                if llm_started is not None else None
                            ),
                            "phase": llm_phase,
                        }
                        raw = json.dumps(tick, ensure_ascii=False)
                        self.wfile.write(f"event: tick\ndata: {raw}\n\n".encode())
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        # ---------------- POST ----------------
        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                if path == "/api/jobs":
                    data = self._body()
                    prompt = str(data.get("prompt") or "").strip()
                    if not prompt:
                        raise ValueError("요청이 비어 있습니다.")
                    profile = str(data.get("profile") or DEFAULT_PROFILE)
                    refs = data.get("refs")
                    job = state.create(
                        root=str(data.get("root") or self._root()),
                        prompt=prompt,
                        profile=profile,
                        refs=refs if isinstance(refs, list) else None,
                        model_mode=str(data.get("model") or state.model_mode or "auto"),
                        workspace_id=self._workspace_id(),
                        run_mode=str(data.get("run_mode") or "apply"),
                        isolate_worktree=bool(data.get("worktree")),
                        auto_verify=bool(data.get("auto_verify")),
                    )
                    state.ui.remember(job.root, profile)
                    self._json(201, {"id": job.id})
                    return

                if path == "/api/worktrees":
                    if state.agent_busy():
                        raise AgentBusyError("에이전트 작업 중에는 Worktree를 적용/폐기할 수 없습니다.")
                    data = self._body()
                    action = str(data.get("action") or "").strip().lower()
                    worktree_id = str(data.get("id") or "").strip()
                    if not worktree_id:
                        raise ValueError("Worktree ID가 필요합니다.")
                    info = state.worktrees.describe(worktree_id)
                    if action == "apply":
                        if str(Path(info["root"]).resolve()) != str(self._root().resolve()):
                            raise ValueError("현재 작업 폴더의 Worktree가 아닙니다.")
                        result = state.worktrees.apply(worktree_id, ack_risk=bool(data.get("ack_risk")))
                    elif action == "discard":
                        result = state.worktrees.discard(worktree_id)
                    else:
                        raise ValueError("지원하지 않는 Worktree 동작입니다.")
                    self._json(200, result)
                    return

                if path == "/api/autocomplete":
                    if state.agent_busy():
                        self._json(409, {"error": "에이전트 작업 중에는 자동완성을 잠시 멈춥니다."})
                        return
                    data = self._body()
                    payload = state.ovms.status_payload()
                    if payload.get("switching") or payload.get("state") != "ready":
                        self._json(409, {
                            "error": "추론 모델이 준비되지 않았습니다.",
                            "ovms_state": payload.get("state"),
                            "switching": bool(payload.get("switching")),
                        })
                        return
                    spec = state.ovms.served_spec()
                    if spec is None:
                        self._json(409, {"error": "현재 로드된 모델을 확인할 수 없습니다."})
                        return
                    # reasoning-first 27B는 자동 요청이 길어져 타이핑을 방해할 수 있으므로
                    # 자동 모드는 Coder에서만, Ctrl+Space 수동 요청은 어느 모델이든 허용한다.
                    if spec.id == "qwen38" and not bool(data.get("manual")):
                        self._json(409, {"error": "Qwen3.8에서는 자동완성을 수동(Ctrl+Space)으로만 실행합니다."})
                        return
                    if not state.autocomplete_gate.acquire(blocking=False):
                        self._json(409, {"error": "이전 자동완성 요청이 아직 처리 중입니다."})
                        return
                    try:
                        result = autocomplete_complete(
                            self._root(),
                            CompletionRequest(
                                path=str(data.get("path") or ""),
                                prefix=str(data.get("prefix") or ""),
                                suffix=str(data.get("suffix") or ""),
                                language=str(data.get("language") or "plain"),
                            ),
                            base_url=state.base_url,
                            model=spec.api_name,
                            generation_kwargs=spec.generation_kwargs,
                            chat_template_kwargs=spec.chat_template_kwargs,
                        )
                    finally:
                        state.autocomplete_gate.release()
                    result["model_id"] = spec.id
                    self._json(200, result)
                    return

                if path == "/api/git/checkpoints":
                    if state.agent_busy():
                        raise AgentBusyError("에이전트 작업 중에는 체크포인트를 변경할 수 없습니다.")
                    data = self._body()
                    action = str(data.get("action") or "create").strip().lower()
                    if action == "create":
                        result = create_checkpoint(self._root(), str(data.get("label") or "manual"))
                    elif action == "rollback":
                        result = rollback_checkpoint(self._root(), str(data.get("id") or ""))
                    elif action == "delete":
                        result = delete_checkpoint(self._root(), str(data.get("id") or ""))
                    else:
                        raise ValueError("지원하지 않는 체크포인트 동작입니다.")
                    self._json(200, result)
                    return

                if path == "/api/tests/suggest":
                    data = self._body()
                    paths = data.get("paths") if isinstance(data.get("paths"), list) else []
                    self._json(200, {"items": suggest_tests(self._root(), paths)})
                    return

                if path == "/api/files/write":
                    data = self._body()
                    result = write_file(
                        self._root(),
                        str(data.get("path") or ""),
                        str(data.get("content") or ""),
                        str(data.get("newline") or "\n"),
                        bool(data.get("bom")),
                        str(data.get("expected_revision") or "") or None,
                        bool(data.get("force")),
                    )
                    self._json(200, result)
                    return

                # ── 터미널 ──────────────────────────────────
                if path == "/api/term":
                    data = self._body()
                    kind = str(data.get("kind") or "shell")
                    if kind == "shell":
                        session = state.procs.open_shell(
                            self._root(), str(data.get("title") or "터미널"))
                        # 선택된 가상환경이 있으면 열자마자 활성화한다.
                        activate = toolchain.activate_command(
                            state.ui.python_of(str(self._root())))
                        if activate:
                            session.send_command(activate)
                    else:
                        command = str(data.get("command") or "").strip()
                        if not command:
                            raise ValueError("실행할 명령이 없습니다.")
                        session = state.procs.run_task(
                            self._root(), command, str(data.get("title") or command[:40]))
                    self._json(201, session.info())
                    return

                if path.startswith("/api/term/"):
                    parts = path.split("/")
                    session_id, action = parts[3], parts[4] if len(parts) > 4 else ""
                    session = state.procs.get(session_id)
                    if not session:
                        self._json(404, {"error": "터미널 세션이 없습니다."})
                        return
                    data = self._body()
                    if action == "command":
                        session.send_command(str(data.get("command") or ""))
                    elif action == "input":
                        session.send_input(str(data.get("data") or ""))
                    elif action == "kill":
                        session.kill()
                    elif action == "close":
                        state.procs.close(session_id)
                    else:
                        self._json(404, {"error": "not found"})
                        return
                    self._json(200, session.info())
                    return

                # ── 파이썬 환경 / 실행 ──────────────────────
                if path == "/api/python/select":
                    data = self._body()
                    state.ui.set_python(str(self._root()), str(data.get("path") or ""))
                    self._json(
                        200,
                        toolchain.python_environments(
                            self._root(), state.ui.python_of(str(self._root()))
                        ),
                    )
                    return

                if path == "/api/python/venv":
                    data = self._body()
                    base = str(data.get("base") or "")
                    name = str(data.get("name") or ".venv")
                    if not base:
                        raise ValueError("기준 파이썬을 고르세요.")
                    if "/" in name or "\\" in name or name in (".", ".."):
                        raise ValueError("가상환경 폴더 이름이 올바르지 않습니다.")
                    command = toolchain.create_venv_command(base, name)
                    session = state.procs.run_task(
                        self._root(), command, f"가상환경 만들기 ({name})")
                    # 만들고 나면 그 환경을 바로 쓰도록 기억해 둔다.
                    state.ui.set_python(
                        str(self._root()),
                        str(toolchain.venv_python(self._root() / name)),
                    )
                    self._json(201, session.info())
                    return

                if path == "/api/python/install":
                    data = self._body()
                    python_path = state.ui.python_of(str(self._root()))
                    if not python_path:
                        raise ValueError("먼저 파이썬 인터프리터를 고르세요.")
                    pkgs = str(data.get("packages") or "").strip()
                    target = pkgs if pkgs else "-r requirements.txt"
                    command = f"& {toolchain.quote(python_path)} -m pip install {target}"
                    session = state.procs.run_task(self._root(), command, "pip install")
                    self._json(201, session.info())
                    return

                if path == "/api/run":
                    data = self._body()
                    rel = str(data.get("path") or "")
                    safe_join(self._root(), rel)          # 루트 밖 실행 차단
                    python_path = state.ui.python_of(str(self._root()))
                    argv = toolchain.run_file_argv(rel, python_path)
                    if argv:
                        session = state.procs.run_argv(
                            self._root(), argv, f"실행 · {rel}",
                            display=" ".join(argv),
                        )
                    else:
                        command = toolchain.run_file_command(rel, python_path)
                        session = state.procs.run_task(
                            self._root(), command, f"실행 · {rel}")
                    self._json(201, session.info())
                    return

                # ── Docker ─────────────────────────────────
                if path == "/api/docker/run":
                    data = self._body()
                    command = toolchain.docker_command(
                        str(data.get("action") or ""),
                        self._root(),
                        str(data.get("service") or ""),
                    )
                    session = state.procs.run_task(self._root(), command, command[:40])
                    self._json(201, session.info())
                    return

                if path == "/api/text/replace":
                    data = self._body()
                    payload = replace_project_text(
                        self._root(),
                        str(data.get("query") or ""),
                        str(data.get("replacement") or ""),
                        case_sensitive=bool(data.get("case_sensitive", False)),
                        apply=bool(data.get("apply", False)),
                    )
                    self._json(200, payload)
                    return

                if path == "/api/diff":
                    # 편집기 버퍼와 디스크 내용을 비교한다(저장 전 변경 확인).
                    data = self._body()
                    rel = str(data.get("path") or "")
                    disk = read_file(self._root(), rel)["content"]
                    payload = diff_lines(disk, str(data.get("text") or ""))
                    payload["path"] = rel
                    payload["kind"] = "buffer"
                    self._json(200, payload)
                    return

                if path == "/api/diff/compare":
                    # 열린 두 편집 버퍼를 직접 비교한다. 저장되지 않은 내용도 포함한다.
                    data = self._body()
                    left = str(data.get("left_text") or "")
                    right = str(data.get("right_text") or "")
                    payload = diff_lines(left, right)
                    payload["left_path"] = str(data.get("left_path") or "")
                    payload["right_path"] = str(data.get("right_path") or "")
                    payload["kind"] = "compare"
                    self._json(200, payload)
                    return

                if path == "/api/context/describe":
                    data = self._body()
                    refs = data.get("refs")
                    items = [
                        context_builder.describe_ref(self._root(), str(r))
                        for r in (refs if isinstance(refs, list) else [])
                    ]
                    self._json(200, {"refs": items})
                    return

                if path == "/api/files/create":
                    data = self._body()
                    self._json(
                        201,
                        create_entry(
                            self._root(),
                            str(data.get("parent") or ""),
                            str(data.get("name") or ""),
                            bool(data.get("dir")),
                        ),
                    )
                    return

                if path == "/api/files/rename":
                    data = self._body()
                    self._json(
                        200,
                        rename_entry(
                            self._root(),
                            str(data.get("path") or ""),
                            str(data.get("to") or ""),
                        ),
                    )
                    return

                if path == "/api/files/duplicate":
                    data = self._body()
                    self._json(
                        201, duplicate_entry(self._root(), str(data.get("path") or ""))
                    )
                    return

                if path == "/api/files/delete":
                    data = self._body()
                    self._json(
                        200, delete_entry(self._root(), str(data.get("path") or ""))
                    )
                    return

                if path == "/api/files/upload":
                    data = self._body()
                    try:
                        blob = base64.b64decode(str(data.get("data_b64") or ""), validate=True)
                    except (binascii.Error, ValueError) as exc:
                        raise ValueError("업로드 데이터를 해석할 수 없습니다.") from exc
                    self._json(
                        201,
                        upload_file(
                            self._root(),
                            str(data.get("parent") or ""),
                            str(data.get("name") or ""),
                            blob,
                        ),
                    )
                    return

                if path == "/api/root":
                    data = self._body()
                    if data.get("model"):
                        mode = str(data.get("model") or "").strip().lower()
                        if mode not in MODES:
                            raise ValueError(f"모델 모드 오류: {mode}")
                        state.model_mode = mode
                        state.ui.set_model(mode)
                    new_root = state.set_root(
                        str(data.get("path") or ""), data.get("profile"), self._workspace_id()
                    )
                    self._json(
                        200,
                        {
                            "root": describe(new_root),
                            "recent": state.ui.snapshot()["recent"],
                        },
                    )
                    return

                if path == "/api/chat/clear":
                    state.chats.clear(self._root())
                    self._json(200, {"ok": True, "items": []})
                    return

                if path == "/api/product/settings":
                    data = self._body()
                    saved = state.settings.update(data.get("settings") if isinstance(data.get("settings"), dict) else data)
                    self._json(200, {"ok": True, "settings": saved})
                    return

                if path == "/api/product/embedding/setup":
                    self._json(202, state.start_embedding_setup())
                    return

                if path == "/api/vector/index":
                    data = self._body()
                    action = str(data.get("action") or "status").lower()
                    if action == "build":
                        self._json(202, state.start_vector_build(self._root()))
                    elif action == "clear":
                        self._json(200, vector_index.clear(self._root()))
                    else:
                        self._json(200, state.vector_status(self._root()))
                    return

                if path == "/api/github/pr":
                    data = self._body()
                    action = str(data.get("action") or "preview").lower()
                    if action == "preview":
                        self._json(200, github_integration.pr_preview(self._root()))
                    elif action == "create":
                        result = github_integration.create_pr(
                            self._root(), title=str(data.get("title") or ""), body=str(data.get("body") or ""),
                            base=str(data.get("base") or ""), confirm=bool(data.get("confirm")),
                        )
                        self._json(200, result)
                    else:
                        raise ValueError("지원하지 않는 GitHub PR action")
                    return

                if path == "/api/update":
                    data = self._body()
                    action = str(data.get("action") or "check").lower()
                    if action == "check":
                        self._json(200, update_manager.status(check_remote=True))
                    elif action == "apply":
                        self._json(200, update_manager.apply_update(confirm=bool(data.get("confirm"))))
                    else:
                        raise ValueError("지원하지 않는 update action")
                    return

                if path == "/api/deployment/first-run":
                    data = self._body()
                    action = str(data.get("action") or "complete").lower()
                    if action == "complete":
                        self._json(200, {"ok": True, "record": deployment.mark_first_run_complete(root=str(self._root()))})
                    elif action == "reset":
                        deployment.reset_first_run()
                        self._json(200, {"ok": True})
                    else:
                        raise ValueError("지원하지 않는 first-run action")
                    return

                if path == "/api/deployment/backup":
                    data = self._body()
                    destination = str(data.get("destination") or "").strip() or None
                    self._json(200, backup_restore.create_backup(destination))
                    return

                if path == "/api/deployment/restore":
                    data = self._body()
                    backup = str(data.get("path") or "").strip()
                    self._json(200, backup_restore.restore_backup(backup, confirm=bool(data.get("confirm"))))
                    return

                if path == "/api/models/select":
                    if state.agent_busy():
                        raise AgentBusyError("에이전트 작업 중에는 모델 선택을 바꿀 수 없습니다.")
                    data = self._body()
                    mode = str(data.get("mode") or data.get("model") or "auto").strip().lower()
                    if mode not in MODES:
                        raise ValueError(f"모델 모드 오류: {mode}")
                    state.model_mode = mode
                    state.ui.set_model(mode)
                    decision = None
                    if mode in ("coder", "qwen38"):
                        decision = route("", mode, [])
                    self._json(
                        200,
                        {
                            "ok": True,
                            "mode": mode,
                            "route": decision,
                            **state.ovms.status_payload(),
                        },
                    )
                    return

                if path == "/api/models/ensure":
                    data = self._body()
                    model_id = str(data.get("id") or "").strip().lower()
                    spec = get_spec(model_id)
                    if state.agent_busy():
                        self._json(
                            409,
                            {
                                "error": "에이전트 작업 중에는 모델을 전환할 수 없습니다. 작업 종료 후 다시 시도하세요.",
                                **state.ovms.status_payload(),
                            },
                        )
                        return

                    def switcher() -> None:
                        try:
                            result = state.ovms.ensure(spec.id)
                            if result.get("current", True):
                                with state.lock:
                                    state.model = spec.api_name
                                state.status.model = spec.api_name
                        except Exception:
                            # ensure()가 generation을 확인해 최신 전환 상태만 갱신한다.
                            # 오래된 전환 예외가 새 target의 switching 상태를 지우면 안 된다.
                            pass

                    threading.Thread(target=switcher, daemon=True).start()
                    self._json(
                        202,
                        {
                            "ok": True,
                            "id": spec.id,
                            "message": f"{spec.label} 전환을 시작했습니다.",
                            **state.ovms.status_payload(),
                        },
                    )
                    return

                if path == "/api/server/ovms":
                    data = self._body()
                    action = str(data.get("action") or "").strip().lower()
                    if state.agent_busy():
                        self._json(409, {"error": "에이전트 작업 중에는 추론 서버를 제어할 수 없습니다."})
                        return
                    requested_port = data.get("port")
                    if requested_port not in (None, "", state.ovms.port, str(state.ovms.port)):
                        state.ovms.stop()
                        state.set_ovms_port(requested_port)
                    model_id = str(data.get("model") or "").strip().lower()
                    if model_id not in ("coder", "qwen38"):
                        served = state.ovms.served_spec()
                        model_id = served.id if served else (
                            state.model_mode if state.model_mode in ("coder", "qwen38") else "coder"
                        )
                    if action == "stop":
                        result = state.ovms.stop()
                    elif action == "start":
                        result = state.ovms.ensure(model_id, wait=False)
                    elif action == "restart":
                        result = state.ovms.restart(model_id)
                    else:
                        raise ValueError("지원하지 않는 추론 서버 동작입니다.")
                    state.status.set_port(state.ovms.port)
                    self._json(202 if action != "stop" else 200, {
                        **result,
                        "action": action,
                        "port": state.ovms.port,
                        "model": model_id,
                    })
                    return

                if path == "/api/server/browser":
                    self._json(200, {"ok": True, "url": state.open_browser()})
                    return

                if path == "/api/server/reload":
                    data = self._body()
                    result = state.restart_ui(
                        data.get("port") or state.ui_port,
                        bool(data.get("open_browser")),
                    )
                    self._json(202, result)
                    return

                if path == "/api/models/route":
                    data = self._body()
                    self._json(
                        200,
                        route(
                            str(data.get("prompt") or ""),
                            str(data.get("mode") or state.model_mode or "auto"),
                            data.get("refs") if isinstance(data.get("refs"), list) else None,
                        ),
                    )
                    return

                if path == "/api/session":
                    data = self._body()
                    tabs = [str(t) for t in (data.get("tabs") or []) if isinstance(t, str)]
                    state.ui.save_session(
                        str(self._root()), tabs, str(data.get("active") or "")
                    )
                    self._json(200, {"ok": True})
                    return

                if path == "/api/root/forget":
                    data = self._body()
                    state.ui.forget(str(data.get("path") or ""))
                    self._json(200, {"recent": state.ui.snapshot()["recent"]})
                    return

                if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                    job_id = path.split("/")[3]
                    with state.lock:
                        job = state.jobs.get(job_id)
                        if not job:
                            self._json(404, {"error": "job not found"})
                            return
                        job.cancelled = True
                        job.cancel_event.set()
                        phase = str(job.llm_phase or "")
                        buffered = phase == "tool"
                        if len(job.events) < 6000:
                            job.events.append({
                                "type": "cancel_requested",
                                "phase": phase,
                                "buffered_tool": buffered,
                                "message": (
                                    "취소 요청됨 · OVMS가 버퍼링한 도구 응답 종료를 기다리는 중"
                                    if buffered else "취소 요청됨 · 현재 응답을 중단하는 중"
                                ),
                            })
                    job.updated.set()
                    self._json(200, {"ok": True, "phase": phase, "buffered_tool": buffered})
                    return

                self._json(404, {"error": "not found"})
            except WorktreeReviewRequiredError as exc:
                self._json(409, {"error": str(exc), "code": "worktree_review_required"})
            except WorktreeConflictError as exc:
                self._json(409, {"error": str(exc), "code": "worktree_conflict"})
            except WorktreeError as exc:
                self._json(400, {"error": str(exc), "code": "worktree_error"})
            except FileConflictError as exc:
                self._json(409, {
                    "error": str(exc),
                    "code": "file_conflict",
                    "path": exc.path,
                    "expected_revision": exc.expected,
                    "current_revision": exc.current,
                })
            except AgentBusyError as exc:
                self._json(409, {"error": str(exc)})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

    return Handler


def main() -> int:
    saved_server = WebUIState(STATE_PATH).server_settings()
    p = argparse.ArgumentParser(description="LocalCoder Turbo Web UI")
    p.add_argument("--root", default=".")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=saved_server["ui_port"])
    p.add_argument("--preview-port", type=int, default=0, help="미리보기 전용 origin 포트(기본: UI+1)")
    p.add_argument(
        "--base-url",
        default=f"http://127.0.0.1:{saved_server['ovms_port']}/v3",
    )
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--no-stream", action="store_true", help="토큰 스트리밍 비활성화")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--start-model-server", action="store_true")
    p.add_argument("--restart-wait-pid", type=int, default=0, help=argparse.SUPPRESS)
    args = p.parse_args()

    # --root를 명시했으면 그것을 쓰고, 아니면 마지막 작업 폴더를 복원한다.
    # 마지막 폴더가 사라졌으면 최근 목록에서 살아 있는 것을 찾아 쓴다.
    preferred = "" if args.root in (".", "") else args.root
    restored = WebUIState(STATE_PATH).best_root(preferred)
    if restored:
        root = Path(restored)
    else:
        root = Path.cwd().resolve()
        print("[!] 저장된 작업 폴더를 찾지 못해 현재 폴더를 사용합니다.")

    state = State(
        root,
        args.base_url,
        args.model,
        stream=not args.no_stream and os.getenv("LOCALCODER_STREAM", "1") != "0",
    )
    bind_deadline = time.monotonic() + (30 if args.restart_wait_pid else 0)
    while True:
        try:
            server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
            break
        except OSError:
            if not args.restart_wait_pid or time.monotonic() >= bind_deadline:
                raise
            time.sleep(0.2)
    server.daemon_threads = True
    state.httpd = server
    state.ui_port = args.port

    # 프로젝트 HTML/JS는 WebUI와 다른 read-only origin에서 실행한다.
    # 따라서 preview 문서가 /api/* 를 호출해도 WebUI 파일 API에는 닿지 않는다.
    requested_preview_port = args.preview_port or (args.port + 1)
    try:
        preview_server = ThreadingHTTPServer(("127.0.0.1", requested_preview_port), make_preview_handler(state))
    except OSError:
        preview_server = ThreadingHTTPServer(("127.0.0.1", 0), make_preview_handler(state))
    preview_server.daemon_threads = True
    state.preview_httpd = preview_server
    state.preview_port = int(preview_server.server_address[1])
    threading.Thread(target=preview_server.serve_forever, daemon=True).start()

    # Windows에서 localhost는 ::1(IPv6)로 먼저 풀린다. IPv4에만 바인딩하면
    # 브라우저가 http://localhost:PORT 에서 연결 거부를 볼 수 있으므로
    # 루프백일 때는 IPv6 루프백에도 함께 바인딩한다(외부 노출 없음).
    v6_server = None
    if args.host in ("127.0.0.1", "localhost", ""):
        try:
            class _V6Server(ThreadingHTTPServer):
                address_family = socket.AF_INET6

            v6_server = _V6Server(("::1", args.port), make_handler(state))
            v6_server.daemon_threads = True
            threading.Thread(target=v6_server.serve_forever, daemon=True).start()
        except OSError:
            v6_server = None      # IPv6가 꺼져 있으면 IPv4만으로 계속한다
    state.ui.set_server_settings(
        ovms_port=state.ovms.port,
        ui_port=args.port,
    )
    # Deployment/uninstaller contract: record the actual WebUI PID outside the
    # program directory. The uninstaller uses this even when the launcher used
    # relative module paths and the process command line contains no InstallDir.
    try:
        WEBUI_PID_PATH.parent.mkdir(parents=True, exist_ok=True)
        pid_payload = {
            "pid": os.getpid(),
            "app_root": str(PACKAGE_ROOT),
            "ui_port": int(args.port),
            "started_at": time.time(),
        }
        tmp_pid = WEBUI_PID_PATH.with_suffix(".tmp")
        tmp_pid.write_text(json.dumps(pid_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_pid, WEBUI_PID_PATH)
    except OSError:
        pass
    url = f"http://{args.host}:{args.port}"
    print(f"LocalCoder Turbo Web UI : {url}")
    print(f"Project                 : {root}")
    print(f"Inference               : {args.base_url}  ({args.model})")
    print(f"Preview (isolated)      : http://127.0.0.1:{state.preview_port}")
    print("작업 폴더는 상단 폴더 칩을 눌러 언제든 바꿀 수 있습니다.")
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    if args.start_model_server:
        def start_default_model() -> None:
            model_id = state.model_mode if state.model_mode in ("coder", "qwen38") else "coder"
            try:
                state.ovms.ensure(model_id)
            except Exception as exc:
                with state.ovms.lock:
                    state.ovms.last_error = str(exc)
                    state.ovms.message = f"기동 실패: {exc}"
                    state.ovms.switching = False

        threading.Thread(target=start_default_model, daemon=True).start()

    # Windows cannot deliver SIGINT to another process; Ctrl+Break is the only
    # console signal a parent can send. Python terminates on SIGBREAK by default,
    # which would skip the cleanup below and leave a stale webui.pid behind.
    if hasattr(signal, "SIGBREAK"):
        def _on_break(_signum: int, _frame: Any) -> None:
            raise KeyboardInterrupt

        try:
            signal.signal(signal.SIGBREAK, _on_break)
        except (ValueError, OSError):
            pass  # 메인 스레드가 아니면 등록할 수 없다. 그때는 기본 동작을 따른다.

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.procs.close_all()
        server.server_close()
        preview_server.shutdown()
        preview_server.server_close()
        if v6_server is not None:
            v6_server.shutdown()
            v6_server.server_close()
        try:
            current = json.loads(WEBUI_PID_PATH.read_text(encoding="utf-8-sig"))
            if int(current.get("pid", -1)) == os.getpid():
                WEBUI_PID_PATH.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
