"""줄 단위 diff 계산.

UI가 바로 그릴 수 있는 구조로 돌려준다(통합 diff 텍스트가 아니라 줄 배열).
"""

from __future__ import annotations

import difflib
from typing import Any


# 변경 줄 주위에 함께 보여 줄 문맥 줄 수.
CONTEXT_LINES = 3
# 한 파일에서 돌려줄 최대 줄 수(거대한 파일이 UI를 멈추게 하지 않도록).
MAX_DIFF_LINES = 4000


def _split(text: str | None) -> list[str]:
    if not text:
        return []
    # BOM은 diff 화면에 보일 필요가 없다(파일 내용 자체는 건드리지 않는다).
    text = text.lstrip("﻿")
    lines = text.replace("\r\n", "\n").split("\n")
    # 파일 끝 개행이 만드는 빈 줄은 세지 않는다(diff 도구들의 관례).
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def diff_lines(before: str | None, after: str | None) -> dict[str, Any]:
    """두 텍스트의 diff를 훅(hunk) 단위로 돌려준다.

    반환 줄 형식: {"t": "ctx"|"add"|"del"|"gap", "a": 원본줄번호, "b": 새줄번호, "s": 내용}
    """
    a = _split(before)
    b = _split(after)

    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    opcodes = matcher.get_opcodes()

    # 변경이 있는 블록 주위만 남긴다.
    keep: list[tuple[str, int, int, int, int]] = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            size = i2 - i1
            if size <= CONTEXT_LINES * 2:
                keep.append((tag, i1, i2, j1, j2))
            else:
                keep.append((tag, i1, i1 + CONTEXT_LINES, j1, j1 + CONTEXT_LINES))
                keep.append(("gap", i1 + CONTEXT_LINES, i2 - CONTEXT_LINES,
                             j1 + CONTEXT_LINES, j2 - CONTEXT_LINES))
                keep.append((tag, i2 - CONTEXT_LINES, i2, j2 - CONTEXT_LINES, j2))
        else:
            keep.append((tag, i1, i2, j1, j2))

    # 앞뒤로 변경이 전혀 없으면 맨 앞/뒤 문맥은 필요 없다.
    while keep and keep[0][0] in ("equal", "gap") and len(keep) > 1:
        if keep[1][0] in ("equal", "gap"):
            keep.pop(0)
        else:
            break
    while keep and keep[-1][0] in ("equal", "gap") and len(keep) > 1:
        if keep[-2][0] in ("equal", "gap"):
            keep.pop()
        else:
            break

    lines: list[dict[str, Any]] = []
    added = 0
    removed = 0
    truncated = False

    for tag, i1, i2, j1, j2 in keep:
        if len(lines) >= MAX_DIFF_LINES:
            truncated = True
            break
        if tag == "gap":
            skipped = i2 - i1
            if skipped > 0:
                lines.append({"t": "gap", "a": None, "b": None,
                              "s": f"⋯ {skipped}줄 생략"})
            continue
        if tag == "equal":
            for n in range(i2 - i1):
                lines.append({"t": "ctx", "a": i1 + n + 1, "b": j1 + n + 1, "s": a[i1 + n]})
            continue
        if tag in ("replace", "delete"):
            for n in range(i1, i2):
                lines.append({"t": "del", "a": n + 1, "b": None, "s": a[n]})
                removed += 1
        if tag in ("replace", "insert"):
            for n in range(j1, j2):
                lines.append({"t": "add", "a": None, "b": n + 1, "s": b[n]})
                added += 1

    # 한 훅이 통째로 상한을 넘길 수 있으므로 마지막에 한 번 더 확인한다.
    # (여기서 표시하지 않으면 UI가 "전부 보여 줬다"고 착각한다.)
    if len(lines) > MAX_DIFF_LINES:
        truncated = True

    return {
        "lines": lines[:MAX_DIFF_LINES],
        "added": added,
        "removed": removed,
        "truncated": truncated,
        "identical": added == 0 and removed == 0,
    }


def summarize(before: str | None, after: str | None) -> dict[str, int]:
    """줄 배열 없이 추가/삭제 줄 수만 센다(목록 표시에 쓴다)."""
    a = _split(before)
    b = _split(after)
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return {"added": added, "removed": removed}
