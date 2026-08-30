"""GitHub CLI 기반 제품 연동.

네트워크/계정 작업은 gh CLI가 설치되고 인증된 경우에만 수행한다.
PR 생성은 명시적인 confirm=true가 없으면 절대 실행하지 않는다.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any


def _run(args: list[str], root: Path, timeout: int = 20) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            args,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def _git(root: Path, *args: str) -> str:
    code, out = _run(["git", *args], root)
    return out if code == 0 else ""


def _parse_github_remote(url: str) -> str:
    url = (url or "").strip()
    patterns = [
        r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$",
        r"https?://[^/]*github\.com/([^/]+/[^/]+?)(?:\.git)?$",
    ]
    for pattern in patterns:
        m = re.search(pattern, url, re.I)
        if m:
            return m.group(1).rstrip(".git")
    return ""


def status(root: str | Path) -> dict[str, Any]:
    root = Path(root).resolve()
    inside = _git(root, "rev-parse", "--is-inside-work-tree") == "true"
    branch = _git(root, "branch", "--show-current") if inside else ""
    remote = _git(root, "remote", "get-url", "origin") if inside else ""
    repo = _parse_github_remote(remote)
    gh = shutil.which("gh") or ""
    authenticated = False
    account = ""
    if gh:
        code, out = _run([gh, "auth", "status"], root, timeout=8)
        authenticated = code == 0
        if authenticated:
            code2, out2 = _run([gh, "api", "user", "--jq", ".login"], root, timeout=8)
            if code2 == 0:
                account = out2.strip()
    return {
        "git": inside,
        "branch": branch,
        "remote": remote,
        "github_repo": repo,
        "gh_installed": bool(gh),
        "gh_path": gh,
        "authenticated": authenticated,
        "account": account,
        "ready": bool(inside and repo and gh and authenticated),
    }


def pr_preview(root: str | Path) -> dict[str, Any]:
    root = Path(root).resolve()
    st = status(root)
    if not st["git"]:
        raise RuntimeError("Git 저장소가 아닙니다.")
    branch = st.get("branch") or "detached"
    diff_stat = _git(root, "diff", "--stat", "HEAD")
    changed = _git(root, "status", "--short")
    title = f"LocalCoder: {branch} changes"
    body = "## Summary\n\nLocalCoder에서 준비한 변경입니다.\n\n## Changed files\n\n```text\n" + (changed or "(clean)") + "\n```\n\n## Diff stat\n\n```text\n" + (diff_stat or "(no diff)") + "\n```\n"
    return {"title": title, "body": body, "status": st}


def create_pr(root: str | Path, *, title: str, body: str, base: str = "", confirm: bool = False) -> dict[str, Any]:
    if not confirm:
        raise RuntimeError("PR 생성은 confirm=true가 필요합니다.")
    root = Path(root).resolve()
    st = status(root)
    if not st["ready"]:
        raise RuntimeError("GitHub CLI 설치/인증 및 GitHub origin remote가 필요합니다.")
    gh = st["gh_path"]
    args = [gh, "pr", "create", "--title", title.strip() or "LocalCoder changes"]
    if base.strip():
        args += ["--base", base.strip()]
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(body)
        body_path = fh.name
    try:
        args += ["--body-file", body_path]
        code, out = _run(args, root, timeout=90)
        if code != 0:
            raise RuntimeError(out or "gh pr create 실패")
        url = next((line.strip() for line in out.splitlines() if line.strip().startswith("http")), out.strip())
        return {"ok": True, "url": url, "output": out}
    finally:
        try:
            Path(body_path).unlink(missing_ok=True)
        except OSError:
            pass
