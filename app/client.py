from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
from typing import Any, Callable


class StreamUnsupported(Exception):
    """서버가 SSE 스트리밍을 지원하지 않을 때 내부적으로 사용."""


class LLMStalledError(RuntimeError):
    """스트림이 열린 뒤 일정 시간 아무 데이터도 오지 않을 때."""


class LLMHardTimeout(RuntimeError):
    """단일 LLM 요청의 절대 실행 시간을 초과했을 때."""


class LLMCancelled(RuntimeError):
    """사용자가 실행 중인 LLM 요청을 취소했을 때."""


class OpenAICompatibleClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "unused",
        timeout: int = 90,
        stream: bool = True,
        idle_timeout: int = 90,
        hard_timeout: int = 180,
        heartbeat_interval: float = 0.5,
        generation_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        # urllib의 소켓 I/O 제한. 기존 600초 단일 대기를 없애고,
        # 스트림 watchdog의 idle/hard timeout과 함께 사용한다.
        self.timeout = max(5, int(timeout))
        self.idle_timeout = max(10, int(idle_timeout))
        self.hard_timeout = max(self.idle_timeout, int(hard_timeout))
        self.heartbeat_interval = max(0.25, float(heartbeat_interval))
        self.stream = stream
        self.chat_template_kwargs = {"enable_thinking": False}
        self.generation_kwargs = dict(generation_kwargs or {})

    # ── 프리필 예산 ────────────────────────────────────────────────
    # 첫 토큰까지 걸리는 시간은 프롬프트 길이에 비례한다. 고정 90초로
    # 재면 큰 참조를 붙였을 때 정상 동작을 오탐으로 끊는다.
    # 실측(Arc 140V, Qwen3-Coder-30B-A3B INT4):
    #   80,000자 참조 → 첫 토큰 97.4초 (≈ 820자/초)
    # 실측치의 약 1.4배 여유를 두고 600자/초로 잡는다.
    PREFILL_CHARS_PER_SEC = 600.0

    # OVMS 의 qwen3coder tool_parser 는 도구 호출 인자를 **전부 버퍼링**한다.
    # 도구 델타가 한 번 오고 나면 호출이 끝날 때까지 SSE 가 한 줄도 오지 않는다.
    # 실측: 200줄짜리 HTML 을 write_file 로 쓰게 하면 도구 델타 1개(5.3초) 뒤
    # 310초 침묵 후 완료. 즉 파일을 쓰는 동안의 침묵은 정상이며,
    # 고정 idle 90초로 재면 큰 파일 쓰기가 100% 실패한다.
    # 위 실측이 약 13 tok/s 였으므로 절반인 6 tok/s 로 보수적으로 잡는다.
    TOOL_DECODE_TOKENS_PER_SEC = 6.0
    # tools=[]인 일반 content 스트림은 도구 파서 버퍼링이 없다.
    # 절대 hard timeout 계산에만 보수적인 decode 하한을 사용하고,
    # socket idle은 기존 90초를 유지해 실제 stall을 수십 분 기다리지 않는다.
    CONTENT_DECODE_TOKENS_PER_SEC = 8.0

    def _tool_budget(self, max_tokens: int) -> float:
        """도구 호출 인자를 다 받을 때까지 기다려 줄 시간(초)."""
        return max(
            float(self.idle_timeout),
            float(self.idle_timeout) + max(0, int(max_tokens)) / self.TOOL_DECODE_TOKENS_PER_SEC,
        )

    @staticmethod
    def _prompt_chars(messages: list[dict[str, Any]]) -> int:
        total = 0
        for m in messages:
            c = m.get("content")
            if isinstance(c, str):
                total += len(c)
            elif isinstance(c, list):  # 멀티파트 content
                for part in c:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        total += len(part["text"])
            for call in m.get("tool_calls") or []:
                fn = call.get("function") or {}
                total += len(str(fn.get("arguments") or ""))
        return total

    def _content_budget(self, max_tokens: int) -> float:
        """일반 content 생성의 절대 decode 예산. socket idle 예산과는 분리한다."""
        return max(
            float(self.hard_timeout),
            max(0, int(max_tokens)) / self.CONTENT_DECODE_TOKENS_PER_SEC,
        )

    def _prefill_budget(self, messages: list[dict[str, Any]]) -> float:
        """첫 토큰을 기다려 줄 시간(초). 기본 타임아웃보다 작아지지 않는다."""
        chars = self._prompt_chars(messages)
        return max(
            float(self.timeout),
            float(self.idle_timeout),
            float(self.timeout) + chars / self.PREFILL_CHARS_PER_SEC,
        )

    def _request(self, path: str, payload: dict[str, Any]) -> urllib.request.Request:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = self._request(path, payload)
        # 비스트림은 프리필 + 전체 생성을 한 번에 기다린다.
        limit = self.hard_timeout
        msgs = payload.get("messages")
        if isinstance(msgs, list):
            limit = max(limit, self._prefill_budget(msgs) + self.hard_timeout)
        try:
            with urllib.request.urlopen(req, timeout=limit) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM HTTP {exc.code}: {detail[:4000]}") from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
            raise LLMHardTimeout(
                f"LLM 응답 제한시간({limit:.0f}초)을 초과했습니다: {self.base_url}"
            ) from exc

    def _payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
        stream: bool,
    ) -> dict[str, Any]:
        generation: dict[str, Any] = {"temperature": temperature}
        generation.update(self.generation_kwargs)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "stream": stream,
            "chat_template_kwargs": dict(self.chat_template_kwargs),
        }
        # 파일 본문 전용 생성처럼 tools=[]인 요청은 tool parser 자체를 타지 않게 한다.
        # OVMS qwen3coder parser가 큰 arguments를 끝까지 버퍼링하는 병목을 우회한다.
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        # ModelSpec의 모델별 샘플링 값을 Profile 기본값보다 우선한다.
        for key, value in generation.items():
            if value is not None:
                payload[key] = value
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    @staticmethod
    def _stream_http_is_unsupported(code: int, detail: str) -> bool:
        """명확한 스트리밍 미지원 응답만 non-stream fallback 대상으로 본다."""
        if code in (404, 405, 406, 415, 501):
            return True
        if code != 400:
            return False
        low = (detail or "").lower()
        return "stream" in low and any(token in low for token in ("unsupported", "not supported", "not_support"))

    def _nonstream_budget(
        self, messages: list[dict[str, Any]], max_tokens: int, has_tools: bool
    ) -> float:
        prefill = self._prefill_budget(messages)
        decode = self._tool_budget(max_tokens) if has_tools else self._content_budget(max_tokens)
        return max(float(self.hard_timeout), prefill + decode)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
        on_delta: Callable[[str], None] | None = None,
        on_status: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """토큰 스트리밍을 우선 시도하고, 미지원 서버에서만 일반 요청으로 폴백한다."""
        if self.stream:
            try:
                return self._chat_stream(
                    messages,
                    tools,
                    temperature,
                    max_tokens,
                    on_delta,
                    on_status,
                    should_stop,
                )
            except StreamUnsupported:
                self.stream = False
        if should_stop and should_stop():
            raise LLMCancelled("사용자가 작업을 중단했습니다.")
        if on_status:
            on_status({"phase": "waiting", "elapsed_sec": 0.0, "idle_sec": 0.0})
        return self._chat_once(
            messages, tools, temperature, max_tokens, should_stop, on_status
        )

    def chat_stream_required(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
        on_delta: Callable[[str], None] | None = None,
        on_status: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """파일 생성처럼 스트리밍이 필수인 경로. non-stream으로 조용히 폴백하지 않는다."""
        if should_stop and should_stop():
            raise LLMCancelled("사용자가 작업을 중단했습니다.")
        return self._chat_stream(
            messages,
            tools,
            temperature,
            max_tokens,
            on_delta,
            on_status,
            should_stop,
        )

    def _chat_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
        should_stop: Callable[[], bool] | None = None,
        on_status: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """비스트림 fallback도 취소/timeout 시 실제 HTTP 연결을 닫는다.

        예전 구현은 daemon thread만 포기해 UI는 취소됐지만 OVMS가 뒤에서 계속 GPU를
        사용할 수 있었다. 표준 경로는 HTTPConnection을 공유해 취소 시 socket을 닫는다.
        테스트/호환 목적으로 인스턴스에서 _post를 monkeypatch한 경우는 기존 worker를 쓴다.
        """
        payload = self._payload(messages, tools, temperature, max_tokens, stream=False)
        started = time.perf_counter()
        limit = self._nonstream_budget(messages, max_tokens, bool(tools))
        done = threading.Event()
        box: dict[str, Any] = {"conn": None}

        def worker() -> None:
            conn = None
            try:
                if should_stop is None or "_post" in self.__dict__:
                    box["data"] = self._post("/chat/completions", payload)
                    return
                parsed = urlparse(self.base_url)
                host = parsed.hostname or "127.0.0.1"
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
                conn = cls(host, port, timeout=limit)
                box["conn"] = conn
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                api_path = (parsed.path.rstrip("/") + "/chat/completions") or "/chat/completions"
                conn.request(
                    "POST", api_path, body=body,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {self.api_key}",
                    },
                )
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace")
                if resp.status >= 400:
                    raise RuntimeError(f"LLM HTTP {resp.status}: {raw[:4000]}")
                box["data"] = json.loads(raw)
            except BaseException as exc:
                box["error"] = exc
            finally:
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                done.set()

        threading.Thread(target=worker, daemon=True).start()
        last_status = 0.0

        def close_conn() -> None:
            conn = box.get("conn")
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

        while not done.wait(0.10):
            elapsed = time.perf_counter() - started
            if should_stop and should_stop():
                close_conn()
                done.wait(0.5)
                raise LLMCancelled("사용자가 작업을 중단했습니다.")
            if elapsed >= limit:
                close_conn()
                done.wait(0.5)
                raise LLMHardTimeout(f"LLM 단일 요청이 {limit:.0f}초를 초과했습니다.")
            if on_status and elapsed - last_status >= self.heartbeat_interval:
                last_status = elapsed
                try:
                    on_status({"phase": "waiting", "elapsed_sec": round(elapsed, 2), "idle_sec": round(elapsed, 2)})
                except Exception:
                    pass

        if should_stop and should_stop():
            close_conn()
            raise LLMCancelled("사용자가 작업을 중단했습니다.")
        if box.get("error") is not None:
            raise box["error"]
        data = box.get("data") or {}
        elapsed = time.perf_counter() - started
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"LLM 응답에 choices가 없습니다: {data}")
        message = choices[0].get("message") or {}
        usage = data.get("usage") or {}
        completion = usage.get("completion_tokens")
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        meta = {
            "elapsed_sec": elapsed,
            "ttft_sec": None,
            "finish_reason": choices[0].get("finish_reason"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": completion,
            "total_tokens": usage.get("total_tokens"),
            "reasoning_chars": len(reasoning) if isinstance(reasoning, str) else 0,
            "tok_per_sec": round(completion / elapsed, 2) if completion and elapsed > 0 else None,
        }
        return message, meta

    def _chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
        on_delta: Callable[[str], None] | None,
        on_status: Callable[[dict[str, Any]], None] | None,
        should_stop: Callable[[], bool] | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        payload = self._payload(messages, tools, temperature, max_tokens, stream=True)
        req = self._request("/chat/completions", payload)

        content_parts: list[str] = []
        tool_slots: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        started = time.perf_counter()
        ttft: float | None = None
        got_chunk = False
        finish_reason: str | None = None
        reasoning_chars = 0

        # 프리필 동안에는 데이터가 한 톨도 오지 않는 게 정상이다.
        # 첫 토큰이 나오기 전까지만 예산을 늘려 잡고, 그 뒤에는 원래의
        # 짧은 idle 제한으로 돌아가 진짜 멈춤을 빨리 잡는다.
        prefill_budget = self._prefill_budget(messages)
        has_tools = bool(tools)
        # 중요: tools=[]인 generate_file content 스트림에는 tool parser 버퍼링 예산을
        # 적용하면 안 된다. 이전 코드는 max_tokens=8192에서 socket read를 약 24분까지
        # 막아 Windows에서 watchdog의 resp.close()가 즉시 깨우지 못할 때 수십 분 hang이 났다.
        silence_budget = self._tool_budget(max_tokens) if has_tools else float(self.idle_timeout)
        decode_budget = self._tool_budget(max_tokens) if has_tools else self._content_budget(max_tokens)
        eff_hard_timeout = max(
            float(self.hard_timeout),
            prefill_budget + decode_budget,
        )

        state_lock = threading.Lock()
        state: dict[str, Any] = {
            "last_activity": started,
            "phase": "waiting",
            "abort": "",
            "prefilling": True,
            # 도구 호출이 시작되면 서버가 완료까지 침묵한다.
            "tool_pending": False,
        }
        done = threading.Event()
        response_box: dict[str, Any] = {"response": None}

        def touch(phase: str) -> None:
            with state_lock:
                state["last_activity"] = time.perf_counter()
                state["phase"] = phase
                # 실제 토큰이 나온 순간 프리필은 끝났다.
                if phase in ("reasoning", "content", "tool"):
                    state["prefilling"] = False
                if phase == "tool":
                    state["tool_pending"] = True
                elif phase in ("done", "content", "reasoning"):
                    state["tool_pending"] = False

        def abort(reason: str) -> None:
            with state_lock:
                if state["abort"]:
                    return
                state["abort"] = reason
                resp = response_box.get("response")
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass

        def watchdog() -> None:
            while not done.wait(self.heartbeat_interval):
                now = time.perf_counter()
                with state_lock:
                    last = float(state["last_activity"])
                    phase = str(state["phase"])
                    already_aborted = str(state["abort"])
                    prefilling = bool(state["prefilling"])
                    tool_pending = bool(state["tool_pending"])
                elapsed = now - started
                idle = now - last
                if on_status:
                    try:
                        on_status(
                            {
                                "phase": phase,
                                "elapsed_sec": round(elapsed, 2),
                                "idle_sec": round(idle, 2),
                            }
                        )
                    except Exception:
                        pass
                if already_aborted:
                    return
                if should_stop and should_stop():
                    abort("cancelled")
                    return
                if elapsed >= eff_hard_timeout:
                    abort("hard_timeout")
                    return
                if prefilling:
                    idle_limit = prefill_budget
                elif tool_pending:
                    idle_limit = silence_budget
                else:
                    idle_limit = float(self.idle_timeout)
                if idle >= idle_limit:
                    abort("idle_timeout")
                    return

        watcher = threading.Thread(target=watchdog, daemon=True)
        watcher.start()
        caught: BaseException | None = None

        try:
            # socket I/O 제한. 한 번의 read 가 최대로 막힐 수 있는 구간은
            # 프리필 또는 도구 인자 생성이다. 둘 중 큰 쪽을 덮어야
            # watchdog 이 판단하기 전에 소켓이 먼저 끊기지 않는다.
            with urllib.request.urlopen(
                req, timeout=max(prefill_budget, silence_budget)
            ) as resp:
                response_box["response"] = resp
                touch("connected")
                with state_lock:
                    pre_abort = str(state["abort"])
                if pre_abort:
                    raise OSError(f"stream aborted: {pre_abort}")

                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "event-stream" not in ctype:
                    raise StreamUnsupported()

                for raw_line in resp:
                    if should_stop and should_stop():
                        abort("cancelled")
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    touch("stream")
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        touch("done")
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue

                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    if choices[0].get("finish_reason"):
                        finish_reason = choices[0]["finish_reason"]
                    delta = choices[0].get("delta") or {}

                    # Qwen3.8/OVMS는 reasoning을 content와 별도 필드로 보낼 수 있다.
                    # 원문 reasoning은 UI에 노출하지 않고, 활동 신호/TTFT로만 사용한다.
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(reasoning, str) and reasoning:
                        got_chunk = True
                        reasoning_chars += len(reasoning)
                        if ttft is None:
                            ttft = time.perf_counter() - started
                        touch("reasoning")

                    piece = delta.get("content")
                    if piece:
                        got_chunk = True
                        if ttft is None:
                            ttft = time.perf_counter() - started
                        touch("content")
                        content_parts.append(piece)
                        if on_delta:
                            on_delta(piece)

                    for tc in delta.get("tool_calls") or []:
                        got_chunk = True
                        if ttft is None:
                            ttft = time.perf_counter() - started
                        touch("tool")
                        idx = int(tc.get("index") or 0)
                        slot = tool_slots.setdefault(
                            idx,
                            {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            },
                        )
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        name = fn.get("name")
                        if name:
                            # 서버에 따라 함수 이름을 여러 조각으로 나눠 보내거나
                            # 매 청크마다 같은 이름을 반복해 보내기도 한다.
                            current = slot["function"]["name"]
                            if not current:
                                slot["function"]["name"] = name
                            elif name != current and not current.endswith(name):
                                slot["function"]["name"] = current + name
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += fn["arguments"]
        except StreamUnsupported:
            raise
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if self._stream_http_is_unsupported(exc.code, detail):
                raise StreamUnsupported() from exc
            caught = RuntimeError(f"LLM HTTP {exc.code}: {detail[:4000]}")
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ValueError) as exc:
            caught = exc
        finally:
            done.set()
            response_box["response"] = None
            watcher.join(timeout=1.0)

        with state_lock:
            abort_reason = str(state["abort"])
            was_prefilling = bool(state["prefilling"])
            was_tool = bool(state["tool_pending"])
        # 어느 구간에서 끊겼는지 알려 줘야 사용자가 원인을 판단할 수 있다.
        if was_prefilling:
            where = f"프롬프트 {self._prompt_chars(messages):,}자 프리필 중"
            stall_limit = prefill_budget
        elif was_tool:
            where = "도구 호출 인자 생성 중(서버가 완료까지 전송하지 않음)"
            stall_limit = tool_budget
        else:
            where = "응답 생성 중"
            stall_limit = float(self.idle_timeout)
        if abort_reason == "cancelled":
            raise LLMCancelled("사용자가 작업을 중단했습니다.") from caught
        if abort_reason == "hard_timeout":
            raise LLMHardTimeout(
                f"LLM 단일 요청이 {eff_hard_timeout:.0f}초를 초과했습니다 ({where})."
            ) from caught
        if abort_reason == "idle_timeout":
            raise LLMStalledError(
                f"LLM 스트림에서 {stall_limit:.0f}초 동안 데이터가 오지 않았습니다 ({where})."
            ) from caught
        if caught is not None:
            if isinstance(caught, (TimeoutError, socket.timeout)):
                raise LLMStalledError(
                    f"LLM 스트림 I/O가 {stall_limit:.0f}초 동안 응답하지 않았습니다 ({where})."
                ) from caught
            if isinstance(caught, urllib.error.URLError):
                if isinstance(caught.reason, (TimeoutError, socket.timeout)):
                    raise LLMStalledError(
                        f"LLM 스트림 I/O가 {stall_limit:.0f}초 동안 응답하지 않았습니다 ({where})."
                    ) from caught
                raise RuntimeError(
                    f"LLM 서버 연결 실패: {self.base_url} ({caught.reason})"
                ) from caught
            raise RuntimeError(f"LLM 스트림 오류: {caught}") from caught

        # reasoning-only 스트림도 정상 스트림이다. 예전에는 여기서 폴백되어
        # 동일 요청을 non-stream으로 한 번 더 실행할 수 있었다.
        if not got_chunk:
            raise StreamUnsupported()

        elapsed = time.perf_counter() - started
        message: dict[str, Any] = {"content": "".join(content_parts) or None}
        if tool_slots:
            message["tool_calls"] = [tool_slots[i] for i in sorted(tool_slots)]

        completion = usage.get("completion_tokens")
        decode_sec = elapsed - (ttft or 0.0)
        meta = {
            "elapsed_sec": elapsed,
            "ttft_sec": round(ttft, 3) if ttft is not None else None,
            "finish_reason": finish_reason,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": completion,
            "total_tokens": usage.get("total_tokens"),
            "reasoning_chars": reasoning_chars,
            "tok_per_sec": (
                round(completion / decode_sec, 2)
                if completion and decode_sec > 0.05
                else None
            ),
        }
        return message, meta
