"""실제 브랜치/인덱스를 건드리지 않는 Git 작업트리 체크포인트."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid
from typing import Any


REF_PREFIX = "refs/localcoder/checkpoints/"


class CheckpointError(RuntimeError):
    pass


def _run(root: Path, args: list[str], *, env: dict[str, str] | None = None, input_text: str | None = None) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )
    if proc.returncode != 0:
        raise CheckpointError((proc.stderr or proc.stdout or "git command failed").strip())
    return (proc.stdout or "").strip()


def _repo_root(root: str | Path) -> Path:
    project = Path(root).expanduser().resolve()
    top = Path(_run(project, ["rev-parse", "--show-toplevel"])).resolve()
    if top != project:
        raise CheckpointError("체크포인트는 Git 저장소 최상위 폴더에서만 사용할 수 있습니다.")
    return top


def is_git_repo(root: str | Path) -> bool:
    try:
        _repo_root(root)
        return True
    except Exception:
        return False


def create_checkpoint(root: str | Path, label: str = "") -> dict[str, Any]:
    repo = _repo_root(root)
    checkpoint_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    ref = REF_PREFIX + checkpoint_id
    head = _run(repo, ["rev-parse", "HEAD"])

    fd, index_name = tempfile.mkstemp(prefix="localcoder-index-")
    os.close(fd)
    try:
        os.unlink(index_name)  # GIT_INDEX_FILE은 없는 파일에서 시작해야 한다.
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = index_name
        _run(repo, ["read-tree", "HEAD"], env=env)
        # 실제 index는 건드리지 않고 현재 working tree + untracked(non-ignored)를 기록한다.
        _run(repo, ["add", "-A"], env=env)
        tree = _run(repo, ["write-tree"], env=env)
        message = "LocalCoder checkpoint " + checkpoint_id
        if label.strip():
            message += " · " + label.strip()[:120]
        commit = _run(repo, ["commit-tree", tree, "-p", head], input_text=message + "\n")
        _run(repo, ["update-ref", ref, commit])
    finally:
        try:
            os.unlink(index_name)
        except OSError:
            pass

    return {"id": checkpoint_id, "ref": ref, "commit": commit, "label": label.strip()[:120]}


def list_checkpoints(root: str | Path, limit: int = 30) -> list[dict[str, Any]]:
    repo = _repo_root(root)
    fmt = "%(refname:short)%09%(objectname)%09%(creatordate:iso8601)%09%(subject)"
    raw = _run(repo, ["for-each-ref", "--sort=-creatordate", f"--format={fmt}", REF_PREFIX])
    items: list[dict[str, Any]] = []
    for line in raw.splitlines():
        parts = line.split("\t", 3)
        if len(parts) < 4:
            continue
        short, commit, created, subject = parts
        checkpoint_id = short.split("/")[-1]
        label = subject.split(" · ", 1)[1] if " · " in subject else ""
        items.append({"id": checkpoint_id, "commit": commit, "created": created, "label": label})
        if len(items) >= limit:
            break
    return items


def _files_at(repo: Path, commit: str) -> set[str]:
    raw = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "-z", "--name-only", commit],
        capture_output=True,
        timeout=60,
    )
    if raw.returncode != 0:
        raise CheckpointError(raw.stderr.decode("utf-8", errors="replace"))
    return {p.decode("utf-8", errors="surrogateescape") for p in raw.stdout.split(b"\0") if p}


def _current_files(repo: Path) -> set[str]:
    raw = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z", "-c", "-o", "--exclude-standard"],
        capture_output=True,
        timeout=60,
    )
    if raw.returncode != 0:
        raise CheckpointError(raw.stderr.decode("utf-8", errors="replace"))
    return {p.decode("utf-8", errors="surrogateescape") for p in raw.stdout.split(b"\0") if p}


def rollback_checkpoint(root: str | Path, checkpoint_id: str) -> dict[str, Any]:
    repo = _repo_root(root)
    if not checkpoint_id or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_T" for ch in checkpoint_id):
        raise CheckpointError("올바르지 않은 체크포인트 ID입니다.")
    ref = REF_PREFIX + checkpoint_id
    commit = _run(repo, ["rev-parse", "--verify", ref])
    saved = _files_at(repo, commit)
    current = _current_files(repo)

    # 체크포인트 이후 만들어진 non-ignored 파일만 제거한다. .git/ignored 파일은 건드리지 않는다.
    removed = 0
    for rel in sorted(current - saved, reverse=True):
        p = (repo / rel).resolve()
        try:
            p.relative_to(repo)
        except ValueError:
            continue
        if p.is_file() or p.is_symlink():
            p.unlink(missing_ok=True)
            removed += 1

    _run(repo, ["restore", f"--source={commit}", "--worktree", "--", "."])
    # 빈 디렉터리만 정리한다.
    for d in sorted((p for p in repo.rglob("*") if p.is_dir() and ".git" not in p.parts), key=lambda x: len(x.parts), reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass
    return {"ok": True, "id": checkpoint_id, "commit": commit, "removed": removed}


def delete_checkpoint(root: str | Path, checkpoint_id: str) -> dict[str, Any]:
    repo = _repo_root(root)
    ref = REF_PREFIX + checkpoint_id
    _run(repo, ["update-ref", "-d", ref])
    return {"ok": True, "id": checkpoint_id}
