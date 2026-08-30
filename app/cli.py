from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .agent import CodingAgent
from .config import DEFAULT_BASE_URL, DEFAULT_MODEL, DEFAULT_PROFILE, PROFILES
from .models import MODELS, get_spec, route


_streamed = {"on": False}


def event_printer(event: dict) -> None:
    t = event.get("type")
    if t == "llm_start":
        print(f"\n[AI] step {event.get('step')} ...", flush=True)
        _streamed["on"] = False
    elif t == "llm_delta":
        # 토큰이 도착하는 즉시 그대로 흘려보낸다.
        if not _streamed["on"]:
            print()
            _streamed["on"] = True
        sys.stdout.write(event.get("text") or "")
        sys.stdout.flush()
    elif t == "llm_end":
        if _streamed["on"]:
            print()
        elapsed = event.get("elapsed_sec")
        parts = []
        if event.get("ttft_sec") is not None:
            parts.append(f"TTFT {event['ttft_sec']:.2f}s")
        if event.get("completion_tokens"):
            parts.append(f"{event['completion_tokens']} tok")
        if event.get("tok_per_sec"):
            parts.append(f"{event['tok_per_sec']:.1f} tok/s")
        suffix = (" · " + " · ".join(parts)) if parts else ""
        print(f"[AI] {elapsed:.2f}s{suffix}" if elapsed else "[AI] done", flush=True)
    elif t == "tool_start":
        print(f"[TOOL] {event.get('tool')} {event.get('args')}", flush=True)
    elif t == "tool_end":
        mark = "OK" if event.get("ok") else "FAIL"
        preview = str(event.get("output") or "").replace("\n", " ")[:180]
        print(f"[{mark}] {event.get('tool')}: {preview}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="GalaxyBook LocalCoder Turbo CLI")
    p.add_argument("--root", default=".", help="프로젝트 루트")
    p.add_argument("--profile", choices=sorted(PROFILES), default=DEFAULT_PROFILE)
    p.add_argument("--base-url", default=DEFAULT_BASE_URL)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument(
        "--model-id",
        choices=["auto", *sorted(MODELS)],
        default="auto",
        help="auto면 요청을 보고 Coder/Qwen3.8을 고른다",
    )
    p.add_argument("-p", "--prompt", help="한 번 실행 후 종료")
    return p


def main() -> int:
    args = build_parser().parse_args()
    root = Path(args.root).expanduser().resolve()
    model_name = args.model
    model_id = args.model_id
    try:
        spec = get_spec(model_id) if model_id in MODELS else None
        if spec is not None:
            model_name = spec.api_name
        agent = CodingAgent(
            root=root,
            profile_name=args.profile,
            base_url=args.base_url,
            model=model_name,
            event=event_printer,
            chat_template_kwargs=(spec.chat_template_kwargs if spec else None),
            model_max_tokens=(spec.max_tokens if spec else None),
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    print("=" * 72)
    print("GalaxyBook LocalCoder Turbo")
    print(f"Project : {root}")
    print(f"Profile : {args.profile}")
    print(f"Model   : {model_name}  (mode={model_id})")
    print("종료: /exit   새 세션: /reset")
    print("=" * 72)

    def execute(prompt: str) -> None:
        nonlocal agent, model_name
        try:
            if model_id == "auto":
                picked = route(prompt, "auto")
                spec = get_spec(picked["id"])
                if spec.api_name != model_name:
                    print(f"[MODEL] {picked['reason']} → {spec.label}", flush=True)
                    model_name = spec.api_name
                    agent.client.model = spec.api_name
                    agent.client.chat_template_kwargs = dict(spec.chat_template_kwargs)
                    agent.model_max_tokens = spec.max_tokens or agent.profile.max_tokens
            answer = agent.run(prompt)
            # 스트리밍으로 이미 화면에 나온 내용을 두 번 찍지 않는다.
            if not _streamed["on"]:
                print("\n" + "=" * 12 + " RESULT " + "=" * 12)
                print(answer)
        except KeyboardInterrupt:
            print("\n중단됨")
        except Exception as exc:
            print(f"\n[ERROR] {type(exc).__name__}: {exc}")

    if args.prompt:
        execute(args.prompt)
        return 0

    while True:
        try:
            prompt = input("\nYou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not prompt:
            continue
        if prompt.lower() in {"/exit", "exit", "quit"}:
            break
        if prompt.lower() == "/reset":
            agent = CodingAgent(
                root=root,
                profile_name=args.profile,
                base_url=args.base_url,
                model=model_name,
                event=event_printer,
            )
            print("세션 컨텍스트를 초기화했습니다.")
            continue
        execute(prompt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
