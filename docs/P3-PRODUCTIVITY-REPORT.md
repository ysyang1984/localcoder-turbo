# P3 Productivity — 결과보고서

## 범위

Architecture Hardening 완료본을 기반으로 제품 생산성 기능 1차를 구현했다.

1. AI 인라인 코드 자동완성
2. Git working-tree checkpoint / rollback
3. Agent PLAN / APPLY
4. 변경 파일 기반 테스트 자동 선택

## 구현 결과

### 1. AI 인라인 자동완성
- `app/autocomplete.py` 추가.
- 현재 파일의 커서 앞 최대 6,000자, 뒤 최대 1,800자만 보내 context를 제한한다.
- 최대 128 completion tokens로 짧은 continuation만 생성한다.
- 코드펜스/설명문을 제거하고 삽입 코드만 반환한다.
- Coder: 입력 후 1.2초 idle 자동 요청 + Ctrl+Space 수동 요청.
- Qwen3.8: reasoning 비용을 고려해 Ctrl+Space 수동 요청만 허용한다.
- 서버에 단일 autocomplete gate를 둬 사용자가 빠르게 타이핑해도 GPU 요청이 중첩되지 않는다.
- UI는 ghost text로 표시하고 Tab 적용 / Esc 취소한다.

### 2. Git Checkpoint / Rollback
- `app/checkpoints.py` 추가.
- `GIT_INDEX_FILE` 임시 index를 사용해 실제 Git index/staging을 건드리지 않는다.
- 현재 working tree와 non-ignored untracked 파일을 Git tree/commit object로 저장한다.
- `refs/localcoder/checkpoints/<id>` 숨은 ref만 생성한다.
- rollback은 branch HEAD/index는 유지하면서 working tree만 체크포인트 상태로 복원한다.
- MUTATION Apply Agent 시작 직전에 자동 checkpoint를 생성한다.

### 3. Agent Plan / Apply
- `CodingAgent(plan_only=True)`를 추가했다.
- PLAN에서는 LLM schema와 Tool 실행 계층 모두 read-only로 고정한다.
- 모델이 쓰기 Tool Call을 환각해도 실제 파일은 변경되지 않는다.
- 계획 완료 후 UI에 `계획 적용` 버튼을 노출한다.
- PLAN에 붙인 파일/폴더 참조를 APPLY 때 그대로 복원한다.

### 4. 테스트 자동 선택
- `app/test_selector.py` 추가.
- Python: 변경된 테스트 파일 자체 또는 `tests/test_<module>.py`를 우선한다.
- JS/TS: `package.json` scripts를 보고 test/typecheck/build 순으로 제안한다.
- Java/Kotlin, .NET, Go, Rust 기본 검증 명령을 지원한다.
- 자동 실행이 아니라 추천/복사 방식이라 예상치 못한 장시간 테스트를 강제하지 않는다.

## 검증

- P3 신규 테스트: 7/7 PASS
- 전체 회귀: 251/251 PASS
- Python compileall: PASS
- app.js / devtools.js / p3features.js `node --check`: PASS
- 임시 Git 저장소에서 tracked + untracked rollback: PASS
- PLAN 상태에서 강제 replace_text 호출 차단: PASS
- 자동완성 코드펜스 제거 및 루트 밖 경로 차단: PASS

## 남은 P3 단계

P3 1차 생산성 기능은 완료했다. 다음 P3.2 후보는 아래 두 가지다.

1. RepoIndex 기반 코드 검색 고도화: 심볼/manifest/키워드 점수를 활용한 retrieval layer와 선택적 embedding 연동.
2. Git worktree Agent: 동일 모델을 공유하되 작업 디렉터리를 격리하고, 동시 추론은 하드웨어 안정성을 고려한 queue/concurrency 제한을 둔다.

현재 32GB Arc 공유메모리 환경에서는 무제한 병렬 Agent보다 **worktree 격리 + 제한된 실행 큐**가 안전하다.
