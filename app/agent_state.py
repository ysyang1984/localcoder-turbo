"""대화 history와 분리한 검증 가능한 Agent 실행 상태."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .task_intent import TaskIntent


@dataclass
class AgentState:
    goal: str = ""
    model: str = ""
    step: int = 0
    current_step: str = "대기"
    completed_steps: list[str] = field(default_factory=list)
    files_examined: set[str] = field(default_factory=set)
    files_modified: set[str] = field(default_factory=set)
    tools_executed: list[dict[str, Any]] = field(default_factory=list)
    tests_executed: list[str] = field(default_factory=list)
    last_error: str = ""
    retry_count: int = 0
    truncation_count: int = 0
    recovery_count: int = 0
    last_recovery: str = ""
    elapsed_sec: float = 0.0
    intent: str = TaskIntent.READ_ONLY.value

    def snapshot(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "model": self.model,
            "step": self.step,
            "current_step": self.current_step,
            "completed_steps": list(self.completed_steps[-12:]),
            "files_examined": sorted(self.files_examined),
            "files_modified": sorted(self.files_modified),
            "tools_executed": list(self.tools_executed[-20:]),
            "tests_executed": list(self.tests_executed[-10:]),
            "last_error": self.last_error,
            "retry_count": self.retry_count,
            "truncation_count": self.truncation_count,
            "recovery_count": self.recovery_count,
            "last_recovery": self.last_recovery,
            "elapsed_sec": round(self.elapsed_sec, 2),
            "intent": self.intent,
        }

    def brief(self) -> str:
        parts = [f"목표={self.goal[:240]}", f"의도={self.intent}"]
        if self.completed_steps:
            parts.append("완료=" + ", ".join(self.completed_steps[-5:]))
        if self.files_modified:
            parts.append("수정=" + ", ".join(sorted(self.files_modified)[-6:]))
        if self.tests_executed:
            parts.append("검증=" + ", ".join(self.tests_executed[-3:]))
        if self.last_error:
            parts.append("최근오류=" + self.last_error[:200])
        return " | ".join(parts)
