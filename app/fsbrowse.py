"""WebUI에서 작업 폴더를 탐색/선택/기억하기 위한 파일시스템 헬퍼."""

from __future__ import annotations

import json
import os
from pathlib import Path
import string
import threading
from typing import Any


MAX_ENTRIES = 400
MAX_RECENT = 14
# 폴더별로 기억할 최대 탭 수.
MAX_SESSION_TABS = 20

# 이 중 하나라도 있으면 "프로젝트 폴더"로 표시한다.
PROJECT_MARKERS = (
    ".git",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "CMakeLists.txt",
    "composer.json",
    "Gemfile",
    "AGENTS.md",
)

# Windows에서 굳이 보여줄 필요 없는 항목.
NOISE_NAMES = {
    "$recycle.bin",
    "system volume information",
    "recovery",
    "$winreagent",
    "documents and settings",
    "config.msi",
}


def list_drives() -> list[str]:
    if os.name != "nt":
        return ["/"]
    drives = []
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if os.path.exists(root):
            drives.append(root)
    return drives


def _is_noise(name: str) -> bool:
    lowered = name.lower()
    if lowered in NOISE_NAMES:
        return True
    return name.startswith("$")


def _marker_of(path: str) -> str | None:
    """폴더가 프로젝트로 보이면 근거가 된 마커 이름을 돌려준다."""
    for marker in PROJECT_MARKERS:
        if os.path.exists(os.path.join(path, marker)):
            return marker
    return None


def describe(path: Path) -> dict[str, Any]:
    text = str(path)
    marker = _marker_of(text)
    return {
        "path": text,
        "name": path.name or text,
        "marker": marker,
        "is_project": marker is not None,
        "exists": path.is_dir(),
    }


def browse(raw_path: str | None, show_hidden: bool = False) -> dict[str, Any]:
    """폴더 하나를 열어 하위 폴더 목록을 돌려준다.

    raw_path가 비어 있으면 드라이브 목록만 돌려준다(Windows 최상위).
    """
    drives = list_drives()
    raw = (raw_path or "").strip()

    if not raw or raw in ("drives", "\\", "//"):
        return {
            "path": "",
            "display": "내 PC",
            "parent": None,
            "drives": drives,
            "entries": [
                {"name": d, "path": d, "marker": None, "is_project": False}
                for d in drives
            ],
            "truncated": False,
        }

    try:
        target = Path(raw).expanduser()
        # C: 처럼 콜론만 넘어온 경우 루트로 보정.
        if os.name == "nt" and len(str(target)) == 2 and str(target)[1] == ":":
            target = Path(str(target) + "\\")
        target = target.resolve()
    except (OSError, ValueError) as exc:
        raise ValueError(f"경로를 해석할 수 없습니다: {raw} ({exc})") from exc

    if not target.exists():
        raise ValueError(f"폴더가 존재하지 않습니다: {target}")
    if not target.is_dir():
        raise ValueError(f"폴더가 아닙니다: {target}")

    entries: list[dict[str, Any]] = []
    truncated = False
    try:
        with os.scandir(target) as it:
            for entry in it:
                if len(entries) >= MAX_ENTRIES:
                    truncated = True
                    break
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if _is_noise(entry.name):
                    continue
                if not show_hidden and entry.name.startswith("."):
                    continue
                entries.append(
                    {
                        "name": entry.name,
                        "path": entry.path,
                        "marker": None,
                        "is_project": False,
                    }
                )
    except PermissionError as exc:
        raise ValueError(f"접근 권한이 없습니다: {target}") from exc

    entries.sort(key=lambda e: e["name"].lower())

    # 항목이 적을 때만 프로젝트 마커를 확인한다(대형 폴더에서의 stat 폭주 방지).
    if len(entries) <= 200:
        for entry in entries:
            marker = _marker_of(entry["path"])
            entry["marker"] = marker
            entry["is_project"] = marker is not None

    parent = str(target.parent) if target.parent != target else ""

    return {
        "path": str(target),
        "display": str(target),
        "parent": parent,
        "drives": drives,
        "entries": entries,
        "truncated": truncated,
        "self": describe(target),
    }


def validate_root(raw: str) -> Path:
    path = Path(raw).expanduser()
    if os.name == "nt" and len(str(path)) == 2 and str(path)[1] == ":":
        path = Path(str(path) + "\\")
    path = path.resolve()
    if not path.exists():
        raise ValueError(f"폴더가 존재하지 않습니다: {path}")
    if not path.is_dir():
        raise ValueError(f"폴더가 아닙니다: {path}")
    return path


class WebUIState:
    """최근 사용 폴더 등 UI 상태를 runtime 폴더에 저장한다."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, Any] = {
            "recent": [], "last_root": "", "last_profile": "",
            "last_model": "auto",
            "sessions": {}, "pythons": {},
            "server": {"ovms_port": 8000, "ui_port": 8765},
        }
        self._load()

    def _load(self) -> None:
        try:
            # utf-8-sig: 메모장이나 PowerShell이 BOM을 붙여 저장해도 읽을 수 있어야 한다.
            # (BOM 하나 때문에 저장해 둔 작업 폴더가 통째로 날아가면 안 된다.)
            raw = self.path.read_text(encoding="utf-8-sig")
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            pass
        recent = self.data.get("recent")
        if not isinstance(recent, list):
            self.data["recent"] = []

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, self.path)
        except OSError:
            pass

    @staticmethod
    def _norm(root: str) -> str:
        """저장 형태를 한 가지로 통일한다.

        Windows 드라이브 경로는 ``C:/...`` 형태로 저장해 브라우저/PowerShell이
        역슬래시/슬래시를 섞어 보내도 같은 workspace로 인식한다. 이 규칙은
        상태 파일을 다른 OS에서 검사할 때도 안정적이다.
        """
        raw = str(root or "").strip()
        if len(raw) >= 3 and raw[1] == ":" and raw[2] in "\\/":
            drive = raw[:2]
            rest = raw[2:].replace("\\", "/")
            while "//" in rest:
                rest = rest.replace("//", "/")
            return drive + rest
        try:
            return str(Path(raw))
        except (OSError, ValueError):
            return raw

    def remember(
        self,
        root: str,
        profile: str | None = None,
        model: str | None = None,
    ) -> None:
        root = self._norm(root)
        with self.lock:
            recent = [p for p in self.data.get("recent", []) if self._norm(p) != root]
            recent.insert(0, root)
            self.data["recent"] = recent[:MAX_RECENT]
            self.data["last_root"] = root
            if profile:
                self.data["last_profile"] = profile
            if model:
                self.data["last_model"] = model
            self._save()

    def forget(self, root: str) -> None:
        root = self._norm(root)
        with self.lock:
            self.data["recent"] = [
                p for p in self.data.get("recent", []) if self._norm(p) != root
            ]
            self._save()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            recent = []
            for p in self.data.get("recent", []):
                info = describe(Path(p))
                recent.append(info)
            return {
                "recent": recent,
                "last_root": self.data.get("last_root", ""),
                "last_profile": self.data.get("last_profile", ""),
                "last_model": self.data.get("last_model", "auto") or "auto",
            }

    def best_root(self, preferred: str = "") -> str:
        """복원할 작업 폴더를 고른다.

        마지막 폴더가 사라졌거나(이름 변경, 외장 드라이브 분리 등) 하면
        조용히 패키지 폴더로 떨어지지 말고 최근 목록에서 살아 있는 것을 찾는다.
        """
        with self.lock:
            candidates = [preferred, self.data.get("last_root", "")]
            candidates += list(self.data.get("recent", []))
        for candidate in candidates:
            if not candidate:
                continue
            try:
                return str(validate_root(candidate))
            except ValueError:
                continue
        return ""

    # ── 세션(열어 둔 탭) ────────────────────────────────────────
    def session_of(self, root: str) -> dict[str, Any]:
        key = self._norm(root)
        with self.lock:
            sessions = self.data.get("sessions") or {}
            s = sessions.get(key) or {}
            return {
                "tabs": [t for t in (s.get("tabs") or []) if isinstance(t, str)],
                "active": s.get("active") or "",
            }

    # ── 폴더별 파이썬 인터프리터 ────────────────────────────────
    def python_of(self, root: str) -> str:
        key = self._norm(root)
        with self.lock:
            table = self.data.get("pythons")
            return (table or {}).get(key, "") if isinstance(table, dict) else ""

    def set_model(self, model: str) -> None:
        with self.lock:
            self.data["last_model"] = model
            self._save()

    def server_settings(self) -> dict[str, int]:
        with self.lock:
            raw = self.data.get("server")
            raw = raw if isinstance(raw, dict) else {}
            try:
                ovms_port = int(raw.get("ovms_port") or 8000)
            except (TypeError, ValueError):
                ovms_port = 8000
            try:
                ui_port = int(raw.get("ui_port") or 8765)
            except (TypeError, ValueError):
                ui_port = 8765
            return {"ovms_port": ovms_port, "ui_port": ui_port}

    def set_server_settings(
        self,
        *,
        ovms_port: int | None = None,
        ui_port: int | None = None,
    ) -> dict[str, int]:
        with self.lock:
            raw = self.data.get("server")
            server = dict(raw) if isinstance(raw, dict) else {}
            if ovms_port is not None:
                server["ovms_port"] = int(ovms_port)
            if ui_port is not None:
                server["ui_port"] = int(ui_port)
            self.data["server"] = server
            self._save()
        return self.server_settings()

    def set_python(self, root: str, python_path: str) -> None:
        key = self._norm(root)
        with self.lock:
            table = self.data.get("pythons")
            if not isinstance(table, dict):
                table = {}
            if python_path:
                table[key] = python_path
            else:
                table.pop(key, None)
            self.data["pythons"] = table
            self._save()

    def save_session(self, root: str, tabs: list[str], active: str) -> None:
        key = self._norm(root)
        with self.lock:
            sessions = self.data.get("sessions")
            if not isinstance(sessions, dict):
                sessions = {}
            sessions[key] = {"tabs": tabs[:MAX_SESSION_TABS], "active": active}
            # 오래된 폴더의 세션이 무한히 쌓이지 않게 최근 폴더 것만 남긴다.
            keep = {self._norm(p) for p in self.data.get("recent", [])}
            keep.add(key)
            self.data["sessions"] = {k: v for k, v in sessions.items() if k in keep}
            self._save()
