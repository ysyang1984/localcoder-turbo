"""작업 폴더별 에이전트 대화 저장.

새로고침·서버 재시작 후에도 같은 폴더면 대화를 이어서 한다.
LLM에는 최근 몇 턴의 사용자/최종 답변만 넘긴다(도구 로그는 UI용).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any


MAX_TURNS = 40
MAX_HISTORY_TURNS = 8
MAX_HISTORY_CHARS = 24_000
MAX_HISTORY_MESSAGE_CHARS = 6_000
MAX_ITEMS = 240


def root_key(root: str | Path) -> str:
    try:
        text = str(Path(root).expanduser().resolve())
    except (OSError, RuntimeError):
        text = str(root)
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def transcript_from_events(
    events: list[dict[str, Any]],
    prompt: str,
    model_label: str,
) -> list[dict[str, Any]]:
    """잡 이벤트에서 화면 복원용 아이템을 만든다."""
    items: list[dict[str, Any]] = [{"type": "user", "text": prompt}]
    ai_parts: list[str] = []
    steps: list[dict[str, Any]] = []
    last_recovery_message = ""

    def flush_ai() -> None:
        text = "".join(ai_parts).strip()
        ai_parts.clear()
        if text:
            items.append({"type": "ai", "text": text, "who": model_label})

    def flush_steps() -> None:
        if not steps:
            return
        cleaned = []
        for s in steps:
            row = dict(s)
            row.pop("pending", None)
            row.pop("_event_id", None)
            cleaned.append(row)
        items.append({"type": "steps", "steps": cleaned})
        steps.clear()

    for event in events:
        kind = event.get("type")
        if kind == "llm_delta":
            flush_steps()
            ai_parts.append(str(event.get("text") or ""))
        elif kind == "tool_start":
            flush_ai()
            args = event.get("args") or {}
            detail = (
                args.get("path")
                or args.get("query")
                or args.get("command")
                or ""
            )
            steps.append(
                {
                    "cls": "run",
                    "icon": "◌",
                    "name": str(event.get("tool") or "tool"),
                    "detail": str(detail)[:120],
                    "pending": True,
                    "_event_id": str(event.get("tool_event_id") or ""),
                }
            )
        elif kind == "tool_end":
            event_id = str(event.get("tool_event_id") or "")
            target = None
            if event_id:
                target = next(
                    (s for s in reversed(steps) if s.get("pending") and s.get("_event_id") == event_id),
                    None,
                )
            if target is None:
                target = next((s for s in reversed(steps) if s.get("pending")), None)
            if target is not None:
                ok = bool(event.get("ok"))
                target["pending"] = False
                target["cls"] = "ok" if ok else "fail"
                target["icon"] = "✓" if ok else "✕"
                elapsed = event.get("elapsed_sec")
                if elapsed is not None:
                    try:
                        timing = f"{float(elapsed):.2f}s" if float(elapsed) < 1 else f"{float(elapsed):.1f}s"
                        target["detail"] = (str(target.get("detail") or "") + " · " + timing).strip(" ·")
                    except (TypeError, ValueError):
                        pass
        elif kind == "recovery":
            flush_ai()
            last_recovery_message = str(event.get("message") or "")
            steps.append(
                {
                    "cls": "warn",
                    "icon": "↻",
                    "name": "복구",
                    "detail": last_recovery_message,
                }
            )
        elif kind == "warning":
            message = str(event.get("message") or "")
            if message and message == last_recovery_message:
                continue
            flush_ai()
            steps.append(
                {
                    "cls": "warn",
                    "icon": "△",
                    "name": "주의",
                    "detail": message,
                }
            )
        elif kind == "error":
            flush_ai()
            steps.append(
                {
                    "cls": "err",
                    "icon": "!",
                    "name": "오류",
                    "detail": str(event.get("message") or ""),
                }
            )
        elif kind == "model_switch":
            flush_ai()
            steps.append(
                {
                    "cls": "warn",
                    "icon": "◐",
                    "name": "모델",
                    "detail": str(event.get("message") or ""),
                }
            )
        elif kind == "agent_end":
            flush_steps()
            if not "".join(ai_parts).strip() and event.get("answer"):
                ai_parts.append(str(event.get("answer") or ""))
            flush_ai()

    flush_steps()
    flush_ai()
    return items


def _clip_history_text(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    if limit < 80:
        return text[:limit]
    head = int(limit * 0.65)
    tail = limit - head - 24
    return text[:head] + "\n…[이전 내용 생략]…\n" + text[-tail:]


def _verified_history_text(verified: dict[str, Any]) -> str:
    """자유형 과거 답변 대신 실제 도구/AgentState에서 확인된 사실만 요약한다."""
    if not isinstance(verified, dict) or not verified:
        return ""
    parts: list[str] = ["[검증된 작업 상태]"]
    intent = str(verified.get("intent") or "").strip()
    if intent:
        parts.append(f"의도: {intent}")
    files = verified.get("files_modified") or []
    if files:
        parts.append("변경 파일: " + ", ".join(str(x) for x in files[:20]))
    tests = verified.get("tests_executed") or []
    if tests:
        parts.append("검증 명령: " + " | ".join(str(x) for x in tests[-6:]))
    completed = verified.get("completed_steps") or []
    if completed:
        parts.append("완료 단계: " + " | ".join(str(x) for x in completed[-6:]))
    error = str(verified.get("last_error") or "").strip()
    if error:
        parts.append("최근 오류: " + error[:240])
    return "\n".join(parts)


def llm_history_from_turns(
    turns: list[dict[str, Any]],
    max_turns: int = MAX_HISTORY_TURNS,
    max_chars: int = MAX_HISTORY_CHARS,
) -> list[dict[str, Any]]:
    """다음 요청에 넣을 짧은 대화 이력.

    턴 수뿐 아니라 총 문자 budget도 제한한다. 최신 대화를 우선 보존하며,
    한 메시지가 지나치게 길면 앞/뒤 문맥을 남기고 가운데를 생략한다.
    """
    max_turns = max(0, int(max_turns))
    max_chars = max(0, int(max_chars))
    if not turns or max_turns == 0 or max_chars == 0:
        return []

    selected: list[list[dict[str, str]]] = []
    used = 0
    for turn in reversed(turns[-max_turns:]):
        prompt = _clip_history_text(
            str(turn.get("prompt") or ""), MAX_HISTORY_MESSAGE_CHARS
        )
        verified_text = _verified_history_text(turn.get("verified") or {})
        answer = _clip_history_text(
            verified_text or str(turn.get("answer") or ""), MAX_HISTORY_MESSAGE_CHARS
        )
        pair: list[dict[str, str]] = []
        if prompt:
            pair.append({"role": "user", "content": prompt})
        if answer:
            pair.append({"role": "assistant", "content": answer})
        if not pair:
            continue

        pair_chars = sum(len(m["content"]) for m in pair)
        remaining = max_chars - used
        if pair_chars <= remaining:
            selected.append(pair)
            used += pair_chars
            continue

        # 가장 최신 턴 하나도 못 넣는 경우에만 남은 budget 안에서 축약해 보존한다.
        if not selected and remaining >= 200:
            if len(pair) == 1:
                pair[0]["content"] = _clip_history_text(pair[0]["content"], remaining)
            else:
                p_budget = max(80, int(remaining * 0.45))
                a_budget = max(80, remaining - p_budget)
                pair[0]["content"] = _clip_history_text(pair[0]["content"], p_budget)
                pair[1]["content"] = _clip_history_text(pair[1]["content"], a_budget)
            selected.append(pair)
        break

    messages: list[dict[str, Any]] = []
    for pair in reversed(selected):
        messages.extend(pair)
    return messages



class ChatStore:
    def __init__(self, directory: str | Path) -> None:
        self.dir = Path(directory)
        self.lock = threading.Lock()

    def _path(self, root: str | Path) -> Path:
        return self.dir / f"{root_key(root)}.json"

    def load(self, root: str | Path) -> dict[str, Any]:
        path = self._path(root)
        with self.lock:
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            turns = data.get("turns")
            items = data.get("items")
            if not isinstance(turns, list):
                turns = []
            if not isinstance(items, list):
                items = []
            return {
                "root": str(root),
                "turns": turns,
                "items": items,
                "updated": data.get("updated") or 0,
            }

    def _write(self, root: str | Path, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(root)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, path)

    def snapshot(self, root: str | Path) -> dict[str, Any]:
        data = self.load(root)
        items = data["items"][-MAX_ITEMS:]
        return {
            "root": str(root),
            "items": items,
            "turns": len(data["turns"]),
            "updated": data.get("updated") or 0,
        }

    def history(
        self,
        root: str | Path,
        max_turns: int = MAX_HISTORY_TURNS,
        max_chars: int = MAX_HISTORY_CHARS,
    ) -> list[dict[str, Any]]:
        return llm_history_from_turns(
            self.load(root)["turns"],
            max_turns=max_turns,
            max_chars=max_chars,
        )

    def append_turn(
        self,
        root: str | Path,
        prompt: str,
        answer: str,
        items: list[dict[str, Any]],
        model: str = "",
        profile: str = "",
        verified: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        data = self.load(root)
        data["turns"].append(
            {
                "ts": time.time(),
                "prompt": prompt,
                "answer": answer,
                "model": model,
                "profile": profile,
                "verified": dict(verified or {}),
            }
        )
        data["turns"] = data["turns"][-MAX_TURNS:]
        combined = list(data["items"]) + list(items)
        data["items"] = combined[-MAX_ITEMS:]
        data["updated"] = time.time()
        data["root"] = str(root)
        with self.lock:
            self._write(root, data)
        return self.snapshot(root)

    def clear(self, root: str | Path) -> None:
        path = self._path(root)
        with self.lock:
            try:
                path.unlink()
            except OSError:
                pass
            extra = path.with_suffix(".tmp")
            try:
                extra.unlink()
            except OSError:
                pass
