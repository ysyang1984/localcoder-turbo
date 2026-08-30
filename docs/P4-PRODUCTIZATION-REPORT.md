# LocalCoder P4 Productization Report

## 버전

`1.5.0`

## 목표

Architecture/P3 기능을 실제 일상 개발 도구로 운영하기 위한 제품 관리 계층을 추가했다. 기존 Agent/OVMS 경로를 바꾸지 않고 설정·모델·Embedding·검색 인덱스·GitHub·업데이트 기능을 별도 모듈로 분리했다.

## 구현 항목

### 1. Settings Center

상단 톱니바퀴에서 여는 통합 설정 화면을 추가했다.

- AI 자동완성 사용 여부 / debounce
- Auto Verify 기본값
- Worktree Agent 기본값
- Embedding endpoint/model/API key
- Vector Index 사용 여부
- 모델 상태
- GitHub 상태
- 설치/업데이트 상태

설정은 `runtime/product-settings.json`에 atomic write로 저장한다. 저장된 Embedding 설정은 현재 프로세스의 `LOCALCODER_EMBEDDING_*` 환경에도 즉시 반영된다.

### 2. Model / Embedding Manager

Coder와 Qwen3.8 각각에 대해 다음을 표시한다.

- 모델 파일 존재 여부
- 추정 디스크 사용량
- 필요한 OVMS runtime 존재 여부
- 현재 GPU 로드 여부
- 예상 생성 속도

Embedding은 health request로 실제 벡터 반환 여부와 차원 수/지연시간을 확인한다. `SETUP-EMBEDDING.ps1 -Persist`를 WebUI에서 실행할 수 있는 원클릭 준비 경로도 제공한다.

### 3. Persistent Vector Index

선택형 SQLite vector cache를 추가했다.

- 저장 위치: `runtime/vector-index/<repo-hash>.sqlite3`
- 파일 mtime + size 기준 변경 파일만 재임베딩
- embedding model 변경 시 기존 벡터 자동 초기화
- WAL 모드 사용
- 명시적 Build/Clear만 수행 — 시작 시 전체 repo 자동 embedding 없음
- Repo Search에 `Vector Index` 모드 추가

기본 Hybrid/Semantic 검색은 Vector Index나 Embedding 서버가 없어도 기존처럼 동작한다.

### 4. GitHub Product Integration

`gh` CLI를 선택적으로 사용한다.

- Git/GitHub origin 감지
- `gh` 설치 여부
- `gh auth status`
- 현재 계정/branch
- 현재 변경으로 PR title/body 초안 생성
- 실제 PR 생성은 `confirm=true` + UI 최종 확인 필수

GitHub가 없거나 인증되지 않아도 LocalCoder의 로컬 기능에는 영향이 없다.

### 5. Safe Update Manager

설치 방식을 구분한다.

- ZIP: 버전만 표시, 자동 덮어쓰기 금지
- Git: upstream 및 ahead/behind 확인
- 원격 fetch는 사용자가 `업데이트 확인`을 누를 때만 실행
- dirty working tree에서는 자동 update 금지
- 적용은 `git pull --ff-only` + 명시적 확인

## 성능/안전 설계

P4 관리 기능은 Coder/Qwen3.8 inference hot path에 들어가지 않는다. 설정센터를 열거나 Vector Index를 명시적으로 빌드할 때만 추가 작업을 수행한다.

Vector Index 역시 embedding model을 강제로 상주시켜 시작하지 않는다. 32GB 공유 메모리 환경에서 기존 OVMS 안정성을 우선한다.

## 검증

- P4 신규 테스트: 5/5 PASS
- 기존 + P4 전체 회귀: 277/277 PASS
- WebUI 실서버 제품 API 연속 smoke: PASS
  - `/api/product/settings`
  - `/api/product/models`
  - `/api/product/embedding`
  - `/api/vector/status`
  - `/api/github/status`
  - `/api/update/status`
  - settings POST 저장
- Python compile: PASS
- `p4features.js` syntax: PASS
- SQLite ResourceWarning: 없음

## P4 이후 남은 단계

### P4.2 배포/운영 고도화

1. Windows one-click installer / uninstall / Start Menu shortcut
2. 서명 없이 배포할 때 SmartScreen 안내와 portable mode
3. 앱 자체 backup/restore/export 설정
4. GitHub PR 실제 실기 E2E
5. 실제 `embeddinggemma`로 대형 Repo Vector Index 빌드/증분/검색 성능 실측
6. 업데이트 적용 후 WebUI 자동 재시작/rollback

### Final Product Acceptance

P4.2까지 개발한다면 마지막에는 설치된 새 PC 상태에서 `설치 → 모델 준비 → 프로젝트 선택 → 코딩 → Worktree → PR → 업데이트` 전체 흐름을 검증한다.
