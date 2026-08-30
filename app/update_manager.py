"""LocalCoder 설치/업데이트 상태 진단.

자동 업데이트를 강제하지 않는다. Git 설치본에서는 사용자가 '업데이트 확인'을
눌렀을 때만 fetch하고, 실제 pull은 clean working tree + confirm=true에서만 수행한다.
ZIP 설치본은 현재 버전/설치 방식만 표시한다.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Any

from .paths import deployment_mode, DATA_ROOT

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = PACKAGE_ROOT / "VERSION"


def _run(args: list[str], root: Path, timeout: int = 30) -> tuple[int, str]:
    try:
        p = subprocess.run(args, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def current_version() -> str:
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def status(*, check_remote: bool = False) -> dict[str, Any]:
    root = PACKAGE_ROOT
    code, inside = _run(["git", "rev-parse", "--is-inside-work-tree"], root, timeout=5)
    is_git = code == 0 and inside.strip() == "true"
    deploy_mode = deployment_mode()
    install_type = "git" if is_git else ("portable" if deploy_mode == "portable" else ("installed" if deploy_mode == "installed" else "zip"))
    result: dict[str, Any] = {
        "version": current_version(),
        "install_type": install_type,
        "git": is_git,
        "remote_checked": False,
        "update_available": False,
        "behind": 0,
        "ahead": 0,
        "dirty": False,
        "message": (("설치본 · UPDATE-LOCALCODER.ps1로 롤백 가능한 패치 업데이트" if install_type == "installed" else ("Portable · 새 ZIP으로 교체" if install_type == "portable" else "ZIP 설치본 · 새 패치 ZIP으로 업데이트")) if not is_git else "Git 설치본"),
    }
    if not is_git:
        return result
    _, dirty = _run(["git", "status", "--porcelain"], root, timeout=8)
    result["dirty"] = bool(dirty.strip())
    _, branch = _run(["git", "branch", "--show-current"], root, timeout=5)
    _, upstream = _run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], root, timeout=5)
    result["branch"] = branch.strip()
    result["upstream"] = upstream.strip()
    if check_remote and upstream.strip():
        code, fetch = _run(["git", "fetch", "--quiet"], root, timeout=60)
        result["remote_checked"] = True
        if code != 0:
            result["message"] = "원격 업데이트 확인 실패: " + fetch[-500:]
            return result
        code, counts = _run(["git", "rev-list", "--left-right", "--count", f"HEAD...{upstream.strip()}"], root, timeout=10)
        if code == 0:
            parts = counts.split()
            if len(parts) >= 2:
                result["ahead"], result["behind"] = int(parts[0]), int(parts[1])
                result["update_available"] = result["behind"] > 0
                result["message"] = f"원격 기준 ahead {result['ahead']} / behind {result['behind']}"
    return result


def apply_update(*, confirm: bool = False) -> dict[str, Any]:
    if not confirm:
        raise RuntimeError("업데이트 적용은 confirm=true가 필요합니다.")
    st = status(check_remote=True)
    if not st.get("git"):
        raise RuntimeError("ZIP 설치본은 자동 pull을 지원하지 않습니다. 새 패치 ZIP을 적용하세요.")
    if st.get("dirty"):
        raise RuntimeError("LocalCoder 설치 폴더에 미커밋 변경이 있어 자동 업데이트를 중단합니다.")
    if not st.get("upstream"):
        raise RuntimeError("upstream branch가 없습니다.")
    code, out = _run(["git", "pull", "--ff-only"], PACKAGE_ROOT, timeout=120)
    if code != 0:
        raise RuntimeError(out or "git pull 실패")
    return {"ok": True, "output": out, "status": status(check_remote=False)}
