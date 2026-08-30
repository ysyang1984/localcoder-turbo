"""프로젝트 전체의 정확한 텍스트 검색.

Repo semantic search와 달리 IDE의 Ctrl+F/프로젝트 검색은 사용자가 입력한 문자열을
그대로 찾는 것이 목적이다. ripgrep이 있으면 JSON stream을 사용하고, 없으면
RepoIndex를 이용해 안전하게 fallback한다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
import shutil
import subprocess
from typing import Any

from .repo_search import UI_SKIP_DIRS
from .files import read_file, write_file
from .repoindex import get_repo_index

MAX_FILE_BYTES = 2 * 1024 * 1024


def _hit(path: str, line: int, column: int, preview: str) -> dict[str, Any]:
    return {
        "path": path.replace("\\", "/"),
        "line": max(1, int(line)),
        "column": max(1, int(column)),
        "preview": preview.rstrip("\r\n")[:700],
    }


def _search_rg(root: Path, query: str, *, case_sensitive: bool, limit: int) -> list[dict[str, Any]] | None:
    rg = shutil.which("rg")
    if not rg:
        return None
    cmd = [
        rg, "--json", "--line-number", "--column", "--color", "never",
        "--fixed-strings", "--hidden", "--max-filesize", "2M",
    ]
    if not case_sensitive:
        cmd.append("--ignore-case")
    for d in sorted(UI_SKIP_DIRS):
        cmd += ["--glob", f"!**/{d}/**"]
    cmd += [query, "."]

    proc = subprocess.Popen(
        cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace",
    )
    hits: list[dict[str, Any]] = []
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get("type") != "match":
                continue
            data = msg.get("data") or {}
            path = ((data.get("path") or {}).get("text") or "").lstrip("./\\")
            line = int(data.get("line_number") or 1)
            text = ((data.get("lines") or {}).get("text") or "")
            subs = data.get("submatches") or []
            if not subs:
                hits.append(_hit(path, line, 1, text))
            else:
                # 한 줄에 여러 번 등장하면 각 위치를 개별 결과로 보여 준다.
                for sub in subs:
                    hits.append(_hit(path, line, int(sub.get("start") or 0) + 1, text))
                    if len(hits) >= limit:
                        break
            if len(hits) >= limit:
                break
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
        if proc.stdout:
            proc.stdout.close()
    return hits[:limit]


def _search_python(root: Path, query: str, *, case_sensitive: bool, limit: int) -> list[dict[str, Any]]:
    index = get_repo_index(root, frozenset(UI_SKIP_DIRS), 20_000)
    needle = query if case_sensitive else query.lower()
    hits: list[dict[str, Any]] = []
    for entry in index.files:
        if entry.size > MAX_FILE_BYTES:
            continue
        try:
            data = entry.path.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), 1):
            hay = line if case_sensitive else line.lower()
            start = 0
            while True:
                at = hay.find(needle, start)
                if at < 0:
                    break
                hits.append(_hit(entry.rel, line_no, at + 1, line))
                if len(hits) >= limit:
                    return hits
                start = at + max(1, len(needle))
    return hits


def search_text(
    root: str | Path,
    query: str,
    *,
    case_sensitive: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    root_path = Path(root).expanduser().resolve()
    query = str(query or "")
    if not query:
        return {"query": "", "case_sensitive": case_sensitive, "hits": [], "truncated": False}
    safe_limit = max(1, min(int(limit or 200), 500))
    hits = _search_rg(root_path, query, case_sensitive=case_sensitive, limit=safe_limit + 1)
    engine = "ripgrep"
    if hits is None:
        engine = "python"
        hits = _search_python(root_path, query, case_sensitive=case_sensitive, limit=safe_limit + 1)
    truncated = len(hits) > safe_limit
    return {
        "query": query,
        "case_sensitive": bool(case_sensitive),
        "engine": engine,
        "hits": hits[:safe_limit],
        "truncated": truncated,
    }


MAX_REPLACE_FILES = 500
MAX_REPLACE_OCCURRENCES = 5000


def _count_literal(text: str, query: str, *, case_sensitive: bool) -> int:
    if not query:
        return 0
    if case_sensitive:
        return text.count(query)
    return sum(1 for _ in re.finditer(re.escape(query), text, flags=re.IGNORECASE))


def _replace_literal(text: str, query: str, replacement: str, *, case_sensitive: bool) -> tuple[str, int]:
    """정확한 문자열 교체. 대소문자 무시 시 원문의 match span을 그대로 사용한다."""
    if not query:
        return text, 0
    if case_sensitive:
        count = text.count(query)
        return text.replace(query, replacement), count
    pattern = re.compile(re.escape(query), flags=re.IGNORECASE)
    return pattern.subn(lambda _m: replacement, text)


def replace_project_text(
    root: str | Path,
    query: str,
    replacement: str,
    *,
    case_sensitive: bool = False,
    apply: bool = False,
) -> dict[str, Any]:
    """프로젝트 전체 exact-text 교체를 미리보기 또는 적용한다.

    apply=False면 파일을 건드리지 않는다. apply=True여도 모든 대상 revision을 먼저
    확보한 뒤 쓰므로, 스캔 도중 외부 변경을 최대한 안전하게 감지한다.
    """
    root_path = Path(root).expanduser().resolve()
    query = str(query or "")
    replacement = str(replacement or "")
    if not query:
        raise ValueError("검색어가 비어 있습니다.")

    index = get_repo_index(root_path, frozenset(UI_SKIP_DIRS), 20_000)
    targets: list[dict[str, Any]] = []
    occurrences = 0
    truncated = False

    for entry in index.files:
        if entry.size > MAX_FILE_BYTES:
            continue
        try:
            info = read_file(root_path, entry.rel)
        except (OSError, ValueError, UnicodeError):
            continue
        count = _count_literal(info["content"], query, case_sensitive=case_sensitive)
        if not count:
            continue
        if len(targets) >= MAX_REPLACE_FILES or occurrences + count > MAX_REPLACE_OCCURRENCES:
            truncated = True
            break
        targets.append({
            "path": entry.rel,
            "count": count,
            "revision": info.get("revision") or "",
            "content": info["content"],
            "newline": info.get("newline") or "\n",
            "bom": bool(info.get("bom")),
        })
        occurrences += count

    result = {
        "query": query,
        "replacement": replacement,
        "case_sensitive": bool(case_sensitive),
        "files": [{"path": x["path"], "count": x["count"]} for x in targets],
        "file_count": len(targets),
        "occurrences": occurrences,
        "truncated": truncated,
        "applied": False,
    }
    if not apply or not targets:
        return result
    if truncated:
        raise ValueError("프로젝트 교체 대상이 안전 상한을 넘었습니다. 검색 범위를 줄여 주세요.")

    # 쓰기 직전에 모든 revision을 다시 확인해 중간 외부 수정을 막는다.
    for item in targets:
        current = read_file(root_path, item["path"])
        if (current.get("revision") or "") != item["revision"]:
            raise ValueError(f"교체 중 파일이 외부에서 변경되었습니다: {item['path']}")

    changed: list[dict[str, Any]] = []
    for item in targets:
        new_text, count = _replace_literal(
            item["content"], query, replacement, case_sensitive=case_sensitive,
        )
        if not count:
            continue
        write_file(
            root_path,
            item["path"],
            new_text,
            newline=item["newline"],
            bom=item["bom"],
            expected_revision=item["revision"],
        )
        changed.append({"path": item["path"], "count": count})
    result["applied"] = True
    result["changed"] = changed
    return result
