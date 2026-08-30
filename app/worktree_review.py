"""Worktree 변경을 적용하기 전에 구조화된 리뷰 정보를 만든다."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
from typing import Any

from .test_selector import suggest_tests

_SECRET_RE = re.compile(r"(?i)(^|/)(\.env($|\.)|.*(secret|credential|private[_-]?key|token).*)")
_SECURITY_RE = re.compile(r"(?i)(auth|security|permission|policy|acl|oauth|jwt|session)")
_MIGRATION_RE = re.compile(r"(?i)(migrations?/|schema\.(sql|prisma)|alembic/|flyway|liquibase)")
_DEPLOY_RE = re.compile(r"(?i)(^|/)(dockerfile|docker-compose|compose\.(ya?ml)|\.github/workflows/|deploy/|k8s/|helm/)")
_LOCK_NAMES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock", "cargo.lock", "go.sum"}


def _git(root: Path, *args: str, timeout: int = 90) -> str:
    p = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or "git failed").strip())
    return p.stdout or ""


def _risk(path: str, status: str, additions: int, deletions: int, binary: bool) -> tuple[str, list[str]]:
    low = path.lower()
    reasons: list[str] = []
    level = "low"
    if _SECRET_RE.search(path):
        return "critical", ["비밀정보/환경 파일 변경"]
    if low.endswith((".pem", ".key", ".p12", ".pfx")):
        return "critical", ["인증서/개인키 파일 변경"]
    if _SECURITY_RE.search(path):
        level = "high"; reasons.append("인증/보안 경로 변경")
    if _MIGRATION_RE.search(path):
        level = "high"; reasons.append("DB 스키마/마이그레이션 변경")
    if Path(path).name.lower() in _LOCK_NAMES:
        level = "high"; reasons.append("의존성 lockfile 변경")
    if _DEPLOY_RE.search(path):
        if level == "low": level = "medium"
        reasons.append("배포/CI 설정 변경")
    changed = additions + deletions
    if binary:
        if level == "low": level = "medium"
        reasons.append("바이너리 변경")
    if changed >= 800:
        if level == "low": level = "high"
        elif level == "medium": level = "high"
        reasons.append(f"대규모 변경 {changed}줄")
    elif changed >= 250 and level == "low":
        level = "medium"; reasons.append(f"큰 변경 {changed}줄")
    if status.startswith("D") and level == "low":
        level = "medium"; reasons.append("파일 삭제")
    return level, reasons


def build_review(worktree_path: str | Path, base_commit: str, final_commit: str) -> dict[str, Any]:
    root = Path(worktree_path).expanduser().resolve()
    names = _git(root, "diff", "--name-status", "-M", base_commit, final_commit)
    nums = _git(root, "diff", "--numstat", "-M", base_commit, final_commit)
    stats: dict[str, tuple[int, int, bool]] = {}
    for raw in nums.splitlines():
        parts = raw.split("\t", 2)
        if len(parts) < 3:
            continue
        a, d, path = parts
        binary = a == "-" or d == "-"
        stats[path] = (0 if binary else int(a or 0), 0 if binary else int(d or 0), binary)

    files: list[dict[str, Any]] = []
    for raw in names.splitlines():
        if not raw.strip():
            continue
        parts = raw.split("\t")
        status = parts[0]
        path = parts[-1]
        additions, deletions, binary = stats.get(path, (0, 0, False))
        level, reasons = _risk(path, status, additions, deletions, binary)
        files.append({
            "path": path, "status": status, "additions": additions, "deletions": deletions,
            "binary": binary, "risk": level, "reasons": reasons,
        })

    order = {"critical": 3, "high": 2, "medium": 1, "low": 0}
    files.sort(key=lambda x: (-order.get(x["risk"], 0), x["path"]))
    counts = {k: sum(1 for f in files if f["risk"] == k) for k in order}
    changed_paths = [f["path"] for f in files]
    tests = suggest_tests(root, changed_paths)
    return {
        "files": files,
        "counts": counts,
        "highest_risk": next((k for k in ("critical", "high", "medium", "low") if counts[k]), "none"),
        "total_additions": sum(f["additions"] for f in files),
        "total_deletions": sum(f["deletions"] for f in files),
        "tests": tests,
        "requires_ack": bool(counts["critical"] or counts["high"]),
    }
