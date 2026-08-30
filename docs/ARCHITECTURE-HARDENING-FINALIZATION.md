# Architecture Hardening Finalization

## 목적

Acceptance 10/10 PASS 이후 남은 마감 항목을 정리한다.

## 반영

- Qwen3.8 health canary 출력 예산 64 tokens로 분리
- Coder health canary는 8 tokens 유지
- canary는 `choices` 존재만으로 통과하지 않고 실제 `content` 또는 `reasoning_content` 생성 여부를 확인
- 모델별 `chat_template_kwargs`를 canary에도 적용
- Windows PowerShell 프로세스 취소 테스트의 `&` 호출 연산자와 테스트 전용 command-policy 해제 반영
- Diff ignore 테스트에서 POSIX 전용 `shlex.quote(... -c ...)` 의존을 제거하고 임시 Python script 실행으로 교체
- 상태파일 테스트는 OS별 `Path` 렌더링이 아니라 제품 계약인 `C:/...` 정규화 문자열을 검증

## 완료 기준

- 전체 unittest GREEN
- Python compileall PASS
- JS syntax check PASS
- Qwen3.8 canary에서 reasoning-only 응답도 실제 추론 신호로 인정
- 비어 있는 choice message는 healthy로 오판하지 않음
