# 속도 튜닝

런타임/모델을 왜 이렇게 골랐는지는 [ARCHITECTURE-DECISION.md](ARCHITECTURE-DECISION.md) 참고.

## 권장 기본값

- OpenVINO Model Server 2026.3+
- Intel 그래픽 최신 드라이버
- `--target_device GPU`
- `Qwen3-Coder-30B-A3B-Instruct-int4-ov`
- `--tool_parser qwen3coder`
- OpenVINO cache 사용
- 시스템 메모리를 많이 먹는 앱 최소화
- 레포 검색은 `rg` 사용

## OVMS 서버 플래그 (02-START-OVMS.ps1이 적용)

| 플래그 | 값 | 효과 |
| --- | --- | --- |
| `--enable_prefix_caching` | `true` | **가장 큰 이득.** 에이전트는 매 스텝 같은 프롬프트 앞부분을 다시 보낸다. 이걸 켜면 그 부분의 prefill을 건너뛴다 |
| `--dynamic_split_fuse` | `true` | 긴 prefill을 잘게 쪼개 decode와 섞어 처리 → 첫 토큰 체감 지연 감소 |
| `--kv_cache_precision` | `u8` | KV 캐시 메모리를 절반으로. 32GB 공유 메모리에서 컨텍스트를 두 배로 쓸 수 있음. 정확도 손실은 사실상 없음 |
| `--max_num_seqs` | `4` | 기본값 256은 서버용. 1인 개발 환경에선 4로 줄여 KV 블록 낭비 제거 |
| `--cache_size` | **주지 않음(동적)** | 주면 디코드가 7배 느려집니다. 아래 경고 참고 |

Qwen3.8은 VLM 자동 감지를 위해 `--task`를 생략하지만 위 스케줄러 옵션은
그대로 전달한다. 특히 1인용 실행에서는 `max_num_seqs=1`을 사용한다. 과거에는
이 옵션이 text_generation 분기에만 있어 Qwen3.8 그래프가 기본값 256으로 생성됐다.

Qwen3.8 내장 MTP는 모델/드라이버별 효과가 다르므로 기본으로 고정하지 않고 측정한다.

```powershell
.\BENCHMARK.ps1 -Model Qwen3.8-27B -AssistantTokens 2
.\BENCHMARK.ps1 -Model Qwen3.8-27B -AssistantTokens 3
.\BENCHMARK.ps1 -Model Qwen3.8-27B -AssistantTokens 5
```

미지정 실행과 비교해 warm decode tok/s가 실제로 높아지는 값만 사용한다.

바꾸고 싶으면 인자로 넘기면 된다:

```powershell
.\02-START-OVMS.ps1 -ForceRestart -MaxNumSeqs 2   # CacheSizeGb 는 0 유지
.\02-START-OVMS.ps1 -ForceRestart -ModelId qwen38
```

Qwen3.8-27B OpenVINO INT4는 공식 카드 기준 OVMS 2026.4+ 가 필요할 수 있다.
2026.3에서 로드가 실패하면 주간 빌드로 올린 뒤 다시 전환한다.

CPU로 강제하거나(GPU 문제 진단용) 다른 모델을 띄울 때:

```powershell
.\02-START-OVMS.ps1 -ForceRestart -Device CPU
.\02-START-OVMS.ps1 -ForceRestart -Model "OpenVINO/gpt-oss-20b-int4-ov" -ModelName gpt-oss-20b
```

## ⚠ --cache_size 는 절대 쓰지 마십시오 (2026-08-29 실측)

가장 크게 데인 항목입니다. KV 캐시를 넉넉히 잡으면 좋을 것 같아
`--cache_size 4` 를 권했는데, **디코드 속도가 7배 무너집니다.**

Arc 140V처럼 시스템 메모리를 공유하는 iGPU에서 `--cache_size` 를 주면
KV 캐시가 `Cache type: static` 풀로 선할당되는데, 이 경로가 GPU에 최적이
아니어서 매 토큰 attention이 느린 메모리를 타게 됩니다.

플래그를 하나씩 분리해 실측한 결과(Qwen3-Coder-30B-A3B, 120토큰 생성 3회 평균):

| 설정 | 속도 |
| --- | --- |
| 튜닝 없음 | 31.6 tok/s |
| `kv_cache_precision u8` 만 | 34.9 tok/s |
| **`cache_size 2` 만** | **4.8 tok/s** |
| `max_num_seqs 4` 만 | 33.3 tok/s |
| **u8 + dynamic + max_num_seqs 4 (권장)** | **34.7 tok/s** |

- `u8` 은 오히려 조금 빠릅니다(옮길 KV 바이트가 절반).
- `max_num_seqs` 는 영향이 거의 없습니다.
- `cache_size` 만 단독으로 붕괴시킵니다.

컨텍스트가 모자라면 `cache_size` 를 키우지 말고 **u8 을 유지한 채 프롬프트를
줄이십시오.** 동적 할당은 필요한 만큼 알아서 늘어납니다.

### 곁다리로 확인한 것

- **메모리 여유가 없으면 별개로 또 느려집니다.** `cache_size 4` 시절 ovms가
  20GB를 요구해 여유가 0.5GB까지 떨어졌고, 하드폴트가 초당 5,000회 발생하며
  **1.0 tok/s** 까지 내려갔습니다. `Free` 가 2GB 아래로 떨어지면 의심하십시오.
- **stale 컴파일 캐시는 크래시를 일으킵니다.** OVMS 버전을 바꾼 뒤 예전
  `runtime\ovcache` 를 그대로 쓰면 로드 직후
  `expert weight provider not initialized` 로 프로세스가 죽습니다.
  버전을 바꿀 때는 `ovcache` 를 비우십시오(자동 재생성).

## 알려진 함정: 도구 호출 인자와 HTTP 400

큰 작업에서 아래 오류가 났었습니다.

```text
LLM HTTP 400: Mediapipe execution failed ... node "LLMExecutor" failed:
Expecting value: line 1 column 1 (char 0)
```

원인은 컨텍스트 길이나 KV 캐시가 아니라 **도구 호출 인자의 형식**입니다.
OVMS는 대화에 되돌려받은 `assistant.tool_calls[].arguments` 문자열에
`json.loads()`를 그대로 돌립니다. 따라서 다음이 섞이면 요청 전체가 400으로 죽습니다.

| 되돌려 보낸 값 | 서버 반응 |
| --- | --- |
| `""` (인자 없는 도구를 스트리밍으로 받을 때) | `Expecting value: line 1 column 1 (char 0)` |
| `"   "` | `Expecting value: line 1 column 4 (char 3)` |
| `"null"` | `Can only get item pairs from a mapping` |
| `'{"path": "a'` (max_tokens에 잘림) | 파싱 실패 |
| `"{}"` | 정상 |

에이전트가 길어질수록 `git_status` 같은 무인자 도구나 잘린 호출을 만날 확률이 올라가서
"큰 요청일수록 자주 터지는" 것처럼 보였습니다.

`app/agent.py`가 이제 되돌려 보내기 전에 인자를 항상 유효한 JSON 오브젝트로 정규화하고,
`finish_reason == "length"`로 잘린 마지막 도구 호출은 버린 뒤 더 작게 재시도시킵니다.
회귀 테스트는 `tests/test_toolcall_roundtrip.py`에 있습니다.

### 선제적 파일 단위 분할

느린 로컬 모델이 여러 파일의 전체 내용을 한 응답에 만들면 출력 한도까지 생성한 뒤
마지막 Tool Call이 잘려 수분을 낭비할 수 있습니다. 에이전트는 최초 시스템 프롬프트부터
다음 분할 기준을 적용합니다.

| 프로필 | 한 턴의 짧은 `replace_text` | 큰 파일 쓰기 |
| --- | ---: | --- |
| Turbo | 최대 2개 | 한 번에 1개 |
| Balanced | 최대 3개 | 한 번에 1개 |
| Deep | 최대 4개 | 한 번에 1개 |

`write_file`, `write_pptx`, 프로필 기준보다 긴 `replace_text`는 큰 쓰기로 취급합니다.
모델이 규칙을 무시해 여러 큰 쓰기를 반환해도 첫 변경만 실행하고 나머지는 다음 단계로
보류합니다. 보류된 대용량 코드는 대화 이력에서 경로만 남겨 다음 요청의 prefill 비용을
늘리지 않습니다. 첫 잘림 복구에서는 `max_tokens`를 즉시 올리지 않고 같은 한도에서
파일/기능 단위로 다시 시도하며, 반복해서 잘릴 때만 출력 한도를 단계적으로 높입니다.

## 토큰 스트리밍

웹 UI와 CLI는 기본적으로 SSE 스트리밍을 사용한다.
전체 응답이 끝날 때까지 기다리지 않고 첫 토큰이 나오는 즉시 화면에 표시되므로
같은 tok/s에서도 체감 속도가 크게 다르다.

웹 UI 상단 배지에서 매 요청의 **TTFT(첫 토큰까지 시간)** 와 **생성속도(tok/s)** 를 바로 볼 수 있다.
이 두 숫자가 튜닝의 기준이다.

- TTFT가 길다 → prefill 문제. 컨텍스트를 줄이거나 prefix caching을 확인할 것
- tok/s가 낮다 → 대역폭 문제. GPU를 쓰는 다른 앱을 끄고, `-Device GPU`가 맞는지 확인할 것

끄려면:

```powershell
py -3.12 -m app.webui --no-stream
```

## ripgrep 설치

Windows:

```powershell
winget install BurntSushi.ripgrep.MSVC
```

자체 에이전트는 `rg`가 없으면 Python 검색으로 fallback하지만,
대형 저장소에서는 ripgrep 설치가 훨씬 빠릅니다.

## 왜 NPU를 주력으로 안 쓰나?

이 구성에서는 LLM 타깃 모델을 GPU에 두는 쪽을 권장합니다.
Lunar Lake 실측 자료에서도 작은 draft 모델을 NPU에 둔 speculative decoding이
CPU draft보다 느린 사례가 있으므로, 단순히 "NPU가 있으니 NPU도 같이 쓰자"가 최적은 아닙니다.

## 컨텍스트

30B MoE는 토큰 생성 자체는 빠르지만 긴 프롬프트 prefill 비용은 커질 수 있습니다.
따라서 레포 전체를 보내는 방식보다 search/read 도구로 컨텍스트를 작게 만드는 것이 중요합니다.

`03-CONFIGURE-GROK.ps1`은 context_window를 32768로 설정합니다.
초기에는 이 값으로 사용하고, 정말 큰 작업에서만 늘리십시오.

## 동시 실행

Arc 140V 하나에 큰 LLM과 이미지 생성 같은 GPU 작업을 동시에 걸면 둘 다 크게 느려질 수 있습니다.
코딩 에이전트를 사용할 때 ComfyUI/영상 생성 같은 GPU 부하는 멈추는 편이 좋습니다.
