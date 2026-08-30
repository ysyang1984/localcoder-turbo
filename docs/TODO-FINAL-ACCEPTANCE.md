# 최종 실기 검증 TODO

현재 요청에 따라 아래 실기 검증은 **P3/P3.x 기능 개발을 모두 끝낸 뒤 최종 통합 Acceptance 단계에서 한 번에 수행**한다.
중간 단계에서는 자동 회귀 테스트만 유지하고, 이 세 항목 때문에 개발 흐름을 중단하지 않는다.

## 최종에 반드시 실행

- [ ] **Ctrl+Space 인라인 자동완성**
  - 실제 Coder 로드 상태에서 코드 중간 `Ctrl+Space`
  - ghost text 표시 확인
  - `Tab` 적용 / `Esc` 취소
  - 기존 파일 저장 및 revision 충돌 보호 회귀 확인

- [ ] **Plan → Apply**
  - PLAN 단계에서 파일 변경 0건 확인
  - 계획에 붙인 @파일/@폴더 참조가 Apply 시 유지되는지 확인
  - Apply 이후 실제 수정 + Diff + 추천 테스트까지 확인

- [ ] **Checkpoint → Rollback**
  - tracked + untracked 파일이 섞인 실제 프로젝트에서 체크포인트 생성
  - 변경 후 Rollback
  - branch HEAD / staged index가 의도치 않게 바뀌지 않는지 확인

## P3.2 완료 후 최종 통합 시 함께 확인

- [ ] **Repo Search**: `Ctrl+Shift+F`에서 함수/클래스/manifest/본문 검색 → 정확한 파일/라인 열기
- [ ] **Worktree Agent**: Worktree ON → Agent 수정 → 메인 폴더 무변경 → Diff → Apply
- [ ] **Worktree 충돌 보호**: 격리 작업 중 메인 파일 수정 → Apply 409 차단
- [ ] **Worktree 폐기**: Discard 후 메인 작업 폴더 무변경


## P3.3 완료 후 최종 통합 시 함께 확인

- [ ] **Hybrid 의미검색**: `로그인 인증`, `웹소켓 재연결` 같은 자연어 질의가 관련 영문 클래스/함수를 상위에 노출하는지 확인
- [ ] **선택형 Embedding**: 로컬 embedding endpoint 연결 시 `embedding` 모드 표시, endpoint 중단 시 semantic-lite 자동 폴백 확인
- [ ] **Worktree Review Gate**: auth/security 또는 migration/lockfile 변경 → HIGH/CRITICAL 표시 → 리뷰 확인 전 Apply 차단
- [ ] **Auto Verify PASS**: 변경 후 추천 테스트 자동 실행 → PASS 이벤트 확인
- [ ] **Auto Verify Repair**: Worktree에서 의도적으로 테스트 실패 → 최대 2회 자동 수정 → 재검증, 메인 폴더는 Apply 전 무변경

## 종료 기준

위 항목과 기존 Architecture Acceptance 10개를 최종 빌드에서 함께 재검증하고 전부 PASS하면 제품 기능 검증 단계 종료로 판정한다.

## P3.3.1 안정화 후 최종 통합 시 함께 확인

- [ ] **Autocomplete Ready Gate**: Coder가 `ready`인 상태에서 Ctrl+Space가 409 없이 실제 completion을 반환
- [ ] **OVMS 비동기 Start 상태**: 서버 패널 Start/Restart → `switching` → canary 성공 후 자동 `ready`, 재시작 없이 고착되지 않음
- [ ] **한국어 어미 검색**: `크롤링하는 수집`, `데이터베이스에서 연결하는 처리`가 관련 영문 코드 상위 노출
- [ ] **Embedding optional setup**: `SETUP-EMBEDDING.ps1 -Persist` 후 active 표시, endpoint 중단 시 semantic-lite fallback
