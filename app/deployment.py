"""P4.2 deployment/first-run diagnostics.

The module is intentionally stdlib-only so it can run on a clean Windows machine
once Python is available. Installation scripts use the same path contract.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
from typing import Any

from .paths import (
    APP_ROOT, DATA_ROOT, MODELS_ROOT, FIRST_RUN_PATH, deployment_mode, snapshot as path_snapshot,
)


def _which(name: str) -> str:
    return shutil.which(name) or ""


def _run(args: list[str], timeout: int = 8) -> tuple[int, str]:
    try:
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def _disk_free(path: Path) -> int:
    try:
        return int(shutil.disk_usage(path if path.exists() else path.parent).free)
    except OSError:
        return 0


def _first_run_record() -> dict[str, Any]:
    try:
        raw = json.loads(FIRST_RUN_PATH.read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}


def mark_first_run_complete(*, root: str = "") -> dict[str, Any]:
    FIRST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "completed": True,
        "completed_at": time.time(),
        "version": _version(),
        "root": str(root or ""),
        "mode": deployment_mode(),
    }
    tmp = FIRST_RUN_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, FIRST_RUN_PATH)
    return payload


def reset_first_run() -> None:
    try:
        FIRST_RUN_PATH.unlink()
    except FileNotFoundError:
        pass


def _version() -> str:
    try:
        return (APP_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def diagnostic() -> dict[str, Any]:
    from .models import MODELS, model_on_disk, ovms_runtime_ready

    py_ok = sys.version_info >= (3, 12)
    tools: dict[str, Any] = {
        "python": {"ready": py_ok, "path": sys.executable, "version": platform.python_version()},
        "git": {"ready": bool(_which("git")), "path": _which("git")},
        "rg": {"ready": bool(_which("rg")), "path": _which("rg")},
        "ollama": {"ready": bool(_which("ollama")), "path": _which("ollama")},
        "gh": {"ready": bool(_which("gh")), "path": _which("gh")},
    }
    if tools["ollama"]["ready"]:
        code, out = _run(["ollama", "list"], timeout=8)
        tools["ollama"]["responding"] = code == 0
        tools["ollama"]["embeddinggemma"] = "embeddinggemma" in out.lower()

    model_rows = []
    for spec in MODELS.values():
        model_rows.append({
            "id": spec.id,
            "label": spec.label,
            "runtime_ready": ovms_runtime_ready(spec),
            "model_ready": model_on_disk(spec),
        })

    rec = _first_run_record()
    free = _disk_free(DATA_ROOT)
    result = {
        "version": _version(),
        "mode": deployment_mode(),
        "paths": path_snapshot(),
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "tools": tools,
        "models": model_rows,
        "disk": {"free_bytes": free, "recommended_free_bytes": 40 * 1024**3, "enough": free >= 40 * 1024**3},
        "first_run": {"completed": bool(rec.get("completed")), "record": rec},
    }
    # A usable first run requires Python + fast model runtime. Git/rg are recommendations.
    coder = next((m for m in model_rows if m["id"] == "coder"), {})
    blockers = []
    if not py_ok:
        blockers.append("Python 3.12+")
    if not coder.get("runtime_ready"):
        blockers.append("Coder OVMS runtime")
    if not result["disk"]["enough"]:
        blockers.append("40GB free disk recommended")
    result["ready_for_coder"] = not blockers
    result["blockers"] = blockers
    return result
