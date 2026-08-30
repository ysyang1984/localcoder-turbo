# LocalCoder Turbo

**로컬 전용 AI 코딩 에이전트 + 웹 IDE** — 인터넷 없이, 코드가 PC 밖으로 나가지 않습니다.
**A fully local AI coding agent with a web IDE** — no internet, no code leaving your machine.

> 갤럭시북5 프로(Intel Core Ultra 7 258V / Arc 140V / 32GB)를 기준으로 튜닝했지만
> Intel Arc iGPU를 가진 Windows PC라면 동작합니다.
> Tuned for Galaxy Book 5 Pro, but runs on any Windows PC with an Intel Arc iGPU.

[한국어](#한국어) · [English](#english)

---

<a name="한국어"></a>

# 한국어

## 무엇인가

Cursor·GitHub Copilot 같은 AI 코딩 도구를 **전부 내 PC 안에서** 돌립니다.

| | |
| --- | --- |
| **추론** | OpenVINO Model Server(OVMS) + Qwen3-Coder 30B-A3B INT4 (약 38 tok/s) |
| **가속** | Intel Arc iGPU (시스템 RAM 공유) |
| **에이전트** | Python 표준 라이브러리만 사용. 외부 패키지 의존 없음 |
| **UI** | 브라우저 3분할 IDE (탐색기 · 편집기 · 에이전트) |
| **네트워크** | 기본적으로 전부 로컬. 웹 검색만 선택적으로 외부 접속 |

속도를 위해 **저장소 전체를 프롬프트에 넣지 않습니다.** 에이전트가
`search_code → read_file → replace_text → targeted test` 순서로 필요한 부분만 읽습니다.

## 빠른 시작

```powershell
# 1. 설치 (관리자 권한 불필요)
.\INSTALL-WINDOWS.bat

# 2. 실행 — 시작 메뉴의 "LocalCoder" 또는
.\RUN-TURBO-WEBUI.bat
```

브라우저에서 `http://127.0.0.1:8765` 가 열립니다.
첫 실행 시 모델(약 16GB)을 Hugging Face에서 자동으로 내려받습니다.

**필수**: Python 3.12+ · **권장**: Git, ripgrep, Ollama(의미검색용)
없으면 First Run이 `winget`으로 설치를 제안합니다.

## 디렉터리 구조

```
LocalCoder-Turbo/
├── app/                    ← 제품 소스 (Python 백엔드 + 웹 UI)
├── deployment/             ← 설치·업데이트·백업·제거 스크립트
├── launcher/               ← 트레이 런처 GUI 소스 (선택)
├── templates/              ← 새 프로젝트용 기본 파일
├── tests/                  ← 자동 테스트 304개
├── docs/                   ← 설계 결정·단계별 작업 보고서
├── runtime/                ← [git 제외] 모델·OVMS·캐시·대화 기록
├── projects/               ← [git 제외] 실제 작업 폴더
├── *.ps1 / *.bat           ← 사용자용 진입점 스크립트
├── VERSION                 ← 제품 버전 (업데이트 패키지가 참조)
└── LICENSE                 ← MIT
```

### `app/` — 백엔드

<details>
<summary><b>에이전트 코어</b> (요청을 받아 실제로 코드를 고치는 부분)</summary>

| 파일 | 줄 수 | 역할 |
| --- | ---: | --- |
| `agent.py` | 1068 | 에이전트 루프. 도구 호출 → 실행 → 재시도 → 답변. 대용량 파일 생성의 청크 분할과 이어쓰기도 여기 |
| `agent_state.py` | 59 | 대화 이력과 **분리한** 실행 상태(수정 파일, 도구 이력, 재시도 횟수). 검증 가능하게 만들기 위한 분리 |
| `tools.py` | 1029 | 에이전트가 쓰는 도구 구현(파일 읽기/쓰기/교체/검색/명령 실행). 읽지 않은 파일 덮어쓰기 차단 등 안전장치 포함 |
| `task_intent.py` | 83 | 요청을 READ_ONLY / MUTATION / EXECUTION 으로 분류. 분석 요청이 파일을 건드리지 못하게 하는 근거 |
| `client.py` | 647 | OpenAI 호환 LLM 클라이언트. SSE 스트리밍, 프롬프트 길이에 비례하는 프리필 예산, 도구 버퍼링 구간 감지 |
| `context.py` | 223 | `@파일` / `@폴더` 참조를 프롬프트용 컨텍스트로 변환. 폴더는 언어 분포 + 구조 + 대표 파일 발췌 |
| `chat.py` | 359 | 작업 폴더별 대화 저장. 새로고침·재시작 후에도 이어짐 |
| `config.py` | 66 | 작업 프로필(turbo / balanced / deep) — 깊이·토큰·스텝 수 |

</details>

<details>
<summary><b>모델 · 추론</b></summary>

| 파일 | 줄 수 | 역할 |
| --- | ---: | --- |
| `models.py` | 966 | 모델 카탈로그, 라우터, OVMS 기동/전환. 32GB에서 두 모델을 동시에 올리지 않도록 메모리 회수를 기다리고 실제 추론 canary로 확인 |
| `metrics.py` | 166 | TTFT·tok/s·스텝 수 기록 |
| `autocomplete.py` | 99 | `Ctrl+Space` 인라인 자동완성 전용 경량 추론 |
| `product_health.py` | 104 | 모델·Embedding 상태 진단 |

</details>

<details>
<summary><b>검색 · 인덱스</b></summary>

| 파일 | 줄 수 | 역할 |
| --- | ---: | --- |
| `repoindex.py` | 223 | 저장소를 한 번 스캔해 여러 기능이 재사용하는 인덱스 |
| `repo_search.py` | 292 | 심볼·경로 기반 코드 검색 |
| `text_search.py` | 251 | 정확 문자열 검색(찾기/바꾸기) |
| `semantic_search.py` | 322 | 한국어 자연어 → 영문 코드 하이브리드 검색. embeddinggemma 연결 시 재정렬, 없으면 semantic-lite로 자동 폴백 |
| `vector_index.py` | 254 | 선택형 영구 벡터 인덱스 |
| `websearch.py` | 159 | 웹 검색(API 키 불필요). **유일한 외부 네트워크 사용처** |

</details>

<details>
<summary><b>파일 · 편집</b></summary>

| 파일 | 줄 수 | 역할 |
| --- | ---: | --- |
| `files.py` | 472 | 편집기용 파일 API. **BOM·CRLF 원본 보존**, 저장 충돌 시 409 |
| `fsbrowse.py` | 375 | 작업 폴더 탐색·선택·기억. 경로를 `C:/...` 로 정규화해 저장 |
| `diffs.py` | 120 | 줄 단위 diff |
| `paths.py` | 105 | **배포 모드별 경로 정책** — source / installed / portable 을 구분해 사용자 데이터를 프로그램 폴더 밖에 둠 |
| `preview_server.py` | 99 | HTML 미리보기 전용 서버. **별도 origin + `connect-src 'none'`** 으로 미리보기가 API를 못 건드리게 격리 |
| `pptxgen.py` | 322 | 표준 라이브러리만으로 PPTX 생성 |

</details>

<details>
<summary><b>Git · 안전장치</b></summary>

| 파일 | 줄 수 | 역할 |
| --- | ---: | --- |
| `checkpoints.py` | 159 | 브랜치·인덱스를 건드리지 않는 Git 체크포인트/롤백 |
| `worktrees.py` | 291 | Git worktree 격리 실행. 메인 폴더를 건드리지 않고 작업한 뒤 검토 후 적용 |
| `worktree_review.py` | 100 | 적용 전 위험도 분류. `.env`·인증서는 critical, 인증 경로·마이그레이션·lockfile은 high |
| `command_policy.py` | 138 | 에이전트 셸 명령 허용 목록(테스트/빌드/조회만). 명령 전후 스냅샷으로 formatter가 바꾼 파일도 diff에 포함 |
| `verification.py` | 79 | 변경 후 자동 검증. worktree에서는 실패 시 최대 2회 자동 수정 |
| `test_selector.py` | 90 | 변경 파일에서 가장 작은 검증 명령 선택 |
| `github_integration.py` | 118 | `gh` CLI 연동. PR 생성은 명시적 confirm 없이는 실행 안 함 |

</details>

<details>
<summary><b>실행 환경 · 배포</b></summary>

| 파일 | 줄 수 | 역할 |
| --- | ---: | --- |
| `webui.py` | 2000 | HTTP 서버 + 모든 API 엔드포인트. 워크스페이스(탭)별 작업 폴더 격리 |
| `cli.py` | 145 | 터미널에서 쓰는 에이전트 |
| `procs.py` | 378 | 통합 터미널·프로세스 관리 |
| `toolchain.py` | 351 | Python 인터프리터/venv 탐지, Docker Compose 실행 명령 생성 |
| `backup_restore.py` | 115 | 모델을 제외한 사용자 데이터만 백업/복원 |
| `deployment.py` | 127 | 설치·First Run 진단 |
| `update_manager.py` | 88 | 설치/업데이트 상태 진단 |
| `product_settings.py` | 153 | 제품 설정 저장소 |

</details>

### `app/ui/` — 프런트엔드

| 파일 | 줄 수 | 역할 |
| --- | ---: | --- |
| `index.html` | 532 | 3분할 레이아웃(탐색기·편집기·에이전트) + 서버 제어 패널 |
| `style.css` | 1703 | macOS 앱 스타일. 라이트/다크 |
| `app.js` | 2521 | 메인 번들 — 트리, 탭, 드래그&드롭, 에이전트 스트리밍, 미리보기 |
| `codemirror_editor.js` | 336 | CodeMirror 편집기 연동 |
| `editor_selection.js` | 294 | 선택 영역 → 에이전트 참조 |
| `editor_tools.js` | 482 | 찾기/바꾸기, 이동 |
| `highlight.js` | 281 | 문법 강조(라이브러리 없이) |
| `markdown.js` | 198 | 마크다운 미리보기 렌더러 |
| `devtools.js` | 463 | 진단 패널 |
| `p3features.js` / `p32features.js` / `p33features.js` / `p4features.js` | 607 | 단계별 기능(자동완성·Plan·Worktree·의미검색·설정센터) |
| `vendor/codemirror/` | — | **오프라인용 벤더링**(769KB). 인터넷 없이 동작하려면 필요 |

### `deployment/` — 배포

| 파일 | 역할 |
| --- | --- |
| `INSTALL-LOCALCODER.ps1` | 사용자 설치. 프로그램/데이터/모델을 분리해 배치 |
| `DEPLOYMENT-COMMON.ps1` | 공통 복사 헬퍼. `projects/`·캐시·**심볼릭 링크**를 모두 제외 |
| `FIRST-RUN-SETUP.ps1` | 사전 요구사항 확인. 필수 누락 시 **exit 2** |
| `UPDATE-LOCALCODER.ps1` | 트랜잭션 패치 업데이트. health check 실패 시 **자동 롤백** |
| `BACKUP-LOCALCODER.ps1` / `RESTORE-LOCALCODER.ps1` | 사용자 데이터 백업/복원 |
| `UNINSTALL-LOCALCODER.ps1` | 제거. **기본값은 데이터·모델 보존** |
| `BUILD-PORTABLE.ps1` | USB용 포터블 zip 생성 |
| `ACCEPTANCE-CLEAN-PC.ps1` | 클린 PC 배포 요건 정적 점검 |

### 루트 스크립트

| 파일 | 역할 |
| --- | --- |
| `INSTALL-WINDOWS.bat` | **설치 진입점** |
| `RUN-TURBO-WEBUI.bat` | 웹 UI 실행 |
| `RUN-TURBO-CLI.bat` | CLI 실행 |
| `BUILD-PORTABLE.bat` | 포터블 빌드 |
| `01-INSTALL-FAST.ps1` | OVMS 런타임 부트스트랩 |
| `02-START-OVMS.ps1` | 추론 서버 수동 기동 (`-ModelId coder\|qwen38`) |
| `03-CONFIGURE-GROK.ps1` / `RUN-GROK-LOCAL.bat` | Grok CLI 연동(선택) |
| `SETUP-EMBEDDING.ps1` | embeddinggemma 설치 도우미 |
| `BENCHMARK.ps1` / `DIAGNOSE.ps1` / `TEST-QWEN38-P0.ps1` | 성능 측정·진단 |

## 주요 기능

**편집기** — 문법 강조 15종, 탭, BOM·CRLF 보존, `Ctrl+P` 빠른 열기, `Ctrl+Space` AI 자동완성(Tab 수락 / Esc 취소), 찾기·바꾸기

**에이전트** — `@파일`/`@폴더` 참조, 드래그&드롭 참조, Plan 후 Apply, 변경 파일 diff, 자동 검증

**안전** — Git 체크포인트/롤백, Worktree 격리 실행 + 위험도 리뷰 게이트, READ_ONLY 요청은 도구 계층에서 차단, 저장 충돌 409

**검색** — 한국어 자연어로 영문 코드 검색(`"데이터베이스 연결"` → `database.py`)

**실행** — 통합 터미널(`` Ctrl+` ``), F5 실행, venv 생성, Docker Compose

**미리보기** — HTML/Markdown/이미지/PDF. HTML은 별도 origin에서 실제 페이지로

### 모델 전환

| 모델 | 속도 | 용도 |
| --- | --- | --- |
| **Qwen3-Coder 30B-A3B** (기본) | ~38 tok/s | 대부분의 작업. MoE 3.3B 활성 |
| **Qwen3.8 27B** | ~6–12 tok/s | 복잡한 버그·아키텍처. Dense INT4 |

32GB에서는 둘을 동시에 올리지 않습니다. 전환 시 메모리 회수를 기다린 뒤 올리고,
실패하면 **이전 모델로 자동 복구**합니다. Qwen3.8은 `runtime\ovms_2026.4`가 필요합니다.

### 의미검색 활성화 (선택)

```powershell
ollama pull embeddinggemma:300m-qat-q4_0
setx LOCALCODER_EMBEDDING_BASE_URL "http://127.0.0.1:11434/v1"
```
설정하지 않아도 `semantic-lite` 로 동작하며, 엔드포인트가 죽어도 자동 폴백합니다.

## 데이터가 저장되는 곳

| 모드 | 프로그램 | 사용자 데이터 |
| --- | --- | --- |
| 소스 체크아웃 | 저장소 | `runtime/` |
| 설치 | `%LOCALAPPDATA%\Programs\LocalCoder` | `%LOCALAPPDATA%\LocalCoder` |
| 포터블 | zip 압축 푼 폴더 | 그 안의 `data/` |

**제거해도 사용자 데이터와 모델은 남습니다.** 전부 지우려면
`UNINSTALL-LOCALCODER.ps1 -PurgeUserData -PurgeModels`.

## 개발

```powershell
python -m unittest discover -s tests -q      # 304개
python -m app.webui --root . --no-browser    # 소스에서 직접 실행
python launcher/build_launcher.py            # 트레이 런처 exe 빌드
```

`runtime/`, `projects/`, 빌드 산출물은 `.gitignore` 로 제외됩니다.
`app/ui/vendor/` 는 오프라인 동작에 필요하므로 **커밋 대상**입니다.

### 주요 환경변수

| 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `LOCALCODER_DATA_DIR` | 모드별 | 사용자 데이터 위치 |
| `LOCALCODER_MODELS_DIR` | `<data>/models` | 모델 위치 |
| `LOCALCODER_PORTABLE` | `0` | `1`이면 포터블 모드 |
| `LOCALCODER_BASE_URL` | `http://127.0.0.1:8000/v3` | 추론 서버 |
| `LOCALCODER_EMBEDDING_BASE_URL` | (없음) | 임베딩 엔드포인트 |
| `LOCALCODER_ALLOW_UNSAFE_COMMANDS` | `0` | `1`이면 에이전트 명령 제한 해제 |

`docs/` 에 단계별 설계 결정과 성능 실측이 있습니다. `docs/SPEED-TUNING.md` 부터 보세요.

## 알려진 제약

- **Windows 전용.** OVMS 기동과 배포 스크립트가 PowerShell 기반입니다
- 큰 파일 생성은 청크로 나뉘어 진행되며, 그 동안 화면에 스트리밍이 보이지 않습니다(OVMS 도구 파서가 인자를 버퍼링)
- 도구 호출 중 취소는 즉시 반영되지 않습니다(취소 요청은 즉시 표시, 실제 종료까지 수 초~수십 초)
- 한국어 검색은 어미 변형을 별칭 사전으로 처리합니다. 사전에 없는 표현은 임베딩을 붙여도 후보에 못 들어올 수 있습니다

## 라이선스

MIT — [LICENSE](LICENSE)

---

<a name="english"></a>

# English

## What it is

Cursor/Copilot-style AI coding, running **entirely on your own machine**.

| | |
| --- | --- |
| **Inference** | OpenVINO Model Server (OVMS) + Qwen3-Coder 30B-A3B INT4 (~38 tok/s) |
| **Acceleration** | Intel Arc iGPU (shares system RAM) |
| **Agent** | Python standard library only. No third-party runtime dependencies |
| **UI** | Three-pane browser IDE (explorer · editor · agent) |
| **Network** | Local by default. Web search is the only optional outbound call |

For speed the agent **never puts the whole repository into the prompt**. It walks
`search_code → read_file → replace_text → targeted test` and reads only what it needs.

## Quick start

```powershell
# 1. Install (no admin rights needed)
.\INSTALL-WINDOWS.bat

# 2. Run — Start Menu "LocalCoder", or
.\RUN-TURBO-WEBUI.bat
```

Opens `http://127.0.0.1:8765`. The first run downloads the model (~16GB) from Hugging Face.

**Required**: Python 3.12+ · **Recommended**: Git, ripgrep, Ollama (for semantic search)
First Run offers to install missing pieces via `winget`.

## Layout

```
LocalCoder-Turbo/
├── app/                    ← Product source (Python backend + web UI)
├── deployment/             ← Install, update, backup, uninstall scripts
├── launcher/               ← Tray launcher GUI source (optional)
├── templates/              ← Starter files for new projects
├── tests/                  ← 304 automated tests
├── docs/                   ← Design decisions and phase reports
├── runtime/                ← [git-ignored] models, OVMS, caches, chat history
├── projects/               ← [git-ignored] your actual working folders
├── *.ps1 / *.bat           ← User-facing entry points
├── VERSION                 ← Product version (read by update packages)
└── LICENSE                 ← MIT
```

### `app/` — backend

<details>
<summary><b>Agent core</b> (takes a request and actually changes code)</summary>

| File | Lines | Role |
| --- | ---: | --- |
| `agent.py` | 1068 | Agent loop: tool call → execute → retry → answer. Also chunking and continuation for large file generation |
| `agent_state.py` | 59 | Execution state kept **separate** from chat history (modified files, tool log, retry counts) so it can be asserted on |
| `tools.py` | 1029 | Tool implementations (read/write/replace/search/run). Includes guards such as refusing to overwrite a file that was never read |
| `task_intent.py` | 83 | Classifies a request as READ_ONLY / MUTATION / EXECUTION — the basis for blocking writes during analysis |
| `client.py` | 647 | OpenAI-compatible LLM client. SSE streaming, prefill budget proportional to prompt size, tool-buffering detection |
| `context.py` | 223 | Turns `@file` / `@folder` references into prompt context. Folders get language mix + structure + key-file excerpts |
| `chat.py` | 359 | Per-folder conversation storage; survives refresh and restart |
| `config.py` | 66 | Work profiles (turbo / balanced / deep) — depth, tokens, step budget |

</details>

<details>
<summary><b>Models &amp; inference</b></summary>

| File | Lines | Role |
| --- | ---: | --- |
| `models.py` | 966 | Model catalog, router, OVMS start/switch. Waits for memory reclaim and confirms with a real inference canary so two models never coexist on 32GB |
| `metrics.py` | 166 | TTFT, tok/s and step accounting |
| `autocomplete.py` | 99 | Lightweight inference path for `Ctrl+Space` inline completion |
| `product_health.py` | 104 | Model / embedding health diagnostics |

</details>

<details>
<summary><b>Search &amp; indexing</b></summary>

| File | Lines | Role |
| --- | ---: | --- |
| `repoindex.py` | 223 | Single repository scan reused by several features |
| `repo_search.py` | 292 | Symbol and path based code search |
| `text_search.py` | 251 | Exact text search (find/replace) |
| `semantic_search.py` | 322 | Korean natural language → English code hybrid search. Reranks via embeddinggemma when configured, falls back to semantic-lite otherwise |
| `vector_index.py` | 254 | Optional persistent vector index |
| `websearch.py` | 159 | Web search, no API key. **The only outbound network path** |

</details>

<details>
<summary><b>Files &amp; editing</b></summary>

| File | Lines | Role |
| --- | ---: | --- |
| `files.py` | 472 | Editor file API. **Preserves BOM and CRLF**, returns 409 on save conflict |
| `fsbrowse.py` | 375 | Working-folder browse/select/remember. Normalises paths to `C:/...` on disk |
| `diffs.py` | 120 | Line-level diff |
| `paths.py` | 105 | **Deployment path policy** — source / installed / portable, keeping user data out of the program directory |
| `preview_server.py` | 99 | HTML preview server on a **separate origin with `connect-src 'none'`**, so a preview cannot reach the API |
| `pptxgen.py` | 322 | PPTX generation using only the standard library |

</details>

<details>
<summary><b>Git &amp; safety</b></summary>

| File | Lines | Role |
| --- | ---: | --- |
| `checkpoints.py` | 159 | Git checkpoints/rollback that never touch your branches or index |
| `worktrees.py` | 291 | Isolated agent runs in a Git worktree; main folder stays untouched until you apply |
| `worktree_review.py` | 100 | Pre-apply risk classification. `.env`/certs are critical; auth paths, migrations and lockfiles are high |
| `command_policy.py` | 138 | Allow-list for agent shell commands (test/build/inspect only) plus before/after snapshots so formatter edits still show in the diff |
| `verification.py` | 79 | Post-change verification; inside a worktree it self-repairs up to twice |
| `test_selector.py` | 90 | Picks the smallest verification command for the changed files |
| `github_integration.py` | 118 | `gh` CLI integration. Never opens a PR without explicit confirmation |

</details>

<details>
<summary><b>Runtime &amp; deployment</b></summary>

| File | Lines | Role |
| --- | ---: | --- |
| `webui.py` | 2000 | HTTP server and every API endpoint. Per-workspace (per-tab) folder isolation |
| `cli.py` | 145 | Terminal agent |
| `procs.py` | 378 | Integrated terminal and process management |
| `toolchain.py` | 351 | Python interpreter/venv detection, Docker Compose command building |
| `backup_restore.py` | 115 | Backs up user data only — never the models |
| `deployment.py` | 127 | Install and first-run diagnostics |
| `update_manager.py` | 88 | Install/update state diagnostics |
| `product_settings.py` | 153 | Product settings store |

</details>

### `app/ui/` — frontend

| File | Lines | Role |
| --- | ---: | --- |
| `index.html` | 532 | Three-pane layout plus server control panel |
| `style.css` | 1703 | macOS-app styling, light and dark |
| `app.js` | 2521 | Main bundle — tree, tabs, drag & drop, agent streaming, preview |
| `codemirror_editor.js` | 336 | CodeMirror integration |
| `editor_selection.js` | 294 | Selection → agent reference |
| `editor_tools.js` | 482 | Find/replace, navigation |
| `highlight.js` | 281 | Syntax highlighting without a library |
| `markdown.js` | 198 | Markdown preview renderer |
| `devtools.js` | 463 | Diagnostics panel |
| `p3features.js` / `p32features.js` / `p33features.js` / `p4features.js` | 607 | Phase features (completion, Plan, worktrees, semantic search, settings) |
| `vendor/codemirror/` | — | **Vendored for offline use** (769KB). Required to run without internet |

### `deployment/`

| File | Role |
| --- | --- |
| `INSTALL-LOCALCODER.ps1` | Per-user install, keeping program / data / models apart |
| `DEPLOYMENT-COMMON.ps1` | Shared copy helpers. Excludes `projects/`, caches and **all reparse points** |
| `FIRST-RUN-SETUP.ps1` | Prerequisite check; **exits 2** when a required item is missing |
| `UPDATE-LOCALCODER.ps1` | Transactional patch update with **automatic rollback** on health-check failure |
| `BACKUP-LOCALCODER.ps1` / `RESTORE-LOCALCODER.ps1` | User-data backup and restore |
| `UNINSTALL-LOCALCODER.ps1` | Uninstall. **Preserves data and models by default** |
| `BUILD-PORTABLE.ps1` | Builds a USB-ready portable zip |
| `ACCEPTANCE-CLEAN-PC.ps1` | Static clean-PC deployment checks |

### Root scripts

| File | Role |
| --- | --- |
| `INSTALL-WINDOWS.bat` | **Install entry point** |
| `RUN-TURBO-WEBUI.bat` | Start the web UI |
| `RUN-TURBO-CLI.bat` | Start the CLI |
| `BUILD-PORTABLE.bat` | Build the portable package |
| `01-INSTALL-FAST.ps1` | Bootstrap the OVMS runtime |
| `02-START-OVMS.ps1` | Start inference manually (`-ModelId coder\|qwen38`) |
| `03-CONFIGURE-GROK.ps1` / `RUN-GROK-LOCAL.bat` | Optional Grok CLI integration |
| `SETUP-EMBEDDING.ps1` | embeddinggemma setup helper |
| `BENCHMARK.ps1` / `DIAGNOSE.ps1` / `TEST-QWEN38-P0.ps1` | Benchmarks and diagnostics |

## Features

**Editor** — 15 languages highlighted, tabs, BOM/CRLF preserved, `Ctrl+P` quick open,
`Ctrl+Space` AI completion (Tab to accept, Esc to dismiss), find & replace

**Agent** — `@file`/`@folder` references, drag & drop references, Plan then Apply,
per-file diffs, automatic verification

**Safety** — Git checkpoints/rollback, worktree isolation with a risk review gate,
READ_ONLY requests blocked at the tool layer, 409 on save conflicts

**Search** — query English code in Korean (`"데이터베이스 연결"` → `database.py`)

**Execution** — integrated terminal (`` Ctrl+` ``), F5 run, venv creation, Docker Compose

**Preview** — HTML / Markdown / images / PDF; HTML renders as a real page on a separate origin

### Switching models

| Model | Speed | Use for |
| --- | --- | --- |
| **Qwen3-Coder 30B-A3B** (default) | ~38 tok/s | Most work. MoE, 3.3B active |
| **Qwen3.8 27B** | ~6–12 tok/s | Hard bugs and architecture. Dense INT4 |

Only one model is resident on a 32GB machine. Switching waits for memory to be
reclaimed, and **rolls back to the previous model** if the new one fails to load.
Qwen3.8 needs `runtime\ovms_2026.4`.

### Enabling semantic search (optional)

```powershell
ollama pull embeddinggemma:300m-qat-q4_0
setx LOCALCODER_EMBEDDING_BASE_URL "http://127.0.0.1:11434/v1"
```
Without it search still works via `semantic-lite`, and a dead endpoint falls back automatically.

## Where data lives

| Mode | Program | User data |
| --- | --- | --- |
| Source checkout | repository | `runtime/` |
| Installed | `%LOCALAPPDATA%\Programs\LocalCoder` | `%LOCALAPPDATA%\LocalCoder` |
| Portable | the unzipped folder | `data/` inside it |

**Uninstalling keeps your data and models.** To remove everything:
`UNINSTALL-LOCALCODER.ps1 -PurgeUserData -PurgeModels`.

## Development

```powershell
python -m unittest discover -s tests -q      # 304 tests
python -m app.webui --root . --no-browser    # run straight from source
python launcher/build_launcher.py            # build the tray launcher exe
```

`runtime/`, `projects/` and build output are git-ignored.
`app/ui/vendor/` **is committed** because offline operation depends on it.

### Key environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `LOCALCODER_DATA_DIR` | per mode | User data location |
| `LOCALCODER_MODELS_DIR` | `<data>/models` | Model location |
| `LOCALCODER_PORTABLE` | `0` | `1` forces portable mode |
| `LOCALCODER_BASE_URL` | `http://127.0.0.1:8000/v3` | Inference server |
| `LOCALCODER_EMBEDDING_BASE_URL` | unset | Embedding endpoint |
| `LOCALCODER_ALLOW_UNSAFE_COMMANDS` | `0` | `1` lifts the agent command allow-list |

`docs/` holds the design decisions and measured numbers per phase.
Start with `docs/SPEED-TUNING.md`.

## Known limitations

- **Windows only.** OVMS startup and the deployment scripts are PowerShell-based
- Large file generation runs in chunks and shows no streaming while it does — the OVMS tool parser buffers arguments
- Cancelling during a tool call is not instant: the request is acknowledged immediately, actual termination takes seconds
- Korean search resolves inflections through an alias table; a phrase outside that table may not reach the candidate set even with embeddings enabled

## License

MIT — see [LICENSE](LICENSE)
