# Cursor / Cline 연동

## 권장

Cursor 자체 편집 기능은 그대로 사용하고, Cline 또는 Continue에서 로컬 OVMS 엔드포인트를 사용합니다.

### OpenAI-compatible 설정

```text
Base URL : http://127.0.0.1:8000/v3
Model    : Qwen3-Coder-30B-A3B-Instruct
API Key  : unused
```

Cline 버전에 따라 Provider 목록에서 OpenAI Compatible / OpenAI Compatible API 형태를 선택하십시오.

## 왜 Cursor 자체 모델 설정 대신 확장인가?

Cursor의 자체 Agent와 별개로 Cline/Continue를 사용하면 로컬 OpenAI-compatible endpoint를 명확히 지정할 수 있고,
파일 수정/터미널/테스트를 로컬 모델 기반으로 처리할 수 있습니다.

## 프로젝트 규칙

프로젝트 루트에 `templates/AGENTS.md` 내용을 복사해 두면
Grok Build 등 AGENTS.md를 읽는 에이전트에서 동일한 개발 원칙을 재사용하기 좋습니다.
