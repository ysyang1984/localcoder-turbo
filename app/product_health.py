"""P4 모델/Embedding 제품 상태 진단."""
from __future__ import annotations

import json
from pathlib import Path
import time
import threading
from typing import Any
import urllib.error
import urllib.request

from .models import MODELS, local_model_dir, model_on_disk, ovms_runtime_dir, ovms_runtime_ready
from .product_settings import ProductSettings

_SIZE_CACHE: dict[str, tuple[float, int, float]] = {}
_SIZE_LOCK = threading.Lock()


def _dir_size(path: Path, cap_files: int = 20000) -> int:
    if not path.exists():
        return 0
    key = str(path)
    now = time.monotonic()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        stamp = 0
    with _SIZE_LOCK:
        cached = _SIZE_CACHE.get(key)
        if cached and cached[0] == stamp and now - cached[2] < 60.0:
            return cached[1]
    total = 0
    count = 0
    try:
        for p in path.rglob("*"):
            if p.is_file():
                total += p.stat().st_size
                count += 1
                if count >= cap_files:
                    break
    except OSError:
        pass
    with _SIZE_LOCK:
        _SIZE_CACHE[key] = (stamp, total, now)
    return total


def model_inventory(controller: Any) -> dict[str, Any]:
    status = controller.status_payload()
    items = []
    for spec in MODELS.values():
        folder = local_model_dir(spec)
        runtime = ovms_runtime_dir(spec)
        items.append({
            "id": spec.id,
            "label": spec.label,
            "role": spec.role,
            "expected": spec.expected,
            "on_disk": model_on_disk(spec),
            "model_dir": str(folder),
            "model_bytes": _dir_size(folder),
            "runtime_ready": ovms_runtime_ready(spec),
            "runtime_dir": str(runtime),
            "loaded": status.get("loaded_id") == spec.id,
            "target": status.get("target_id") == spec.id,
        })
    return {"controller": status, "items": items}


def embedding_health(settings: ProductSettings, timeout: float = 5.0) -> dict[str, Any]:
    cfg = settings.section("embedding")
    enabled = bool(cfg.get("enabled"))
    base = str(cfg.get("base_url") or "").rstrip("/")
    model = str(cfg.get("model") or "")
    if not enabled:
        return {"enabled": False, "state": "disabled", "message": "Embedding 사용 안 함", "model": model, "base_url": base}
    if not base or not model:
        return {"enabled": True, "state": "misconfigured", "message": "Embedding endpoint/model 설정이 필요합니다.", "model": model, "base_url": base}
    body = json.dumps({"model": model, "input": ["health"]}).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/embeddings",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg.get('api_key') or 'unused'}"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        rows = data.get("data") if isinstance(data, dict) else None
        vec = rows[0].get("embedding") if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
        if not isinstance(vec, list) or not vec:
            raise RuntimeError("embedding vector missing")
        return {
            "enabled": True, "state": "ready", "message": "Embedding 준비됨",
            "model": model, "base_url": base, "dimensions": len(vec),
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
    except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, RuntimeError) as exc:
        return {
            "enabled": True, "state": "error", "message": str(exc),
            "model": model, "base_url": base,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
