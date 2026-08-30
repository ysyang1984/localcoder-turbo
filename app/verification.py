"""P3.3 변경 기반 자동 검증과 제한된 수정 루프."""
from __future__ import annotations

from typing import Any, Callable

from .test_selector import suggest_tests

MAX_VERIFY_COMMANDS = 2
MAX_REPAIR_ROUNDS = 2


def _clip(text: str, n: int = 6000) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[:n] + "\n... [검증 출력 생략]"


def run_verification(agent, emit: Callable[[dict[str, Any]], None], *, max_commands: int = MAX_VERIFY_COMMANDS) -> dict[str, Any]:
    changed = sorted(agent.state.files_modified)
    suggestions = suggest_tests(agent.root, changed)
    if not suggestions:
        report = {"status": "skipped", "commands": [], "reason": "변경에 대응하는 자동 검증 명령을 찾지 못했습니다."}
        emit({"type": "verification_skipped", **report})
        return report
    results: list[dict[str, Any]] = []
    for idx, item in enumerate(suggestions[:max_commands], 1):
        command = item["command"]
        emit({"type": "verification_start", "command": command, "reason": item.get("reason", ""), "index": idx})
        result = agent.tools.execute("run_command", {"command": command, "timeout": 240})
        if command not in agent.state.tests_executed:
            agent.state.tests_executed.append(command)
        row = {"command": command, "reason": item.get("reason", ""), "ok": bool(result.ok), "output": _clip(result.output)}
        results.append(row)
        emit({"type": "verification_end", **row, "index": idx})
        if not result.ok:
            return {"status": "failed", "commands": results, "failed": row}
    return {"status": "passed", "commands": results}


def verify_with_repair(
    agent,
    original_prompt: str,
    emit: Callable[[dict[str, Any]], None],
    *,
    repair_enabled: bool,
    max_repairs: int = MAX_REPAIR_ROUNDS,
) -> dict[str, Any]:
    """검증 실패 시 Worktree에서만 최대 2회 수정하고 재검증한다."""
    latest_answer = ""
    reports: list[dict[str, Any]] = []
    original_goal = agent.state.goal
    for round_no in range(max_repairs + 1):
        report = run_verification(agent, emit)
        reports.append(report)
        if report["status"] in {"passed", "skipped"}:
            emit({"type": "verification_complete", "status": report["status"], "repair_rounds": round_no})
            agent.state.goal = original_goal
            return {"status": report["status"], "reports": reports, "answer": latest_answer, "repair_rounds": round_no}
        if not repair_enabled or round_no >= max_repairs:
            emit({"type": "verification_complete", "status": "failed", "repair_rounds": round_no})
            agent.state.goal = original_goal
            return {"status": "failed", "reports": reports, "answer": latest_answer, "repair_rounds": round_no}
        failed = report.get("failed") or {}
        emit({
            "type": "verification_repair",
            "round": round_no + 1,
            "command": failed.get("command", ""),
            "message": f"검증 실패를 바탕으로 {round_no + 1}/{max_repairs}회 자동 수정합니다.",
        })
        repair_prompt = (
            "자동 검증이 실패했다. 원래 사용자 요청의 범위를 넓히지 말고 실패 원인만 최소 수정해라. "
            "필요한 파일을 먼저 다시 읽고, 관련 코드만 고친 뒤 완료하라.\n\n"
            f"[원래 요청]\n{original_prompt}\n\n"
            f"[실패 명령]\n{failed.get('command','')}\n\n"
            f"[실패 출력]\n{_clip(failed.get('output',''))}"
        )
        latest_answer = agent.run(repair_prompt)
        agent.state.goal = original_goal
    agent.state.goal = original_goal
    return {"status": "failed", "reports": reports, "answer": latest_answer, "repair_rounds": max_repairs}
