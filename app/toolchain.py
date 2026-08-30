"""파이썬 인터프리터/가상환경 탐지, 실행 명령 생성, Docker 정보 조회."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .procs import IS_WINDOWS, quote


# 프로젝트 안에서 가상환경으로 인정할 폴더 이름.
VENV_DIRS = (".venv", "venv", "env", ".virtualenv")

COMPOSE_NAMES = (
    "docker-compose.yml", "docker-compose.yaml",
    "compose.yml", "compose.yaml",
)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def _is_store_stub(path: str) -> bool:
    """Microsoft Store의 python 별칭은 실행하면 스토어만 열리므로 목록에서 뺀다."""
    low = os.path.normcase(path)
    if "windowsapps" not in low:
        return False
    try:
        return os.path.getsize(path) == 0
    except OSError:
        return True


def _run(argv: list[str], cwd: Path | None = None, timeout: int = 20) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return -1, ""


# ── 파이썬 인터프리터 ──────────────────────────────────────────

def venv_python(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def _venv_version(venv_dir: Path) -> str:
    """pyvenv.cfg에서 버전을 읽는다(인터프리터를 실행하지 않아 빠르다)."""
    cfg = venv_dir / "pyvenv.cfg"
    try:
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("version"):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def find_project_venvs(root: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in VENV_DIRS:
        d = root / name
        py = venv_python(d)
        if py.is_file():
            out.append({
                "path": str(py),
                "label": f"{name}",
                "kind": "venv",
                "version": _venv_version(d),
                "dir": str(d),
            })
    return out


def find_system_pythons() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    if IS_WINDOWS:
        # py 런처가 설치된 버전을 한 번에 알려 준다.
        #   -V:3.12 *        C:\...\python.exe
        code, text = _run(["py", "-0p"], timeout=10)
        if code == 0:
            for line in text.splitlines():
                m = re.match(r"\s*-?V?:?\s*([\d.]+)[^\s]*\s+\*?\s*(.+\.exe)\s*$",
                             line, re.IGNORECASE)
                if not m:
                    continue
                version, path = m.group(1), m.group(2).strip()
                if _is_store_stub(path) or not Path(path).is_file():
                    continue
                key = os.path.normcase(path)
                if key in seen:
                    continue
                seen.add(key)
                out.append({
                    "path": path,
                    "label": f"Python {version}",
                    "kind": "system",
                    "version": version,
                })

    for exe in ("python3", "python"):
        found = shutil.which(exe)
        if not found or _is_store_stub(found):
            continue
        key = os.path.normcase(found)
        if key in seen:
            continue
        seen.add(key)
        out.append({"path": found, "label": exe, "kind": "system", "version": ""})

    return out


def python_environments(root: Path, selected: str = "") -> dict[str, Any]:
    envs = find_project_venvs(root) + find_system_pythons()
    for e in envs:
        e["selected"] = bool(selected) and os.path.normcase(e["path"]) == os.path.normcase(selected)
    active = next((e for e in envs if e["selected"]), None)
    if not active and envs:
        # 프로젝트 안의 venv가 있으면 그것을 기본으로 본다.
        active = envs[0]
    return {
        "envs": envs,
        "active": active,
        "has_requirements": (root / "requirements.txt").is_file(),
        "has_pyproject": (root / "pyproject.toml").is_file(),
    }


def create_venv_command(base_python: str, venv_name: str = ".venv") -> str:
    """가상환경 생성 + pip 최신화 + requirements 설치까지 한 줄로."""
    py = quote(base_python)
    vdir = quote(venv_name)
    vpy = quote(str(Path(venv_name) / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")))
    if IS_WINDOWS:
        return (
            f"& {py} -m venv {vdir}; "
            f"if ($LASTEXITCODE -eq 0) {{ & {vpy} -m pip install --upgrade pip; "
            f"if (Test-Path requirements.txt) {{ & {vpy} -m pip install -r requirements.txt }} }}"
        )
    return (
        f"{py} -m venv {vdir} && {vpy} -m pip install --upgrade pip"
        f" && ([ -f requirements.txt ] && {vpy} -m pip install -r requirements.txt || true)"
    )


def activate_command(python_path: str) -> str:
    """터미널 세션에서 가상환경을 활성화하는 명령(없으면 빈 문자열)."""
    py = Path(python_path)
    scripts = py.parent
    if IS_WINDOWS:
        activate = scripts / "Activate.ps1"
        return f"& {quote(str(activate))}" if activate.is_file() else ""
    activate = scripts / "activate"
    return f". {quote(str(activate))}" if activate.is_file() else ""


# ── 파일 실행 ──────────────────────────────────────────────────

# 확장자별 실행 방법. python은 선택된 인터프리터를 쓴다.
RUNNERS: dict[str, str] = {
    ".py": "python",
    ".js": "node",
    ".mjs": "node",
    ".ts": "npx tsx",
    ".ps1": "powershell",
    ".sh": "bash",
    ".bat": "cmd",
    ".cmd": "cmd",
}


def can_run(rel_path: str) -> bool:
    return Path(rel_path).suffix.lower() in RUNNERS


def run_file_command(rel_path: str, python_path: str = "") -> str:
    """편집기에서 F5로 실행할 명령을 만든다(셸 경유, 표시/폴백용)."""
    ext = Path(rel_path).suffix.lower()
    target = quote(rel_path)
    runner = RUNNERS.get(ext)
    if runner is None:
        raise ValueError(f"실행 방법을 모르는 파일입니다: {rel_path}")

    if runner == "python":
        py = quote(python_path) if python_path else ("py" if IS_WINDOWS else "python3")
        return f"& {py} -u {target}" if IS_WINDOWS else f"{py} -u {target}"
    if runner == "node":
        return f"node {target}"
    if runner == "npx tsx":
        return f"npx --yes tsx {target}"
    if runner == "powershell":
        return f"& {target}" if IS_WINDOWS else f"pwsh {target}"
    if runner == "bash":
        return f"bash {target}"
    if runner == "cmd":
        return f"cmd /c {target}"
    raise ValueError(f"실행 방법을 모르는 파일입니다: {rel_path}")


def run_file_argv(rel_path: str, python_path: str = "") -> list[str] | None:
    """가능하면 셸 없이 바로 띄운다. input()이 stdin 파이프로 들어와야 하므로.

    셸 문자열이 필요한 형식(.ts / .ps1 / .bat 등)은 None.
    """
    ext = Path(rel_path).suffix.lower()
    runner = RUNNERS.get(ext)
    if runner == "python":
        if python_path:
            return [python_path, "-u", rel_path]
        if IS_WINDOWS:
            return ["py", "-3", "-u", rel_path]
        return ["python3", "-u", rel_path]
    if runner == "node":
        return ["node", rel_path]
    return None


# ── Docker ────────────────────────────────────────────────────

def _compose_argv() -> list[str] | None:
    if shutil.which("docker"):
        code, _ = _run(["docker", "compose", "version"], timeout=15)
        if code == 0:
            return ["docker", "compose"]
    if shutil.which("docker-compose"):
        return ["docker-compose"]
    return None


def find_compose_file(root: Path) -> str:
    for name in COMPOSE_NAMES:
        if (root / name).is_file():
            return name
    return ""


def docker_info(root: Path) -> dict[str, Any]:
    """Dockerfile/compose 존재 여부와, compose가 해석한 환경변수를 돌려준다.

    YAML을 직접 파싱하지 않고 `docker compose config --format json`을 쓴다.
    그래야 .env / env_file / 변수 치환이 Docker와 똑같이 해석된다.
    """
    dockerfile = (root / "Dockerfile").is_file()
    compose_file = find_compose_file(root)
    env_file = (root / ".env").is_file()

    info: dict[str, Any] = {
        "dockerfile": dockerfile,
        "compose_file": compose_file,
        "env_file": env_file,
        "docker": bool(shutil.which("docker")),
        "compose_cmd": "",
        "services": [],
        "message": "",
    }

    if not dockerfile and not compose_file:
        info["message"] = "이 폴더에는 Dockerfile도 compose 파일도 없습니다."
        return info
    if not info["docker"]:
        info["message"] = "docker 명령을 찾을 수 없습니다. Docker Desktop을 설치/실행하세요."
        return info

    compose = _compose_argv()
    if not compose_file:
        info["message"] = "Dockerfile만 있습니다. 이미지 빌드/실행만 가능합니다."
        return info
    if not compose:
        info["message"] = "docker compose를 사용할 수 없습니다."
        return info

    info["compose_cmd"] = " ".join(compose)
    code, text = _run(compose + ["config", "--format", "json"], cwd=root, timeout=40)
    if code != 0:
        info["message"] = "compose 설정을 읽지 못했습니다: " + text.strip()[:300]
        return info

    try:
        cfg = json.loads(text)
    except json.JSONDecodeError:
        info["message"] = "compose 설정 JSON을 해석하지 못했습니다."
        return info

    for name, svc in (cfg.get("services") or {}).items():
        env = svc.get("environment") or {}
        if isinstance(env, list):
            parsed = {}
            for item in env:
                k, _, v = str(item).partition("=")
                parsed[k] = v
            env = parsed
        ports = []
        for p in svc.get("ports") or []:
            if isinstance(p, dict):
                ports.append(f"{p.get('published', '')}:{p.get('target', '')}".strip(":"))
            else:
                ports.append(str(p))
        info["services"].append({
            "name": name,
            "image": svc.get("image") or "",
            "build": bool(svc.get("build")),
            "ports": ports,
            "env": {str(k): ("" if v is None else str(v)) for k, v in env.items()},
        })
    info["services"].sort(key=lambda s: s["name"])
    return info


def docker_command(action: str, root: Path, service: str = "", image: str = "") -> str:
    """UI 버튼에 대응하는 docker 명령 문자열."""
    compose = _compose_argv()
    c = " ".join(compose) if compose else "docker compose"
    svc = f" {service}" if service else ""

    if action == "up":
        return f"{c} up --build{svc}"
    if action == "up-d":
        return f"{c} up -d --build{svc}"
    if action == "down":
        return f"{c} down"
    if action == "logs":
        return f"{c} logs -f --tail=200{svc}"
    if action == "ps":
        return f"{c} ps"
    if action == "build":
        return f"{c} build{svc}"
    if action == "image-build":
        tag = image or (root.name.lower().replace(" ", "-") or "app")
        return f"docker build -t {tag} ."
    if action == "image-run":
        tag = image or (root.name.lower().replace(" ", "-") or "app")
        env = " --env-file .env" if (root / ".env").is_file() else ""
        return f"docker run --rm -it{env} {tag}"
    raise ValueError(f"알 수 없는 docker 동작: {action}")
