"""저장소 구조를 한 번 스캔해 여러 기능이 재사용하는 경량 인덱스.

대형 폴더 참조는 과거에 profile/listing/key-files 단계마다 ``os.walk``를
반복했다. 3~4천 파일 저장소에서는 같은 트리를 한 요청에서 세 번 이상 읽게
되어 Agent가 시작되기 전부터 지연이 생겼다. 이 모듈은 한 번의 스캔 결과를
짧게 캐시하고 파일 변경 시 명시적으로 무효화한다.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
import os
from pathlib import Path
import threading
import time
from typing import Iterable


@dataclass(frozen=True)
class FileEntry:
    path: Path
    rel: str
    name: str
    suffix: str
    size: int
    mtime_ns: int
    depth: int
    top: str


class RepoIndex:
    def __init__(self, root: Path, skip_dirs: frozenset[str], max_files: int = 20_000) -> None:
        self.root = root.resolve()
        self.skip_dirs = skip_dirs
        self.max_files = max(100, int(max_files))
        self.files: list[FileEntry] = []
        self.dirs: set[str] = {"."}
        self.children_dirs: dict[str, list[str]] = {}
        self.children_files: dict[str, list[FileEntry]] = {}
        self.truncated = False
        self.built_at = time.monotonic()
        self._scan()

    def _scan(self) -> None:
        total = 0
        for current, dirs, names in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in self.skip_dirs)
            cur = Path(current)
            rel_dir = "." if cur == self.root else str(cur.relative_to(self.root)).replace("\\", "/")
            self.dirs.add(rel_dir)
            child_dir_rels: list[str] = []
            for name in dirs:
                child = cur / name
                child_rel = str(child.relative_to(self.root)).replace("\\", "/")
                self.dirs.add(child_rel)
                child_dir_rels.append(child_rel)
            self.children_dirs[rel_dir] = child_dir_rels

            bucket = "(최상위)" if rel_dir == "." else rel_dir.split("/", 1)[0]
            entries: list[FileEntry] = []
            for name in sorted(names, key=str.lower):
                if total >= self.max_files:
                    self.truncated = True
                    break
                path = cur / name
                try:
                    st = path.stat()
                except OSError:
                    continue
                rel = str(path.relative_to(self.root)).replace("\\", "/")
                entry = FileEntry(
                    path=path,
                    rel=rel,
                    name=name,
                    suffix=path.suffix.lower() or "(확장자 없음)",
                    size=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                    depth=max(0, len(Path(rel).parts) - 1),
                    top=bucket,
                )
                entries.append(entry)
                self.files.append(entry)
                total += 1
            self.children_files[rel_dir] = entries
            if self.truncated:
                dirs[:] = []
                break

    @property
    def file_count(self) -> int:
        return len(self.files)

    def profile(self) -> str:
        ext_counts = Counter(e.suffix for e in self.files)
        top_counts = Counter(e.top for e in self.files)
        exts = ext_counts.most_common(12)
        tops = top_counts.most_common(10)
        lines = [
            "구성: " + " · ".join(f"{ext} {count}" for ext, count in exts),
            "큰 하위 폴더: " + " · ".join(f"{name} ({count})" for name, count in tops),
        ]
        if self.truncated:
            lines.append(f"[인덱스는 처음 {self.file_count:,}개 파일까지만 집계]")
        return "\n".join(lines)

    def listing(self, limit: int = 200, max_depth: int = 3, files_per_dir: int = 10) -> tuple[str, bool]:
        lines: list[str] = []
        queue: deque[tuple[str, int]] = deque([(".", 0)])
        cut = False
        while queue and len(lines) < limit:
            rel, level = queue.popleft()
            subdirs = self.children_dirs.get(rel, [])
            files = self.children_files.get(rel, [])
            lines.append(f"{rel}/  [{len(subdirs)} 폴더, {len(files)} 파일]")
            for child in subdirs:
                lines.append(f"  {Path(child).name}/")
                if len(lines) >= limit:
                    cut = True
                    break
            if len(lines) >= limit:
                break
            for entry in files[:files_per_dir]:
                lines.append(f"  {entry.name}")
                if len(lines) >= limit:
                    cut = True
                    break
            if len(files) > files_per_dir and len(lines) < limit:
                lines.append(f"  ... 파일 {len(files) - files_per_dir}개 더")
            if level + 1 < max_depth:
                for child in subdirs:
                    queue.append((child, level + 1))
        if queue or self.truncated:
            cut = True
            if len(lines) < limit:
                lines.append("... [구조 일부 생략. 필요하면 repo_tree/read_file로 더 들어가세요.]")
        return "\n".join(lines) or "(빈 폴더)", cut

    def key_files(
        self,
        manifest_names: set[str],
        code_exts: set[str],
        entry_stems: set[str],
        max_key_files: int = 12,
        max_depth: int = 3,
    ) -> list[Path]:
        docs: list[tuple[int, int, FileEntry]] = []
        code: list[tuple[int, int, FileEntry]] = []
        for e in self.files:
            if e.depth > max_depth or e.size == 0 or e.size > 400_000:
                continue
            lower = e.name.lower()
            if lower in manifest_names:
                docs.append((100 - e.depth * 30, e.size, e))
            elif e.path.suffix.lower() in code_exts:
                bonus = 30 if e.path.stem.lower() in entry_stems else 0
                code.append((50 + bonus - e.depth * 4, e.size, e))

        def take(pool: list[tuple[int, int, FileEntry]], quota: int) -> list[Path]:
            pool.sort(key=lambda item: (-item[0], -item[1]))
            out: list[Path] = []
            seen_dirs: set[str] = set()
            for _score, _size, entry in pool:
                if len(out) >= quota:
                    break
                bucket = str(entry.path.parent)
                if bucket in seen_dirs:
                    continue
                seen_dirs.add(bucket)
                out.append(entry.path)
            for _score, _size, entry in pool:
                if len(out) >= quota:
                    break
                if entry.path not in out:
                    out.append(entry.path)
            return out

        doc_quota = max(2, max_key_files // 4)
        picked = take(docs, doc_quota)
        picked += take(code, max_key_files - len(picked))
        return picked[:max_key_files]

    def metadata_snapshot(self, *, text_only: bool = False, text_exts: set[str] | None = None) -> dict[str, tuple[int, int]]:
        if not text_only:
            return {e.rel: (e.mtime_ns, e.size) for e in self.files}
        extset = text_exts or set()
        return {
            e.rel: (e.mtime_ns, e.size)
            for e in self.files
            if e.path.suffix.lower() in extset or e.path.suffix == ""
        }


_CACHE: dict[tuple[str, tuple[str, ...], int], RepoIndex] = {}
_LOCK = threading.Lock()
_CACHE_TTL_SEC = 3.0


def get_repo_index(root: str | Path, skip_dirs: Iterable[str], max_files: int = 20_000, *, force: bool = False) -> RepoIndex:
    root_path = Path(root).expanduser().resolve()
    frozen = frozenset(skip_dirs)
    key = (str(root_path), tuple(sorted(frozen)), max(100, int(max_files)))
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(key)
        if not force and cached is not None and now - cached.built_at <= _CACHE_TTL_SEC:
            return cached
    built = RepoIndex(root_path, frozen, max_files=max_files)
    with _LOCK:
        _CACHE[key] = built
    return built


def invalidate_repo_index(root: str | Path | None = None) -> None:
    with _LOCK:
        if root is None:
            _CACHE.clear()
            return
        try:
            prefix = str(Path(root).expanduser().resolve())
        except (OSError, RuntimeError):
            prefix = str(root)
        for key in [k for k in _CACHE if k[0] == prefix]:
            _CACHE.pop(key, None)
