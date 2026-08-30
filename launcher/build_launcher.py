"""런처를 단일 exe 로 빌드한다.

    python launcher/build_launcher.py

결과: LocalCoder-Launcher.exe (프로젝트 루트)
기존 app/ 코드는 전혀 건드리지 않는다. exe 는 시스템 파이썬으로
`python -m app.webui` 를 실행하는 얇은 GUI 껍데기다.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NAME = "LocalCoder-Launcher"


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller 가 없습니다:  python -m pip install pyinstaller")
        return 1

    build = HERE / "_build"
    dist = HERE / "_dist"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",
        "--windowed",             # 콘솔 창 없이 GUI 만
        "--name", NAME,
        "--distpath", str(dist),
        "--workpath", str(build),
        "--specpath", str(build),
        "--noconfirm",
        str(HERE / "localcoder_launcher.py"),
    ]
    icon = HERE / "launcher.ico"
    if icon.is_file():
        cmd[3:3] = ["--icon", str(icon)]

    print("$", " ".join(cmd), flush=True)
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        return result.returncode

    built = dist / f"{NAME}.exe"
    target = ROOT / f"{NAME}.exe"
    if built.is_file():
        shutil.copy2(built, target)
        size = target.stat().st_size / 1024 / 1024
        print(f"\n완료: {target}  ({size:.1f} MB)")
    else:
        print("빌드 산출물을 찾지 못했습니다:", built)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
