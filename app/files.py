"""웹 UI 편집기용 파일 읽기/쓰기/트리 API.

모든 경로는 프로젝트 루트 안으로 강제 제한된다(RepoTools와 동일한 규칙).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .tools import SKIP_DIRS


# 트리/빠른 열기에서만 추가로 접는 폴더들(벤더링된 의존성 등).
# 에이전트의 검색 규칙(tools.SKIP_DIRS)은 건드리지 않는다.
UI_SKIP_DIRS = SKIP_DIRS | {
    "site-packages", "dist-packages", "vendor", "Pods", "bower_components",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".nox",
    ".gradle", ".terraform", ".turbo", ".parcel-cache", ".svelte-kit",
    ".svn", ".hg", "__pypackages__",
}


# 편집기에서 열 수 있는 최대 크기. 이보다 크면 열지 않는다.
BOM = bytes((0xEF, 0xBB, 0xBF))

MAX_EDIT_BYTES = 2 * 1024 * 1024
# 한 폴더에서 반환할 최대 항목 수.
MAX_TREE_ENTRIES = 1500
# 빠른 열기(Ctrl+P)용 인덱스 최대 파일 수.
MAX_INDEX_FILES = 8000

EXT_LANG = {
    ".py": "python", ".pyw": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript",
    ".json": "json", ".jsonc": "json", ".jsonl": "json",
    ".html": "html", ".htm": "html", ".vue": "html", ".svelte": "html", ".xml": "html",
    ".css": "css", ".scss": "css", ".sass": "css", ".less": "css",
    ".md": "markdown", ".markdown": "markdown", ".mdx": "markdown",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell",
    ".ps1": "powershell", ".psm1": "powershell", ".psd1": "powershell",
    ".bat": "shell", ".cmd": "shell",
    ".yaml": "yaml", ".yml": "yaml",
    ".toml": "toml", ".ini": "toml", ".cfg": "toml", ".conf": "toml", ".properties": "toml",
    ".java": "clike", ".kt": "clike", ".kts": "clike", ".c": "clike", ".h": "clike",
    ".cpp": "clike", ".hpp": "clike", ".cc": "clike", ".cs": "clike", ".swift": "clike",
    ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "clike",
    ".sql": "sql",
    ".gradle": "clike", ".dockerfile": "shell",
}



class FileConflictError(RuntimeError):
    """편집기를 연 뒤 디스크 파일이 바뀌어 저장 충돌이 발생했을 때."""

    def __init__(self, path: str, expected: str, current: str) -> None:
        super().__init__(f"파일이 외부에서 변경되었습니다: {path}")
        self.path = path
        self.expected = expected
        self.current = current


def _revision_from_stat(stat) -> str:
    """저장 충돌 감지용 가벼운 revision. 나노초 mtime + 크기를 사용한다."""
    return f"{int(stat.st_mtime_ns):x}-{int(stat.st_size):x}"


FILENAME_LANG = {
    "dockerfile": "shell",
    "makefile": "shell",
    "justfile": "shell",
    ".gitignore": "shell",
    ".env": "shell",
    ".env.example": "shell",
}

# 빠른 열기 인덱스에서 제외할 확장자(편집기에서 열 수 없는 것들).
BINARY_EXTS = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a", ".lib", ".pdb",
    ".pyc", ".pyo", ".pyd", ".class", ".jar", ".war",
    ".zip", ".gz", ".tar", ".bz2", ".xz", ".7z", ".rar",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tiff", ".svgz",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv", ".webm", ".flac",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".db", ".sqlite", ".sqlite3", ".mdb",
    ".safetensors", ".onnx", ".pt", ".pth", ".ckpt", ".gguf", ".npy", ".npz",
    ".binlfs_part", ".lfs_part",
}

ICON_BY_LANG = {
    "python": "PY", "javascript": "JS", "typescript": "TS", "json": "{}",
    "html": "<>", "css": "CSS", "markdown": "MD", "shell": "$_",
    "powershell": "PS", "yaml": "YML", "toml": "CFG", "clike": "C",
    "go": "GO", "rust": "RS", "ruby": "RB", "sql": "SQL",
}


def language_of(path: Path) -> str:
    name = path.name.lower()
    if name in FILENAME_LANG:
        return FILENAME_LANG[name]
    return EXT_LANG.get(path.suffix.lower(), "plain")


def safe_join(root: Path, rel: str | None) -> Path:
    """루트 기준 상대 경로를 안전하게 절대 경로로 만든다."""
    rel = (rel or "").strip().replace("\\", "/").lstrip("/")
    candidate = (root / rel).resolve() if rel else root.resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("프로젝트 폴더 밖 경로는 사용할 수 없습니다.") from exc
    return candidate


def rel_of(root: Path, path: Path) -> str:
    return str(path.relative_to(root.resolve())).replace("\\", "/")


def _looks_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(8192)
    except OSError:
        return True
    return b"\x00" in head


def list_dir(root: Path, rel: str | None) -> dict[str, Any]:
    """한 폴더의 직계 자식만 반환한다(트리는 펼칠 때마다 지연 로딩)."""
    target = safe_join(root, rel)
    if not target.is_dir():
        raise ValueError(f"폴더가 아닙니다: {rel}")

    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    truncated = False

    try:
        with os.scandir(target) as it:
            for entry in it:
                if len(dirs) + len(files) >= MAX_TREE_ENTRIES:
                    truncated = True
                    break
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if entry.name in UI_SKIP_DIRS:
                        continue
                    dirs.append(
                        {
                            "name": entry.name,
                            "path": rel_of(root, Path(entry.path)),
                            "dir": True,
                        }
                    )
                else:
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        size = 0
                    lang = language_of(Path(entry.name))
                    files.append(
                        {
                            "name": entry.name,
                            "path": rel_of(root, Path(entry.path)),
                            "dir": False,
                            "size": size,
                            "lang": lang,
                            "icon": ICON_BY_LANG.get(lang, "·"),
                        }
                    )
    except PermissionError as exc:
        raise ValueError(f"접근 권한이 없습니다: {rel}") from exc

    dirs.sort(key=lambda e: e["name"].lower())
    files.sort(key=lambda e: e["name"].lower())
    return {
        "path": rel_of(root, target) if target != root.resolve() else "",
        "entries": dirs + files,
        "truncated": truncated,
    }


def index_files(root: Path) -> dict[str, Any]:
    """Ctrl+P 빠른 열기용 평면 파일 목록.

    어차피 편집기에서 열 수 없는 바이너리는 넣지 않는다.
    """
    out: list[str] = []
    truncated = False
    root = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in UI_SKIP_DIRS]
        for name in filenames:
            if len(out) >= MAX_INDEX_FILES:
                truncated = True
                break
            if Path(name).suffix.lower() in BINARY_EXTS:
                continue
            full = Path(dirpath) / name
            try:
                out.append(rel_of(root, full))
            except ValueError:
                continue
        if truncated:
            break
    out.sort(key=str.lower)
    return {"files": out, "truncated": truncated}


def read_file(root: Path, rel: str) -> dict[str, Any]:
    path = safe_join(root, rel)
    if not path.is_file():
        raise ValueError(f"파일이 없습니다: {rel}")

    stat = path.stat()
    if stat.st_size > MAX_EDIT_BYTES:
        raise ValueError(
            f"파일이 너무 큽니다({stat.st_size / 1024 / 1024:.1f} MB). "
            f"편집기는 {MAX_EDIT_BYTES // 1024 // 1024} MB까지 엽니다."
        )
    if _looks_binary(path):
        raise ValueError("바이너리 파일은 편집기에서 열 수 없습니다.")

    raw = path.read_bytes()
    # BOM은 편집기로 넘기지 않되 저장할 때 그대로 되돌린다.
    # (PowerShell이 읽는 .ps1 등은 BOM이 있어야 한글이 깨지지 않는다.)
    bom = raw.startswith(BOM)
    if bom:
        raw = raw[len(BOM):]
    # 원본 줄바꿈도 기억했다가 저장할 때 복원한다.
    newline = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

    return {
        "path": rel_of(root, path),
        "name": path.name,
        "content": text,
        "lang": language_of(path),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "revision": _revision_from_stat(stat),
        "newline": newline,
        "bom": bom,
    }


def write_file(
    root: Path,
    rel: str,
    content: str,
    newline: str = "\n",
    bom: bool = False,
    expected_revision: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    path = safe_join(root, rel)
    if path.is_dir():
        raise ValueError(f"폴더에는 쓸 수 없습니다: {rel}")
    if path.exists() and expected_revision and not force:
        current = _revision_from_stat(path.stat())
        if current != expected_revision:
            raise FileConflictError(rel_of(root, path), expected_revision, current)
    path.parent.mkdir(parents=True, exist_ok=True)

    body = content.replace("\r\n", "\n")
    if newline == "\r\n":
        body = body.replace("\n", "\r\n")
    data = body.encode("utf-8")
    if bom:
        data = BOM + data
    path.write_bytes(data)

    stat = path.stat()
    return {
        "path": rel_of(root, path),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "revision": _revision_from_stat(stat),
    }


def stat_file(root: Path, rel: str) -> dict[str, Any]:
    path = safe_join(root, rel)
    if not path.exists():
        return {"path": rel, "exists": False}
    stat = path.stat()
    return {
        "path": rel_of(root, path),
        "exists": True,
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "revision": _revision_from_stat(stat),
    }


# ── 파일 관리(생성/이름변경/삭제/업로드) ──────────────────────────────

# 드래그&드랍으로 올릴 수 있는 파일 하나의 최대 크기.
MAX_UPLOAD_BYTES = 16 * 1024 * 1024

_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def check_name(name: str) -> str:
    """파일/폴더 이름 하나를 검증한다(경로 구분자 불가)."""
    name = (name or "").strip()
    if not name:
        raise ValueError("이름이 비어 있습니다.")
    if name in (".", ".."):
        raise ValueError("사용할 수 없는 이름입니다.")
    if "/" in name or "\\" in name:
        raise ValueError("이름에는 경로 구분자를 쓸 수 없습니다.")
    if any(ch in name for ch in '<>:"|?*') or any(ord(ch) < 32 for ch in name):
        raise ValueError('이름에 다음 문자는 쓸 수 없습니다: < > : " | ? *')
    if Path(name).stem.lower() in _WINDOWS_RESERVED:
        raise ValueError(f"Windows 예약어는 쓸 수 없습니다: {name}")
    if len(name) > 255:
        raise ValueError("이름이 너무 깁니다.")
    return name


def _require_inside(root: Path, path: Path) -> None:
    """루트 자체를 대상으로 하는 파괴적 작업을 막는다."""
    if path.resolve() == root.resolve():
        raise ValueError("프로젝트 루트 자체는 대상이 될 수 없습니다.")


def create_entry(root: Path, parent_rel: str, name: str, is_dir: bool) -> dict[str, Any]:
    """빈 파일 또는 폴더를 만든다."""
    name = check_name(name)
    parent = safe_join(root, parent_rel)
    if not parent.is_dir():
        raise ValueError(f"폴더가 아닙니다: {parent_rel}")

    target = safe_join(root, f"{parent_rel}/{name}" if parent_rel else name)
    if target.exists():
        raise ValueError(f"이미 존재합니다: {name}")

    if is_dir:
        target.mkdir(parents=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()

    return {"path": rel_of(root, target), "name": name, "dir": is_dir}


def rename_entry(root: Path, rel: str, new_rel: str) -> dict[str, Any]:
    """이름 변경 및 이동(폴더 간 드래그)을 모두 처리한다."""
    src = safe_join(root, rel)
    _require_inside(root, src)
    if not src.exists():
        raise ValueError(f"대상이 없습니다: {rel}")

    check_name(Path(new_rel.replace("\\", "/")).name)
    dst = safe_join(root, new_rel)
    _require_inside(root, dst)

    if dst == src:
        return {"path": rel_of(root, src), "name": src.name}
    # Windows는 대소문자를 구분하지 않으므로 같은 파일로의 이동을 따로 걸러낸다.
    if str(dst).lower() == str(src).lower() and dst.name != src.name:
        src.rename(dst)
        return {"path": rel_of(root, dst), "name": dst.name}
    if dst.exists():
        raise ValueError(f"이미 존재합니다: {dst.name}")
    # 폴더를 자기 자신의 하위로 옮기려는 시도를 막는다.
    if src.is_dir() and str(dst).lower().startswith(str(src).lower() + os.sep):
        raise ValueError("폴더를 자기 하위 폴더로 옮길 수 없습니다.")

    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return {"path": rel_of(root, dst), "name": dst.name}


def delete_entry(root: Path, rel: str) -> dict[str, Any]:
    """파일 또는 폴더(재귀)를 삭제한다."""
    target = safe_join(root, rel)
    _require_inside(root, target)
    if not target.exists():
        raise ValueError(f"대상이 없습니다: {rel}")

    was_dir = target.is_dir()
    if was_dir:
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"path": rel_of(root, target), "dir": was_dir}


def unique_child(root: Path, parent_rel: str, name: str) -> str:
    """같은 이름이 있으면 'name (2).ext' 처럼 번호를 붙여 충돌을 피한다."""
    name = check_name(name)
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    candidate = name
    n = 2
    while safe_join(root, f"{parent_rel}/{candidate}" if parent_rel else candidate).exists():
        candidate = f"{stem} ({n}){dot}{ext}" if dot else f"{stem} ({n})"
        n += 1
        if n > 999:
            raise ValueError("이름 충돌을 해결하지 못했습니다.")
    return candidate


def upload_file(root: Path, parent_rel: str, name: str, data: bytes) -> dict[str, Any]:
    """드래그&드랍으로 받은 파일을 프로젝트 안에 저장한다."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"파일이 너무 큽니다({len(data) / 1024 / 1024:.1f} MB). "
            f"{MAX_UPLOAD_BYTES // 1024 // 1024} MB까지 올릴 수 있습니다."
        )
    # 하위 경로가 섞여 오면(폴더 드랍) 각 구간을 따로 검증한다.
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError("이름이 비어 있습니다.")
    for part in parts:
        check_name(part)

    parent = safe_join(root, parent_rel)
    if not parent.is_dir():
        raise ValueError(f"폴더가 아닙니다: {parent_rel}")

    sub_rel = "/".join(parts[:-1])
    dest_dir_rel = f"{parent_rel}/{sub_rel}".strip("/") if sub_rel else parent_rel
    dest_dir = safe_join(root, dest_dir_rel)
    dest_dir.mkdir(parents=True, exist_ok=True)

    final_name = unique_child(root, dest_dir_rel, parts[-1])
    target = safe_join(root, f"{dest_dir_rel}/{final_name}".strip("/"))
    target.write_bytes(data)

    return {
        "path": rel_of(root, target),
        "name": final_name,
        "size": len(data),
        "lang": language_of(target),
        "text": not _looks_binary(target),
    }


def duplicate_entry(root: Path, rel: str) -> dict[str, Any]:
    """파일 또는 폴더를 같은 위치에 복제한다."""
    src = safe_join(root, rel)
    _require_inside(root, src)
    if not src.exists():
        raise ValueError(f"대상이 없습니다: {rel}")

    parent_rel = str(Path(rel.replace("\\", "/")).parent)
    parent_rel = "" if parent_rel == "." else parent_rel
    name = unique_child(root, parent_rel, src.name)
    dst = safe_join(root, f"{parent_rel}/{name}".strip("/"))

    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return {"path": rel_of(root, dst), "name": name, "dir": dst.is_dir()}
