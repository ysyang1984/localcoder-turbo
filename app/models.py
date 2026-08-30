"""로컬 모델 카탈로그, 스마트 라우터, OVMS 기동/전환.

32GB 공유 메모리에서는 30B MoE와 27B Dense를 동시에 올리지 않는다.
전환은 OVMS를 해당 모델로 재기동하는 방식이다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.request


PACKAGE_ROOT = Path(__file__).resolve().parent.parent
from .paths import MODELS_ROOT, LOGS_ROOT, RUNTIME_BIN_ROOT
OVMS_DIR = RUNTIME_BIN_ROOT / "ovms"
MODELS_DIR = MODELS_ROOT
START_SCRIPT = PACKAGE_ROOT / "02-START-OVMS.ps1"

DEFAULT_PORT = int(os.getenv("LOCALCODER_PORT", "8000"))
DEFAULT_BASE_URL = os.getenv("LOCALCODER_BASE_URL", f"http://127.0.0.1:{DEFAULT_PORT}/v3")

# Arc 140V는 시스템 RAM을 GPU 메모리로 공유한다. 큰 모델을 교체한 직후
# 이전 GPU allocation이 회수되기 전에 다음 모델을 올리면 OVMS가 살아 있어도
# 추론이 진행되지 않는 wedge 상태에 들어갈 수 있다.
MODEL_SWAP_RECLAIM_TIMEOUT = int(os.getenv("LOCALCODER_MODEL_RECLAIM_TIMEOUT", "120"))
MODEL_SWAP_MIN_FREE_GB = float(os.getenv("LOCALCODER_MODEL_MIN_FREE_GB", "10"))
MODEL_HEALTH_TTL_SEC = int(os.getenv("LOCALCODER_MODEL_HEALTH_TTL", "120"))
MODEL_HEALTH_TIMEOUT_SEC = int(os.getenv("LOCALCODER_MODEL_HEALTH_TIMEOUT", "25"))
MODEL_READY_CANARY_GRACE_SEC = int(os.getenv("LOCALCODER_MODEL_CANARY_GRACE", "75"))


@dataclass(frozen=True)
class ModelSpec:
    id: str
    label: str
    short: str
    api_name: str
    source: str
    tool_parser: str
    role: str
    expected: str
    description: str
    task: str = "text_generation"
    extra_args: tuple[str, ...] = ()
    markers: tuple[tuple[str, int], ...] = ()
    chat_template_kwargs: dict[str, Any] = field(default_factory=lambda: {"enable_thinking": False})
    # 모델별 샘플링/출력 설정. Profile은 작업 깊이, 이 값은 모델 특성을 담당한다.
    generation_kwargs: dict[str, Any] = field(default_factory=dict)
    max_tokens: int | None = None
    # 한 번 잘린 뒤 재시도할 때의 출력 상한. 큰 파일 하나를 통째로 쓰려면
    # 4096으로도 모자라 잘림이 반복될 수 있다.
    recovery_max_tokens: int = 8192
    history_turns: int = 8
    history_chars: int = 24_000
    ref_context_chars: int = 64_000
    # 모델마다 필요한 OVMS runtime과 compile cache를 분리한다.
    # Qwen3.8은 qwen3_5 아키텍처 때문에 2026.4+ runtime이 필요하다.
    ovms_runtime: str = "ovms"
    cache_namespace: str = "default"
    # Health canary는 모델의 추론 특성에 맞는 아주 짧은 출력 예산을 쓴다.
    # reasoning-first 모델은 너무 작은 max_tokens에서 final content가 비어 있을 수 있다.
    health_max_tokens: int = 8


MODELS: dict[str, ModelSpec] = {
    "coder": ModelSpec(
        id="coder",
        label="Qwen3-Coder 30B-A3B",
        short="Coder · 빠름",
        api_name="Qwen3-Coder-30B-A3B-Instruct",
        source="OpenVINO/Qwen3-Coder-30B-A3B-Instruct-int4-ov",
        tool_parser="qwen3coder",
        role="fast",
        expected="~38 tok/s",
        description="자동완성·간단 수정·검색·반복 에이전트 작업. MoE 3.3B 활성.",
        markers=(("openvino_model.bin", 8_000_000_000),),
        generation_kwargs={"temperature": 0.05, "top_p": 0.90},
        history_turns=8,
        history_chars=24_000,
        ref_context_chars=64_000,
        ovms_runtime="ovms",
        cache_namespace="coder-2026.3",
        health_max_tokens=8,
    ),
    "qwen38": ModelSpec(
        id="qwen38",
        label="Qwen3.8 27B",
        short="3.8 · 고난도",
        api_name="Qwen3.8-27B",
        source="OpenVINO/Qwen3.8-27B-int4-ov",
        tool_parser="",
        role="hard",
        expected="~6–12 tok/s",
        description="복잡한 버그·아키텍처·여러 파일 수정. Dense 27B INT4. 32GB에서는 Coder와 동시에 올리지 않음.",
        extra_args=("--allowed_media_domains", "all"),
        markers=(("openvino_language_model.bin", 10_000_000_000),),
        chat_template_kwargs={"enable_thinking": False, "reasoning_effort": "low"},
        # OpenAI 호환 API에서 안정적으로 통과하는 표준 샘플링 항목만 사용한다.
        generation_kwargs={
            "temperature": 0.70,
            "top_p": 0.80,
            "presence_penalty": 1.20,
        },
        # Arc 140V에서 27B dense의 긴 단일 출력을 피한다. 잘린 도구 호출은
        # agent의 복구 경로가 한 번만 2048까지 늘려 처리한다.
        max_tokens=1536,
        recovery_max_tokens=2048,
        history_turns=3,
        history_chars=10_000,
        ref_context_chars=28_000,
        ovms_runtime="ovms_2026.4",
        cache_namespace="qwen38-2026.4",
        health_max_tokens=64,
    ),
}

DEFAULT_MODEL_ID = os.getenv("LOCALCODER_MODEL_ID", "coder")
DEFAULT_MODEL_MODE = os.getenv("LOCALCODER_MODEL_MODE", "auto")
MODES = ("auto",) + tuple(MODELS)


HARD_RE = re.compile(
    r"(아키텍처|architecture|리팩터|refactor|여러\s*파일|multi[- ]file|"
    r"근본\s*원인|root cause|설계\b|깊게|고난도|어려운\s*버그|"
    r"전면|마이그레이션|migration|동시성|deadlock|race condition|"
    r"타입\s*시스템|제네릭|추론|SWE|대규모|전면\s*재작성|"
    r"across (many|multiple) files|hard bug)",
    re.I,
)
FAST_RE = re.compile(
    r"(오타|typo|이름만|rename|찾아|검색|한\s*줄|주석|로그\s*찍|"
    r"간단한|짧게|어디\s*있|autocomplete|한줄)",
    re.I,
)


def get_spec(model_id: str) -> ModelSpec:
    if model_id not in MODELS:
        raise ValueError(f"알 수 없는 모델: {model_id}")
    return MODELS[model_id]


def spec_by_api_name(name: str | None) -> ModelSpec | None:
    if not name:
        return None
    for spec in MODELS.values():
        if spec.api_name == name or spec.source == name:
            return spec
    lowered = name.lower()
    for spec in MODELS.values():
        if spec.api_name.lower() in lowered or spec.id in lowered:
            return spec
    return None


def public_catalog() -> list[dict[str, Any]]:
    return [
        {
            "id": s.id,
            "label": s.label,
            "short": s.short,
            "api_name": s.api_name,
            "role": s.role,
            "expected": s.expected,
            "description": s.description,
            "ovms_runtime": s.ovms_runtime,
        }
        for s in MODELS.values()
    ]


def route(
    prompt: str,
    mode: str = "auto",
    refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """작업에 쓸 모델을 고른다. mode가 특정 모델이면 그대로 쓴다."""
    mode = (mode or "auto").strip().lower()
    if mode in MODELS:
        spec = MODELS[mode]
        return {
            "id": spec.id,
            "mode": mode,
            "reason": "사용자가 모델을 지정했습니다.",
            "label": spec.label,
        }

    # auto는 항상 빠른 Coder를 쓴다.
    #
    # 예전에는 "요청이 900자 이상" 또는 "참조 4개 이상"이면 Dense 27B로 보냈는데,
    # 900자는 한글로 버그 상황을 한 문단 쓰면 넘는 평범한 길이라 대부분의 요청이
    # 5 tok/s 모델로 새고 있었다. Dense 27B는 토큰당 15.5GB를 읽어야 해서
    # 이 기기(대역폭 136.5GB/s)에서는 구조적으로 Coder보다 5~7배 느리다.
    # 느린 모델은 사용자가 명시적으로 고를 때만 쓴다.
    text = prompt or ""
    spec = MODELS["coder"]
    reason = "기본 경로: 빠른 Coder."
    if FAST_RE.search(text):
        reason = "간단한 검색/수정으로 보여 Coder로 보냅니다."
    elif HARD_RE.search(text):
        reason = (
            "고난도로 보이지만 auto는 속도를 우선해 Coder를 씁니다. "
            f"필요하면 모델을 {MODELS['qwen38'].label}로 직접 지정하세요."
        )
    return {"id": spec.id, "mode": "auto", "reason": reason, "label": spec.label}


def _ps(command: str, timeout: int = 90) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                command,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def local_model_dir(spec: ModelSpec) -> Path:
    return MODELS_DIR / spec.source


def ovms_runtime_dir(spec: ModelSpec) -> Path:
    override = os.getenv(f"LOCALCODER_OVMS_{spec.id.upper()}_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (RUNTIME_BIN_ROOT / spec.ovms_runtime).resolve()


def ovms_runtime_ready(spec: ModelSpec) -> bool:
    folder = ovms_runtime_dir(spec)
    if not folder.is_dir():
        return False
    return any(folder.rglob("ovms.exe")) and any(folder.rglob("setupvars.bat"))


def model_on_disk(spec: ModelSpec) -> bool:
    """가중치 파일이 충분히 있으면 다시 받을 필요가 없다."""
    folder = local_model_dir(spec)
    if not folder.is_dir():
        return False
    markers = spec.markers or (("openvino_model.bin", 1_000_000),)
    for name, min_size in markers:
        path = folder / name
        try:
            if not path.is_file() or path.stat().st_size < min_size:
                return False
        except OSError:
            return False
    return True


def heal_local_model(spec: ModelSpec) -> None:
    """끊긴 LFS 잔여물을 지워 OVMS가 0%부터 다시 받지 않게 한다."""
    folder = local_model_dir(spec)
    wip = folder.parent / (folder.name + ".lfswip")
    if wip.exists() and model_on_disk(spec):
        try:
            if wip.is_dir():
                shutil.rmtree(wip, ignore_errors=True)
            else:
                wip.unlink()
        except OSError:
            pass


def ovms_running() -> bool:
    code, out = _ps(
        "(Get-Process -Name ovms -ErrorAction SilentlyContinue | Measure-Object).Count",
        timeout=15,
    )
    try:
        return int(re.findall(r"\d+", out or "0")[-1]) > 0
    except (IndexError, ValueError):
        return False


def last_ovms_log(lines: int = 20) -> str:
    logs = LOGS_ROOT
    candidates = list(logs.glob("ovms-*.log")) + [logs / "ovms.log"]
    existing = [p for p in candidates if p.is_file()]
    if not existing:
        return ""
    try:
        path = max(existing, key=lambda p: p.stat().st_mtime_ns)
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def ovms_source_from_cmdline() -> str:
    code, out = _ps(
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -ieq 'ovms.exe' } "
        "| Select-Object -ExpandProperty CommandLine | Out-String",
        timeout=20,
    )
    if code != 0 or not out:
        return ""
    match = re.search(r"--source_model\s+(\S+)", out)
    if not match:
        return ""
    return match.group(1).strip().strip("\"'")


def list_served(base_url: str = DEFAULT_BASE_URL) -> list[str]:
    origin = base_url.rstrip("/")
    if origin.endswith("/v3") or origin.endswith("/v1"):
        origin = origin.rsplit("/", 1)[0]
    try:
        req = urllib.request.Request(f"{origin}/v1/models", method="GET")
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        names = [m.get("id") or m.get("name") for m in (data.get("data") or [])]
        return [n for n in names if n]
    except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError):
        return []



def available_physical_memory_gb() -> float | None:
    """Windows의 현재 사용 가능한 물리 메모리를 GB로 읽는다.

    Windows 외 검증 환경이나 CIM 실패 시 None을 반환해 기능을 비활성화한다.
    """
    code, out = _ps(
        "$os=Get-CimInstance Win32_OperatingSystem; "
        "[Console]::WriteLine([double]$os.FreePhysicalMemory / 1MB)",
        timeout=10,
    )
    if code != 0:
        return None
    for line in reversed((out or "").splitlines()):
        try:
            value = float(line.strip().replace(",", "."))
        except ValueError:
            continue
        if value >= 0:
            return value
    return None


def min_free_before_load_gb(spec: ModelSpec) -> float:
    """모델을 새로 올리기 전에 확보할 최소 가용 RAM.

    Dense 27B는 Coder보다 메모리 압박에 민감하므로 조금 더 보수적으로 본다.
    환경변수 값은 공통 하한으로 취급한다.
    """
    base = MODEL_SWAP_MIN_FREE_GB
    return max(base, 12.0 if spec.id == "qwen38" else 10.0)


def wait_for_memory_reclaim(
    spec: ModelSpec,
    timeout: int = MODEL_SWAP_RECLAIM_TIMEOUT,
    should_stop: Any = None,
    stable_samples: int = 3,
) -> dict[str, Any]:
    """OVMS 종료 뒤 공유메모리 회수가 안정될 때까지 기다린다.

    Windows에서만 실제 메모리 값을 사용한다. CIM을 사용할 수 없는 테스트/타 OS는
    즉시 skip한다. threshold 미달 상태에서 새 15~16GB 모델을 올리는 것보다
    명확하게 실패시키는 편이 swap/wedge를 예방한다.
    """
    required = min_free_before_load_gb(spec)
    first = available_physical_memory_gb()
    if first is None:
        return {"ok": True, "skipped": True, "required_gb": required}

    deadline = time.monotonic() + max(1, timeout)
    stable = 0
    last = first
    while time.monotonic() < deadline:
        if should_stop and should_stop():
            raise ModelSwitchCancelled("메모리 회수 대기를 사용자가 중단했습니다.")
        current = available_physical_memory_gb()
        if current is None:
            return {"ok": True, "skipped": True, "required_gb": required}
        last = current
        if current >= required and not ovms_running():
            stable += 1
            if stable >= max(1, stable_samples):
                return {
                    "ok": True,
                    "skipped": False,
                    "free_gb": current,
                    "required_gb": required,
                    "recovered_gb": max(0.0, current - first),
                }
        else:
            stable = 0
        time.sleep(1.0)

    raise RuntimeError(
        f"{spec.label} 로드 전 메모리 회수가 부족합니다. "
        f"가용 {last:.1f}GB / 필요 {required:.1f}GB. "
        "브라우저·Docker 등 메모리 사용량을 줄인 뒤 다시 시도하세요."
    )


def probe_model_inference(
    spec: ModelSpec,
    base_url: str = DEFAULT_BASE_URL,
    timeout: int = MODEL_HEALTH_TIMEOUT_SEC,
) -> tuple[bool, str]:
    """모델 목록이 아니라 실제 짧은 추론까지 되는지 확인한다."""
    endpoint = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": spec.api_name,
        "messages": [{"role": "user", "content": "Reply exactly: OK"}],
        "max_tokens": max(4, int(spec.health_max_tokens)),
        "temperature": 0,
        "stream": False,
        "chat_template_kwargs": dict(spec.chat_template_kwargs or {}),
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=max(2, timeout)) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = data.get("choices") or []
        if not choices:
            return False, "choices 없음"
        message = choices[0].get("message") or {}
        content = str(message.get("content") or "").strip()
        reasoning = str(
            message.get("reasoning_content")
            or message.get("reasoning")
            or ""
        ).strip()
        # /v1/models만 살아 있고 executor가 wedge된 상태를 걸러내려면
        # choices 존재만으로는 부족하다. content 또는 reasoning 토큰이 실제로
        # 생성됐을 때만 healthy로 인정한다.
        if not content and not reasoning:
            return False, "content/reasoning 모두 비어 있음"
        if content:
            return True, f"content={content[:100]}"
        return True, f"reasoning={reasoning[:100]}"
    except Exception as exc:  # health probe는 원인 문자열을 상위 전환 로직에 전달한다.
        return False, f"{type(exc).__name__}: {exc}"


class ModelSwitchCancelled(RuntimeError):
    """사용자가 모델 전환 대기 중 작업을 취소했을 때."""


class OvmsController:
    """한 프로세스만 유지하고, 모델 전환 요청을 순서대로 직렬화한다.

    전환 중 다른 모델 요청이 오면 잘못된 target을 기다리기만 하지 않고,
    기존 전환이 끝난 뒤 최신 요청이 실제로 launch할 기회를 얻는다.
    generation 번호로 오래된 전환이 최신 UI 상태를 덮어쓰는 것도 막는다.
    """

    def __init__(self, port: int = DEFAULT_PORT, base_url: str = DEFAULT_BASE_URL) -> None:
        self.port = port
        self.base_url = base_url
        self.lock = threading.Lock()
        self.switching = False
        self.target_id = ""
        self.message = ""
        self.last_error = ""
        self._ensure_gate = threading.Lock()
        self._generation = 0
        self._health_ok_at: dict[str, float] = {}

    def set_port(self, port: int) -> None:
        """다음 상태 확인/기동부터 사용할 OVMS 포트를 바꾼다."""
        port = int(port)
        if not 1 <= port <= 65535:
            raise ValueError("포트는 1~65535 범위여야 합니다.")
        with self.lock:
            self.port = port
            self.base_url = f"http://127.0.0.1:{port}/v3"

    def stop(self) -> dict[str, Any]:
        """이 컨트롤러 포트에 연결된 OVMS만 종료한다."""
        if self._ensure_gate.locked():
            raise RuntimeError("모델 전환 중에는 서버를 중지할 수 없습니다.")
        command = (
            f"$port={self.port}; "
            "$procs=Get-CimInstance Win32_Process | Where-Object { "
            "$_.Name -ieq 'ovms.exe' -and ("
            "-not $_.CommandLine -or $_.CommandLine -match ('--rest_port\\s+' + $port + '(?:\\s|$)'))}; "
            "$ids=@($procs | Select-Object -ExpandProperty ProcessId); "
            "$procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; "
            "Write-Output ('OVMS_STOPPED:' + ($ids -join ','))"
        )
        code, out = _ps(command, timeout=30)
        if code != 0:
            raise RuntimeError(out.strip() or "OVMS 중지 실패")
        # stop() 직후 restart()가 이어져도 GPU 공유메모리가 회수되기 전에
        # 다음 모델을 올리지 않도록 최소한의 quiescence barrier를 둔다.
        wait_for_memory_reclaim(get_spec("coder"), timeout=MODEL_SWAP_RECLAIM_TIMEOUT)
        with self.lock:
            self._generation += 1
            self.switching = False
            self.target_id = ""
            self.message = "추론 서버 중지됨"
            self.last_error = ""
        marker = re.search(r"OVMS_STOPPED:([0-9,]*)", out)
        ids = [value for value in (marker.group(1).split(",") if marker else []) if value]
        return {"ok": True, "stopped": len(ids), "process_ids": ids}

    def restart(self, model_id: str) -> dict[str, Any]:
        """현재 포트의 OVMS를 내리고 지정 모델로 다시 올린다."""
        self.stop()
        return self.ensure(model_id, wait=False)

    def served_spec(self) -> ModelSpec | None:
        names = list_served(self.base_url)
        if not names:
            return None
        return spec_by_api_name(names[0])

    def _begin_transition(self, spec: ModelSpec) -> int:
        with self.lock:
            self._generation += 1
            generation = self._generation
            self.switching = True
            self.target_id = spec.id
            self.message = self._progress_message(spec)
            self.last_error = ""
            return generation

    def _is_current(self, generation: int) -> bool:
        with self.lock:
            return self._generation == generation

    def _update_if_current(self, generation: int, **values: Any) -> bool:
        with self.lock:
            if self._generation != generation:
                return False
            for key, value in values.items():
                setattr(self, key, value)
            return True

    def status_payload(self) -> dict[str, Any]:
        served = self.served_spec()
        with self.lock:
            switching = self.switching
            target = self.target_id
            message = self.message
            error = self.last_error
            generation = self._generation
        # UI/API가 각자 switching/loaded_id 조합을 재해석하지 않도록
        # 단일 상태 필드를 제공한다. served 모델이 있으면 이전 전환 오류가
        # 남아 있어도 실제 사용 가능한 모델이므로 ready로 본다.
        if switching:
            state = "switching"
        elif served is not None:
            state = "ready"
        elif error:
            state = "error"
        else:
            state = "down"
        return {
            "state": state,
            "switching": switching,
            "target_id": target,
            "generation": generation,
            "loaded_id": served.id if served else "",
            "loaded_label": served.label if served else "",
            "loaded_api": served.api_name if served else "",
            "message": message,
            "error": error,
            "catalog": public_catalog(),
            "modes": list(MODES),
        }

    def _progress_message(self, spec: ModelSpec) -> str:
        if model_on_disk(spec):
            return f"{spec.label} GPU 로드 중 (디스크에 있음 · 다시 받지 않음)"
        parts = list(MODELS_DIR.rglob("*lfs_part")) if MODELS_DIR.exists() else []
        if parts:
            total = sum(p.stat().st_size for p in parts if p.exists())
            return f"{spec.label} 내려받는 중 {total / 1024 ** 3:.1f} GB"
        return f"{spec.label} 준비 중…"

    def _health_recent(self, spec: ModelSpec) -> bool:
        stamp = self._health_ok_at.get(spec.id, 0.0)
        return bool(stamp and (time.monotonic() - stamp) < MODEL_HEALTH_TTL_SEC)

    def _probe_and_mark_health(self, spec: ModelSpec) -> tuple[bool, str]:
        ok, detail = probe_model_inference(spec, self.base_url, MODEL_HEALTH_TIMEOUT_SEC)
        if ok:
            self._health_ok_at[spec.id] = time.monotonic()
        return ok, detail

    def _wait_until(
        self,
        spec: ModelSpec,
        timeout: int,
        generation: int,
        should_stop: Any = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        started = time.monotonic()
        saw_process = False
        dead_streak = 0
        first_served_at: float | None = None
        next_probe_at = 0.0
        last_probe_error = ""
        while time.monotonic() < deadline:
            if should_stop and should_stop():
                raise ModelSwitchCancelled("사용자가 모델 전환 대기를 중단했습니다.")
            served = self.served_spec()
            now = time.monotonic()
            if served and served.id == spec.id:
                if first_served_at is None:
                    first_served_at = now
                    self._update_if_current(
                        generation,
                        message=f"{spec.label} 모델 등록됨 · 짧은 추론 확인 중",
                    )
                if now >= next_probe_at:
                    ok, detail = self._probe_and_mark_health(spec)
                    if ok:
                        current = self._update_if_current(
                            generation,
                            switching=False,
                            message=f"준비됨 · {spec.label}",
                            last_error="",
                        )
                        return {
                            "ok": True,
                            "id": spec.id,
                            "switched": True,
                            "current": current,
                            "generation": generation,
                            "message": f"{spec.label} 로드 및 추론 확인 완료",
                        }
                    last_probe_error = detail
                    next_probe_at = now + 3.0
                if first_served_at and (now - first_served_at) >= MODEL_READY_CANARY_GRACE_SEC:
                    raise RuntimeError(
                        f"{spec.label}은 /v1/models에 보이지만 실제 추론이 응답하지 않습니다. "
                        f"마지막 canary 오류: {last_probe_error or '응답 없음'}"
                    )

            alive = ovms_running()
            if alive:
                saw_process = True
                dead_streak = 0
            elif saw_process or (now - started > 25):
                dead_streak += 1
                if dead_streak >= 4:
                    snippet = last_ovms_log(18).strip()
                    raise RuntimeError(
                        f"{spec.label} 프로세스가 종료됐습니다. "
                        "OVMS runtime/메모리 상태를 확인하세요.\n"
                        + (snippet[-1800:] if snippet else "(로그 없음)")
                    )
            if not (served and served.id == spec.id):
                self._update_if_current(
                    generation, message=self._progress_message(spec)
                )
            for _ in range(4):
                if should_stop and should_stop():
                    raise ModelSwitchCancelled("사용자가 모델 전환 대기를 중단했습니다.")
                time.sleep(0.25)
        suffix = f" 마지막 canary 오류: {last_probe_error}" if last_probe_error else ""
        raise RuntimeError(
            f"{spec.label} 준비 시간이 너무 깁니다. runtime/logs/ovms-*.log 를 확인하세요.{suffix}"
        )

    def _launch(self, spec: ModelSpec, force: bool) -> None:
        if not START_SCRIPT.is_file():
            raise RuntimeError(f"시작 스크립트가 없습니다: {START_SCRIPT}")
        runtime = ovms_runtime_dir(spec)
        if not ovms_runtime_ready(spec):
            raise RuntimeError(
                f"{spec.label}에 필요한 OVMS runtime을 찾지 못했습니다: {runtime}. "
                f"runtime/{spec.ovms_runtime}에 해당 버전을 설치하세요."
            )
        heal_local_model(spec)
        # 모델 교체는 15~16GB급 공유메모리 allocation을 연속으로 바꾼다.
        # ForceRestart 전에 현재 프로세스를 스크립트가 내리므로, 실제 메모리 배리어는
        # 시작 스크립트에도 존재한다. 여기서는 이미 OVMS가 내려가 있는 복구/수동 stop
        # 경로를 한 번 더 보호한다.
        if not ovms_running():
            wait_for_memory_reclaim(spec, timeout=MODEL_SWAP_RECLAIM_TIMEOUT)
        cmd = (
            f"& '{START_SCRIPT}' "
            + ("-ForceRestart " if force else "")
            + f"-ModelId '{spec.id}' -Port {self.port} "
            + f"-RuntimeDir '{runtime}' -CacheNamespace '{spec.cache_namespace}'"
        )
        code, out = _ps(cmd, timeout=120)
        if code != 0:
            raise RuntimeError(out.strip() or "OVMS 시작 실패")

    def _rollback_previous(
        self,
        previous: ModelSpec,
        failed: ModelSpec,
        generation: int,
        timeout: int,
        original_error: BaseException,
    ) -> str:
        """target 전환 실패 뒤 직전 정상 모델을 복구한다."""
        self._update_if_current(
            generation,
            switching=True,
            target_id=previous.id,
            message=f"{failed.label} 전환 실패 · {previous.label} 자동 복구 중",
            last_error=str(original_error),
        )
        try:
            self._launch(previous, force=True)
            self._wait_until(previous, max(30, min(timeout, 900)), generation, should_stop=None)
        except Exception as rollback_error:
            self._update_if_current(
                generation,
                switching=False,
                target_id="",
                message=f"{failed.label} 전환 실패 · 이전 모델 복구도 실패",
                last_error=f"{original_error}; rollback: {rollback_error}",
            )
            return f"이전 모델 복구 실패: {rollback_error}"
        self._update_if_current(
            generation,
            switching=False,
            target_id="",
            message=f"{failed.label} 전환 실패 · {previous.label} 자동 복구 완료",
            last_error=str(original_error),
        )
        return f"{previous.label} 자동 복구 완료"

    def _acquire_transition_slot(
        self,
        wait: bool,
        timeout: int,
        should_stop: Any = None,
    ) -> bool:
        """전환 gate를 짧게 폴링해 취소 요청을 즉시 반영한다."""
        if not wait:
            if should_stop and should_stop():
                raise ModelSwitchCancelled("사용자가 모델 전환을 중단했습니다.")
            return self._ensure_gate.acquire(blocking=False)
        deadline = time.monotonic() + max(0.1, float(timeout))
        while time.monotonic() < deadline:
            if should_stop and should_stop():
                raise ModelSwitchCancelled("사용자가 모델 전환을 중단했습니다.")
            remain = deadline - time.monotonic()
            if self._ensure_gate.acquire(timeout=min(0.25, max(0.01, remain))):
                return True
        return False

    def ensure(
        self,
        model_id: str,
        wait: bool = True,
        timeout: int = 1800,
        should_stop: Any = None,
    ) -> dict[str, Any]:
        spec = get_spec(model_id)
        if should_stop and should_stop():
            raise ModelSwitchCancelled("사용자가 모델 전환을 중단했습니다.")
        served = self.served_spec()
        previous_spec = served
        # 필요한 runtime 자체가 없으면 현재 정상 모델을 내리기 전에 실패시킨다.
        if (not served or served.id != spec.id) and not ovms_runtime_ready(spec):
            runtime = ovms_runtime_dir(spec)
            raise RuntimeError(
                f"{spec.label}에 필요한 OVMS runtime이 없습니다: {runtime}. "
                f"runtime/{spec.ovms_runtime}를 확인하세요."
            )
        with self.lock:
            active_switch = self.switching
            active_target = self.target_id
            current_generation = self._generation
        # 같은 모델이 떠 있어도 /v1/models 응답만으로 healthy라 판단하지 않는다.
        # 반복 모델 전환 뒤 Arc 공유메모리가 고갈되면 프로세스/모델 목록은 살아 있지만
        # 실제 추론은 무한 정지하는 wedge 상태가 가능하다.
        force_restart_same = False
        if (
            served
            and served.id == spec.id
            and (not active_switch or active_target == spec.id)
        ):
            if self._health_recent(spec):
                return {
                    "ok": True,
                    "id": spec.id,
                    "switched": False,
                    "current": True,
                    "generation": current_generation,
                    "message": f"이미 {spec.label} 입니다.",
                }
            ok, detail = self._probe_and_mark_health(spec)
            if ok:
                return {
                    "ok": True,
                    "id": spec.id,
                    "switched": False,
                    "current": True,
                    "generation": current_generation,
                    "message": f"이미 {spec.label} 입니다. · 추론 정상",
                }
            force_restart_same = True
            with self.lock:
                self.last_error = f"추론 health check 실패: {detail}"

        generation = self._begin_transition(spec)
        started = time.monotonic()

        # 핵심: 다른 target 전환 중이라면 target이 저절로 뜨기를 기다리지 않는다.
        # 전환 슬롯을 기다린 뒤 반드시 현재 상태를 재확인하고 필요하면 직접 launch한다.
        try:
            acquired = self._acquire_transition_slot(wait, timeout, should_stop)
        except ModelSwitchCancelled:
            self._update_if_current(
                generation,
                switching=False,
                last_error="",
                message=f"전환 취소 · {spec.label}",
            )
            raise
        if not acquired:
            current = self._update_if_current(
                generation,
                switching=False,
                last_error="다른 모델 전환이 진행 중입니다.",
                message="전환 슬롯 사용 중 · 잠시 후 다시 시도하세요.",
            )
            return {
                "ok": False,
                "busy": True,
                "id": spec.id,
                "current": current,
                "generation": generation,
                "message": "다른 모델 전환이 진행 중입니다.",
            }

        gate_transferred = False
        try:
            remaining = max(1, int(timeout - (time.monotonic() - started)))

            # 기다리는 동안 앞선 전환이 같은 target을 이미 올렸을 수 있다.
            served = self.served_spec()
            if served and served.id == spec.id and not force_restart_same:
                if self._health_recent(spec):
                    current = self._update_if_current(
                        generation,
                        switching=False,
                        message=f"준비됨 · {spec.label}",
                        last_error="",
                    )
                    return {
                        "ok": True,
                        "id": spec.id,
                        "switched": False,
                        "current": current,
                        "generation": generation,
                        "message": f"이미 {spec.label} 입니다.",
                    }

            current_source = ovms_source_from_cmdline()
            if force_restart_same or current_source != spec.source:
                self._launch(spec, force=bool(current_source) or force_restart_same)

            if not wait:
                # 비동기 start도 Ready/실패가 확정될 때까지 transition gate를 유지한다.
                # 예전에는 여기서 바로 return하면서 switching=True가 영구히 남았다.
                # Lock은 소유 스레드 개념이 없는 threading.Lock이므로 finalizer가
                # 준비 확인 후 안전하게 release할 수 있다. generation으로 오래된
                # finalizer가 최신 전환 상태를 덮어쓰는 것도 막는다.
                gate_transferred = True

                def finalize_nonblocking() -> None:
                    try:
                        self._wait_until(spec, remaining, generation, should_stop=None)
                    except Exception as exc:
                        if not self._is_current(generation):
                            return
                        if previous_spec and previous_spec.id != spec.id:
                            try:
                                self._rollback_previous(
                                    previous_spec, spec, generation, max(60, timeout // 2), exc
                                )
                            except Exception as rollback_exc:
                                self._update_if_current(
                                    generation, switching=False, target_id="",
                                    last_error=f"{exc}; rollback: {rollback_exc}",
                                    message=f"전환 실패: {exc}",
                                )
                        else:
                            self._update_if_current(
                                generation, switching=False, target_id="",
                                last_error=str(exc), message=f"전환 실패: {exc}",
                            )
                    finally:
                        try:
                            self._ensure_gate.release()
                        except RuntimeError:
                            pass

                try:
                    threading.Thread(
                        target=finalize_nonblocking,
                        name=f"ovms-ready-{spec.id}-{generation}",
                        daemon=True,
                    ).start()
                except Exception:
                    gate_transferred = False
                    raise
                current = self._is_current(generation)
                return {
                    "ok": True,
                    "id": spec.id,
                    "switched": True,
                    "current": current,
                    "generation": generation,
                    "message": self.message,
                }
            return self._wait_until(spec, remaining, generation, should_stop)
        except ModelSwitchCancelled as exc:
            if previous_spec and previous_spec.id != spec.id:
                rollback_note = self._rollback_previous(
                    previous_spec, spec, generation, max(60, timeout // 2), exc
                )
                raise ModelSwitchCancelled(f"{exc} · {rollback_note}") from exc
            self._update_if_current(
                generation, switching=False, last_error="", message=f"전환 취소 · {spec.label}",
            )
            raise
        except Exception as exc:
            if previous_spec and previous_spec.id != spec.id:
                rollback_note = self._rollback_previous(
                    previous_spec, spec, generation, max(60, timeout // 2), exc
                )
                raise RuntimeError(f"{spec.label} 전환 실패: {exc} · {rollback_note}") from exc
            self._update_if_current(
                generation, switching=False, last_error=str(exc), message=f"전환 실패: {exc}",
            )
            raise
        finally:
            if not gate_transferred:
                self._ensure_gate.release()
