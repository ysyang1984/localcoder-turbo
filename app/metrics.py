from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any


class ModelMetricsStore:
    """모델별 실제 성능/작업 통계를 작고 안전한 JSON으로 누적한다."""

    VERSION = 1

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.lock = threading.Lock()
        self.data: dict[str, Any] = {"version": self.VERSION, "models": {}}
        self._load()

    @staticmethod
    def _blank() -> dict[str, Any]:
        return {
            "llm_calls": 0,
            "ttft_samples": 0,
            "ttft_sum_sec": 0.0,
            "tps_samples": 0,
            "tps_sum": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "llm_elapsed_sec": 0.0,
            "jobs": 0,
            "job_ok": 0,
            "job_error": 0,
            "job_cancelled": 0,
            "job_elapsed_sec": 0.0,
            "last": {},
        }

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            return
        if isinstance(raw, dict) and isinstance(raw.get("models"), dict):
            self.data = raw

    def _write_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    def _entry_locked(self, model_id: str) -> dict[str, Any]:
        models = self.data.setdefault("models", {})
        entry = models.setdefault(model_id, self._blank())
        # 과거 버전 파일에도 새 필드를 안전하게 보강한다.
        for key, value in self._blank().items():
            entry.setdefault(key, value if not isinstance(value, dict) else {})
        return entry

    @staticmethod
    def _number(value: Any) -> float | None:
        try:
            if value is None:
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    def record_llm(self, model_id: str, meta: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            e = self._entry_locked(model_id)
            e["llm_calls"] += 1

            elapsed = self._number(meta.get("elapsed_sec"))
            ttft = self._number(meta.get("ttft_sec"))
            tps = self._number(meta.get("tok_per_sec"))
            prompt_tokens = int(meta.get("prompt_tokens") or 0)
            completion_tokens = int(meta.get("completion_tokens") or 0)

            if elapsed is not None and elapsed >= 0:
                e["llm_elapsed_sec"] += elapsed
            if ttft is not None and ttft >= 0:
                e["ttft_samples"] += 1
                e["ttft_sum_sec"] += ttft
            if tps is not None and tps >= 0:
                e["tps_samples"] += 1
                e["tps_sum"] += tps
            e["prompt_tokens"] += max(0, prompt_tokens)
            e["completion_tokens"] += max(0, completion_tokens)
            e["last"] = {
                "at": time.time(),
                "elapsed_sec": elapsed,
                "ttft_sec": ttft,
                "tok_per_sec": tps,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "finish_reason": meta.get("finish_reason"),
            }
            self._write_locked()
            return self._public_entry(model_id, e)

    def record_job(self, model_id: str, elapsed_sec: float, status: str) -> dict[str, Any]:
        with self.lock:
            e = self._entry_locked(model_id)
            e["jobs"] += 1
            e["job_elapsed_sec"] += max(0.0, float(elapsed_sec))
            if status == "done":
                e["job_ok"] += 1
            elif status == "cancelled":
                e["job_cancelled"] += 1
            else:
                e["job_error"] += 1
            self._write_locked()
            return self._public_entry(model_id, e)

    @staticmethod
    def _public_entry(model_id: str, e: dict[str, Any]) -> dict[str, Any]:
        ttft_n = int(e.get("ttft_samples") or 0)
        tps_n = int(e.get("tps_samples") or 0)
        jobs = int(e.get("jobs") or 0)
        return {
            "model_id": model_id,
            "llm_calls": int(e.get("llm_calls") or 0),
            "avg_ttft_sec": (
                round(float(e.get("ttft_sum_sec") or 0.0) / ttft_n, 3)
                if ttft_n else None
            ),
            "avg_tok_per_sec": (
                round(float(e.get("tps_sum") or 0.0) / tps_n, 2)
                if tps_n else None
            ),
            "avg_llm_elapsed_sec": (
                round(float(e.get("llm_elapsed_sec") or 0.0) / max(1, int(e.get("llm_calls") or 0)), 3)
                if e.get("llm_calls") else None
            ),
            "prompt_tokens": int(e.get("prompt_tokens") or 0),
            "completion_tokens": int(e.get("completion_tokens") or 0),
            "jobs": jobs,
            "job_ok": int(e.get("job_ok") or 0),
            "job_error": int(e.get("job_error") or 0),
            "job_cancelled": int(e.get("job_cancelled") or 0),
            "avg_job_elapsed_sec": (
                round(float(e.get("job_elapsed_sec") or 0.0) / jobs, 3) if jobs else None
            ),
            "last": dict(e.get("last") or {}),
        }

    def snapshot(self, model_id: str | None = None) -> dict[str, Any]:
        with self.lock:
            models = self.data.get("models") or {}
            if model_id is not None:
                entry = models.get(model_id)
                return self._public_entry(model_id, entry or self._blank())
            return {
                "version": self.data.get("version", self.VERSION),
                "models": {
                    key: self._public_entry(key, value)
                    for key, value in models.items()
                    if isinstance(value, dict)
                },
            }
