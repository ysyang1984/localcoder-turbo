"""P3.3 하이브리드 의미검색.

기존 RepoIndex/symbol/rg 후보를 먼저 좁힌 뒤 의미 점수로 재정렬한다.
추가 모델이 없어도 identifier/path 기반 semantic-lite가 동작하고,
LOCALCODER_EMBEDDING_BASE_URL이 설정되면 OpenAI-compatible embeddings로
상위 후보만 재랭킹한다. 전체 저장소를 임베딩하지 않아 32GB 환경의 메모리를
계속 점유하지 않는다.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import math
import os
import re
import urllib.error
import urllib.request
import threading
from typing import Any

from .repo_search import search_repo, UI_SKIP_DIRS, _symbols, language_of
from .repoindex import get_repo_index

_EMBED_MAX_CANDIDATES = 64
_EMBED_TIMEOUT_SEC = 12

# 임베딩 서버가 없어도 한국어 개발 질의를 영문 식별자에 어느 정도 연결한다.
_ALIASES: dict[str, tuple[str, ...]] = {
    "로그인": ("login", "signin", "auth", "authentication", "session", "credential"),
    "인증": ("auth", "authentication", "authorize", "authorization", "token", "jwt", "oauth"),
    "사용자": ("user", "account", "member", "profile"),
    "웹소켓": ("websocket", "socket", "ws", "wss"),
    "소켓": ("socket", "websocket", "ws"),
    "데이터베이스": ("database", "db", "repository", "dao", "sql", "persistence"),
    "디비": ("database", "db", "sql"),
    "캐시": ("cache", "cached", "memo", "redis"),
    "테스트": ("test", "tests", "spec", "pytest", "unittest", "verify", "validation"),
    "검증": ("verify", "verification", "validate", "validation", "test"),
    "오류": ("error", "exception", "failure", "failed", "fault"),
    "에러": ("error", "exception", "failure", "failed", "fault"),
    "설정": ("config", "configuration", "settings", "options"),
    "업로드": ("upload", "artifact", "attachment", "multipart"),
    "다운로드": ("download", "fetch", "artifact"),
    "삭제": ("delete", "remove", "unlink", "drop"),
    "생성": ("create", "new", "generate", "build"),
    "수정": ("update", "modify", "edit", "patch", "replace"),
    "작업": ("job", "task", "work", "worker"),
    "큐": ("queue", "job", "task", "scheduler"),
    "크롤러": ("crawler", "crawl", "scrape", "scraper", "worker"),
    "크롤링": ("crawler", "crawl", "scrape", "scraper", "harvest"),
    "수집": ("collect", "collector", "collection", "ingest", "ingestion", "crawl", "scrape"),
    "수집기": ("collector", "crawler", "ingestor", "worker"),
    "처리": ("process", "processor", "handle", "handler", "service", "controller"),
    "연결": ("connect", "connection", "client", "session", "pool"),
    "검색": ("search", "query", "find", "lookup", "index"),
    "저장": ("save", "store", "storage", "persist", "repository"),
    "전송": ("send", "transmit", "transfer", "upload", "publish"),
    "분석": ("analyze", "analysis", "inspect", "classify", "detect"),
    "모니터링": ("monitor", "metrics", "telemetry", "observability", "health"),
    "채증": ("evidence", "capture", "artifact", "screenshot", "warc"),
}

# 한국어 조사/어미가 붙은 개발 질의를 원형 alias에 연결한다.
# 예: ``크롤링하는`` -> ``크롤링``, ``데이터베이스에서`` -> ``데이터베이스``.
_KOREAN_SUFFIXES = (
    "으로부터", "에서부터", "에게서", "으로", "에서", "에게", "까지", "부터",
    "하는", "하기", "하게", "해서", "하여", "하고", "하며", "되는", "되어", "된",
    "합니다", "한다", "관련", "처리",
    "을", "를", "이", "가", "은", "는", "의", "에", "로", "과", "와", "도", "만",
)

def _alias_expansions(token: str) -> tuple[str, ...]:
    exact = _ALIASES.get(token)
    if exact:
        return exact
    # 가장 긴 alias부터 검사해 ``데이터베이스에서``가 ``데이터`` 같은 짧은
    # 우연한 접두사에 먼저 매칭되는 것을 피한다.
    for base in sorted(_ALIASES, key=len, reverse=True):
        if len(base) < 2 or not token.startswith(base):
            continue
        suffix = token[len(base):]
        if suffix and suffix in _KOREAN_SUFFIXES:
            return _ALIASES[base]
    return ()


@dataclass(frozen=True)
class _SemanticDoc:
    item: dict[str, Any]
    counts: Counter[str]
    norm: float
    low_text: str

_SEM_CACHE: dict[str, tuple[tuple[int, int, int], list[_SemanticDoc]]] = {}
_SEM_LOCK = threading.Lock()



def _identifier_parts(text: str) -> list[str]:
    # camelCase/PascalCase/snake/kebab/path를 모두 쪼갠다.
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text or ""))
    raw = [t.lower() for t in re.split(r"[^0-9A-Za-z가-힣]+", expanded) if len(t) >= 2]
    out: list[str] = []
    for token in raw:
        out.append(token)
        out.extend(_alias_expansions(token))
    return out


def _index_signature(index) -> tuple[int, int, int]:
    return (
        index.file_count,
        max((e.mtime_ns for e in index.files), default=0),
        sum(e.size for e in index.files),
    )

def _make_doc(item: dict[str, Any]) -> _SemanticDoc:
    text = " ".join(str(item.get(k) or "") for k in ("name", "path", "excerpt", "kind", "language"))
    counts = Counter(_identifier_parts(text))
    norm = math.sqrt(sum(v * v for v in counts.values())) or 1.0
    return _SemanticDoc(dict(item), counts, norm, text.lower())

def _semantic_docs(root: str):
    index = get_repo_index(root, UI_SKIP_DIRS, max_files=20_000)
    key = str(index.root)
    sig = _index_signature(index)
    with _SEM_LOCK:
        cached = _SEM_CACHE.get(key)
        if cached and cached[0] == sig:
            return index, cached[1]
    docs: list[_SemanticDoc] = []
    for entry in index.files:
        docs.append(_make_doc({
            "kind": "file", "path": entry.rel, "line": 1, "name": entry.name,
            "excerpt": entry.rel, "language": language_of(entry.path), "score": 0,
        }))
    for sym in _symbols(index):
        docs.append(_make_doc({
            "kind": sym.kind, "path": sym.path, "line": sym.line, "name": sym.name,
            "excerpt": sym.excerpt, "language": sym.language, "score": 0,
        }))
    with _SEM_LOCK:
        _SEM_CACHE[key] = (sig, docs)
    return index, docs

def invalidate_semantic_search(root: str | None = None) -> None:
    with _SEM_LOCK:
        if root is None:
            _SEM_CACHE.clear(); return
        try:
            key = str(__import__("pathlib").Path(root).expanduser().resolve())
        except Exception:
            key = str(root)
        _SEM_CACHE.pop(key, None)

def _score_doc(query: str, qcounts: Counter[str], qnorm: float, doc: _SemanticDoc) -> float:
    if not qcounts or not doc.counts:
        return 0.0
    overlap = sum(min(qcounts[t], doc.counts.get(t, 0)) for t in qcounts)
    cosine = sum(qcounts[t] * doc.counts.get(t, 0) for t in qcounts) / (qnorm * doc.norm)
    phrase_bonus = 0.35 if query.lower().strip() and query.lower().strip() in doc.low_text else 0.0
    return cosine * 100.0 + overlap * 8.0 + phrase_bonus * 100.0


def _semantic_lite_score(query: str, item: dict[str, Any]) -> float:
    q = _identifier_parts(query)
    if not q:
        return 0.0
    text = " ".join(
        str(item.get(k) or "") for k in ("name", "path", "excerpt", "kind", "language")
    )
    d = _identifier_parts(text)
    if not d:
        return 0.0
    qc, dc = Counter(q), Counter(d)
    overlap = sum(min(qc[t], dc[t]) for t in qc)
    qnorm = math.sqrt(sum(v * v for v in qc.values())) or 1.0
    dnorm = math.sqrt(sum(v * v for v in dc.values())) or 1.0
    cosine = sum(qc[t] * dc.get(t, 0) for t in qc) / (qnorm * dnorm)
    phrase_bonus = 0.0
    qlow = query.lower().strip()
    if qlow and qlow in text.lower():
        phrase_bonus = 0.35
    return cosine * 100.0 + overlap * 8.0 + phrase_bonus * 100.0


def embedding_config() -> tuple[str, str, str]:
    base = os.getenv("LOCALCODER_EMBEDDING_BASE_URL", "").strip().rstrip("/")
    model = os.getenv("LOCALCODER_EMBEDDING_MODEL", "embeddinggemma:300m-qat-q4_0").strip()
    key = os.getenv("LOCALCODER_EMBEDDING_API_KEY", "unused").strip() or "unused"
    return base, model, key


def embed_texts(texts: list[str]) -> list[list[float]]:
    base, model, key = embedding_config()
    if not base:
        raise RuntimeError("embedding endpoint not configured")
    payload = json.dumps({"model": model, "input": texts}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/embeddings",
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=_EMBED_TIMEOUT_SEC) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"embedding request failed: {exc}") from exc
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise RuntimeError("embedding response shape mismatch")
    out: list[list[float]] = []
    for row in rows:
        vec = row.get("embedding") if isinstance(row, dict) else None
        if not isinstance(vec, list) or not vec:
            raise RuntimeError("embedding vector missing")
        out.append([float(v) for v in vec])
    return out



# Backward-compatible private aliases.
def _embedding_config() -> tuple[str, str, str]:
    return embedding_config()

def _embed_openai(texts: list[str]) -> list[list[float]]:
    return embed_texts(texts)

def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (na * nb)


def hybrid_search(root: str, query: str, *, limit: int = 60, mode: str = "hybrid") -> dict[str, Any]:
    """lexical/symbol 후보를 의미 점수로 재정렬한다.

    mode:
      lexical  - 기존 검색 그대로
      hybrid   - semantic-lite + 가능하면 embedding rerank
      semantic - hybrid와 같지만 의미 점수 비중을 더 높임
    """
    mode = (mode or "hybrid").strip().lower()
    if mode not in {"lexical", "hybrid", "semantic"}:
        mode = "hybrid"
    base = search_repo(root, query, limit=max(limit, 100 if mode != "lexical" else limit))
    if mode == "lexical":
        base["search_mode"] = "lexical"
        base["embedding_used"] = False
        return base

    items = [dict(x) for x in base.get("items", [])]
    # lexical 결과가 0이어도 전체 RepoIndex의 path/symbol 메타데이터를 대상으로
    # 의미 후보를 만든다. 후보 토큰은 저장소 signature별로 캐시해 warm query 비용을 낮춘다.
    index, docs = _semantic_docs(root)
    known = {(str(x.get("path") or ""), int(x.get("line") or 0), str(x.get("kind") or "")) for x in items}
    qcounts = Counter(_identifier_parts(query))
    qnorm = math.sqrt(sum(v * v for v in qcounts.values())) or 1.0
    scored_docs: list[tuple[float, _SemanticDoc]] = []
    for doc in docs:
        lite = _score_doc(query, qcounts, qnorm, doc)
        if lite > 0:
            scored_docs.append((lite, doc))
    scored_docs.sort(key=lambda pair: -pair[0])
    for lite, doc in scored_docs[:120]:
        candidate = dict(doc.item)
        candidate["semantic_score"] = round(lite, 3)
        key = (str(candidate.get("path") or ""), int(candidate.get("line") or 0), str(candidate.get("kind") or ""))
        if key not in known:
            items.append(candidate); known.add(key)

    for item in items:
        lite = float(item.get("semantic_score") or _semantic_lite_score(query, item))
        item["semantic_score"] = round(lite, 3)
        lexical = float(item.get("score") or 0)
        weight = 1.15 if mode == "semantic" else 0.72
        item["hybrid_score"] = lexical + lite * weight

    embedding_used = False
    embedding_error = ""
    base_url, embedding_model, _key = _embedding_config()
    base["embedding_configured"] = bool(base_url)
    base["embedding_model"] = embedding_model
    base["embedding_status"] = "not-configured" if not base_url else "configured"
    if base_url:
        top = sorted(items, key=lambda x: -float(x.get("hybrid_score") or 0))[:_EMBED_MAX_CANDIDATES]
        texts = [query] + [
            " | ".join(str(x.get(k) or "") for k in ("kind", "name", "path", "excerpt"))[:1600]
            for x in top
        ]
        try:
            vectors = _embed_openai(texts)
            qv = vectors[0]
            for item, vec in zip(top, vectors[1:]):
                sim = _cosine(qv, vec)
                item["embedding_score"] = round(sim, 5)
                item["hybrid_score"] = float(item.get("hybrid_score") or 0) + max(-1.0, min(1.0, sim)) * 115.0
            embedding_used = True
            base["embedding_status"] = "active"
        except RuntimeError as exc:
            embedding_error = str(exc)[:300]
            base["embedding_status"] = "fallback"

    items.sort(
        key=lambda x: (-float(x.get("hybrid_score") or 0), str(x.get("path") or ""), int(x.get("line") or 0))
    )
    base["items"] = items[:max(1, min(int(limit), 120))]
    base["search_mode"] = "embedding" if embedding_used else "semantic-lite"
    base["embedding_used"] = embedding_used
    if embedding_error:
        base["embedding_error"] = embedding_error
    return base
