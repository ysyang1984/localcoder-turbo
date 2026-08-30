# Continue 연동

Intel OpenVINO 공식 VS Code Local Assistant 예제와 같은 방식입니다.

Continue 설정 파일에 다음을 사용하십시오.

```yaml
name: LocalCoder Turbo
version: 1.0.0
schema: v1

models:
  - name: OVMS Qwen3-Coder-30B-A3B-Instruct
    provider: openai
    model: Qwen3-Coder-30B-A3B-Instruct
    apiKey: unused
    apiBase: http://127.0.0.1:8000/v3
    roles:
      - chat
      - edit
      - apply
      - autocomplete
    capabilities:
      - tool_use
    autocompleteOptions:
      maxPromptTokens: 500
      debounceDelay: 124
      modelTimeout: 400
      useCache: true
      onlyMyCode: true

context:
  - provider: code
  - provider: diff
  - provider: terminal
  - provider: problems
  - provider: folder
  - provider: codebase
```

## 속도 팁

자동완성까지 30B 모델로 쓰면 코드베이스/IDE 상태에 따라 부담이 생길 수 있습니다.
채팅/에이전트는 30B를 사용하고, 자동완성은 더 작은 별도 모델로 분리하면 체감이 더 좋아질 수 있습니다.
