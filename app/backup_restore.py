"""Backup/restore mutable LocalCoder user data without copying huge model/cache files."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import time
import zipfile
from typing import Any

from .paths import APP_ROOT, DATA_ROOT, BACKUPS_ROOT

EXCLUDE_TOP = {"models", "ovcache", "cache", "logs", "updates", "worktrees", "backups"}
MAX_RESTORE_FILES = 100_000


def _version() -> str:
    try:
        return (APP_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def create_backup(destination: str | Path | None = None) -> dict[str, Any]:
    BACKUPS_ROOT.mkdir(parents=True, exist_ok=True)
    if destination:
        out = Path(destination).expanduser().resolve()
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = BACKUPS_ROOT / f"localcoder-userdata-{stamp}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    count = 0
    total = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest = {
            "format": 1,
            "version": _version(),
            "created_at": time.time(),
            "data_root": str(DATA_ROOT),
            "excluded": sorted(EXCLUDE_TOP),
        }
        zf.writestr("backup-manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        if DATA_ROOT.exists():
            for p in DATA_ROOT.rglob("*"):
                if not p.is_file():
                    continue
                rel = p.relative_to(DATA_ROOT)
                if rel.parts and rel.parts[0].lower() in EXCLUDE_TOP:
                    continue
                # Never include the backup being currently written.
                if p.resolve() in {out.resolve(), tmp.resolve()}:
                    continue
                try:
                    zf.write(p, Path("data") / rel)
                    count += 1
                    total += p.stat().st_size
                except OSError:
                    continue
    os.replace(tmp, out)
    return {"ok": True, "path": str(out), "files": count, "source_bytes": total, "version": _version()}


def _safe_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members: list[zipfile.ZipInfo] = []
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        parts = [p for p in name.split("/") if p not in {"", "."}]
        if any(p == ".." for p in parts) or (parts and ":" in parts[0]):
            raise RuntimeError(f"unsafe backup path: {info.filename}")
        members.append(info)
        if len(members) > MAX_RESTORE_FILES:
            raise RuntimeError("backup contains too many files")
    return members


def restore_backup(path: str | Path, *, confirm: bool = False) -> dict[str, Any]:
    if not confirm:
        raise RuntimeError("restore requires confirm=true")
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(src)
    stage = DATA_ROOT / ".restore-stage"
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    restored = 0
    try:
        with zipfile.ZipFile(src, "r") as zf:
            members = _safe_members(zf)
            if "backup-manifest.json" not in {i.filename for i in members}:
                raise RuntimeError("not a LocalCoder backup")
            for info in members:
                if info.is_dir() or not info.filename.startswith("data/"):
                    continue
                rel = Path(*[p for p in info.filename[5:].replace("\\", "/").split("/") if p])
                if not rel.parts or rel.parts[0].lower() in EXCLUDE_TOP:
                    continue
                target = (stage / rel).resolve()
                target.relative_to(stage.resolve())
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as r, target.open("wb") as w:
                    shutil.copyfileobj(r, w)
                restored += 1
        for p in stage.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(stage)
            dest = DATA_ROOT / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(p, dest)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"ok": True, "restored_files": restored, "path": str(src)}
