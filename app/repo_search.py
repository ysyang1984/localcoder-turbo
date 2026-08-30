"""RepoIndex 기반 코드 검색.

파일명만 훑는 팔레트와 달리 함수/클래스/타입/manifest를 우선 인덱싱하고,
필요하면 ripgrep 본문 검색을 합쳐 대형 저장소에서도 관련 코드가 먼저 오도록 한다.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any

from .repoindex import RepoIndex, get_repo_index

UI_SKIP_DIRS = {
    ".git", ".idea", ".vscode", ".venv", "venv", "__pycache__",
    "node_modules", "dist", "build", ".next", ".nuxt", "coverage", "htmlcov",
    "target", "bin", "obj", ".cache", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".nox", ".coverage", "site-packages",
    "dist-packages", "vendor", "Pods", "bower_components", ".gradle",
    ".terraform", ".turbo", ".parcel-cache", ".svelte-kit", ".svn", ".hg",
    "__pypackages__",
}
_EXT_LANG = {
    ".py":"python", ".js":"javascript", ".jsx":"javascript", ".ts":"typescript",
    ".tsx":"typescript", ".json":"json", ".html":"html", ".htm":"html",
    ".css":"css", ".scss":"css", ".md":"markdown", ".sh":"shell",
    ".ps1":"powershell", ".yaml":"yaml", ".yml":"yaml", ".toml":"toml",
    ".java":"clike", ".kt":"clike", ".kts":"clike", ".c":"clike",
    ".h":"clike", ".cpp":"clike", ".hpp":"clike", ".cs":"clike",
    ".go":"go", ".rs":"rust", ".rb":"ruby", ".php":"clike", ".sql":"sql",
}
def language_of(path: Path) -> str:
    name = path.name.lower()
    if name in {"dockerfile", "makefile", "justfile"}: return "shell"
    return _EXT_LANG.get(path.suffix.lower(), "plain")

MAX_SOURCE_BYTES = 400_000
SYMBOL_CACHE_TTL = 30.0
MANIFEST_NAMES = {
    "pyproject.toml", "requirements.txt", "package.json", "package-lock.json",
    "pnpm-lock.yaml", "yarn.lock", "pom.xml", "build.gradle", "build.gradle.kts",
    "settings.gradle", "settings.gradle.kts", "dockerfile", "docker-compose.yml",
    "docker-compose.yaml", "compose.yml", "compose.yaml", "cargo.toml", "go.mod",
    "go.sum", "makefile", "justfile", "readme.md", "agents.md", "claude.md",
    ".env.example", "tsconfig.json", "vite.config.ts", "next.config.js",
}
CODE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".kts", ".go",
    ".rs", ".cs", ".c", ".h", ".cpp", ".hpp", ".php", ".rb", ".swift",
    ".vue", ".svelte", ".sql", ".sh", ".ps1",
}


@dataclass(frozen=True)
class SymbolEntry:
    path: str
    line: int
    name: str
    kind: str
    excerpt: str
    language: str


@dataclass
class _CachedSymbols:
    signature: tuple[int, int, int]
    built_at: float
    symbols: list[SymbolEntry]


_SYMBOL_CACHE: dict[str, _CachedSymbols] = {}
_LOCK = threading.Lock()


_PATTERNS: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    ".py": [
        ("class", re.compile(r"^\s*class\s+([A-Za-z_]\w*)")),
        ("function", re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)")),
    ],
    ".js": [
        ("class", re.compile(r"^\s*(?:export\s+)?class\s+([A-Za-z_$][\w$]*)")),
        ("function", re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)")),
        ("symbol", re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=")),
    ],
    ".jsx": [], ".ts": [], ".tsx": [],
    ".java": [
        ("class", re.compile(r"^\s*(?:public\s+|protected\s+|private\s+|abstract\s+|final\s+)*(?:class|interface|enum|record)\s+([A-Za-z_]\w*)")),
        ("function", re.compile(r"^\s*(?:public|protected|private|static|final|synchronized|abstract|native|default|\s)+[\w<>\[\], ?]+\s+([A-Za-z_]\w*)\s*\(")),
    ],
    ".kt": [
        ("class", re.compile(r"^\s*(?:data\s+|sealed\s+|open\s+)?(?:class|interface|object)\s+([A-Za-z_]\w*)")),
        ("function", re.compile(r"^\s*(?:suspend\s+)?fun\s+([A-Za-z_]\w*)")),
    ],
    ".go": [
        ("function", re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(")),
        ("type", re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+")),
    ],
    ".rs": [
        ("function", re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)")),
        ("type", re.compile(r"^\s*(?:pub\s+)?(?:struct|enum|trait|type)\s+([A-Za-z_]\w*)")),
    ],
    ".cs": [
        ("class", re.compile(r"^\s*(?:public|internal|private|protected|static|sealed|abstract|partial|\s)*(?:class|interface|record|enum)\s+([A-Za-z_]\w*)")),
        ("function", re.compile(r"^\s*(?:public|internal|private|protected|static|async|virtual|override|sealed|partial|\s)+[\w<>\[\],?]+\s+([A-Za-z_]\w*)\s*\(")),
    ],
}
_PATTERNS[".jsx"] = _PATTERNS[".js"]
_PATTERNS[".ts"] = _PATTERNS[".js"] + [
    ("type", re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)")),
]
_PATTERNS[".tsx"] = _PATTERNS[".ts"]


def _signature(index: RepoIndex) -> tuple[int, int, int]:
    max_mtime = max((e.mtime_ns for e in index.files), default=0)
    total_size = sum(e.size for e in index.files)
    return index.file_count, max_mtime, total_size


def _build_symbols(index: RepoIndex) -> list[SymbolEntry]:
    out: list[SymbolEntry] = []
    for entry in index.files:
        ext = entry.path.suffix.lower()
        pats = _PATTERNS.get(ext)
        if not pats or entry.size <= 0 or entry.size > MAX_SOURCE_BYTES:
            continue
        try:
            with entry.path.open("r", encoding="utf-8-sig", errors="replace") as fh:
                for lineno, raw in enumerate(fh, 1):
                    line = raw.rstrip("\r\n")
                    for kind, rx in pats:
                        match = rx.match(line)
                        if match:
                            out.append(SymbolEntry(
                                path=entry.rel,
                                line=lineno,
                                name=match.group(1),
                                kind=kind,
                                excerpt=line.strip()[:280],
                                language=language_of(entry.path),
                            ))
                            break
        except OSError:
            continue
    return out


def _symbols(index: RepoIndex) -> list[SymbolEntry]:
    key = str(index.root)
    sig = _signature(index)
    now = time.monotonic()
    with _LOCK:
        cached = _SYMBOL_CACHE.get(key)
        if cached and cached.signature == sig and now - cached.built_at <= SYMBOL_CACHE_TTL:
            return cached.symbols
    built = _build_symbols(index)
    with _LOCK:
        _SYMBOL_CACHE[key] = _CachedSymbols(sig, now, built)
    return built


def invalidate_repo_search(root: str | Path | None = None) -> None:
    with _LOCK:
        if root is None:
            _SYMBOL_CACHE.clear()
            return
        try:
            key = str(Path(root).expanduser().resolve())
        except Exception:
            key = str(root)
        _SYMBOL_CACHE.pop(key, None)


def _score(text: str, query: str, tokens: list[str]) -> int:
    low = text.lower()
    q = query.lower()
    score = 0
    if low == q:
        score += 160
    elif low.startswith(q):
        score += 100
    elif q in low:
        score += 60
    for token in tokens:
        if token in low:
            score += 16
    return score


def _rg_hits(index: RepoIndex, query: str, limit: int) -> list[dict[str, Any]]:
    rg = shutil.which("rg")
    if not rg or not query.strip():
        return []
    cmd = [rg, "--json", "--smart-case", "--fixed-strings", "--max-columns", "600", "--max-count", "4"]
    for name in sorted(UI_SKIP_DIRS):
        cmd += ["--glob", f"!{name}/**"]
    cmd += [query, str(index.root)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=12)
    except (OSError, subprocess.TimeoutExpired):
        return []
    hits: list[dict[str, Any]] = []
    for raw in proc.stdout.splitlines():
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if item.get("type") != "match":
            continue
        data = item.get("data") or {}
        ptext = ((data.get("path") or {}).get("text") or "")
        try:
            rel = str(Path(ptext).resolve().relative_to(index.root)).replace("\\", "/")
        except Exception:
            rel = ptext.replace("\\", "/")
        lines = ((data.get("lines") or {}).get("text") or "").strip()
        line_no = int(data.get("line_number") or 1)
        hits.append({
            "kind": "content", "path": rel, "line": line_no,
            "name": Path(rel).name, "excerpt": lines[:320],
            "language": language_of(Path(rel)), "score": 45,
        })
        if len(hits) >= limit:
            break
    return hits


def search_repo(root: str | Path, query: str, *, limit: int = 60) -> dict[str, Any]:
    q = " ".join(str(query or "").strip().split())
    if not q:
        return {"query": "", "items": [], "indexed_files": 0, "symbols": 0, "elapsed_ms": 0}
    started = time.perf_counter()
    limit = max(1, min(int(limit), 120))
    index = get_repo_index(root, UI_SKIP_DIRS, max_files=20_000)
    symbols = _symbols(index)
    tokens = [t.lower() for t in re.split(r"[^\w.$-]+", q) if t]
    merged: dict[tuple[str, int, str], dict[str, Any]] = {}

    def push(item: dict[str, Any], score: int) -> None:
        item = dict(item)
        item["score"] = int(score)
        key = (str(item.get("path") or ""), int(item.get("line") or 0), str(item.get("kind") or ""))
        old = merged.get(key)
        if old is None or int(old.get("score") or 0) < score:
            merged[key] = item

    for entry in index.files:
        path_score = _score(entry.rel, q, tokens)
        name_score = _score(entry.name, q, tokens)
        manifest = entry.name.lower() in MANIFEST_NAMES
        score = max(path_score, name_score + (20 if name_score > 0 else 0))
        if manifest and score > 0:
            score += 35
        if score > 0:
            push({
                "kind": "manifest" if manifest else "file",
                "path": entry.rel, "line": 1, "name": entry.name,
                "excerpt": entry.rel, "language": language_of(entry.path),
            }, score)

    for sym in symbols:
        score = _score(sym.name, q, tokens) + _score(sym.path, q, tokens) // 3
        if score > 0:
            push({
                "kind": sym.kind, "path": sym.path, "line": sym.line,
                "name": sym.name, "excerpt": sym.excerpt, "language": sym.language,
            }, score + 50)

    # 텍스트 본문 검색은 rg가 있을 때만 추가한다. symbol/path 결과보다 기본 우선순위는 낮다.
    for hit in _rg_hits(index, q, min(limit, 80)):
        score = int(hit.pop("score", 45)) + _score(hit.get("excerpt", ""), q, tokens) // 2
        push(hit, score)

    items = sorted(
        merged.values(),
        key=lambda x: (-int(x.get("score") or 0), str(x.get("path") or ""), int(x.get("line") or 0)),
    )[:limit]
    elapsed = (time.perf_counter() - started) * 1000
    return {
        "query": q,
        "items": items,
        "indexed_files": index.file_count,
        "symbols": len(symbols),
        "truncated": index.truncated,
        "elapsed_ms": round(elapsed, 1),
    }
