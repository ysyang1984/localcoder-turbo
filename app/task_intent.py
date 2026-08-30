"""사용자 요청을 읽기/변경/실행 의도로 가볍게 분류한다.

로컬 모델에게 의도 분류를 한 번 더 시키면 TTFT만 늘어난다. 명백한 동사
패턴으로 먼저 분류하고, 모호한 요청은 파일을 건드리지 않는 READ_ONLY로 둔다.
"""
from __future__ import annotations

from enum import Enum
import re


class TaskIntent(str, Enum):
    READ_ONLY = "read_only"
    MUTATION = "mutation"
    EXECUTION = "execution"


# "수정 요지가 있는지", "수정 방향 알려줘"처럼 수정이라는 단어가 있어도
# 실제 변경을 요구하지 않는 표현은 먼저 읽기 요청으로 분리한다.
_READ_ONLY_META_RE = re.compile(
    r"(?i)(수정\s*(요지|방향|필요|사항|포인트|할\s*부분)|개선\s*(요지|여지|방향|점)|"
    r"문제점|어떤\s*부분.*(고쳐|바꿔)|what\s+(should|needs)\s+.*(change|fix))"
)
_MUTATION_RE = re.compile(
    r"(?i)(만들어|만들고|생성해|생성하|수정해|수정하|고쳐|고치고|추가해|추가하|"
    r"삭제해|삭제하|제거해|변경해|변경하|바꿔|구현해|구현하|적용해|적용하|"
    r"반영해|반영하|리팩터링해|리팩터링하|꾸며|꾸미고|작성해|작성하|저장해|덮어써|"
    r"(?:파일|폴더)?\s*생성(?:해|하|\s|$)|(?:파일에\s*)?써(?:줘|라|\s|$)|기록해|기록하|"
    r"\bcreate\b|\bedit\b|\bmodify\b|\bupdate\b|\bfix\b|\badd\b|\bremove\b|"
    r"\bdelete\b|\bimplement\b|\brefactor\b|\brewrite\b|\bgenerate\b|\bstyle\b)"
)
_EXECUTION_RE = re.compile(
    r"(?i)(실행해|실행하|돌려|테스트해|테스트하|검증해|검증하|빌드해|빌드하|"
    r"컴파일해|컴파일하|배포해|배포하|docker\s+(compose|build|run)|pytest|unittest|"
    r"\brun\b|\btest\b|\bbuild\b|\bcompile\b|\bdeploy\b)"
)

_NEGATED_MUTATION_RE = re.compile(
    r"(?i)(?:수정|변경|생성|삭제|제거|추가|적용|반영|구현|작성|저장)\s*하지\s*(?:마|말고|않(?:고|아|도록)?)|"
    r"(?:고치|바꾸|만들|꾸미|건드리)\s*지\s*(?:마|말고|않(?:고|아|도록)?)|"
    r"\b(?:do\s+not|don't|dont)\s+(?:modify|edit|change|create|delete|remove|add|rewrite|update)\b|"
    r"\bwithout\s+(?:modifying|editing|changing)\b"
)

_READ_RE = re.compile(
    r"(?i)(분석|요약|설명|찾아|검색|확인|검토|비교|알려|읽어|구조|원인|"
    r"analy[sz]e|summari[sz]e|explain|inspect|review|compare|find|search|show)"
)


def classify_task_intent(prompt: str) -> TaskIntent:
    text = (prompt or "").strip()
    # "수정하지 마", "do not modify" 같은 금지 표현의 동사를
    # 긍정적인 변경 요청으로 오인하지 않도록 먼저 제거한다.
    # 다만 같은 문장 뒤의 실제 변경 요청(예: "기존 파일은 수정하지 말고 새 파일 만들어줘")은
    # 남아 있으므로 아래 MUTATION 판정에서 정상적으로 잡힌다.
    intent_text = _NEGATED_MUTATION_RE.sub(" ", text)
    if _READ_ONLY_META_RE.search(text) and not re.search(r"(?i)(수정해|고쳐|반영해|적용해|진행해)", intent_text):
        return TaskIntent.READ_ONLY
    if _MUTATION_RE.search(intent_text):
        return TaskIntent.MUTATION
    if _EXECUTION_RE.search(text):
        return TaskIntent.EXECUTION
    if _READ_RE.search(text):
        return TaskIntent.READ_ONLY
    return TaskIntent.READ_ONLY


def intent_instruction(intent: TaskIntent) -> str:
    if intent is TaskIntent.MUTATION:
        return (
            "작업 의도: MUTATION. 사용자가 실제 변경을 요청했다. 설명만 하고 끝내지 말고 "
            "필요한 파일 도구를 사용해 변경하고 검증하라."
        )
    if intent is TaskIntent.EXECUTION:
        return (
            "작업 의도: EXECUTION. 우선 현재 파일을 함부로 수정하지 말고 요청된 실행/테스트/빌드를 수행하라. "
            "실패 원인을 고치라는 명시적 요청이 있을 때만 파일을 변경하라."
        )
    return (
        "작업 의도: READ_ONLY. 분석/요약/확인 요청이다. 파일을 생성·수정·삭제하지 마라. "
        "필요한 읽기/검색 도구만 사용하고 결과를 근거로 답하라."
    )
