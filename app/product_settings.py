"""P4 제품 설정 저장소.

사용자 설정을 배포 모드별 사용자 데이터 경로에 원자적으로 저장하고,
Embedding처럼 프로세스 환경변수를 사용하는 기존 모듈에는 런타임 설정을 반영한다.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import Any

from .paths import PRODUCT_SETTINGS_PATH
DEFAULT_PATH = PRODUCT_SETTINGS_PATH

DEFAULTS: dict[str, Any] = {
    "autocomplete": {"enabled": True, "debounce_ms": 1200},
    "agent": {"auto_verify_default": True, "worktree_default": False},
    "embedding": {
        "enabled": False,
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "embeddinggemma:300m-qat-q4_0",
        "api_key": "unused",
    },
    "vector_index": {
        "enabled": True,
        "max_files": 4000,
        "max_file_bytes": 196608,
        "max_chunks_per_file": 4,
    },
    "github": {"enabled": True},
    "updates": {"channel": "stable", "check_on_start": False},
}


def _clone(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False))


def _merge(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    out = _clone(base)
    for key, value in incoming.items():
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = _merge(out[key], value)
        elif key in out:
            out[key] = value
    return out


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


class ProductSettings:
    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.data = _clone(DEFAULTS)
        self._load()
        self.apply_runtime_env()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                self.data = _merge(DEFAULTS, raw)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            self.data = _clone(DEFAULTS)
        self.data = self._validated(self.data)

    def _validated(self, data: dict[str, Any]) -> dict[str, Any]:
        out = _merge(DEFAULTS, data)
        ac = out["autocomplete"]
        ac["enabled"] = bool(ac.get("enabled", True))
        ac["debounce_ms"] = _clamp_int(ac.get("debounce_ms"), 250, 5000, 1200)

        agent = out["agent"]
        agent["auto_verify_default"] = bool(agent.get("auto_verify_default", True))
        agent["worktree_default"] = bool(agent.get("worktree_default", False))

        emb = out["embedding"]
        emb["enabled"] = bool(emb.get("enabled", False))
        emb["base_url"] = str(emb.get("base_url") or "").strip().rstrip("/")
        emb["model"] = str(emb.get("model") or DEFAULTS["embedding"]["model"]).strip()
        emb["api_key"] = str(emb.get("api_key") or "unused").strip() or "unused"

        vec = out["vector_index"]
        vec["enabled"] = bool(vec.get("enabled", True))
        vec["max_files"] = _clamp_int(vec.get("max_files"), 100, 20000, 4000)
        vec["max_file_bytes"] = _clamp_int(vec.get("max_file_bytes"), 16384, 1048576, 196608)
        vec["max_chunks_per_file"] = _clamp_int(vec.get("max_chunks_per_file"), 1, 12, 4)

        gh = out["github"]
        gh["enabled"] = bool(gh.get("enabled", True))
        updates = out["updates"]
        updates["channel"] = str(updates.get("channel") or "stable").strip().lower()
        if updates["channel"] not in {"stable", "preview"}:
            updates["channel"] = "stable"
        updates["check_on_start"] = bool(updates.get("check_on_start", False))
        return out

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def snapshot(self, *, include_secret: bool = False) -> dict[str, Any]:
        with self.lock:
            out = _clone(self.data)
        if not include_secret:
            key = out.get("embedding", {}).get("api_key", "")
            out["embedding"]["api_key_set"] = bool(key and key != "unused")
            out["embedding"]["api_key"] = "" if key in {"", "unused"} else "••••••••"
        return out

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("설정은 JSON object여야 합니다.")
        with self.lock:
            # 마스킹된 값은 기존 secret을 유지한다.
            emb_patch = patch.get("embedding") if isinstance(patch.get("embedding"), dict) else None
            if emb_patch and str(emb_patch.get("api_key") or "") == "••••••••":
                emb_patch = dict(emb_patch)
                emb_patch.pop("api_key", None)
                patch = dict(patch)
                patch["embedding"] = emb_patch
            self.data = self._validated(_merge(self.data, patch))
            self._save()
            self.apply_runtime_env()
            return self.snapshot()

    def section(self, name: str) -> dict[str, Any]:
        with self.lock:
            value = self.data.get(name)
            return _clone(value) if isinstance(value, dict) else {}

    def apply_runtime_env(self) -> None:
        with self.lock:
            emb = dict(self.data.get("embedding") or {})
        if emb.get("enabled") and emb.get("base_url"):
            os.environ["LOCALCODER_EMBEDDING_BASE_URL"] = str(emb["base_url"])
            os.environ["LOCALCODER_EMBEDDING_MODEL"] = str(emb.get("model") or "")
            os.environ["LOCALCODER_EMBEDDING_API_KEY"] = str(emb.get("api_key") or "unused")
        else:
            os.environ.pop("LOCALCODER_EMBEDDING_BASE_URL", None)
            os.environ.pop("LOCALCODER_EMBEDDING_MODEL", None)
            os.environ.pop("LOCALCODER_EMBEDDING_API_KEY", None)
