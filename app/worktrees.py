"""Git worktree 기반 Agent 격리 실행.

현재 working tree를 숨은 checkpoint commit으로 스냅샷한 뒤 detached worktree를 만들고,
Agent 변경은 그 폴더 안에만 남긴다. 사용자가 Apply를 누를 때 메인 working tree가 시작 시점과
같은지 검증한 후 final snapshot을 worktree-only restore로 반영한다. 실제 branch HEAD/index는
건드리지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import tempfile
import hashlib
import uuid
from typing import Any

from .checkpoints import create_checkpoint, delete_checkpoint, is_git_repo
from .repoindex import invalidate_repo_index
from .repo_search import invalidate_repo_search
from .worktree_review import build_review


class WorktreeError(RuntimeError):
    pass


class WorktreeConflictError(WorktreeError):
    pass


class WorktreeReviewRequiredError(WorktreeError):
    pass


@dataclass
class WorktreeRecord:
    id: str
    root: str
    path: str
    base_commit: str
    base_checkpoint_id: str
    final_commit: str = ""
    final_checkpoint_id: str = ""
    status: str = "active"
    created: str = ""
    label: str = ""
    changed_files: int = 0


def _run(root: Path, args: list[str], *, timeout: int = 90) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    if proc.returncode != 0:
        raise WorktreeError((proc.stderr or proc.stdout or "git command failed").strip())
    return (proc.stdout or "").strip()


def _tree_oid(root: Path, commit: str) -> str:
    return _run(root, ["rev-parse", f"{commit}^{{tree}}"])


def _changed_count(root: Path, base: str, final: str) -> int:
    raw = _run(root, ["diff", "--name-only", base, final])
    return len([line for line in raw.splitlines() if line.strip()])


def _deleted_paths(root: Path, base: str, final: str) -> list[str]:
    raw = _run(root, ["diff", "--name-only", "--diff-filter=D", base, final])
    return [line.strip() for line in raw.splitlines() if line.strip()]


class WorktreeManager:
    def __init__(self, storage_dir: str | Path) -> None:
        self.storage_dir = Path(storage_dir).expanduser().resolve()
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path = self.storage_dir / "registry.json"
        self.lock = threading.RLock()
        self.records: dict[str, WorktreeRecord] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        for item in raw.get("items", []) if isinstance(raw, dict) else []:
            try:
                rec = WorktreeRecord(**item)
            except (TypeError, ValueError):
                continue
            self.records[rec.id] = rec

    def _save(self) -> None:
        tmp = self.registry_path.with_suffix(".tmp")
        payload = {"version": 1, "items": [asdict(r) for r in self.records.values()]}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.registry_path)

    def _record(self, worktree_id: str) -> WorktreeRecord:
        rec = self.records.get(worktree_id)
        if rec is None:
            raise WorktreeError("Worktree 작업을 찾을 수 없습니다.")
        return rec

    def _worktree_path(self, project: Path, worktree_id: str) -> Path:
        # LocalCoder 자체 저장소를 작업할 때 runtime/worktrees가 main working tree 내부일 수 있다.
        # Git은 main working tree 안에 다른 worktree를 만들 수 없으므로 그 경우 OS temp로 우회한다.
        try:
            self.storage_dir.relative_to(project)
            inside_project = True
        except ValueError:
            inside_project = False
        if not inside_project:
            return self.storage_dir / worktree_id
        digest = hashlib.sha1(str(project).encode("utf-8", errors="replace")).hexdigest()[:10]
        base = Path(tempfile.gettempdir()) / "LocalCoderWorktrees" / digest
        base.mkdir(parents=True, exist_ok=True)
        return base / worktree_id

    def create(self, root: str | Path, label: str = "agent") -> dict[str, Any]:
        project = Path(root).expanduser().resolve()
        if not is_git_repo(project):
            raise WorktreeError("Worktree Agent는 Git 저장소 최상위 폴더에서만 사용할 수 있습니다.")
        with self.lock:
            worktree_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
            checkpoint = create_checkpoint(project, f"worktree-base:{label}")
            path = self._worktree_path(project, worktree_id)
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
            try:
                _run(project, ["worktree", "add", "--detach", str(path), checkpoint["commit"]], timeout=180)
            except Exception:
                try:
                    delete_checkpoint(project, checkpoint["id"])
                except Exception:
                    pass
                raise
            rec = WorktreeRecord(
                id=worktree_id,
                root=str(project),
                path=str(path),
                base_commit=checkpoint["commit"],
                base_checkpoint_id=checkpoint["id"],
                status="active",
                created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                label=str(label or "agent")[:120],
            )
            self.records[rec.id] = rec
            self._save()
            return self.describe(rec.id)

    def finalize(self, worktree_id: str) -> dict[str, Any]:
        with self.lock:
            rec = self._record(worktree_id)
            if rec.status not in {"active", "ready"}:
                return self.describe(worktree_id)
            path = Path(rec.path)
            if not path.exists():
                raise WorktreeError("Worktree 폴더가 사라졌습니다.")
            if not rec.final_commit:
                final_cp = create_checkpoint(path, f"worktree-final:{rec.id}")
                rec.final_commit = final_cp["commit"]
                rec.final_checkpoint_id = final_cp["id"]
            rec.changed_files = _changed_count(Path(rec.root), rec.base_commit, rec.final_commit)
            rec.status = "ready"
            self._save()
            return self.describe(rec.id)

    def describe(self, worktree_id: str) -> dict[str, Any]:
        rec = self._record(worktree_id)
        return asdict(rec)

    def list(self, root: str | Path | None = None) -> list[dict[str, Any]]:
        root_key = str(Path(root).expanduser().resolve()) if root else ""
        with self.lock:
            items = [asdict(r) for r in self.records.values() if not root_key or r.root == root_key]
        return sorted(items, key=lambda x: x.get("created", ""), reverse=True)

    def diff(self, worktree_id: str, *, max_chars: int = 120_000) -> dict[str, Any]:
        with self.lock:
            rec = self._record(worktree_id)
            if not rec.final_commit:
                self.finalize(worktree_id)
                rec = self._record(worktree_id)
            root = Path(rec.root)
            raw = _run(root, ["diff", "--stat", rec.base_commit, rec.final_commit])
            names = _run(root, ["diff", "--name-status", rec.base_commit, rec.final_commit])
            patch = _run(root, ["diff", "--no-ext-diff", "--binary", rec.base_commit, rec.final_commit], timeout=120)
            truncated = len(patch) > max_chars
            if truncated:
                patch = patch[:max_chars] + "\n... [diff truncated]\n"
            return {
                "id": rec.id, "status": rec.status, "stat": raw, "names": names,
                "patch": patch, "truncated": truncated, "changed_files": rec.changed_files,
            }

    def review(self, worktree_id: str) -> dict[str, Any]:
        with self.lock:
            rec = self._record(worktree_id)
            if not rec.final_commit:
                self.finalize(worktree_id)
                rec = self._record(worktree_id)
            review = build_review(rec.path, rec.base_commit, rec.final_commit)
            return {"id": rec.id, "status": rec.status, **review}

    def _cleanup_worktree(self, rec: WorktreeRecord) -> None:
        root = Path(rec.root)
        path = Path(rec.path)
        try:
            _run(root, ["worktree", "remove", "--force", str(path)], timeout=120)
        except Exception:
            shutil.rmtree(path, ignore_errors=True)
            try:
                _run(root, ["worktree", "prune"])
            except Exception:
                pass

    def apply(self, worktree_id: str, *, ack_risk: bool = False) -> dict[str, Any]:
        with self.lock:
            rec = self._record(worktree_id)
            if rec.status != "ready":
                self.finalize(worktree_id)
                rec = self._record(worktree_id)
            root = Path(rec.root)
            review = build_review(rec.path, rec.base_commit, rec.final_commit)
            if review.get("requires_ack") and not ack_risk:
                counts = review.get("counts") or {}
                raise WorktreeReviewRequiredError(
                    "고위험 변경 확인이 필요합니다 "
                    f"(critical {int(counts.get('critical', 0))}, high {int(counts.get('high', 0))}). "
                    "리뷰 후 다시 Apply하세요."
                )
            # 메인 폴더가 Agent 시작 이후 바뀌었는지 working tree 전체(snapshot commit)로 확인한다.
            guard = create_checkpoint(root, f"worktree-apply-guard:{rec.id}")
            try:
                if _tree_oid(root, guard["commit"]) != _tree_oid(root, rec.base_commit):
                    raise WorktreeConflictError(
                        "Worktree Agent 실행 후 메인 작업 폴더가 변경되었습니다. 변경을 먼저 정리한 뒤 다시 적용하세요."
                    )
            finally:
                try:
                    delete_checkpoint(root, guard["id"])
                except Exception:
                    pass

            # final commit의 파일 상태를 worktree에만 복원한다. 실제 git index/staging/HEAD는 유지한다.
            _run(root, ["restore", f"--source={rec.final_commit}", "--worktree", "--", "."], timeout=180)
            for rel in _deleted_paths(root, rec.base_commit, rec.final_commit):
                target = (root / rel).resolve()
                try:
                    target.relative_to(root)
                except ValueError:
                    continue
                if target.is_file() or target.is_symlink():
                    target.unlink(missing_ok=True)
            rec.status = "applied"
            self._cleanup_worktree(rec)
            if rec.final_checkpoint_id:
                try:
                    delete_checkpoint(root, rec.final_checkpoint_id)
                except Exception:
                    pass
            invalidate_repo_index(root)
            invalidate_repo_search(root)
            self._save()
            return self.describe(rec.id)

    def discard(self, worktree_id: str) -> dict[str, Any]:
        with self.lock:
            rec = self._record(worktree_id)
            if rec.status in {"applied", "discarded"}:
                return self.describe(rec.id)
            root = Path(rec.root)
            self._cleanup_worktree(rec)
            for cp_id in (rec.final_checkpoint_id, rec.base_checkpoint_id):
                if cp_id:
                    try:
                        delete_checkpoint(root, cp_id)
                    except Exception:
                        pass
            rec.status = "discarded"
            self._save()
            return self.describe(rec.id)
