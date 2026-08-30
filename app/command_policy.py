"""Agent ``run_command`` 권한 정책과 명령 전후 파일 스냅샷.

통합 터미널은 사용자가 직접 조작하지만 Agent의 셸 도구는 검증/빌드 중심으로
제한한다. 또한 formatter/codegen처럼 셸 명령이 파일을 바꿨을 때도 Agent diff에
포함될 수 있도록 명령 전후 저장소 상태를 비교한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Iterable

from .repoindex import get_repo_index


SAFE_COMMAND_PATTERNS = [
    r"(?i)^git\s+(status|diff|log|show|rev-parse|branch|ls-files)(?:\s|$)",
    r'(?i)^(?:"[^"]*python(?:3(?:\.\d+)?)?(?:\.exe)?"|[^\s]*python(?:3(?:\.\d+)?)?(?:\.exe)?|py)(?:\s+-[0-9.]+)?\s+-m\s+(pytest|unittest|compileall)(?:\s|$)',
    r"(?i)^pytest(?:\s|$)",
    r"(?i)^(npm|pnpm|yarn)\s+(test|run\s+(test|build|lint|typecheck|check))(?:\s|$)",
    r"(?i)^node\s+--check(?:\s|$)",
    r"(?i)^(ruff\s+check|mypy|tsc\s+--noEmit)(?:\s|$)",
    r"(?i)^go\s+(test|build|vet)(?:\s|$)",
    r"(?i)^cargo\s+(test|check|build)(?:\s|$)",
    r"(?i)^dotnet\s+(test|build)(?:\s|$)",
    r"(?i)^(mvn|mvnw|gradle|gradlew)\b.*\b(test|check|build|package)\b",
    r"(?i)^docker\s+compose\s+(config|ps|logs)(?:\s|$)",
    r"(?i)^(rg|grep|cat|type|dir|ls|pwd|get-childitem|get-content)(?:\s|$)",
]

SHELL_CONTROL_RE = re.compile(r"(?:&&|\|\||[;|<>])")
OUTSIDE_PATH_RE = re.compile(
    r"(?i)(?:^|[\s\"'=])(?:\.\.[\\/]|~[\\/]|[A-Z]:[\\/]|\\\\|/[A-Za-z0-9_.-]|\$HOME|%USERPROFILE%)"
)
HARD_DENY_PATTERNS = [
    r"(?i)\bformat\s+[a-z]:", r"(?i)\bdiskpart\b", r"(?i)\bbcdedit\b",
    r"(?i)\bshutdown(\.exe)?\b", r"(?i)\brestart-computer\b", r"(?i)\bstop-computer\b",
    r"(?i)\brm\s+-rf\s+/(?:\s|$)", r"(?i)\brm\s+-rf\s+~(?:\s|$)",
    r"(?i)\bdel\s+/[sq].*[a-z]:\\", r"(?i)\brd\s+/s\s+/q\s+[a-z]:\\",
    r"(?i)remove-item\b.*-recurse\b.*-force\b.*[a-z]:\\(?:\s|$)",
    r"(?i)\breg\s+delete\s+HKLM\\",
]


def dangerous_pattern(command: str) -> str | None:
    for pattern in HARD_DENY_PATTERNS:
        if re.search(pattern, command or ""):
            return pattern
    return None


def policy_error(command: str) -> str | None:
    if os.getenv("LOCALCODER_ALLOW_UNSAFE_COMMANDS", "").strip() == "1":
        return None
    text = (command or "").strip()
    if not text:
        return "빈 명령은 실행할 수 없습니다."
    if SHELL_CONTROL_RE.search(text):
        return "셸 연결/리다이렉션 연산자(; && || | < >)가 포함된 명령은 Agent 자동 실행이 허용되지 않습니다."
    safe = any(re.search(pattern, text) for pattern in SAFE_COMMAND_PATTERNS)
    path_scan = text
    py_launcher = re.match(
        r'(?i)^("[^"]*python(?:3(?:\.\d+)?)?(?:\.exe)?"|[^\s]*python(?:3(?:\.\d+)?)?(?:\.exe)?)\s+-m\s+(pytest|unittest|compileall)\b',
        text,
    )
    if safe and py_launcher:
        path_scan = text[py_launcher.end(1):]
    if OUTSIDE_PATH_RE.search(path_scan):
        return "프로젝트 밖 경로로 이동하거나 접근할 수 있는 명령은 Agent 자동 실행이 허용되지 않습니다."
    if safe:
        return None
    return (
        "허용되지 않은 Agent 명령입니다. run_command는 테스트/빌드/조회 명령만 자동 실행합니다. "
        "임의 셸 명령은 하단 통합 터미널에서 사용자가 직접 실행하세요. "
        "고급 사용자는 LOCALCODER_ALLOW_UNSAFE_COMMANDS=1 로 명시적으로 해제할 수 있습니다."
    )


@dataclass
class SnapshotEntry:
    mtime_ns: int
    size: int
    content: str | None = None


@dataclass
class ProjectSnapshot:
    files: dict[str, SnapshotEntry] = field(default_factory=dict)
    content_bytes: int = 0
    truncated_content: bool = False


def capture_project_snapshot(
    root: Path,
    skip_dirs: Iterable[str],
    text_exts: set[str],
    *,
    max_files: int = 20_000,
    max_content_total: int = 16 * 1024 * 1024,
    max_content_file: int = 512 * 1024,
) -> ProjectSnapshot:
    """명령 실행 전후 비교용 스냅샷.

    메타데이터는 최대 2만 파일까지 보존하고, diff 본문은 전체 16MB/파일당
    512KB 안에서만 읽는다. 대형/바이너리 파일은 변경 사실만 추적한다.
    """
    idx = get_repo_index(root, skip_dirs, max_files=max_files, force=True)
    snap = ProjectSnapshot()
    for entry in idx.files:
        content: str | None = None
        suffix = entry.path.suffix.lower()
        is_text = suffix in text_exts or entry.path.suffix == "" or entry.name.lower() in {"dockerfile", "makefile", "justfile"}
        if is_text and entry.size <= max_content_file and snap.content_bytes + entry.size <= max_content_total:
            try:
                raw = entry.path.read_bytes()
                if b"\x00" not in raw[:8192]:
                    if raw.startswith(bytes((0xEF, 0xBB, 0xBF))):
                        raw = raw[3:]
                    content = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
                    snap.content_bytes += len(raw)
            except OSError:
                content = None
        elif is_text:
            snap.truncated_content = True
        snap.files[entry.rel] = SnapshotEntry(entry.mtime_ns, entry.size, content)
    return snap


def changed_paths(before: ProjectSnapshot, after: ProjectSnapshot) -> list[str]:
    out: list[str] = []
    for rel in sorted(set(before.files) | set(after.files)):
        a = before.files.get(rel)
        b = after.files.get(rel)
        if a is None or b is None or (a.mtime_ns, a.size) != (b.mtime_ns, b.size):
            out.append(rel)
    return out
