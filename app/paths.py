"""LocalCoder deployment/runtime path policy.

Source/developer checkouts keep the legacy ``runtime`` layout for compatibility.
Installed launchers set LOCALCODER_DATA_DIR / LOCALCODER_MODELS_DIR so mutable user
state is kept outside the application directory. A ``portable.flag`` switches to a
self-contained ``data`` directory next to the program files.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_BIN_ROOT = APP_ROOT / "runtime"  # OVMS runtimes are application assets.


def _truthy(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "on"}


def _local_appdata() -> Path:
    raw = os.getenv("LOCALAPPDATA") or os.getenv("APPDATA")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "AppData" / "Local"


def deployment_mode() -> str:
    if _truthy("LOCALCODER_PORTABLE") or (APP_ROOT / "portable.flag").exists():
        return "portable"
    if os.getenv("LOCALCODER_DATA_DIR") or (APP_ROOT / "install.json").exists():
        return "installed"
    return "source"


def data_root() -> Path:
    override = str(os.getenv("LOCALCODER_DATA_DIR", "")).strip()
    if override:
        return Path(override).expanduser().resolve()
    mode = deployment_mode()
    if mode == "portable":
        return (APP_ROOT / "data").resolve()
    if mode == "installed":
        return (_local_appdata() / "LocalCoder").resolve()
    # Compatibility with existing source checkouts and patch-based upgrades.
    return (APP_ROOT / "runtime").resolve()


def models_root() -> Path:
    override = str(os.getenv("LOCALCODER_MODELS_DIR", "")).strip()
    if override:
        return Path(override).expanduser().resolve()
    return (data_root() / "models").resolve()


def ensure_user_dirs() -> dict[str, Path]:
    root = data_root()
    paths = {
        "data": root,
        "models": models_root(),
        "logs": root / "logs",
        "chats": root / "chats",
        "worktrees": root / "worktrees",
        "vector_index": root / "vector-index",
        "checkpoints": root / "checkpoints",
        "backups": root / "backups",
        "updates": root / "updates",
        "cache": root / "cache",
        "ovcache": root / "ovcache",
    }
    for p in paths.values():
        p.mkdir(parents=True, exist_ok=True)
    return paths


USER_DIRS = ensure_user_dirs()
DATA_ROOT = USER_DIRS["data"]
MODELS_ROOT = USER_DIRS["models"]
LOGS_ROOT = USER_DIRS["logs"]
CHATS_ROOT = USER_DIRS["chats"]
WORKTREES_ROOT = USER_DIRS["worktrees"]
VECTOR_INDEX_ROOT = USER_DIRS["vector_index"]
BACKUPS_ROOT = USER_DIRS["backups"]
UPDATES_ROOT = USER_DIRS["updates"]
OVCACHE_ROOT = USER_DIRS["ovcache"]
STATE_PATH = DATA_ROOT / "webui-state.json"
METRICS_PATH = DATA_ROOT / "model-metrics.json"
PRODUCT_SETTINGS_PATH = DATA_ROOT / "product-settings.json"
FIRST_RUN_PATH = DATA_ROOT / "first-run.json"
INSTALL_STATE_PATH = DATA_ROOT / "install-state.json"
WEBUI_PID_PATH = DATA_ROOT / "webui.pid"


def snapshot() -> dict[str, Any]:
    return {
        "mode": deployment_mode(),
        "app_root": str(APP_ROOT),
        "data_root": str(DATA_ROOT),
        "models_root": str(MODELS_ROOT),
        "logs_root": str(LOGS_ROOT),
        "runtime_bin_root": str(RUNTIME_BIN_ROOT),
        "portable": deployment_mode() == "portable",
        "installed": deployment_mode() == "installed",
    }
