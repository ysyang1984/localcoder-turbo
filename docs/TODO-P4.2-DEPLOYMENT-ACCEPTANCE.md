# P4.2 Clean-PC Deployment Acceptance TODO

모든 코드 검증 후 실제 Windows 11 새 PC/VM에서 수행한다.

- [ ] 관리자 권한 없는 계정에서 `INSTALL-WINDOWS.bat`
- [ ] 경로에 공백/한글 사용자명 환경
- [ ] Python 미설치 상태 → First Run 설치/안내
- [ ] Git/ripgrep 미설치 상태 → 설치/안내
- [ ] WebUI 최초 기동 및 배포/진단 Wizard
- [ ] Program/Data/Models 경로가 서로 분리됨
- [ ] Coder OVMS runtime 준비 및 모델 최초 다운로드
- [ ] WebUI 재부팅 후 마지막 작업 폴더/설정 복원
- [ ] 사용자 데이터 Backup → 설정 변경 → Restore → 복구
- [ ] 패치 ZIP 업데이트 성공
- [ ] 의도적으로 깨진 패치 → health check 실패 → 자동 rollback
- [ ] Uninstall 기본 실행 → 사용자 데이터/모델 보존
- [ ] 재설치 후 기존 데이터 재사용
- [ ] Portable ZIP을 별도 폴더에서 실행
- [ ] Portable 삭제 후 레지스트리/사용자 데이터 잔존 없음
- [ ] embeddinggemma 선택 설치/미설치 fallback
- [ ] 인터넷 끊김 상태에서 기존 모델/CodeMirror/IDE 기능 동작
