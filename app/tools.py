from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import threading
import time
import tempfile
from typing import Any, Callable

from . import pptxgen
from . import websearch
from .command_policy import (
    HARD_DENY_PATTERNS, OUTSIDE_PATH_RE, SAFE_COMMAND_PATTERNS, SHELL_CONTROL_RE,
    capture_project_snapshot, changed_paths, dangerous_pattern, policy_error,
)
from .repoindex import get_repo_index, invalidate_repo_index
from .repo_search import invalidate_repo_search


BOM = bytes((0xEF, 0xBB, 0xBF))


SKIP_DIRS = {
    ".git", ".idea", ".vscode", ".venv", "venv", "__pycache__",
    "node_modules", "dist", "build", ".next", ".nuxt", "coverage", "htmlcov",
    "target", "bin", "obj", ".cache", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".nox", ".coverage",
}

READ_ONLY_TOOLS = frozenset({
    "repo_tree", "search_code", "search_web", "read_file", "git_status", "git_diff",
})
FILE_MUTATION_TOOLS = frozenset({
    "replace_text", "generate_file", "create_file", "rewrite_file", "write_file", "write_pptx",
})

TEXT_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".kts", ".go",
    ".rs", ".c", ".h", ".cpp", ".hpp", ".cs", ".php", ".rb", ".swift",
    ".sql", ".html", ".htm", ".css", ".scss", ".vue", ".svelte", ".xml",
    ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".md", ".txt", ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
    ".gradle", ".properties", ".env.example", ".dockerfile",
}

SMALL_WRITE_MAX_CHARS = 3072



def _is_text_candidate(path: Path) -> bool:
    if path.name.lower() in {"dockerfile", "makefile", "justfile"}:
        return True
    return path.suffix.lower() in TEXT_EXTS or path.suffix == ""


@dataclass
class ToolResult:
    ok: bool
    output: str

    def as_text(self) -> str:
        return json.dumps(
            {"ok": self.ok, "output": self.output},
            ensure_ascii=False,
        )


class RepoTools:
    def __init__(
        self,
        root: str | Path,
        output_limit: int = 12000,
        command_timeout: int = 120,
        event: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        if not self.root.exists() or not self.root.is_dir():
            raise ValueError(f"프로젝트 폴더가 없습니다: {self.root}")
        self.output_limit = max(2000, output_limit)
        self.command_timeout = command_timeout
        self.event = event or (lambda _: None)
        self.should_stop = should_stop or (lambda: False)
        self._cache: dict[str, str] = {}
        self._cache_lock = threading.Lock()
        self.rg = shutil.which("rg")
        # 이번 작업에서 바뀐 파일: rel -> {"before": 최초 내용, "after": 최신 내용, "kind": ...}
        self.changes: dict[str, dict[str, Any]] = {}
        self._changes_lock = threading.Lock()
        # 이번 세션에서 내용을 확인한 파일(rel). 확인 없이 기존 파일을 통째로
        # 덮어쓰는 것을 막는 데 쓴다.
        self._seen_files: set[str] = set()
        # Agent가 분류한 작업 의도. READ_ONLY/EXECUTION은 프롬프트가 아니라
        # 도구 계층에서도 강제해 로컬 모델이 지시를 무시해도 파일을 못 바꾼다.
        self.access_mode = "mutation"

    def set_access_mode(self, mode: str) -> None:
        value = (mode or "read_only").strip().lower()
        if value not in {"read_only", "mutation", "execution"}:
            value = "read_only"
        self.access_mode = value

    def can_execute(self, name: str) -> tuple[bool, str]:
        if self.access_mode == "read_only" and name not in READ_ONLY_TOOLS:
            return False, (
                "ToolDenied: 현재 작업은 READ_ONLY입니다. 파일 변경/명령 실행 도구는 사용할 수 없습니다. "
                "repo_tree/search_code/read_file/git_status/git_diff/search_web만 사용해 분석 결과를 반환하세요."
            )
        if self.access_mode == "execution" and name in FILE_MUTATION_TOOLS:
            return False, (
                "ToolDenied: 현재 작업은 EXECUTION입니다. 파일 변경 도구는 사용할 수 없습니다. "
                "요청된 테스트/빌드/조회만 실행하세요."
            )
        return True, ""

    def _emit(self, **data: Any) -> None:
        self.event(data)

    def _clip(self, text: str) -> str:
        if len(text) <= self.output_limit:
            return text
        head = self.output_limit * 3 // 4
        tail = self.output_limit - head
        return (
            text[:head]
            + f"\n\n... [출력 {len(text) - self.output_limit:,}자 생략] ...\n\n"
            + text[-tail:]
        )

    def _resolve(self, rel: str | None = None) -> Path:
        rel = (rel or ".").strip()
        candidate = (self.root / rel).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("프로젝트 폴더 밖 경로는 사용할 수 없습니다.") from exc
        return candidate

    def _rel(self, path: Path) -> str:
        return str(path.relative_to(self.root)).replace("\\", "/")

    @staticmethod
    def _read_preserved(path: Path) -> tuple[str, str, bool]:
        """본문·줄바꿈·BOM을 함께 읽는다. 에이전트가 CRLF/.ps1을 깨지 않게."""
        raw = path.read_bytes()
        bom = raw.startswith(BOM)
        if bom:
            raw = raw[len(BOM):]
        newline = "\r\n" if b"\r\n" in raw else "\n"
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
        return text, newline, bom

    @staticmethod
    def _write_preserved(path: Path, text: str, newline: str, bom: bool) -> None:
        body = text.replace("\r\n", "\n")
        if newline == "\r\n":
            body = body.replace("\n", "\r\n")
        data = body.encode("utf-8")
        if bom:
            data = BOM + data
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    # 변경 본문을 통째로 들고 있으면 메모리가 커지므로 파일당 상한을 둔다.
    MAX_TRACKED_CHARS = 512 * 1024

    def _record_change(self, path: Path, before: str | None, after: str | None) -> None:
        """파일 변경을 기록하고 UI가 즉시 반영할 수 있게 이벤트를 보낸다."""
        rel = self._rel(path)
        cap = self.MAX_TRACKED_CHARS

        def clip(text: str | None) -> str | None:
            if text is None:
                return None
            return text if len(text) <= cap else text[:cap]

        with self._changes_lock:
            entry = self.changes.get(rel)
            if entry is None:
                kind = "created" if before is None else ("deleted" if after is None else "modified")
                self.changes[rel] = {
                    "before": clip(before),
                    "after": clip(after),
                    "kind": kind,
                }
            else:
                # before는 최초 상태를 유지해야 세션 전체 diff가 맞는다.
                entry["after"] = clip(after)
                if entry["before"] is None and after is not None:
                    entry["kind"] = "created"
                elif after is None:
                    entry["kind"] = "deleted"
                else:
                    entry["kind"] = "created" if entry["before"] is None else "modified"
            kind = self.changes[rel]["kind"]

        self._emit(type="file_changed", path=rel, kind=kind)

    def changed_files(self) -> dict[str, dict[str, Any]]:
        with self._changes_lock:
            return {k: dict(v) for k, v in self.changes.items()}

    def _invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()
        invalidate_repo_index(self.root)
        invalidate_repo_search(self.root)

    def tool_specs(self) -> list[dict[str, Any]]:
        def fn(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None):
            return {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {
                        "type": "object",
                        "properties": properties,
                        "required": required or [],
                        "additionalProperties": False,
                    },
                },
            }

        specs = [
            fn(
                "repo_tree",
                "프로젝트의 얕은 파일 트리를 본다. 전체 레포를 읽는 대신 먼저 구조를 파악할 때 사용.",
                {
                    "path": {"type": "string", "description": "프로젝트 기준 상대 경로"},
                    "depth": {"type": "integer", "minimum": 1, "maximum": 5},
                    "max_entries": {"type": "integer", "minimum": 20, "maximum": 800},
                },
            ),
            fn(
                "search_web",
                "인터넷에서 정보를 검색한다. 코드 검색이 아니라 외부 웹 검색이다. 결과는 출처 URL과 함께 짧다.",
                {
                    "query": {"type": "string", "description": "검색어"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 8},
                },
                ["query"],
            ),
            fn(
                "search_code",
                "코드/텍스트에서 문자열 또는 정규식을 검색한다. 가능하면 ripgrep을 사용하므로 매우 빠르다.",
                {
                    "query": {"type": "string"},
                    "path": {"type": "string", "description": "검색 시작 상대 경로"},
                    "glob": {"type": "string", "description": "예: *.py, *.ts"},
                    "regex": {"type": "boolean"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                ["query"],
            ),
            fn(
                "read_file",
                "파일의 필요한 라인 범위만 읽는다. 큰 파일 전체 읽기는 피한다.",
                {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "end_line": {"type": "integer", "minimum": 1},
                },
                ["path"],
            ),
            fn(
                "replace_text",
                "파일에서 정확히 일치하는 기존 텍스트를 새 텍스트로 교체한다. 기존 파일 수정에 우선 사용.",
                {
                    "path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                    "count": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                ["path", "old_text", "new_text"],
            ),
            fn(
                "generate_file",
                "2KB 이상이 예상되는 새 텍스트 파일(HTML/CSS/JS/Python 등)을 생성한다. "
                "파일 본문을 arguments에 넣지 말고 path와 짧고 구체적인 instructions만 보낸다. "
                "본문은 별도 일반 스트림으로 생성되어 대형 Tool JSON 버퍼링을 피한다.",
                {
                    "path": {"type": "string"},
                    "instructions": {
                        "type": "string",
                        "description": "만들 파일의 요구사항. 이미 읽은 코드의 클래스/함수/규칙을 구체적으로 포함한다.",
                    },
                },
                ["path", "instructions"],
            ),
            fn(
                "create_file",
                "3KB 이하의 작은 새 텍스트 파일만 생성한다. 이미 존재하는 파일에는 사용할 수 없다. "
                "큰 HTML/소스 파일은 generate_file을 사용한다.",
                {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                ["path", "content"],
            ),
            fn(
                "rewrite_file",
                "기존 파일 전체를 의도적으로 재작성한다. 반드시 먼저 read_file로 현재 파일을 읽어야 하며, "
                "일부 수정에는 사용하지 말고 replace_text를 사용한다.",
                {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "reason": {
                        "type": "string",
                        "description": "부분 수정이 아니라 전체 재작성이 필요한 이유",
                    },
                },
                ["path", "content", "reason"],
            ),
            fn(
                "write_pptx",
                "작업 폴더 안에 PowerPoint(.pptx)를 만든다. 인터넷 검색 결과를 슬라이드로 정리할 때 사용. 경로는 반드시 .pptx.",
                {
                    "path": {
                        "type": "string",
                        "description": "프로젝트 기준 상대 경로. 예: notes/brief.pptx",
                    },
                    "title": {"type": "string", "description": "문서 제목(첫 슬라이드 기본 제목)"},
                    "slides_json": {
                        "type": "string",
                        "description": (
                            '슬라이드 JSON 배열 문자열. '
                            '예: [{"title":"개요","bullets":["첫째","둘째"]},'
                            '{"title":"결론","body":"한 줄 요약"}]'
                        ),
                    },
                },
                ["path"],
            ),
            fn(
                "run_command",
                "프로젝트 루트에서 빌드/테스트/git/개발 명령을 실행한다.",
                {
                    "command": {"type": "string"},
                    "timeout": {"type": "integer", "minimum": 1, "maximum": 900},
                },
                ["command"],
            ),
            fn(
                "git_status",
                "git status --short를 확인한다.",
                {},
            ),
            fn(
                "git_diff",
                "현재 변경 diff를 확인한다. 출력이 길면 제한된다.",
                {
                    "path": {"type": "string", "description": "선택적 상대 경로"},
                },
            ),
        ]
        # 읽기 전용/실행 전용 작업에는 애초에 불필요한 쓰기 도구를 LLM schema에서 숨긴다.
        return [
            spec for spec in specs
            if self.can_execute(str((spec.get("function") or {}).get("name") or ""))[0]
        ]

    def execute(self, name: str, args: dict[str, Any]) -> ToolResult:
        if self.should_stop():
            return ToolResult(False, "사용자 중단으로 도구 실행을 취소했습니다.")
        event_id = f"{name}-{threading.get_ident()}-{time.time_ns()}"
        started = time.perf_counter()
        self._emit(type="tool_start", tool=name, args=args, tool_event_id=event_id)
        allowed, denial = self.can_execute(name)
        if not allowed:
            self._emit(type="tool_denied", tool=name, access_mode=self.access_mode, message=denial)
            self._emit(
                type="tool_end", tool=name, ok=False, output=denial, elapsed_sec=0.0,
                tool_event_id=event_id,
            )
            return ToolResult(False, denial)
        try:
            method = getattr(self, f"tool_{name}", None)
            if method is None:
                result = ToolResult(False, f"알 수 없는 도구: {name}")
            else:
                result = method(**args)
        except Exception as exc:
            result = ToolResult(False, f"{type(exc).__name__}: {exc}")
        elapsed = time.perf_counter() - started
        clipped = self._clip(result.output)
        self._emit(
            type="tool_end",
            tool=name,
            ok=result.ok,
            output=clipped,
            elapsed_sec=round(elapsed, 4),
            tool_event_id=event_id,
        )
        return ToolResult(result.ok, clipped)

    @staticmethod
    def is_read_only(name: str) -> bool:
        return name in {
            "repo_tree", "search_code", "search_web",
            "read_file", "git_status", "git_diff",
        }

    def execute_many(self, calls: list[tuple[str, dict[str, Any]]]) -> list[ToolResult]:
        if self.should_stop():
            return [ToolResult(False, "사용자 중단으로 도구 실행을 취소했습니다.") for _ in calls]
        if len(calls) <= 1 or not all(self.is_read_only(name) for name, _ in calls):
            return [self.execute(name, args) for name, args in calls]

        workers = min(4, len(calls))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self.execute, name, args) for name, args in calls]
            return [f.result() for f in futures]

    def tool_repo_tree(self, path: str = "", depth: int = 2, max_entries: int = 300) -> ToolResult:
        base = self._resolve(path)
        if not base.exists():
            return ToolResult(False, f"경로 없음: {path}")
        if not base.is_dir():
            return ToolResult(False, f"폴더가 아님: {path}")

        key = f"tree:{self._rel(base)}:{depth}:{max_entries}"
        with self._cache_lock:
            cached = self._cache.get(key)
        if cached is not None:
            return ToolResult(True, cached + "\n[cache]")

        # RepoIndex가 BFS 구조를 한 번 만들어 context/profile과 같은 결과를 재사용한다.
        index = get_repo_index(base, SKIP_DIRS, max_files=20_000)
        text, cut = index.listing(
            limit=max_entries,
            max_depth=max(1, min(int(depth), 5)),
            files_per_dir=12,
        )
        if cut and "필요하면" not in text:
            text += "\n... [구조 일부 생략. path를 지정해 필요한 폴더만 다시 조회하세요.]"
        with self._cache_lock:
            self._cache[key] = text
        return ToolResult(True, text)

    def tool_search_code(
        self,
        query: str,
        path: str = "",
        glob: str = "",
        regex: bool = False,
        max_results: int = 80,
    ) -> ToolResult:
        base = self._resolve(path)
        if not base.exists():
            return ToolResult(False, f"경로 없음: {path}")

        key = f"search:{query}:{self._rel(base)}:{glob}:{regex}:{max_results}"
        with self._cache_lock:
            cached = self._cache.get(key)
        if cached is not None:
            return ToolResult(True, cached + "\n[cache]")

        if self.rg:
            cmd = [
                self.rg,
                "--line-number",
                "--column",
                "--no-heading",
                "--color", "never",
                "--hidden",
                "--glob", "!.git/**",
                "--glob", "!node_modules/**",
                "--glob", "!dist/**",
                "--glob", "!build/**",
                "--glob", "!.venv/**",
                "--max-count", str(max_results),
            ]
            if not regex:
                cmd.append("--fixed-strings")
            if glob:
                cmd += ["--glob", glob]
            cmd += [query, str(base)]
            proc = subprocess.run(
                cmd,
                cwd=self.root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            raw = proc.stdout.strip()
            lines = raw.splitlines()[:max_results]
            cleaned = []
            for line in lines:
                try:
                    absolute, rest = line.split(":", 1)
                    p = Path(absolute)
                    cleaned.append(f"{self._rel(p)}:{rest}")
                except Exception:
                    cleaned.append(line)
            text = "\n".join(cleaned) or "검색 결과 없음"
        else:
            matcher = re.compile(query if regex else re.escape(query), re.IGNORECASE)
            hits: list[str] = []
            for current, dirs, names in os.walk(base):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                for name in names:
                    if glob and not fnmatch.fnmatch(name, glob):
                        continue
                    p = Path(current) / name
                    if not _is_text_candidate(p):
                        continue
                    try:
                        with p.open("r", encoding="utf-8", errors="replace") as f:
                            for idx, line in enumerate(f, 1):
                                if matcher.search(line):
                                    hits.append(f"{self._rel(p)}:{idx}:{line.rstrip()[:400]}")
                                    if len(hits) >= max_results:
                                        break
                    except (OSError, UnicodeError):
                        pass
                    if len(hits) >= max_results:
                        break
                if len(hits) >= max_results:
                    break
            text = "\n".join(hits) or "검색 결과 없음"

        with self._cache_lock:
            self._cache[key] = text
        return ToolResult(True, text)

    # 참조 검사를 적용할 확장자(다른 파일이 이름으로 끌어다 쓰는 자산들).
    _REFERENCED_EXTS = {
        ".css", ".js", ".mjs", ".ts", ".json", ".scss", ".less",
        ".env", ".yml", ".yaml", ".toml", ".ini", ".cfg",
    }
    _MAX_REF_SCAN_FILES = 400

    def _reference_holders(self, target: Path) -> list[str]:
        """이 파일 이름을 이미 참조하고 있는 기존 파일들을 찾는다."""
        if target.suffix.lower() not in self._REFERENCED_EXTS:
            return []
        name = target.name
        holders: list[str] = []
        scanned = 0
        for current, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for entry in names:
                if scanned >= self._MAX_REF_SCAN_FILES:
                    return holders
                candidate = Path(current) / entry
                if candidate == target or not _is_text_candidate(candidate):
                    continue
                try:
                    if candidate.stat().st_size > 512 * 1024:
                        continue
                    body = candidate.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                scanned += 1
                if name in body:
                    holders.append(self._rel(candidate))
        return holders

    def _mark_seen(self, p: Path) -> None:
        try:
            self._seen_files.add(self._rel(p))
        except ValueError:
            pass

    def tool_read_file(self, path: str, start_line: int = 1, end_line: int = 240) -> ToolResult:
        p = self._resolve(path)
        if not p.exists() or not p.is_file():
            return ToolResult(False, f"파일 없음: {path}")
        self._mark_seen(p)
        if end_line < start_line:
            start_line, end_line = end_line, start_line
        end_line = min(end_line, start_line + 499)

        stat = p.stat()
        key = f"read:{self._rel(p)}:{stat.st_mtime_ns}:{start_line}:{end_line}"
        with self._cache_lock:
            cached = self._cache.get(key)
        if cached is not None:
            return ToolResult(True, cached + "\n[cache]")

        lines: list[str] = []
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for idx, line in enumerate(f, 1):
                if idx < start_line:
                    continue
                if idx > end_line:
                    break
                lines.append(f"{idx:>6} | {line.rstrip()}")

        text = "\n".join(lines) if lines else "(빈 범위)"
        with self._cache_lock:
            self._cache[key] = text
        return ToolResult(True, text)

    # read_file 출력의 줄번호 접두사: "  12 | " / "12| " 등
    _LINENO_RE = re.compile(r"^[ \t]*\d+[ \t]*\|[ \t]?", re.M)

    @classmethod
    def _match_variants(cls, old_text: str) -> list[str]:
        """모델이 흔히 만드는 old_text 변형을 우선순위대로 돌려준다."""
        variants: list[str] = []

        def add(value: str) -> None:
            if value and value not in variants:
                variants.append(value)

        base = old_text.replace("\r\n", "\n")
        add(base)
        add(cls._LINENO_RE.sub("", base))            # 줄번호 접두사 제거
        for source in list(variants):
            add("\n".join(line.rstrip() for line in source.split("\n")))  # 우측 공백 정리
        return variants

    @classmethod
    def _replace_miss_hint(cls, text: str, old_text: str) -> str:
        """왜 못 찾았는지 모델이 바로 고칠 수 있게 알려 준다."""
        parts = ["교체 대상 old_text를 찾지 못했습니다."]
        if cls._LINENO_RE.search(old_text):
            parts.append(
                "old_text에 read_file 출력의 줄번호 접두사('12 | ')가 섞여 있습니다. "
                "번호를 빼고 파일에 실제로 있는 원문만 넣으세요."
            )
        # 첫 줄만이라도 파일에 있는지 알려 주면 범위를 좁히기 쉽다.
        first = cls._LINENO_RE.sub("", old_text.replace("\r\n", "\n")).strip().split("\n")[0].strip()
        if first and len(first) >= 4:
            idx = text.find(first)
            if idx >= 0:
                line_no = text.count("\n", 0, idx) + 1
                parts.append(
                    f"다만 첫 줄 '{first[:60]}' 은(는) {line_no}번째 줄에 있습니다. "
                    "그 주변 원문을 다시 read_file로 확인한 뒤 정확히 복사하세요."
                )
            else:
                parts.append("첫 줄조차 파일에 없습니다. read_file로 현재 내용을 다시 확인하세요.")
        return " ".join(parts)

    def tool_replace_text(
        self,
        path: str,
        old_text: str,
        new_text: str,
        count: int = 1,
    ) -> ToolResult:
        p = self._resolve(path)
        if not p.exists() or not p.is_file():
            return ToolResult(False, f"파일 없음: {path}")
        if not old_text:
            return ToolResult(False, "old_text는 비어 있을 수 없습니다.")

        text, newline, bom = self._read_preserved(p)

        # read_file은 "  12 | <div>" 처럼 줄번호를 붙여 보여 준다.
        # 모델이 그 출력을 그대로 old_text로 넘기는 일이 잦아서, 완전 일치가
        # 실패하면 모델이 흔히 만드는 변형들을 차례로 시도한다.
        matched = None
        for candidate in self._match_variants(old_text):
            hits = text.count(candidate)
            if hits:
                matched, found = candidate, hits
                break

        if matched is None:
            return ToolResult(False, self._replace_miss_hint(text, old_text))
        old_text = matched
        if found > count:
            return ToolResult(
                False,
                f"old_text가 {found}회 발견됐습니다. 모호한 교체를 막기 위해 더 긴 문맥을 지정하세요.",
            )

        updated = text.replace(old_text, new_text, count)
        self._write_preserved(p, updated, newline, bom)
        self._invalidate_cache()
        self._record_change(p, text, updated)
        return ToolResult(
            True,
            f"수정 완료: {self._rel(p)} (교체 {min(found, count)}회, {len(text)} -> {len(updated)} chars)",
        )

    def validate_generated_file_target(self, path: str) -> ToolResult:
        """generate_file이 긴 본문을 만들기 전에 경로/참조 안전성을 빠르게 확인한다."""
        p = self._resolve(path)
        if p.exists():
            return ToolResult(
                False,
                f"생성 차단: {self._rel(p)} 은(는) 이미 존재합니다. 기존 파일은 read_file 후 replace_text로 수정하세요.",
            )
        consumers = self._reference_holders(p)
        unread = [c for c in consumers if c not in self._seen_files]
        if unread:
            return ToolResult(
                False,
                f"참조 확인 필요: {self._rel(p)} 은(는) {', '.join(unread[:5])} 에서 이미 참조합니다. "
                "먼저 read_file로 참조 파일을 읽고 실제 구조를 확인하세요.",
            )
        return ToolResult(True, f"생성 가능: {self._rel(p)}")

    def commit_generated_file(self, path: str, content: str) -> ToolResult:
        """별도 LLM 스트림으로 생성한 새 파일을 같은 디렉터리에 atomic commit한다."""
        checked = self.validate_generated_file_target(path)
        if not checked.ok:
            return checked
        p = self._resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        normalized = content.replace("\r\n", "\n")
        newline = "\r\n" if "\r\n" in content else "\n"
        fd, temp_name = tempfile.mkstemp(prefix=f".{p.name}.localcoder-", suffix=".tmp", dir=p.parent)
        os.close(fd)
        temp = Path(temp_name)
        try:
            self._write_preserved(temp, normalized, newline, False)
            os.replace(temp, p)
        finally:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass
        self._invalidate_cache()
        self._mark_seen(p)
        self._record_change(p, None, normalized)
        return ToolResult(True, f"생성 완료: {self._rel(p)} ({len(normalized)} chars, atomic)")

    def tool_create_file(self, path: str, content: str) -> ToolResult:
        """작은 신규 파일 전용. 기존 파일 overwrite 의미를 제거한다."""
        p = self._resolve(path)
        if p.exists():
            return ToolResult(
                False,
                f"생성 차단: {self._rel(p)} 은(는) 이미 존재합니다. 기존 파일은 replace_text 또는 rewrite_file을 사용하세요.",
            )
        return self.tool_write_file(path, content, full_rewrite=False)

    def tool_rewrite_file(self, path: str, content: str, reason: str) -> ToolResult:
        """기존 파일 전체 재작성 전용. read-before-rewrite와 명시적 이유를 요구한다."""
        p = self._resolve(path)
        if not p.exists() or not p.is_file():
            return ToolResult(False, f"파일 없음: {path}")
        rel = self._rel(p)
        if rel not in self._seen_files:
            return ToolResult(False, f"재작성 차단: {rel} 을(를) 먼저 read_file로 확인하세요.")
        if len((reason or "").strip()) < 8:
            return ToolResult(False, "rewrite_file에는 전체 재작성이 필요한 구체적인 reason이 필요합니다.")
        return self.tool_write_file(path, content, full_rewrite=True)

    def tool_write_file(
        self,
        path: str,
        content: str,
        full_rewrite: bool = False,
    ) -> ToolResult:
        p = self._resolve(path)
        existed = p.exists() and p.is_file()

        if not existed and len(content) > SMALL_WRITE_MAX_CHARS:
            return ToolResult(
                False,
                f"대형 write_file 차단: {len(content):,}자입니다. "
                "3KB를 넘는 새 텍스트 파일은 본문을 Tool JSON에 넣지 말고 generate_file(path, instructions)을 사용하세요.",
            )

        # 읽지 않은 기존 파일을 통째로 덮어쓰지 못하게 막는다.
        #
        # 모델이 원본을 보지 않고 write_file로 전체를 새로 쓰면 실제로 있던
        # 마크업/코드가 통째로 사라진다(실측: 3,461자 페이지가 1,863자로 줄며
        # nav/hero/features/FAQ/footer 전부 소실). 새 파일 생성은 그대로 허용한다.
        if existed and self._rel(p) not in self._seen_files:
            return ToolResult(
                False,
                f"덮어쓰기 차단: {self._rel(p)} 은(는) 이미 존재하는데 아직 읽지 않았습니다. "
                "먼저 read_file로 현재 내용을 확인하세요. "
                "일부만 바꾸는 경우에는 write_file 대신 replace_text를 쓰십시오.",
            )

        # 새 파일이라도, 다른 파일이 이미 그 이름을 참조하고 있다면
        # 참조하는 쪽을 먼저 읽게 한다.
        #
        # styles.css를 HTML보다 먼저 써서 실제 class와 전혀 안 맞는 선택자를
        # 만드는 일이 반복됐다(파일은 생기지만 화면은 그대로라 "반영이 안 된다"로 보인다).
        if not existed:
            consumers = self._reference_holders(p)
            unread = [c for c in consumers if c not in self._seen_files]
            if unread:
                return ToolResult(
                    False,
                    f"참조 확인 필요: {self._rel(p)} 은(는) "
                    f"{', '.join(unread[:5])} 에서 이미 참조하고 있습니다. "
                    "추측으로 만들면 실제 class/함수명과 맞지 않아 효과가 없습니다. "
                    "먼저 read_file로 그 파일들을 읽어 실제 구조를 확인한 뒤 작성하세요.",
                )

        # 읽었더라도, 기존 내용을 크게 날려 버리는 전체 재작성은 막는다.
        #
        # "꾸며 줘" 같은 요청에서 모델이 원본 구조를 버리고 자기 스타일로 페이지를
        # 통째로 다시 쓰는 일이 반복됐다(실측: hero/features-grid/faq-section이
        # Bootstrap 마크업으로 대체되며 사용자 작업물이 소실). 정말 전체를 다시
        # 쓸 의도라면 full_rewrite=true 로 명시하게 한다.
        if existed and not full_rewrite:
            old_len = len(self._read_preserved(p)[0])
            new_len = len(content.replace("\r\n", "\n"))
            if old_len >= 500 and new_len < old_len * 0.6:
                return ToolResult(
                    False,
                    f"전체 재작성 차단: {self._rel(p)} 이(가) {old_len}자에서 {new_len}자로 "
                    f"{100 - int(new_len / old_len * 100)}% 줄어듭니다. 기존 내용이 사라질 수 있습니다. "
                    "바꿔야 할 부분만 replace_text로 수정하세요. "
                    "정말 파일 전체를 새로 써야 한다면 full_rewrite=true 를 함께 넘기세요.",
                )

        if existed:
            before, newline, bom = self._read_preserved(p)
        else:
            before, newline, bom = None, ("\r\n" if "\r\n" in content else "\n"), False
        self._write_preserved(p, content.replace("\r\n", "\n"), newline, bom)
        self._invalidate_cache()
        self._mark_seen(p)      # 방금 쓴 내용은 아는 상태다
        self._record_change(p, before, content.replace("\r\n", "\n"))
        return ToolResult(
            True,
            f"{'덮어쓰기' if existed else '생성'} 완료: {self._rel(p)} ({len(content)} chars)",
        )

    def tool_search_web(self, query: str, max_results: int = 5) -> ToolResult:
        data = websearch.search(query, max_results)
        if not data.get("ok"):
            return ToolResult(False, str(data.get("error") or "검색 실패"))
        results = data.get("results") or []
        if not results:
            return ToolResult(False, f"검색 결과 없음: {query}")
        lines = [f"출처: {data.get('source')}  질의: {data.get('query')}"]
        for i, item in enumerate(results, 1):
            lines.append(f"{i}. {item.get('title') or '(제목 없음)'}")
            if item.get("url"):
                lines.append(f"   {item['url']}")
            if item.get("snippet"):
                lines.append(f"   {item['snippet']}")
        return ToolResult(True, "\n".join(lines))

    def tool_write_pptx(
        self,
        path: str,
        title: str = "",
        slides_json: str = "",
        slides: list | None = None,
    ) -> ToolResult:
        p = self._resolve(path)
        if p.suffix.lower() != ".pptx":
            return ToolResult(False, "경로는 .pptx 로 끝나야 합니다.")
        parsed: list = []
        if isinstance(slides, list) and slides:
            parsed = slides
        elif isinstance(slides_json, str) and slides_json.strip():
            try:
                loaded = json.loads(slides_json)
            except json.JSONDecodeError as exc:
                return ToolResult(False, f"slides_json이 JSON이 아닙니다: {exc}")
            if not isinstance(loaded, list):
                return ToolResult(False, "slides_json은 객체 배열이어야 합니다.")
            parsed = loaded
        if not parsed:
            if title.strip():
                parsed = [{"title": title.strip(), "bullets": []}]
            else:
                return ToolResult(False, "슬라이드가 비어 있습니다. slides_json을 넣으세요.")

        existed = p.exists()
        try:
            count = pptxgen.build_pptx(p, title, parsed)
        except (OSError, ValueError) as exc:
            return ToolResult(False, f"pptx 생성 실패: {exc}")
        self._invalidate_cache()
        self._record_change(p, None if not existed else "(pptx)", "(pptx)")
        return ToolResult(
            True,
            f"{'덮어쓰기' if existed else '생성'} 완료: {self._rel(p)} ({count}장)",
        )

    @staticmethod
    def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
        if proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True, timeout=5,
                )
            else:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _is_dangerous_command(self, command: str) -> str | None:
        return dangerous_pattern(command)

    def _command_policy_error(self, command: str) -> str | None:
        return policy_error(command)

    @staticmethod
    def _command_is_read_only(command: str) -> bool:
        return bool(re.match(
            r"(?i)^\s*(git\s+(status|diff|log|show|rev-parse|branch|ls-files)|"
            r"rg\b|grep\b|cat\b|type\b|dir\b|ls\b|pwd\b|get-childitem\b|get-content\b|"
            r"docker\s+compose\s+(config|ps|logs)\b)",
            command or "",
        ))

    def _record_command_snapshot_changes(self, before, after) -> list[str]:
        changed = changed_paths(before, after)
        placeholder = "[내용 추적 생략: 파일이 크거나 바이너리여서 변경 사실만 기록했습니다.]"
        for rel in changed:
            p = self.root / rel
            a = before.files.get(rel)
            b = after.files.get(rel)
            before_text = None if a is None else (a.content if a.content is not None else placeholder)
            after_text = None if b is None else (b.content if b.content is not None else placeholder)
            self._record_change(p, before_text, after_text)
        return changed

    def tool_run_command(self, command: str, timeout: int | None = None) -> ToolResult:
        deny = self._is_dangerous_command(command)
        if deny:
            return ToolResult(False, f"위험 명령 차단: {command}")
        policy_error = self._command_policy_error(command)
        if policy_error:
            return ToolResult(False, f"명령 권한 정책: {policy_error}")
        if self.should_stop():
            return ToolResult(False, "사용자 중단으로 명령을 실행하지 않았습니다.")

        timeout = min(int(timeout or self.command_timeout), 900)
        track_files = not self._command_is_read_only(command)
        before_snapshot = (
            capture_project_snapshot(self.root, SKIP_DIRS, TEXT_EXTS)
            if track_files else None
        )
        if os.name == "nt":
            shell = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
            popen_kwargs: dict[str, Any] = {
                "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            }
        else:
            shell = ["/bin/bash", "-lc", command]
            popen_kwargs = {"start_new_session": True}

        started = time.monotonic()
        proc = subprocess.Popen(
            shell,
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )
        cancelled = False
        timed_out = False
        try:
            while proc.poll() is None:
                if self.should_stop():
                    cancelled = True
                    self._terminate_process_tree(proc)
                    break
                if time.monotonic() - started >= timeout:
                    timed_out = True
                    self._terminate_process_tree(proc)
                    break
                time.sleep(0.10)
            out, err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            self._terminate_process_tree(proc)
            out, err = proc.communicate()

        if cancelled:
            return ToolResult(False, f"$ {command}\n[cancelled] 사용자 중단으로 프로세스 트리를 종료했습니다.")
        if timed_out:
            return ToolResult(False, f"$ {command}\n[timeout={timeout}s] 명령 제한시간을 초과해 종료했습니다.")

        combined = (
            f"$ {command}\n"
            f"[exit={proc.returncode}]\n"
            f"{out or ''}"
            + (f"\n[stderr]\n{err}" if err else "")
        )
        ok = proc.returncode == 0
        self._invalidate_cache()
        tracked: list[str] = []
        if before_snapshot is not None:
            try:
                after_snapshot = capture_project_snapshot(self.root, SKIP_DIRS, TEXT_EXTS)
                tracked = self._record_command_snapshot_changes(before_snapshot, after_snapshot)
            except Exception as exc:
                self._emit(type="warning", message=f"명령 변경 파일 추적 실패: {exc}")
        self._emit(type="tree_dirty", reason="run_command", changed=tracked)
        if tracked:
            combined += "\n[tracked changes] " + ", ".join(tracked[:40])
            if len(tracked) > 40:
                combined += f" ... 외 {len(tracked) - 40}개"
        return ToolResult(ok, combined.strip())

    def tool_git_status(self) -> ToolResult:
        return self.tool_run_command("git status --short", timeout=30)

    def tool_git_diff(self, path: str = "") -> ToolResult:
        if path:
            p = self._resolve(path)
            rel = self._rel(p)
            cmd = f'git diff -- "{rel}"'
        else:
            cmd = "git diff --"
        return self.tool_run_command(cmd, timeout=30)
