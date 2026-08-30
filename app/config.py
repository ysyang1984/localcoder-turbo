from __future__ import annotations

import os
from dataclasses import dataclass

from .models import DEFAULT_MODEL_ID, MODELS, get_spec


@dataclass(frozen=True)
class Profile:
    name: str
    temperature: float
    max_tokens: int
    max_steps: int
    tool_output_chars: int
    command_timeout: int
    max_short_edits_per_turn: int
    large_edit_chars: int


PROFILES = {
    "turbo": Profile(
        name="turbo",
        temperature=0.05,
        # max_tokens는 상한일 뿐이라 짧은 응답의 속도에는 영향이 없다.
        # 2048로는 200줄짜리 HTML을 write_file 로 쓰다가 finish_reason=length 로
        # 잘리고, 이때 OVMS는 도구 이름만 보내고 인자를 0자로 버린다.
        # (2026-08-29 실측) 그러면 매번 잘림 복구 왕복이 한 번씩 더 든다.
        max_tokens=4096,
        max_steps=18,
        tool_output_chars=12000,
        command_timeout=120,
        max_short_edits_per_turn=2,
        large_edit_chars=2000,
    ),
    "balanced": Profile(
        name="balanced",
        temperature=0.10,
        max_tokens=3072,
        max_steps=24,
        tool_output_chars=16000,
        command_timeout=180,
        max_short_edits_per_turn=3,
        large_edit_chars=3000,
    ),
    "deep": Profile(
        name="deep",
        temperature=0.10,
        max_tokens=4096,
        max_steps=32,
        tool_output_chars=20000,
        command_timeout=300,
        max_short_edits_per_turn=4,
        large_edit_chars=4000,
    ),
}


DEFAULT_BASE_URL = os.getenv("LOCALCODER_BASE_URL", "http://127.0.0.1:8000/v3")
DEFAULT_MODEL_ID = os.getenv("LOCALCODER_MODEL_ID", DEFAULT_MODEL_ID)
DEFAULT_MODEL = os.getenv(
    "LOCALCODER_MODEL",
    MODELS.get(DEFAULT_MODEL_ID, get_spec("coder")).api_name,
)
DEFAULT_PROFILE = os.getenv("LOCALCODER_PROFILE", "turbo")
DEFAULT_MODEL_MODE = os.getenv("LOCALCODER_MODEL_MODE", "auto")
