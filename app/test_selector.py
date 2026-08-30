"""변경 파일을 기반으로 가장 작은 검증 명령을 고른다."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Any


def _exists(root: Path, rel: str) -> bool:
    return (root / rel).is_file()


def _python_tests(root: Path, paths: list[str]) -> list[str]:
    tests: list[str] = []
    for rel in paths:
        p = Path(rel)
        if p.suffix != ".py":
            continue
        if "tests" in p.parts or p.name.startswith("test_"):
            if (root / p).is_file() and p.as_posix() not in tests:
                tests.append(p.as_posix())
            continue
        candidates = [
            Path("tests") / ("test_" + p.name),
            p.parent / ("test_" + p.name),
        ]
        for c in candidates:
            s = c.as_posix()
            if _exists(root, s) and s not in tests:
                tests.append(s)
    if tests:
        return ["python -m pytest -q " + " ".join(f'"{t}"' if " " in t else t for t in tests[:8])]
    if any(Path(p).suffix == ".py" for p in paths):
        if (root / "pytest.ini").exists() or (root / "pyproject.toml").exists() or (root / "tests").is_dir():
            return ["python -m pytest -q"]
        return ["python -m compileall -q ."]
    return []


def _package_scripts(root: Path) -> dict[str, Any]:
    p = root / "package.json"
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
    except Exception:
        return {}


def suggest_tests(root: str | Path, changed_paths: Iterable[str]) -> list[dict[str, str]]:
    project = Path(root).expanduser().resolve()
    paths = [str(p).replace("\\", "/") for p in changed_paths if str(p).strip()]
    commands: list[tuple[str, str]] = []

    for cmd in _python_tests(project, paths):
        commands.append((cmd, "Python 변경 검증"))

    js_changed = any(Path(p).suffix.lower() in {".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte"} for p in paths)
    if js_changed:
        scripts = _package_scripts(project)
        if "test" in scripts:
            commands.append(("npm test", "JavaScript/TypeScript 테스트"))
        elif "typecheck" in scripts:
            commands.append(("npm run typecheck", "TypeScript 타입 검사"))
        elif "build" in scripts:
            commands.append(("npm run build", "프런트엔드 빌드 검증"))

    if any(Path(p).suffix.lower() in {".java", ".kt", ".kts"} for p in paths):
        if (project / "gradlew").exists() or (project / "gradlew.bat").exists():
            commands.append(("./gradlew test", "Gradle 테스트"))
        elif (project / "mvnw").exists() or (project / "pom.xml").exists():
            commands.append(("mvn test", "Maven 테스트"))
    if any(Path(p).suffix.lower() == ".cs" for p in paths) and list(project.glob("*.sln")) + list(project.glob("*.csproj")):
        commands.append(("dotnet test", ".NET 테스트"))
    if any(Path(p).suffix.lower() == ".go" for p in paths) and (project / "go.mod").exists():
        commands.append(("go test ./...", "Go 테스트"))
    if any(Path(p).suffix.lower() == ".rs" for p in paths) and (project / "Cargo.toml").exists():
        commands.append(("cargo test", "Rust 테스트"))

    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for command, reason in commands:
        if command in seen:
            continue
        seen.add(command)
        out.append({"command": command, "reason": reason})
        if len(out) >= 4:
            break
    return out
