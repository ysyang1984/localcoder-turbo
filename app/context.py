"""에이전트에게 붙여 보낼 참조 컨텍스트(@파일 / @폴더 / 선택 영역)를 만든다.

속도가 우선이므로 무제한으로 넣지 않는다. 파일당·전체 상한을 두고
넘치면 잘라 낸 사실을 프롬프트에 명시한다(모델이 필요하면 read_file로 더 읽는다).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .files import UI_SKIP_DIRS, language_of, safe_join
from .tools import _is_text_candidate
from .repoindex import RepoIndex, get_repo_index


# 참조 하나당 최대 문자 수.
MAX_REF_CHARS = 24_000
# 모든 참조를 합친 최대 문자 수.
MAX_TOTAL_CHARS = 80_000
# 폴더 참조에서 나열할 최대 항목 수.
MAX_DIR_ENTRIES = 200


def _fence(path: Path) -> str:
    lang = language_of(path)
    return "" if lang == "plain" else lang


def _read_text(path: Path, limit: int) -> tuple[str, bool]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return f"[읽기 실패: {exc}]", False
    if b"\x00" in raw[:8192]:
        return "[바이너리 파일이라 본문을 넣지 않았습니다]", False
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    if text.startswith("﻿"):
        text = text[1:]
    if len(text) > limit:
        return text[:limit], True
    return text, False


# 프로필 계산에서 훑을 최대 파일 수(거대 저장소 보호).
MAX_PROFILE_FILES = 20_000


def _dir_profile(index: RepoIndex) -> tuple[str, int]:
    """이미 구축한 RepoIndex에서 언어/확장자 분포를 만든다."""
    return index.profile(), index.file_count


# 폴더 참조에 함께 넣을 대표 파일 수와 파일당 발췌 길이.
MAX_KEY_FILES = 12
KEY_FILE_CHARS = 1_600

# 저장소 성격을 가장 빨리 알려 주는 파일들.
_MANIFEST_NAMES = {
    "readme.md", "package.json", "pyproject.toml", "pom.xml", "build.gradle",
    "build.gradle.kts", "go.mod", "cargo.toml", "requirements.txt",
    "docker-compose.yml", "compose.yml", "makefile", "setup.py",
}
_ENTRY_STEMS = {"main", "app", "index", "server", "cli", "application", "__init__"}
_CODE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".java", ".go", ".rs",
    ".rb", ".cs", ".kt", ".swift", ".php", ".c", ".cpp",
}


def _pick_key_files(index: RepoIndex) -> list[Path]:
    """RepoIndex에서 문서/코드 쿼터를 지켜 대표 파일을 고른다."""
    return index.key_files(
        _MANIFEST_NAMES, _CODE_EXTS, _ENTRY_STEMS,
        max_key_files=MAX_KEY_FILES, max_depth=3,
    )


def _key_file_excerpts(index: RepoIndex, target: Path, rel_prefix: str, budget: int) -> str:
    """대표 파일들의 앞부분을 붙인다."""
    out: list[str] = []
    used = 0
    for path in _pick_key_files(index):
        if used >= budget:
            break
        body, cut = _read_text(path, min(KEY_FILE_CHARS, budget - used))
        if not body.strip():
            continue
        try:
            rel = str(path.relative_to(target)).replace("\\", "/")
        except ValueError:
            continue
        fence = _fence(path)
        head = f"--- {rel_prefix}/{rel}" + (" (앞부분만)" if cut else "") + " ---"
        block = f"{head}\n```{fence}\n{body}\n```"
        out.append(block)
        used += len(block)
    if not out:
        return ""
    return "핵심 파일 발췌:\n" + "\n\n".join(out)


def _dir_listing(index: RepoIndex, limit: int) -> tuple[str, bool]:
    """RepoIndex의 BFS 구조를 그대로 사용한다."""
    return index.listing(limit=limit, max_depth=3, files_per_dir=10)


def build(
    root: Path,
    refs: list[dict[str, Any]],
    max_total_chars: int = MAX_TOTAL_CHARS,
    max_ref_chars: int = MAX_REF_CHARS,
) -> dict[str, Any]:
    """참조 목록을 프롬프트에 넣을 텍스트 한 덩어리로 만든다.

    Dense 모델처럼 긴 prefill 비용이 큰 경우 호출자가 모델별 budget을 줄일 수 있다.
    """
    max_total_chars = max(2_000, int(max_total_chars))
    max_ref_chars = max(1_000, min(int(max_ref_chars), max_total_chars))
    if not refs:
        return {"text": "", "used": [], "chars": 0}

    blocks: list[str] = []
    used: list[dict[str, Any]] = []
    total = 0

    for ref in refs:
        if total >= max_total_chars:
            blocks.append("\n[참조 컨텍스트 상한에 도달해 나머지는 넣지 않았습니다. "
                          "필요하면 read_file 도구로 직접 읽으세요.]")
            break

        rel = str(ref.get("path") or "").strip()
        if not rel:
            continue
        try:
            target = safe_join(root, rel)
        except ValueError:
            continue
        if not target.exists():
            continue

        budget = min(max_ref_chars, max_total_chars - total)

        if target.is_dir():
            # profile/listing/key-files가 같은 폴더를 세 번 걷지 않도록 한 번만 인덱싱한다.
            index = get_repo_index(target, UI_SKIP_DIRS, MAX_PROFILE_FILES)
            profile, file_count = _dir_profile(index)
            body, cut = _dir_listing(index, MAX_DIR_ENTRIES)
            header = f"--- 폴더: {rel}/ (파일 {file_count:,}개) ---"
            block = f"{header}\n{profile}\n구조:\n{body}"
            if cut:
                block += "\n[구조 일부 생략]"
            # 구조만 주면 모델이 코드를 안 읽고 "문서 저장소"라고 요약한다.
            # 대표 파일 앞부분을 함께 붙여 성격을 바로 잡아 준다.
            excerpt_budget = max(0, min(budget, max_total_chars - total - len(block)))
            excerpts = _key_file_excerpts(index, target, rel, excerpt_budget)
            if excerpts:
                block += "\n\n" + excerpts
            block += (
                "\n[위는 구조와 대표 파일 일부일 뿐이다. 실제 동작을 설명하려면 "
                "search_code / read_file 로 더 열어 확인하라.]"
            )
            used.append({"path": rel, "kind": "dir", "truncated": cut,
                         "files": file_count})
        else:
            start = ref.get("start")
            end = ref.get("end")
            body, cut = _read_text(target, budget)
            if start and end:
                # 선택 영역 참조: 해당 줄만 잘라 보낸다.
                all_lines = body.split("\n")
                s = max(1, int(start))
                e = min(len(all_lines), int(end))
                body = "\n".join(all_lines[s - 1:e])
                header = f"--- 파일: {rel} ({s}-{e}번째 줄) ---"
                used.append({"path": rel, "kind": "selection", "start": s, "end": e,
                             "truncated": cut})
            else:
                total_lines = body.count("\n") + 1
                header = f"--- 파일: {rel} ({total_lines}줄" + (", 일부만" if cut else "") + ") ---"
                used.append({"path": rel, "kind": "file", "truncated": cut})
            fence = _fence(target)
            block = f"{header}\n```{fence}\n{body}\n```"
            if cut:
                block += "\n[길이 제한으로 잘렸습니다. 더 필요하면 read_file로 읽으세요.]"

        blocks.append(block)
        total += len(block)

    if not blocks:
        return {"text": "", "used": [], "chars": 0}

    prefix = (
        "다음은 사용자가 직접 지정한 참조 자료다. 요청을 처리할 때 우선 참고하라.\n"
        "===== 참조 시작 =====\n"
    )
    suffix = "\n===== 참조 끝 =====\n"
    text = prefix + "\n\n".join(blocks) + suffix
    if len(text) > max_total_chars:
        reserve = len(suffix) + len("\n[전체 참조 budget에 맞춰 마지막 부분을 생략했습니다.]\n")
        keep = max(0, max_total_chars - reserve)
        text = text[:keep] + "\n[전체 참조 budget에 맞춰 마지막 부분을 생략했습니다.]" + suffix
    return {"text": text, "used": used, "chars": len(text)}


def describe_ref(root: Path, rel: str) -> dict[str, Any]:
    """UI 칩에 표시할 참조 정보(존재 여부/종류/크기)를 돌려준다."""
    try:
        target = safe_join(root, rel)
    except ValueError:
        return {"path": rel, "exists": False}
    if not target.exists():
        return {"path": rel, "exists": False}
    if target.is_dir():
        return {"path": rel, "exists": True, "kind": "dir"}
    return {
        "path": rel,
        "exists": True,
        "kind": "file",
        "size": target.stat().st_size,
        "text": _is_text_candidate(target),
    }
