# LocalCoder Final Integrated Acceptance

- 기준 버전: 1.4.2
- 검증일: 2026-08-30
- 대상: Architecture Hardening + P3.1 + P3.2 + P3.3 + P3.3.1
- 최종 판정: **PASS**

## 1. 검증 계층

### A. 실제 Galaxy Book 5 Pro / Intel Arc 140V 실기 증적

대화에서 사용자가 직접 수행한 실기 결과를 최종 증적으로 포함한다.

- Architecture Acceptance: **10/10 PASS**
- Coder ↔ Qwen3.8 반복 전환: 5회 연속 wedge 없음
- 대형 `dashboard.html`: 322줄 / 8,893자 / 128초, chunk continuation 정상
- Ctrl+Space 실제 Coder: TTFT 0.40초, ghost text, Tab 적용, Esc 취소 PASS
- OVMS async Start/Restart: `switching → ready` 자동 해제 PASS
- 대형 Repo 한국어 어미 검색: PASS
- embedding active / endpoint down / 모델명 오류 / 미설정 fallback: PASS

### B. 최종 통합 시나리오

실제 WebUI Python 서버 + 임시 Git 저장소 + OpenAI-compatible deterministic model/embedding 서버를 한 프로세스 흐름으로 연결해 수행했다.

**20 / 20 PASS**

1. Autocomplete ready gate + completion response
2. READ_ONLY hard gate
3. Plan 단계 파일 변경 0건 + refs 유지
4. Plan → Apply 실제 `replace_text` + 추천 테스트
5. Checkpoint → Rollback tracked/untracked 복원
6. Checkpoint가 HEAD/index(staging) 보존
7. Repo Search exact symbol
8. Hybrid 검색 + embedding active
9. 한국어 어미 semantic-lite 검색
10. embedding endpoint down → semantic-lite fallback
11. Worktree Agent 실행 중 main 무변경
12. Worktree Diff
13. Worktree Apply
14. Worktree main 변경 → 409 conflict
15. Worktree Discard
16. Worktree HIGH risk Review Gate + no-ack 차단
17. Auto Verify PASS / repair 0회
18. Auto Verify FAIL → repair 1회 → PASS
19. repaired Worktree Apply
20. Preview CSP: inline style/script 허용 + `connect-src 'none'`

## 2. Acceptance 중 발견·수정한 제품 결함

### 부정형 변경 표현을 MUTATION으로 오인

다음 요청이 잘못 MUTATION으로 분류됐다.

```text
파일은 절대 수정하지 마. 문제점만 분석해줘.
```

원인은 `수정하지` 안의 `수정하`가 `_MUTATION_RE`에 먼저 걸리는 것이었다.

수정:

- `수정하지 마`, `변경하지 말고`, `고치지 마`, `do not modify`, `without changing` 등 부정 변경 표현을 먼저 제거한 뒤 intent를 판정한다.
- `기존 파일은 수정하지 말고 새 파일 만들어줘`처럼 뒤에 실제 변경 요청이 있으면 MUTATION이 유지된다.
- READ_ONLY tool policy가 두 번째 방어선으로 계속 적용된다.

회귀 케이스:

- `파일은 절대 수정하지 마. 문제점만 분석해줘` → READ_ONLY
- `do not modify files; just analyze the code` → READ_ONLY
- `기존 파일은 수정하지 말고 새 파일 만들어줘` → MUTATION

## 3. 전체 회귀

```text
unittest discover       272 / 272 PASS
Python compileall       PASS
app.js node --check     PASS
devtools.js             PASS
p3features.js            PASS
p32features.js           PASS
p33features.js           PASS
Final integration       20 / 20 PASS
```

## 4. 최종 판정

필수 Architecture/P3 기능 검증은 종료한다.

- Architecture Hardening: COMPLETE
- P3.1 Productivity: COMPLETE
- P3.2 Repo Search / Worktree: COMPLETE
- P3.3 Semantic / Review / AutoVerify: COMPLETE
- P3.3.1 Stability: COMPLETE
- Final Integrated Acceptance: **PASS**

이후 작업은 안정화 P3.x가 아니라 선택적 **P4 제품화** 단계로 전환한다.
