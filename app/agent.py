from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .client import (
    LLMCancelled,
    LLMHardTimeout,
    LLMStalledError,
    OpenAICompatibleClient,
    StreamUnsupported,
)
from .config import DEFAULT_BASE_URL, DEFAULT_MODEL, PROFILES
from .tools import RepoTools, ToolResult
from .agent_state import AgentState
from .task_intent import TaskIntent, classify_task_intent, intent_instruction

SYSTEM_PROMPT = """당신은 로컬에서 동작하는 실전 코딩 에이전트다.
목표는 사용자의 요청을 최소한의 지연과 최소한의 컨텍스트로 정확히 완료하는 것이다.

중요 규칙:
1. 레포 전체를 읽지 마라. repo_tree/search_code로 먼저 범위를 좁혀라.
2. 관련 파일의 필요한 라인만 read_file로 읽어라.
3. 파일 변경 도구의 역할을 엄격히 지켜라.
   - 기존 파일 일부 수정: replace_text
   - 3KB 이하의 작은 새 파일: create_file
   - 2KB 이상이 예상되는 새 HTML/JS/Python 등: generate_file(path, instructions)
   - 기존 파일 전체 재작성: 먼저 read_file 후 rewrite_file(path, content, reason)
   write_file은 하위 호환용 내부 도구이므로 새 호출에 사용하지 마라.
   큰 파일 본문 전체를 Tool arguments에 넣지 마라. generate_file은 일반 content 스트림을 사용한다.
3-1. 다른 파일이 참조하는 파일(CSS/JS/설정 등)을 새로 만들 때는 반드시
   먼저 참조하는 쪽을 read_file로 읽어 실제 클래스명/함수명/키를 확인한 뒤 작성하라.
   예: styles.css를 만들기 전에 그 CSS를 쓰는 HTML을 먼저 읽어 실제 class를 확인한다.
   추측으로 만든 선택자는 화면에 아무 효과가 없다.
4. 사용자가 구현/수정을 요청하면 설명만 하지 말고 실제 파일을 수정하라.
5. 수정 후 관련된 가장 작은 테스트/빌드부터 실행하라.
6. 오류가 나면 원인을 찾아 수정하고 다시 검증하라.
7. 기존 아키텍처, 코딩 스타일, 공개 API를 불필요하게 바꾸지 마라.
8. 대규모 의존성 설치나 전면 재작성은 꼭 필요한 경우가 아니면 하지 마라.
9. git diff와 git status를 활용해 변경 범위를 확인하라.
10. 최종 답변에는 변경 파일, 핵심 변경, 검증 결과, 남은 위험만 짧게 적어라.
11. 같은 파일/검색을 불필요하게 반복하지 마라.
12. 명령 출력이 길면 필요한 오류 부분만 추가로 조사하라.
13. 인터넷 정보가 필요하면 search_web을 쓰고, 답에 출처 URL을 남겨라.
14. 슬라이드/PPT 요청은 write_pptx로 작업 폴더에 .pptx를 만들어라. 설명만 하지 마라.
15. 도구가 필요한 순간에는 긴 계획/설명을 먼저 쓰지 말고 필요한 도구 호출을 즉시 반환하라.
16. 한 번에 지나치게 많은 도구를 호출하지 말고, 다음 판단에 필요한 최소 도구부터 실행하라.
17. 같은 도구와 같은 인자를 반복 호출하지 마라. 이미 받은 결과를 사용해 다음 단계로 진행하라.

도구는 프로젝트 루트 내부로 제한되어 있다.
"""


_DEFERRED_PREFIX = "[agent chunk deferred]"
# "실제로는 안 했는데 했다고 말하는" 답변을 잡아내기 위한 패턴.
_COMPLETION_CLAIM_RE = re.compile(
    r"(생성했|만들었|만들어|수정했|추가했|반영했|업데이트|적용했|작성했|고쳤|"
    r"created|updated|added|modified|generated)"
)
_FILE_MUTATION_TOOLS = {"replace_text", "create_file", "rewrite_file", "write_file", "generate_file", "write_pptx"}


_TEST_COMMAND_RE = re.compile(
    r"(?i)(pytest|unittest|npm\s+(run\s+)?test|pnpm\s+(run\s+)?test|yarn\s+test|"
    r"mvn\s+.*test|gradle\w*\s+.*test|dotnet\s+test|go\s+test|cargo\s+test|ctest)"
)



class CodingAgent:
    MAX_TRUNCATION_RECOVERY = 3
    MAX_STALL_RETRY = 1
    MAX_DUPLICATE_CALLS = 3
    MAX_LOOP_BREAKS = 2
    MAX_GENERATE_FILE_ATTEMPTS = 2
    # 대형 파일은 한 번에 8192토큰을 생성하지 않는다. Arc 140V 실측 8.4 tok/s에서
    # 8192토큰은 16분 이상 걸려 hard timeout보다 먼저 끝나지 않았다.
    # 1280토큰 단위로 끊으면 한 패스가 보통 2~3분 안에 끝나 finish_reason=length를
    # 정상적으로 관찰하고 이어쓰기 경로로 진입할 수 있다.
    FILE_GENERATION_CHUNK_TOKENS = 1280
    MAX_FILE_CONTINUATIONS = 7  # 최초 1회 + 이어쓰기 7회 = 최대 8개 청크
    MAX_FILE_GENERATION_SECONDS = 900  # 파일 하나에 최대 15분

    MAX_NOOP_NUDGES = 2
    # 이력에 남길 지난 답변 길이 상한(베껴쓰기 방지 + prefill 절감).
    MAX_HISTORY_ANSWER_CHARS = 700

    def __init__(
        self,
        root: str | Path,
        profile_name: str = "turbo",
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        event: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        stream: bool = True,
        history: list[dict[str, Any]] | None = None,
        chat_template_kwargs: dict[str, Any] | None = None,
        model_max_tokens: int | None = None,
        recovery_max_tokens: int | None = None,
        generation_kwargs: dict[str, Any] | None = None,
        plan_only: bool = False,
    ) -> None:
        if profile_name not in PROFILES:
            raise ValueError(f"알 수 없는 profile: {profile_name}")
        self.profile = PROFILES[profile_name]
        self.root = Path(root).expanduser().resolve()
        self.event = event or (lambda _: None)
        self.should_stop = should_stop or (lambda: False)
        self.plan_only = bool(plan_only)
        self.client = OpenAICompatibleClient(
            base_url=base_url,
            model=model,
            stream=stream,
            generation_kwargs=generation_kwargs,
        )
        if chat_template_kwargs:
            self.client.chat_template_kwargs = dict(chat_template_kwargs)
        self.model_max_tokens = max(256, int(model_max_tokens or self.profile.max_tokens))
        self.recovery_max_tokens = max(
            self.model_max_tokens,
            int(recovery_max_tokens or 4096),
        )
        self.tools = RepoTools(
            self.root,
            output_limit=self.profile.tool_output_chars,
            command_timeout=self.profile.command_timeout,
            event=self.event,
            should_stop=self.should_stop,
        )
        self.messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT + self._chunk_policy_prompt(),
            }
        ]
        self._history_prompts: list[str] = []
        if history:
            for msg in history:
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role")
                content = msg.get("content")
                if role not in {"user", "assistant"} or not content:
                    continue
                text = str(content)
                if role == "user":
                    self._history_prompts.append(text)
                else:
                    # 지난 답변을 통째로 넣으면 모델이 그걸 그대로 베껴 쓴다.
                    # 무엇을 했는지 알 정도만 남기고 자른다(prefill도 줄어든다).
                    if len(text) > self.MAX_HISTORY_ANSWER_CHARS:
                        text = (
                            text[: self.MAX_HISTORY_ANSWER_CHARS]
                            + "\n…(이전 답변 요약 생략)"
                        )
                self.messages.append({"role": role, "content": text})
            # 과거 답변은 "그때 그렇게 보고했다"일 뿐 현재 파일 상태가 아니다.
            # 이 경고가 없으면 모델이 예전에 "생성했습니다"라고 말한 파일이
            # 지금도 있다고 믿고 도구를 하나도 부르지 않은 채 완료 보고를 반복한다.
            self.messages.append(
                {
                    "role": "user",
                    "content": (
                        "위 내용은 이전 요청의 기록이다. 그때 만들었다거나 고쳤다고 한 파일이 "
                        "지금도 그대로 있다고 가정하지 마라. 파일은 그 뒤에 지워졌거나 바뀌었을 수 있다. "
                        "이번 요청은 반드시 도구로 현재 상태를 직접 확인한 뒤 처리하라."
                    ),
                }
            )
        self._required_args = self._tool_required_args()
        self.state = AgentState(model=model)
        self._tool_counts: dict[str, int] = {}
        self._tool_result_cache: dict[str, ToolResult] = {}
        self._mutation_result_cache: dict[str, ToolResult] = {}
        self._generate_path_attempts: dict[str, int] = {}
        self._loop_breaks = 0
        self._noop_nudges = 0
        self._run_started = 0.0

    @staticmethod
    def _normalize_prompt(text: str) -> str:
        return re.sub(r"\s+", " ", (text or "").strip().lower())

    def _is_repeat_request(self, prompt: str) -> bool:
        """같은(또는 거의 같은) 요청이 이력에 있었는지 본다."""
        current = self._normalize_prompt(prompt)
        if len(current) < 6:
            return False
        for past in self._history_prompts:
            other = self._normalize_prompt(past)
            if not other:
                continue
            if current == other or current in other or other in current:
                return True
        return False

    def _emit(self, **data: Any) -> None:
        self.event(data)

    def _emit_state(self) -> None:
        if self._run_started:
            self.state.elapsed_sec = max(0.0, time.perf_counter() - self._run_started)
        self._emit(type="agent_state", state=self.state.snapshot())

    def _emit_recovery(self, kind: str, message: str, attempt: int) -> None:
        self.state.recovery_count += 1
        self.state.last_recovery = message
        self._emit_state()
        self._emit(
            type="recovery",
            kind=kind,
            message=message,
            attempt=attempt,
            elapsed_sec=round(self.state.elapsed_sec, 2),
        )

    def _chunk_policy_prompt(self) -> str:
        """프로필에 맞는 선제적 작업 분할 규칙을 최초 요청부터 제공한다."""
        return f"""

작업 분할 규칙({self.profile.name}):
- 여러 파일을 만들거나 크게 고칠 때는 파일 단위로 순서대로 진행하라.
- generate_file/create_file/rewrite_file/write_pptx는 한 응답에 하나만 호출하고 다른 파일 변경과 섞지 마라.
- 2KB 이상이 예상되는 새 텍스트 파일은 generate_file을 사용하고, 작은 새 파일은 create_file을 사용하라. 기존 파일 전체 재작성은 rewrite_file만 사용하라.
- 짧은 replace_text는 같은 기능 범위에서 한 응답에 최대 {self.profile.max_short_edits_per_turn}개까지만 묶어라.
- old_text와 new_text 합계가 약 {self.profile.large_edit_chars}자를 넘는 replace_text는 큰 쓰기로 보고 그 호출 하나만 반환하라.
- 여러 페이지 생성처럼 대상 파일이 여러 개면 첫 파일 하나를 완료한 뒤 다음 모델 단계에서 다음 파일을 처리하라.
- 도구 호출 전에 구현 코드나 장문의 설명을 출력하지 마라. 코드 전체는 도구 인자에만 넣어라.
- 출력 한도를 늘려 한 번에 끝내려 하지 말고, 파일/기능 단위로 완료하고 검증하라.
"""

    @staticmethod
    def _parse_args(raw: Any) -> dict[str, Any]:
        """도구 인자를 항상 dict로 만든다."""
        if isinstance(raw, dict):
            return raw
        if raw is None or not str(raw).strip():
            return {}
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _tool_required_args(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for spec in self.tools.tool_specs():
            fn = spec.get("function") or {}
            params = fn.get("parameters") or {}
            out[str(fn.get("name") or "")] = {str(x) for x in (params.get("required") or [])}
        return out

    def _call_complete(self, call: dict[str, Any]) -> bool:
        """길이 제한으로 끝난 응답에서 실행 가능한 완성 Tool Call인지 판별."""
        fn = call.get("function") or {}
        name = str(fn.get("name") or "").strip()
        if not name:
            return False
        raw = fn.get("arguments")
        if isinstance(raw, dict):
            args = raw
        elif raw is None or not str(raw).strip():
            args = {}
        else:
            try:
                parsed = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return False
            if not isinstance(parsed, dict):
                return False
            args = parsed
        required = self._required_args.get(name, set())
        return required.issubset(args.keys())

    def _recovery_prompt(self, completed_tools: bool) -> str:
        progress = self.state.brief()
        if completed_tools:
            return (
                "직전 응답이 길이 제한으로 종료됐다. 이미 완료된 도구 결과는 유지하고 "
                "분석을 처음부터 반복하지 마라. 설명을 길게 쓰지 말고 현재 작업을 계속하기 위한 "
                "다음 도구 호출 하나만 우선 반환해라.\n현재 진행 상태: " + progress
            )
        return (
            "직전 응답이 길이 제한으로 잘렸다. 이전 장문의 설명을 반복하지 마라. "
            "설명을 출력하지 말고 현재 작업을 계속하기 위해 필요한 다음 도구 호출 하나만 반환해라. "
            "큰 파일 전체 쓰기보다 search/read/replace_text처럼 작은 단위로 진행해라.\n"
            "현재 진행 상태: " + progress
        )

    def _is_large_file_mutation(self, name: str, args: dict[str, Any]) -> bool:
        if name in {"create_file", "rewrite_file", "write_file", "generate_file", "write_pptx"}:
            return True
        if name != "replace_text":
            return False
        size = len(str(args.get("old_text") or "")) + len(str(args.get("new_text") or ""))
        return size > self.profile.large_edit_chars

    def _allowed_file_mutations(
        self,
        parsed: list[tuple[str, str, dict[str, Any]]],
    ) -> set[int]:
        """한 모델 턴에서 실행해도 되는 파일 변경 호출 인덱스를 반환한다.

        읽기/검색 호출은 제한하지 않는다. 큰 쓰기가 포함된 턴은 첫 파일 변경 하나만,
        짧은 replace_text만 있는 턴은 프로필 한도까지만 실행한다.
        """
        mutations = [
            idx for idx, (_, name, _args) in enumerate(parsed) if name in _FILE_MUTATION_TOOLS
        ]
        if not mutations:
            return set()
        if any(self._is_large_file_mutation(parsed[idx][1], parsed[idx][2]) for idx in mutations):
            return {mutations[0]}
        return set(mutations[: self.profile.max_short_edits_per_turn])

    @staticmethod
    def _history_tool_args(
        idx: int,
        name: str,
        args: dict[str, Any],
        allowed_mutations: set[int],
    ) -> dict[str, Any]:
        """보류한 대용량 코드가 다음 LLM 프롬프트를 다시 차지하지 않게 축약한다."""
        if name in _FILE_MUTATION_TOOLS and idx not in allowed_mutations:
            path = str(args.get("path") or "").strip()
            return {"path": path} if path else {}
        return args

    def _next_recovery_tokens(self, current: int, attempt: int) -> int:
        """첫 잘림은 범위만 축소하고, 반복될 때만 출력 한도를 단계적으로 늘린다."""
        if attempt <= 1:
            return current
        return min(self.recovery_max_tokens, max(current + 512, int(current * 1.5)))

    @staticmethod
    def _tool_signature(name: str, args: dict[str, Any]) -> str:
        try:
            arg_text = json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except TypeError:
            arg_text = repr(args)
        return f"{name}:{arg_text}"

    def _cached_result(self, signature: str, count: int) -> ToolResult | None:
        cached = self._tool_result_cache.get(signature)
        if cached is None:
            return None
        return ToolResult(
            cached.ok,
            cached.output + f"\n[agent cache] 동일 도구 호출 {count}회째라 이전 결과를 재사용했습니다.",
        )

    @staticmethod
    def _clean_generated_content(text: str) -> str:
        """모델이 실수로 붙인 Markdown 코드펜스만 제거한다."""
        value = (text or "").replace("\r\n", "\n")
        stripped = value.strip()
        if stripped.startswith("```") and stripped.endswith("```"):
            first_nl = stripped.find("\n")
            if first_nl >= 0:
                stripped = stripped[first_nl + 1:]
            if stripped.endswith("```"):
                stripped = stripped[:-3]
            value = stripped.strip("\n") + "\n"
        return value

    @staticmethod
    def _merge_generated_continuation(existing: str, continuation: str) -> str:
        """continuation이 직전 꼬리를 조금 반복해도 중복을 제거해 이어 붙인다."""
        if not existing:
            return continuation
        if not continuation:
            return existing
        max_overlap = min(2000, len(existing), len(continuation))
        for size in range(max_overlap, 15, -1):
            if existing[-size:] == continuation[:size]:
                return existing + continuation[size:]
        return existing + continuation

    def _generate_file(self, args: dict[str, Any]) -> ToolResult:
        """짧은 Tool Call 뒤 일반 content 스트림으로 새 파일 본문을 생성한다."""
        path = str(args.get("path") or "").strip()
        instructions = str(args.get("instructions") or "").strip()
        if not path or not instructions:
            return ToolResult(False, "generate_file에는 path와 instructions가 필요합니다.")
        checked = self.tools.validate_generated_file_target(path)
        if not checked.ok:
            return checked

        attempts = self._generate_path_attempts.get(path, 0)
        if attempts >= self.MAX_GENERATE_FILE_ATTEMPTS:
            return ToolResult(
                False,
                f"generate_file 재시도 한도 초과: {path}. 같은 파일 생성을 반복하지 말고 요구사항을 줄이거나 파일을 분리하세요.",
            )
        self._generate_path_attempts[path] = attempts + 1

        event_id = f"generate_file-{time.time_ns()}"
        started = time.perf_counter()
        result = ToolResult(False, "파일 생성이 완료되지 않았습니다.")
        self._emit(
            type="tool_start", tool="generate_file",
            args={"path": path, "instructions": instructions[:240]},
            tool_event_id=event_id,
        )
        self._emit(type="file_generation_start", path=path)
        total_chars = 0
        last_progress = 0

        def on_status(status: dict[str, Any]) -> None:
            self._emit(type="file_generation_status", path=path, **status)

        base_system = (
            "You generate exactly one project file. Output only raw file contents. "
            "Do not use Markdown fences, explanations, prefaces, or tool calls. "
            "The result must be complete and directly savable to disk."
        )
        accumulated = ""
        continuation_no = 0
        # recovery_max_tokens(보통 8192)는 Tool-call 복구 상한이다. 파일 생성 한 패스에
        # 그대로 사용하면 저전력 iGPU에서 finish_reason=length 전에 hard timeout이 난다.
        # generate_file은 별도의 작은 청크 상한을 사용한다.
        chunk_tokens = max(512, min(self.FILE_GENERATION_CHUNK_TOKENS, self.recovery_max_tokens))
        pass_streamed_parts: list[str] = []

        def generation_should_stop() -> bool:
            return self.should_stop() or (time.perf_counter() - started >= self.MAX_FILE_GENERATION_SECONDS)

        def on_delta(piece: str) -> None:
            nonlocal last_progress, total_chars, pass_streamed_parts
            if not piece:
                return
            pass_streamed_parts.append(piece)
            total_chars += len(piece)
            if total_chars - last_progress >= 512:
                last_progress = total_chars
                self._emit(type="file_generation_progress", path=path, chars=total_chars)

        try:
            while True:
                if time.perf_counter() - started >= self.MAX_FILE_GENERATION_SECONDS:
                    result = ToolResult(
                        False,
                        f"파일 생성 총 시간이 {self.MAX_FILE_GENERATION_SECONDS}초를 초과했습니다. "
                        "이미 생성된 부분은 디스크에 반영하지 않았습니다. 파일을 분리하거나 요구사항을 줄이세요.",
                    )
                    break
                if continuation_no == 0:
                    generation_messages = [
                        {"role": "system", "content": base_system},
                        {
                            "role": "user",
                            "content": (
                                f"Target file: {path}\n"
                                f"Requirements:\n{instructions}\n\n"
                                "Produce the complete file now. Output raw file contents only."
                            ),
                        },
                    ]
                else:
                    tail = accumulated[-4000:]
                    generation_messages = [
                        {
                            "role": "system",
                            "content": (
                                base_system
                                + " You are continuing a file whose previous output hit the token limit. "
                                  "Return only the exact continuation after the previous last character. "
                                  "Do not restart, repeat the file header, or add commentary."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (
                                f"Target file: {path}\nRequirements:\n{instructions}\n\n"
                                "Previous output ends with the text below:\n"
                                "----- TAIL -----\n"
                                f"{tail}\n"
                                "----- END TAIL -----\n"
                                "Continue immediately after the previous last character."
                            ),
                        },
                    ]

                self._emit(
                    type="file_generation_chunk_start",
                    path=path,
                    chunk=continuation_no + 1,
                    max_chunks=self.MAX_FILE_CONTINUATIONS + 1,
                    max_tokens=chunk_tokens,
                    chars=len(accumulated),
                )
                chat_fn = getattr(self.client, "chat_stream_required", None)
                if not callable(chat_fn):
                    chat_fn = self.client.chat
                pass_streamed_parts = []
                try:
                    message, meta = chat_fn(
                        messages=generation_messages,
                        tools=[],
                        temperature=self.profile.temperature,
                        max_tokens=chunk_tokens,
                        on_delta=on_delta,
                        on_status=on_status,
                        should_stop=generation_should_stop,
                    )
                except LLMCancelled:
                    if self.should_stop():
                        raise
                    if time.perf_counter() - started >= self.MAX_FILE_GENERATION_SECONDS:
                        result = ToolResult(
                            False,
                            f"파일 생성 총 시간이 {self.MAX_FILE_GENERATION_SECONDS}초를 초과했습니다. "
                            "이미 생성된 부분은 디스크에 반영하지 않았습니다. 파일을 분리하거나 요구사항을 줄이세요.",
                        )
                        break
                    raise
                except (LLMStalledError, LLMHardTimeout) as exc:
                    # 스트림 중 timeout이어도 이미 받은 본문을 버리지 않는다. 이전 구현은
                    # 이 부분을 전부 폐기해 Agent가 같은 generate_file을 처음부터 반복했다.
                    salvaged = self._clean_generated_content("".join(pass_streamed_parts))
                    if not salvaged:
                        raise
                    accumulated = self._merge_generated_continuation(accumulated, salvaged)
                    continuation_no += 1
                    self._emit(
                        type="warning",
                        message=(
                            f"{path} 생성 청크가 시간 한도에 도달했지만 "
                            f"수신한 {len(salvaged):,}자를 보존하고 {continuation_no}차 이어쓰기를 시작합니다."
                        ),
                    )
                    self._emit(
                        type="file_generation_continue",
                        path=path,
                        continuation=continuation_no,
                        chars=len(accumulated),
                        reason=type(exc).__name__,
                    )
                    if continuation_no > self.MAX_FILE_CONTINUATIONS:
                        result = ToolResult(
                            False,
                            f"파일 생성이 {self.MAX_FILE_CONTINUATIONS + 1}개 구간에서도 완료되지 않았습니다. "
                            "파일 요구사항을 줄이거나 HTML/CSS/JS를 분리하세요.",
                        )
                        break
                    continue
                if self.should_stop():
                    result = ToolResult(False, "사용자 중단으로 파일 생성을 취소했습니다.")
                    break

                part = self._clean_generated_content(str(message.get("content") or ""))
                if part:
                    accumulated = self._merge_generated_continuation(accumulated, part)

                if meta.get("finish_reason") != "length":
                    if not accumulated.strip():
                        result = ToolResult(False, "파일 생성 모델이 빈 내용을 반환했습니다.")
                    else:
                        result = self.tools.commit_generated_file(path, accumulated)
                        if result.ok:
                            self._emit(
                                type="file_generation_end",
                                path=path,
                                chars=len(accumulated),
                                continuations=continuation_no,
                                **meta,
                            )
                    break

                continuation_no += 1
                if continuation_no > self.MAX_FILE_CONTINUATIONS:
                    result = ToolResult(
                        False,
                        f"파일 생성이 {self.MAX_FILE_CONTINUATIONS + 1}개 구간에서도 완료되지 않았습니다. "
                        "파일 요구사항을 줄이거나 HTML/CSS/JS를 분리하세요.",
                    )
                    break
                self._emit(
                    type="warning",
                    message=(
                        f"{path} 생성 청크({chunk_tokens} tokens)가 토큰 한도에서 끝나 "
                        f"{continuation_no}차 이어쓰기를 시작합니다."
                    ),
                )
                self._emit(
                    type="file_generation_continue",
                    path=path,
                    continuation=continuation_no,
                    chars=len(accumulated),
                    reason="length",
                )
        except StreamUnsupported as exc:
            result = ToolResult(False, f"파일 생성에는 SSE 스트리밍이 필요합니다: {exc}")
        except (LLMCancelled, LLMStalledError, LLMHardTimeout) as exc:
            result = ToolResult(False, f"파일 생성 실패: {exc}")
        except Exception as exc:
            result = ToolResult(False, f"파일 생성 실패: {type(exc).__name__}: {exc}")
        finally:
            elapsed = time.perf_counter() - started
            self._emit(
                type="tool_end",
                tool="generate_file",
                ok=result.ok,
                output=result.output[: self.profile.tool_output_chars],
                elapsed_sec=round(elapsed, 4),
                tool_event_id=event_id,
            )
        return result

    @staticmethod
    def _generate_failure_retryable(result: ToolResult | None) -> bool:
        """generate_file 전체 재시도가 의미 있는 실패인지 판별한다.

        청크/총 시간 상한을 이미 소진한 경우 다시 처음부터 시작하면 같은 수십 분 작업을
        반복할 뿐이다. 연결 일시 오류나 빈 응답처럼 짧게 재시도할 가치가 있는 실패만 허용한다.
        """
        if result is None or result.ok:
            return False
        text = result.output or ""
        terminal_markers = (
            "파일 생성 총 시간이",
            "개 구간에서도 완료되지 않았습니다",
            "SSE 스트리밍이 필요합니다",
            "사용자 중단으로 파일 생성을 취소했습니다",
            "generate_file 재시도 한도 초과",
        )
        return not any(marker in text for marker in terminal_markers)

    def _execute_tools(
        self,
        parsed: list[tuple[str, str, dict[str, Any]]],
    ) -> tuple[list[ToolResult], bool]:
        """중복 도구 호출을 캐시/차단하고 새 호출만 실제 실행한다."""
        results: list[ToolResult | None] = [None] * len(parsed)
        pending: list[tuple[int, str, dict[str, Any], str]] = []
        loop_nudge = False
        allowed_mutations = self._allowed_file_mutations(parsed)

        for idx, (_, name, args) in enumerate(parsed):
            if name in _FILE_MUTATION_TOOLS and idx not in allowed_mutations:
                results[idx] = ToolResult(
                    False,
                    _DEFERRED_PREFIX
                    + " 큰 파일 쓰기는 한 번에 하나씩, 짧은 교체는 현재 모드의 한도만 "
                    "실행합니다. 이 변경은 실행되지 않았으므로 다음 모델 단계에서 단독으로 다시 호출하세요.",
                )
                self._emit(
                    type="warning",
                    message=f"작업 분할 · {name} 호출을 다음 단계로 보류했습니다.",
                )
                continue
            signature = self._tool_signature(name, args)
            count = self._tool_counts.get(signature, 0) + 1
            self._tool_counts[signature] = count

            if count == 1:
                pending.append((idx, name, args, signature))
                continue

            # generate_file은 첫 시도가 timeout/length 등으로 실패했을 때 동일 요청 1회는
            # 정상 복구 시도로 허용한다. 성공한 호출을 모델이 다시 요구하면 파일을 다시
            # 생성하지 않고 기존 성공 결과를 idempotent success로 되돌린다.
            if name == "generate_file":
                previous = self._mutation_result_cache.get(signature)
                if previous is not None and previous.ok:
                    results[idx] = ToolResult(
                        True,
                        previous.output + "\n[idempotent] 이미 완료된 generate_file 결과를 재사용했습니다.",
                    )
                    continue
                if previous is not None and not self._generate_failure_retryable(previous):
                    results[idx] = ToolResult(
                        False,
                        previous.output
                        + "\n[idempotent] 이 실패는 내부 청크 복구/시간 상한을 이미 소진해 처음부터 재실행하지 않습니다.",
                    )
                    self._emit(
                        type="warning",
                        message="generate_file 종결 실패 · 동일 파일 전체 재생성을 차단했습니다.",
                    )
                    continue
                if count <= self.MAX_GENERATE_FILE_ATTEMPTS:
                    pending.append((idx, name, args, signature))
                    self._emit(
                        type="warning",
                        message=f"generate_file 일시 실패 후 제한적 재시도 · {count}/{self.MAX_GENERATE_FILE_ATTEMPTS}",
                    )
                    continue

            if count >= self.MAX_DUPLICATE_CALLS:
                loop_nudge = True
                results[idx] = ToolResult(
                    False,
                    "반복 루프 차단: 같은 도구와 같은 인자를 이미 여러 번 실행했습니다. "
                    "기존 결과를 사용해 다른 다음 단계 또는 최종 답변으로 진행하세요.",
                )
                self._emit(
                    type="warning",
                    message=f"반복 Tool Call 차단 · {name} 동일 인자 {count}회",
                )
                continue

            if self.tools.is_read_only(name):
                cached = self._cached_result(signature, count)
                if cached is not None:
                    results[idx] = cached
                    self._emit(
                        type="warning",
                        message=f"동일 {name} 호출을 다시 실행하지 않고 캐시 결과를 재사용합니다.",
                    )
                    continue

            # 변경/명령 도구는 같은 인자를 두 번 실행하지 않는다.
            results[idx] = ToolResult(
                False,
                "중복 실행 차단: 이 변경/명령 도구는 같은 인자로 이미 실행했습니다. "
                "현재 파일/테스트 결과를 확인한 뒤 다음 단계로 진행하세요.",
            )
            self._emit(type="warning", message=f"중복 변경 Tool Call 차단 · {name}")

        if pending:
            mutating = any(not self.tools.is_read_only(name) for _, name, _, _ in pending)
            if mutating:
                # 파일 변경 뒤 이전 read/search 캐시는 오래된 결과일 수 있다.
                self._tool_result_cache.clear()

            # generate_file은 Tool arguments에 본문을 넣지 않고 별도 LLM content 스트림을 사용한다.
            # 일반 읽기 도구 병렬화와 섞지 않고 파일 단위로 순차 처리한다.
            if any(name == "generate_file" for _, name, _, _ in pending):
                real = []
                for _idx, name, args, _signature in pending:
                    if name == "generate_file":
                        allowed, denial = self.tools.can_execute(name)
                        if not allowed:
                            self._emit(type="tool_denied", tool=name, access_mode=self.tools.access_mode, message=denial)
                            real.append(ToolResult(False, denial))
                        else:
                            real.append(self._generate_file(args))
                    else:
                        real.append(self.tools.execute(name, args))
            else:
                real = self.tools.execute_many([(name, args) for _, name, args, _ in pending])

            for (idx, name, _args, signature), result in zip(pending, real):
                results[idx] = result
                if self.tools.is_read_only(name) and not mutating:
                    self._tool_result_cache[signature] = result
                elif name == "generate_file":
                    self._mutation_result_cache[signature] = result

        return [r if r is not None else ToolResult(False, "도구 결과 없음") for r in results], loop_nudge

    def _record_tool_state(self, name: str, args: dict[str, Any], result: ToolResult) -> None:
        detail = args.get("path") or args.get("query") or args.get("command") or ""
        if result.output.startswith(_DEFERRED_PREFIX):
            self.state.current_step = "작업 분할 · 다음 파일 대기"
            self.state.tools_executed.append(
                {"name": name, "detail": str(detail)[:200], "ok": False, "deferred": True}
            )
            self._emit_state()
            return
        self.state.current_step = f"{name} {'성공' if result.ok else '실패'}"
        self.state.tools_executed.append(
            {"name": name, "detail": str(detail)[:200], "ok": result.ok}
        )
        if result.ok:
            self.state.completed_steps.append(name)
        else:
            self.state.last_error = result.output[:300]

        path = str(args.get("path") or "").strip()
        if name == "read_file" and path:
            self.state.files_examined.add(path)
        if name in {"replace_text", "create_file", "rewrite_file", "write_file", "generate_file", "write_pptx"} and path and result.ok:
            self.state.files_modified.add(path)
        if name == "run_command":
            command = str(args.get("command") or "")
            if result.ok and _TEST_COMMAND_RE.search(command):
                self.state.tests_executed.append(command[:240])
        self._emit_state()

    def _cancelled_answer(self, steps: int) -> str:
        self.state.current_step = "사용자 중단"
        self._emit_state()
        stopped = "사용자가 작업을 중단했습니다."
        self._emit(type="agent_end", answer=stopped, steps=steps)
        return stopped

    def run(self, prompt: str, context: str = "") -> str:
        self._run_started = time.perf_counter()
        self.state.goal = prompt.strip()
        intent = classify_task_intent(prompt)
        self.state.intent = "plan" if self.plan_only else intent.value
        # PLAN은 분석 도구만 허용한다. 계획을 세우는 동안 파일/명령 실행이 발생하지 않는다.
        # 일반 요청도 프롬프트 권고에만 의존하지 않고 Tool schema + 실행 계층을 함께 잠근다.
        self.tools.set_access_mode("read_only" if self.plan_only else intent.value)
        self.state.current_step = "요청 준비"
        self.messages.append(
            {
                "role": "user",
                "content": (
                    f"프로젝트 루트: {self.root}\n"
                    + (
                        "실행 모드: PLAN. 실제 파일/명령을 변경하지 말고 현재 코드를 읽어 실행 가능한 단계별 계획만 작성하라. "
                        "각 단계에 대상 파일, 변경 요지, 검증 방법을 포함하고 마지막에 위험/확인사항을 적어라.\n"
                        if self.plan_only else intent_instruction(intent) + "\n"
                    )
                    + (context + "\n" if context else "")
                    + f"요청: {prompt}"
                ),
            }
        )
        if self._is_repeat_request(prompt):
            # 같은 요청이 또 오면 모델은 이전 답변을 거의 그대로 복사한다.
            # 실측: 동일 프롬프트 3회에 대해 세 번 모두 같은 요약이 나왔고,
            # 도구는 한 번도 호출되지 않았다.
            self.messages.append(
                {
                    "role": "user",
                    "content": (
                        "이 요청은 이전에도 받은 적이 있다. 지난 답변을 반복하지 마라. "
                        "파일은 그 뒤로 바뀌었을 수 있으니 도구로 현재 내용을 다시 확인하고, "
                        "이번에는 실제 코드를 읽어 더 구체적으로 답하라."
                    ),
                }
            )
            self._emit(type="warning", message="같은 요청 반복 · 이전 답변 재사용을 막고 재조사합니다.")

        self._emit(type="agent_start", profile=self.profile.name, root=str(self.root))
        self._emit_state()

        current_max_tokens = self.model_max_tokens
        truncation_retries = 0
        stall_retries = 0

        for step in range(1, self.profile.max_steps + 1):
            self.state.step = step
            self.state.current_step = "모델 판단"
            self._emit_state()
            if self.should_stop():
                return self._cancelled_answer(step - 1)
            self._emit(
                type="llm_start",
                step=step,
                model=self.client.model,
                max_tokens=current_max_tokens,
            )

            def on_delta(piece: str, _step: int = step) -> None:
                self._emit(type="llm_delta", step=_step, text=piece)

            def on_status(status: dict[str, Any], _step: int = step) -> None:
                self._emit(type="llm_status", step=_step, model=self.client.model, **status)

            try:
                message, meta = self.client.chat(
                    messages=self.messages,
                    tools=self.tools.tool_specs(),
                    temperature=self.profile.temperature,
                    max_tokens=current_max_tokens,
                    on_delta=on_delta,
                    on_status=on_status,
                    should_stop=self.should_stop,
                )
            except LLMCancelled as exc:
                self._emit(type="llm_abort", step=step, message=str(exc))
                return self._cancelled_answer(step - 1)
            except (LLMStalledError, LLMHardTimeout) as exc:
                self.state.last_error = str(exc)
                self.state.retry_count += 1
                self._emit_state()
                self._emit(type="llm_abort", step=step, message=str(exc))
                if stall_retries >= self.MAX_STALL_RETRY:
                    raise
                stall_retries += 1
                recovery_message = f"{exc} 동일 컨텍스트로 1회 복구 재시도합니다."
                self._emit_recovery("stall", recovery_message, stall_retries)
                self._emit(type="warning", message=recovery_message)
                continue

            stall_retries = 0
            self._emit(type="llm_end", step=step, **meta)

            truncated = meta.get("finish_reason") == "length"
            raw_calls = message.get("tool_calls") or []

            safe_calls: list[dict[str, Any]] = []
            dropped = 0
            for call in raw_calls:
                if truncated and not self._call_complete(call):
                    dropped += 1
                    continue
                safe_calls.append(call)
            if truncated:
                self.state.truncation_count += 1
                self.state.retry_count += 1
                self._emit_state()
            if truncated and dropped:
                self._emit(
                    type="warning",
                    message=(
                        f"응답이 max_tokens({current_max_tokens})에서 잘려 "
                        f"불완전한 도구 호출 {dropped}개를 실행하지 않았습니다."
                    ),
                )

            parsed: list[tuple[str, str, dict[str, Any]]] = []
            for call in safe_calls:
                fn = call.get("function") or {}
                name = str(fn.get("name") or "")
                if not name:
                    continue
                parsed.append(
                    (
                        str(call.get("id") or f"call-{step}-{len(parsed)}"),
                        name,
                        self._parse_args(fn.get("arguments")),
                    )
                )

            if parsed:
                allowed_mutations = self._allowed_file_mutations(parsed)
                assistant_message: dict[str, Any] = {
                    "role": "assistant",
                    "content": None if truncated else message.get("content"),
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(
                                    self._history_tool_args(
                                        idx, name, args, allowed_mutations
                                    ),
                                    ensure_ascii=False,
                                ),
                            },
                        }
                        for idx, (call_id, name, args) in enumerate(parsed)
                    ],
                }
                self.messages.append(assistant_message)
            elif not truncated:
                self.messages.append({"role": "assistant", "content": message.get("content")})

            if not parsed:
                answer = (message.get("content") or "").strip()
                if truncated:
                    truncation_retries += 1
                    if truncation_retries > self.MAX_TRUNCATION_RECOVERY:
                        raise RuntimeError(
                            "응답 길이 제한 복구를 3회 시도했지만 Tool Call을 완성하지 못했습니다."
                        )
                    current_max_tokens = self._next_recovery_tokens(
                        current_max_tokens, truncation_retries
                    )
                    self.messages.append({"role": "user", "content": self._recovery_prompt(False)})
                    recovery_message = (
                        "응답이 잘려 완료된 분석은 버리고 파일/기능 단위로 더 작게 재시도합니다. "
                        f"다음 출력 한도 {current_max_tokens} tokens."
                    )
                    self._emit_recovery("truncation", recovery_message, truncation_retries)
                    self._emit(type="warning", message=recovery_message)
                    continue
                # 아무것도 고치지 않고 "했습니다"라고 끝내는 것을 막는다.
                #
                # 작은 로컬 모델은 도구를 한 번도 호출하지 않은 채 "styles.css를
                # 생성했습니다" 같은 완료 보고를 지어내는 일이 잦다. 사용자에게는
                # "빠른데 반영이 안 된다"로 보인다. 실제 변경이 0건인데 답변이
                # 완료를 주장하면 한 번 되돌려 실제로 실행하게 만든다.
                if (
                    self.state.intent == TaskIntent.MUTATION.value
                    and not self.state.files_modified
                    and self._noop_nudges < self.MAX_NOOP_NUDGES
                    and _COMPLETION_CLAIM_RE.search(answer)
                ):
                    self._noop_nudges += 1
                    self.state.retry_count += 1
                    nudge = (
                        "실제로는 파일을 하나도 만들거나 고치지 않았다. "
                        "설명만 하지 말고 지금 도구를 호출해서 진짜로 작업을 수행하라. "
                        "큰 새 파일은 generate_file, 작은 새 파일은 create_file, 기존 일부 수정은 replace_text, 전체 재작성은 read_file 후 rewrite_file을 쓴다."
                    )
                    self.messages.append({"role": "user", "content": nudge})
                    self._emit_recovery("noop", nudge, self._noop_nudges)
                    self._emit(
                        type="warning",
                        message="변경 0건인데 완료로 답해 실제 실행을 요구했습니다.",
                    )
                    continue

                self.state.current_step = "완료"
                self._emit_state()
                self._emit(type="agent_end", answer=answer, steps=step)
                return answer

            self.state.current_step = "도구 실행"
            self._emit_state()
            results, loop_nudge = self._execute_tools(parsed)

            for (call_id, name, args), result in zip(parsed, results):
                self._record_tool_state(name, args, result)
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": result.as_text(),
                    }
                )

            if self.should_stop():
                return self._cancelled_answer(step)

            if loop_nudge:
                self._loop_breaks += 1
                self.state.retry_count += 1
                self._emit_state()
                self._emit_recovery(
                    "tool_loop",
                    "동일 Tool Call 반복을 감지해 기존 결과를 사용하고 다음 단계로 전환합니다.",
                    self._loop_breaks,
                )
                if self._loop_breaks > self.MAX_LOOP_BREAKS:
                    raise RuntimeError("동일 Tool Call 반복 루프가 계속되어 작업을 중단했습니다.")
                self.messages.append(
                    {
                        "role": "user",
                        "content": (
                            "반복 루프가 감지됐다. 같은 도구와 같은 인자를 다시 호출하지 마라. "
                            "이미 받은 결과를 사용해 다른 다음 단계나 최종 답변으로 진행해라.\n"
                            "현재 진행 상태: " + self.state.brief()
                        ),
                    }
                )

            if truncated:
                truncation_retries += 1
                if truncation_retries > self.MAX_TRUNCATION_RECOVERY:
                    raise RuntimeError("응답 길이 제한 복구를 3회 시도했지만 작업을 완료하지 못했습니다.")
                current_max_tokens = self._next_recovery_tokens(
                    current_max_tokens, truncation_retries
                )
                self.messages.append({"role": "user", "content": self._recovery_prompt(True)})
                recovery_message = (
                    "완료된 도구 호출은 유지하고, 잘린 나머지를 파일/기능 단위로 이어서 복구합니다. "
                    f"다음 출력 한도 {current_max_tokens} tokens."
                )
                self._emit_recovery("truncation", recovery_message, truncation_retries)
                self._emit(type="warning", message=recovery_message)
            else:
                truncation_retries = 0
                current_max_tokens = self.model_max_tokens

        final = (
            f"최대 에이전트 단계({self.profile.max_steps})에 도달했습니다. "
            "현재 변경사항을 git diff로 확인한 뒤 요청을 더 작게 나누어 실행하세요."
        )
        self.state.current_step = "단계 제한 종료"
        self._emit_state()
        self._emit(type="agent_end", answer=final, steps=self.profile.max_steps)
        return final
