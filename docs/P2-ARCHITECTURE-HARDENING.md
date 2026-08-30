# P2 Architecture Hardening 결과

## 목표

P0/P1에서 안정화한 모델·파일·세션 경계를 유지하면서, 누적된 단일 파일 복잡성과 대형 저장소의 반복 스캔, 과거 AI 답변 재탕, `run_command` 변경 누락을 정리한다.

## 반영

### 1. RepoIndex

`app/repoindex.py`를 추가했다. 대형 폴더를 참조할 때 구조, 확장자/언어 분포, 대표 파일 후보를 각각 `os.walk`하던 경로를 한 번의 인덱스로 합쳤다. 파일 변경 도구와 `run_command` 후에는 인덱스를 무효화한다.

- 최대 파일 수 보호
- BFS 구조 출력
- 대표 문서/코드 쿼터
- 3초 단기 캐시 + 명시적 invalidate
- 참조 컨텍스트 최종 hard char budget 적용

합성 3,001파일 저장소에서 같은 폴더 참조를 반복한 로컬 측정:

- 기존: median 약 0.056초
- P2 warm cache: median 약 0.005초

첫 cold build는 인덱스 메타데이터 생성 비용 때문에 약 0.12초로 더 들 수 있다. 목적은 한 번의 요청/연속 요청에서 같은 트리를 반복 스캔하지 않는 것이다.

### 2. 검증 상태 중심 History

새 턴부터 `ChatStore`에 `verified` 상태를 함께 저장한다. 다음 LLM 요청에는 자유형 과거 답변보다 아래 실제 상태가 우선한다.

- 작업 의도
- 실제 변경 파일
- 실행한 검증 명령
- 완료된 도구 단계
- 최근 오류

기존 저장된 대화는 호환성을 위해 기존 답변을 fallback으로 사용한다.

### 3. Task Intent

`app/task_intent.py`를 추가해 추가 LLM 호출 없이 요청을 세 종류로 구분한다.

- `READ_ONLY`: 분석/요약/검토. 파일 변경 금지 지시
- `MUTATION`: 실제 파일 변경 요청. 변경 0건 완료 환각 방지 적용
- `EXECUTION`: 실행/테스트/빌드. 명시적 수정 요청이 없으면 파일 변경 금지

따라서 "수정 요지가 있는지 분석해줘" 같은 읽기 요청이 `업데이트/수정` 단어 때문에 파일 변경을 강요받지 않는다.

### 4. run_command 변경 추적

`app/command_policy.py`로 Agent shell 권한 정책을 분리하고 명령 전후 프로젝트 스냅샷을 추가했다.

formatter, codegen, build script 등이 파일을 변경하면 `write_file/replace_text`를 거치지 않아도 Agent 변경 목록과 Diff에 반영한다. 메모리 보호를 위해 본문 추적은 파일당 512KB, 전체 16MB로 제한하며 그보다 큰 파일은 변경 사실만 기록한다.

### 5. 모듈 분리

- `agent_state.py`: AgentState
- `task_intent.py`: 요청 의도
- `repoindex.py`: 저장소 인덱스
- `command_policy.py`: 셸 권한/스냅샷
- `preview_server.py`: Preview origin
- `ui/devtools.js`: 터미널/F5/Python/Docker

주요 파일 라인 수 변화:

- `app/ui/app.js`: 약 2,898 → 2,458
- `app/tools.py`: 약 1,064 → 984
- `app/agent.py`: 약 891 → 841
- `app/webui.py`: Preview handler를 별도 모듈로 이동

## 검증

- P2 신규 회귀: 7/7 PASS
- P0/P1/P2 핵심 회귀: 66/66 PASS
- 전체: 221개 중 219 PASS
- Python 전체 compile: PASS
- `app.js`, `devtools.js` Node syntax check: PASS

전체 테스트의 2개 실패는 이전 단계에서도 동일한 Linux 검증 환경의 Windows 경로 전용 테스트다.

1. Windows 공백 경로 quoting
2. `C:\\...` session path separator normalization

Windows 실기에서 최종 E2E를 수행해야 한다.

## P2 이후

필수 구조 구현 단계는 종료한다. 다음은 기능 개발 단계가 아니라 Galaxy Book 5 Pro 실기 Acceptance/E2E 단계다.

- Coder 신규 대형 HTML 생성
- 기존 파일 부분 수정
- READ_ONLY 분석 요청 무변경 확인
- formatter/codegen `run_command` 변경 Diff 확인
- 큰 KSPO repo 참조 반복 속도 확인
- 브라우저 탭별 workspace 격리
- 편집기 revision 충돌
- Preview 격리
- 취소/모델 전환/연속 작업
