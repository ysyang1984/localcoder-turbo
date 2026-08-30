"""짧은 코드 자동완성 요청을 위한 경량 추론 계층."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .client import OpenAICompatibleClient
from .files import safe_join


MAX_PREFIX_CHARS = 6000
MAX_SUFFIX_CHARS = 1800
MAX_COMPLETION_TOKENS = 128


@dataclass(frozen=True)
class CompletionRequest:
    path: str
    prefix: str
    suffix: str
    language: str = "plain"


def _trim_prefix(text: str) -> str:
    value = text or ""
    return value[-MAX_PREFIX_CHARS:]


def _trim_suffix(text: str) -> str:
    value = text or ""
    return value[:MAX_SUFFIX_CHARS]


def _clean_completion(text: str) -> str:
    value = (text or "").replace("\r\n", "\n")
    stripped = value.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3:
            value = "\n".join(lines[1:-1])
    # 모델이 안내문을 붙이면 inline completion으로 쓸 수 없다.
    for marker in ("Here is", "다음은", "완성 코드", "Explanation:"):
        if value.lstrip().startswith(marker):
            return ""
    return value.rstrip("\n")


def complete(
    root: str | Path,
    req: CompletionRequest,
    *,
    base_url: str,
    model: str,
    generation_kwargs: dict[str, Any] | None = None,
    chat_template_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """현재 커서 앞/뒤 문맥으로 짧은 continuation만 생성한다."""
    project = Path(root).expanduser().resolve()
    # 요청 경로가 작업 폴더를 벗어나지 않는지만 확인한다. 실제 디스크 읽기는 하지 않는다.
    if req.path:
        safe_join(project, req.path)

    prefix = _trim_prefix(req.prefix)
    suffix = _trim_suffix(req.suffix)
    if not prefix.strip():
        return {"text": "", "reason": "empty_prefix"}

    client = OpenAICompatibleClient(
        base_url=base_url,
        model=model,
        stream=True,
        generation_kwargs=generation_kwargs,
        timeout=45,
        idle_timeout=30,
        hard_timeout=45,
    )
    if chat_template_kwargs:
        client.chat_template_kwargs = dict(chat_template_kwargs)

    system = (
        "You are an inline code completion engine. Return ONLY the code that should be inserted "
        "at the cursor. Do not repeat existing prefix/suffix. No markdown fences, explanations, "
        "comments about the task, or tool calls. Keep the completion short and locally consistent."
    )
    user = (
        f"file: {req.path or '(buffer)'}\nlanguage: {req.language}\n"
        "<PREFIX>\n" + prefix + "\n</PREFIX>\n"
        "<CURSOR/>\n"
        "<SUFFIX>\n" + suffix + "\n</SUFFIX>"
    )
    message, meta = client.chat_stream_required(
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        tools=[],
        temperature=0.05,
        max_tokens=MAX_COMPLETION_TOKENS,
    )
    text = _clean_completion(str(message.get("content") or ""))
    return {"text": text, "meta": meta}
