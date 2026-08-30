"""P4 선택형 Persistent Vector Index.

Embedding을 항상 상주시켜 RAM을 잡아먹지 않는다. 사용자가 명시적으로 빌드할 때
현재 설정된 OpenAI-compatible embedding endpoint를 사용해 SQLite에 벡터를 저장하고,
다음 실행부터 재사용한다. 파일 mtime/size가 바뀐 항목만 다시 임베딩한다.
"""
from __future__ import annotations

from array import array
from contextlib import closing
import hashlib
import math
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable

from .repo_search import UI_SKIP_DIRS, language_of
from .repoindex import get_repo_index
from .semantic_search import embed_texts, embedding_config

from .paths import VECTOR_INDEX_ROOT
INDEX_DIR = VECTOR_INDEX_ROOT
INDEX_DIR.mkdir(parents=True, exist_ok=True)

TEXT_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".kts", ".go", ".rs", ".cs",
    ".c", ".h", ".cpp", ".hpp", ".php", ".rb", ".swift", ".vue", ".svelte", ".sql",
    ".sh", ".ps1", ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".css",
}
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _key(root: Path) -> str:
    return hashlib.sha1(str(root.resolve()).encode("utf-8", errors="replace")).hexdigest()[:20]


def db_path(root: str | Path) -> Path:
    return INDEX_DIR / f"{_key(Path(root))}.sqlite3"


def _lock(root: Path) -> threading.Lock:
    key = str(root.resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute("""
        CREATE TABLE IF NOT EXISTS chunks (
            path TEXT NOT NULL,
            chunk_no INTEGER NOT NULL,
            line INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            model TEXT NOT NULL,
            text TEXT NOT NULL,
            vector BLOB NOT NULL,
            dims INTEGER NOT NULL,
            PRIMARY KEY(path, chunk_no)
        )
    """)
    con.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path)")
    return con


def _pack(vec: list[float]) -> bytes:
    a = array("f", [float(x) for x in vec])
    return a.tobytes()


def _unpack(blob: bytes, dims: int) -> list[float]:
    a = array("f")
    a.frombytes(blob)
    if dims and len(a) != dims:
        return []
    return list(a)


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _chunks(text: str, max_chunks: int) -> list[tuple[int, str]]:
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 1
    chars = 0
    for idx, line in enumerate(lines, 1):
        if not buf:
            start = idx
        buf.append(line)
        chars += len(line) + 1
        if chars >= 1800:
            out.append((start, "\n".join(buf)[:2200]))
            buf, chars = [], 0
            if len(out) >= max_chunks:
                return out
    if buf and len(out) < max_chunks:
        out.append((start, "\n".join(buf)[:2200]))
    return out


def status(root: str | Path) -> dict[str, Any]:
    root = Path(root).resolve()
    path = db_path(root)
    if not path.exists():
        return {"ready": False, "path": str(path), "files": 0, "chunks": 0, "model": "", "bytes": 0}
    try:
        with closing(_connect(path)) as con:
            chunks = int(con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            files = int(con.execute("SELECT COUNT(DISTINCT path) FROM chunks").fetchone()[0])
            row = con.execute("SELECT value FROM meta WHERE key='model'").fetchone()
            updated = con.execute("SELECT value FROM meta WHERE key='updated_at'").fetchone()
        return {
            "ready": chunks > 0,
            "path": str(path),
            "files": files,
            "chunks": chunks,
            "model": row[0] if row else "",
            "updated_at": updated[0] if updated else "",
            "bytes": path.stat().st_size,
        }
    except (OSError, sqlite3.Error):
        return {"ready": False, "path": str(path), "files": 0, "chunks": 0, "model": "", "bytes": path.stat().st_size if path.exists() else 0}


def clear(root: str | Path) -> dict[str, Any]:
    path = db_path(root)
    try:
        path.unlink(missing_ok=True)
        Path(str(path) + "-wal").unlink(missing_ok=True)
        Path(str(path) + "-shm").unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Vector index 삭제 실패: {exc}") from exc
    return status(root)


def build(
    root: str | Path,
    *,
    max_files: int = 4000,
    max_file_bytes: int = 196608,
    max_chunks_per_file: int = 4,
    batch_size: int = 12,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    root = Path(root).resolve()
    base, model, _ = embedding_config()
    if not base or not model:
        raise RuntimeError("Embedding 설정을 먼저 활성화하세요.")
    lock = _lock(root)
    if not lock.acquire(blocking=False):
        raise RuntimeError("이 저장소의 Vector Index 빌드가 이미 진행 중입니다.")
    started = time.perf_counter()
    try:
        index = get_repo_index(root, UI_SKIP_DIRS, max_files=max_files)
        candidates = [e for e in index.files if e.size <= max_file_bytes and (e.path.suffix.lower() in TEXT_EXTS or e.name.lower() in {"dockerfile","makefile"})]
        path = db_path(root)
        with closing(_connect(path)) as con:
            old_model_row = con.execute("SELECT value FROM meta WHERE key='model'").fetchone()
            old_model = old_model_row[0] if old_model_row else ""
            if old_model and old_model != model:
                con.execute("DELETE FROM chunks")
            existing = {
                row[0]: (int(row[1]), int(row[2]))
                for row in con.execute("SELECT path, MAX(mtime_ns), MAX(size) FROM chunks GROUP BY path")
            }
            current_paths = {e.rel for e in candidates}
            for stale in set(existing) - current_paths:
                con.execute("DELETE FROM chunks WHERE path=?", (stale,))
            pending: list[tuple[str, int, int, int, str]] = []
            skipped = 0
            for entry in candidates:
                if existing.get(entry.rel) == (entry.mtime_ns, entry.size) and old_model == model:
                    skipped += 1
                    continue
                try:
                    text = entry.path.read_text(encoding="utf-8-sig", errors="replace")
                except OSError:
                    continue
                con.execute("DELETE FROM chunks WHERE path=?", (entry.rel,))
                for chunk_no, (line, chunk) in enumerate(_chunks(text, max_chunks_per_file)):
                    label = f"path: {entry.rel}\nlanguage: {language_of(entry.path)}\nline: {line}\n{chunk}"
                    pending.append((entry.rel, chunk_no, line, entry.mtime_ns, entry.size, label))
            total = len(pending)
            done = 0
            for pos in range(0, total, batch_size):
                group = pending[pos:pos + batch_size]
                vectors = embed_texts([g[5] for g in group])
                if len(vectors) != len(group):
                    raise RuntimeError("Embedding 응답 수가 요청 수와 다릅니다.")
                for g, vec in zip(group, vectors):
                    rel, chunk_no, line, mtime_ns, size, label = g
                    con.execute(
                        "INSERT OR REPLACE INTO chunks(path,chunk_no,line,mtime_ns,size,model,text,vector,dims) VALUES(?,?,?,?,?,?,?,?,?)",
                        (rel, chunk_no, line, mtime_ns, size, model, label, _pack(vec), len(vec)),
                    )
                    done += 1
                con.commit()
                if progress:
                    progress({"done": done, "total": total, "files": len(candidates), "model": model})
            con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('model',?)", (model,))
            con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('root',?)", (str(root),))
            con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('updated_at',?)", (time.strftime("%Y-%m-%dT%H:%M:%S"),))
            con.commit()
        out = status(root)
        out.update({"built_chunks": total, "skipped_files": skipped, "elapsed_sec": round(time.perf_counter() - started, 2)})
        return out
    finally:
        lock.release()


def search(root: str | Path, query: str, *, limit: int = 30) -> dict[str, Any]:
    root = Path(root).resolve()
    st = status(root)
    if not st.get("ready"):
        raise RuntimeError("Persistent Vector Index가 없습니다. 먼저 빌드하세요.")
    started = time.perf_counter()
    qvec = embed_texts([query])[0]
    rows: list[dict[str, Any]] = []
    with closing(_connect(db_path(root))) as con:
        for path, chunk_no, line, text, blob, dims in con.execute("SELECT path,chunk_no,line,text,vector,dims FROM chunks"):
            vec = _unpack(blob, int(dims))
            score = _cosine(qvec, vec)
            if score <= -1:
                continue
            excerpt = str(text).split("\n", 3)[-1][:340]
            rows.append({
                "kind": "vector", "path": path, "line": int(line), "name": Path(path).name,
                "excerpt": excerpt, "language": language_of(Path(path)),
                "score": round(score * 100, 4), "vector_score": round(score, 6),
            })
    rows.sort(key=lambda x: (-float(x["vector_score"]), x["path"], x["line"]))
    return {
        "query": query,
        "items": rows[:max(1, min(int(limit), 120))],
        "indexed_files": st["files"], "symbols": 0,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "search_mode": "vector", "embedding_used": True, "embedding_model": st.get("model") or "",
        "vector_index": st,
    }
