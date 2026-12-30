"""Plain-Korean explanations for collapsed error incidents.

The error ledger's job is not to show more logs; it is to tell the owner what
broke, whose side it broke on, and what to look at next -- in language a primary
schooler can read. This module owns that translation layer.

Matching is table-driven: an ordered tuple of rules, each a regex plus a builder.
Rules R1..R11 come from `explain_rules_draft.md` and every one of them was
observed in this backend's own JSONL traces between 2026-07-26 and 2026-07-28.
No speculative rule is registered here.

Two invariants matter more than coverage:

* An error that matches nothing is still surfaced, as `UNCLASSIFIED`. Silently
  dropping an unexplained error is the worst failure mode this module can have.
* When the cause is not established, `whose_fault` is `'unknown'` and
  `confidence` is `'heuristic'`. A guess is never written as a fact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from kait_os_main.core.common.error_taxonomy import ErrorCategory

if TYPE_CHECKING:
    from kait_os_main.core.common.observability.error_fingerprint import ErrorIncident


UNCLASSIFIED_RULE_ID = "UNCLASSIFIED"

# whose_fault vocabulary (spec 3.2). 'unknown' is the honest default, not a gap.
FAULT_OURS = "ours"
FAULT_PROVIDER = "provider"
FAULT_USER = "user"
FAULT_UNKNOWN = "unknown"

# severity vocabulary (spec 3.2 + rule pack severity table).
SEVERITY_BLOCKING = "blocking"
SEVERITY_DEGRADED = "degraded"
SEVERITY_BENIGN = "benign"
SEVERITY_WATCH = "watch"

CONFIDENCE_CONFIRMED = "confirmed"
CONFIDENCE_HEURISTIC = "heuristic"


@dataclass(frozen=True, slots=True)
class ErrorExplanation:
    """One human-readable verdict about a collapsed incident."""

    title: str
    what_happened: str
    why: str
    whose_fault: str
    impact: str
    where_to_look: str
    severity: str
    rule_id: str
    confidence: str


def explain(incident: ErrorIncident, *, category: str | None = None) -> ErrorExplanation:
    """Translate one incident into plain Korean.

    `category` is the machine classification (`ErrorCategory` value) used only as
    the fallback key when no rule matches; a matched rule always wins over it.
    """

    haystack = _build_haystack(incident)
    level = _normalize_level(incident.root_level)

    for rule in _RULES:
        if rule.levels is not None and level not in rule.levels:
            continue
        if rule.pattern.search(haystack):
            return rule.build(incident, haystack)

    return _build_unclassified(incident, category)


# ---------------------------------------------------------------------------
# matching input
# ---------------------------------------------------------------------------


def _build_haystack(incident: ErrorIncident) -> str:
    """Text the rules are matched against.

    `canonical_message` is capped at 200 chars upstream, so a signature can be
    truncated out of it; the terminal frame and the representative traceback are
    joined in so exception type names stay reachable.
    """

    parts = (
        incident.canonical_message,
        incident.terminal_frame,
        incident.representative_traceback,
    )
    return "\n".join(str(part) for part in parts if part)


def _normalize_level(level: object) -> str:
    return str(level or "").strip().upper()


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------


def _provider_hint(incident: ErrorIncident) -> str:
    """'openai / gpt-5' style hint, or an honest note that it was not recorded."""

    provider = str(incident.provider or "").strip()
    model = str(incident.model or "").strip()
    if provider and model:
        return f"이번 기록은 {provider}의 {model}입니다."
    if provider:
        return f"이번 기록에 남은 회사 이름은 {provider}입니다."
    if model:
        return f"이번 기록에 남은 모델 이름은 {model}입니다."
    return "이번 기록에는 어느 회사·어느 모델인지가 남아 있지 않습니다."


def _seen_window(incident: ErrorIncident) -> str:
    first = str(incident.first_seen or "").strip()
    last = str(incident.last_seen or "").strip()
    if first and last and first != last:
        return f"이 사건은 {first}부터 {last}까지 기록에 남아 있습니다."
    if last:
        return f"이 사건은 {last}에 기록됐습니다."
    return "이 사건이 언제 났는지는 기록에 남아 있지 않습니다."


# ---------------------------------------------------------------------------
# rule builders (R1~R11) -- 순서는 _RULES 튜플이 정한다
# ---------------------------------------------------------------------------


def _build_r10(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="서로 순서를 기다립니다",
        what_happened=(
            "여러 AI가 같은 물건을 동시에 쓰려고 줄을 서 있습니다. "
            "고장이 난 것이 아니라, 앞사람이 끝나기를 기다리느라 느려지는 중입니다."
        ),
        why=(
            "한 번에 한 명만 쓸 수 있게 잠금을 걸어 둔 자리가 있는데, "
            "그 자리를 원하는 요청이 한꺼번에 몰렸습니다. 이 줄은 우리가 만든 것입니다."
        ),
        whose_fault=FAULT_OURS,
        impact=(
            "지금 당장 답이 사라지지는 않습니다. 다만 줄이 길어지면 대기가 길어지고, "
            "기다리다 지쳐 끊기는 일(R1)이 뒤따라 나오는 것을 여러 번 봤습니다."
        ),
        where_to_look=(
            "얼마나 오래 기다렸는지(wait 값)와, 같은 시간대에 R1(연결 끊김)이 늘었는지를 "
            "나란히 봅니다. 이 줄은 사고의 앞선 신호로 쓰는 것입니다."
        ),
        severity=SEVERITY_WATCH,
        rule_id="R10",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r11(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="한 번 삐끗해 다시 걸었어요",
        what_happened=(
            "아직 죽지 않았습니다. AI 회사 쪽과의 연결이 한 번 삐끗해서 "
            "우리가 곧바로 다시 걸었고, 그 다시 건 사실이 기록으로 남은 것입니다."
        ),
        why=(
            "상대편 서버가 잠깐 흔들릴 때 나는 소리입니다. 한두 번은 정상 범위지만, "
            "이 숫자가 갑자기 늘면 곧 진짜로 끊기는 일(R1)이 터집니다."
        ),
        whose_fault=FAULT_PROVIDER,
        impact=(
            "이번 요청 자체는 대체로 살아남습니다. 대신 답이 느려지고, "
            "다시 걸기가 계속 실패하면 그때부터 답이 통째로 사라집니다."
        ),
        where_to_look=(
            f"{_provider_hint(incident)} 이 줄의 개수를 R1과 같은 화면에 놓고 보면 "
            "'왜 갑자기 죽었지'가 한눈에 보입니다."
        ),
        severity=SEVERITY_WATCH,
        rule_id="R11",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r1(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="AI 회사 서버가 끊었어요",
        what_happened=(
            "AI에게 글을 써 달라고 부탁했는데, 상대편(AI 회사) 서버가 도중에 "
            "'지금 내 쪽에 문제가 생겼다'며 전화를 끊어 버렸습니다. 그래서 답이 오다가 멈췄습니다."
        ),
        why=(
            "우리 코드가 틀려서가 아니라 상대편이 먼저 끊었습니다. "
            "다만 우리는 한 번만 다시 걸어 보고 포기하기 때문에, "
            "두 번째도 끊기면 그 대답은 그대로 사라집니다. 이 '한 번만' 규칙은 우리가 정한 것입니다."
        ),
        whose_fault=FAULT_PROVIDER,
        impact=(
            "이 요청은 답을 받지 못했습니다. 같은 시각에 여러 개가 몰리면 "
            "AI 여러 대가 한꺼번에 멈춘 것처럼 보입니다."
        ),
        where_to_look=(
            f"{_provider_hint(incident)} 어느 회사·어느 모델에서 났는지, 그 시각에 요청이 몇 개나 "
            "몰렸는지를 봅니다. 같은 시간대에 '다시 걸었다'(R11)가 늘었는지도 함께 봅니다."
        ),
        severity=SEVERITY_BLOCKING,
        rule_id="R1",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r3(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="시작 기록이 너무 커요",
        what_happened=(
            "AI를 깨울 때 '지난번에 무슨 얘기를 했었지' 하고 붙여 주는 과거 기록이 너무 커서, "
            "본론을 시작하기도 전에 자리가 꽉 찼습니다."
        ),
        why=(
            "AI가 한 번에 읽을 수 있는 글자 수에는 한도가 있습니다. "
            "과거 기록을 얼마나 붙일지 정하는 것은 우리 규칙인데, 그 규칙이 한도를 넘겼습니다."
        ),
        whose_fault=FAULT_OURS,
        impact="이 AI는 첫 마디도 시작하지 못했습니다.",
        where_to_look=(
            "허용된 자리(prompt_budget)와 실제로 필요했던 양(required_tokens)을 나란히 봅니다. "
            "둘의 차이가 곧 얼마나 덜어 내야 하는지입니다."
        ),
        severity=SEVERITY_BLOCKING,
        rule_id="R3",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r2(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="대화가 너무 길어요",
        what_happened=(
            "AI가 한 번에 읽을 수 있는 글자 수에는 정해진 한도가 있습니다. "
            "대화가 길어져 그 한도를 넘겼는데, 길이를 줄여 주는 기능이 이번 모드에서는 꺼져 있어서 "
            "그냥 포기했습니다."
        ),
        why=(
            "넘긴 양이 아주 조금이어도 줄여 주는 장치가 없으면 통째로 실패합니다. "
            "07-28 사례는 한도의 100.4%, 겨우 1,192글자를 넘겨서 죽었습니다. "
            "줄이는 규칙은 우리가 만든 것입니다."
        ),
        whose_fault=FAULT_OURS,
        impact="이 요청은 AI에게 전달조차 되지 못했습니다.",
        where_to_look=(
            "한도를 몇 % 넘겼는지를 먼저 봅니다. 101% 근처면 줄이는 규칙이 잘못된 것이고, "
            "500%면 애초에 너무 많이 담은 것입니다. 원인이 서로 다릅니다."
        ),
        severity=SEVERITY_BLOCKING,
        rule_id="R2",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r4(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="사람이 멈춘 것입니다",
        what_happened=(
            "이건 고장이 아닙니다. 누군가 정지 버튼을 눌렀거나 시스템이 그만하라고 해서 멈춘 것입니다."
        ),
        why=(
            "멈추는 동작도 기록에는 빨간 글씨(ERROR)로 찍히게 되어 있어서, "
            "겉보기에는 사고처럼 보입니다. 실제로는 정상 동작입니다."
        ),
        whose_fault=FAULT_USER,
        impact=(
            "누구의 잘못도 아니고 피해도 없습니다. 다만 07-26~27에만 49건이 나와서, "
            "이 줄이 진짜 에러 목록을 가리는 가장 큰 잡음입니다."
        ),
        where_to_look=(
            "따로 고칠 것은 없습니다. 이 줄은 목록에서 접어 두고, "
            "'멈춘 적 없는데 이 줄이 났다'는 경우에만 들여다봅니다."
        ),
        severity=SEVERITY_BENIGN,
        rule_id="R4",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r5(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    """Tool execution failure. 하위 분류는 메시지 안의 신호로 갈린다."""

    if _R5_ACCESS_DENIED.search(haystack):
        return ErrorExplanation(
            title="이 기능은 안 열려 있어요",
            what_happened=(
                "AI가 도구를 쓰려고 했는데, '너에게는 이 기능을 열어 주지 않았다'며 거절당했습니다."
            ),
            why=(
                "코드가 고장 난 것이 아니라, 이 AI에게 그 도구를 쓸 권한을 아직 안 준 상태입니다. "
                "권한은 사람이 설정에서 정합니다."
            ),
            whose_fault=FAULT_USER,
            impact="AI는 살아 있고, 그 도구 하나만 못 썼습니다. 대답의 일부가 비었을 수 있습니다.",
            where_to_look=(
                "이 AI의 도구 권한 설정을 봅니다. 일부러 막은 것이면 정상이고, "
                "열어 줘야 하는 도구였다면 설정을 고치면 끝납니다."
            ),
            severity=SEVERITY_DEGRADED,
            rule_id="R5",
            confidence=CONFIDENCE_CONFIRMED,
        )

    if _R5_FILE_ERROR.search(haystack):
        return ErrorExplanation(
            title="파일을 못 찾았어요",
            what_happened=(
                "AI가 파일을 읽거나 쓰려다 실패했습니다. 파일이 그 자리에 없었거나, 열 수 없었습니다."
            ),
            why=(
                "AI가 없는 경로를 짚었을 수도 있고, 파일이 정말 사라졌을 수도 있습니다. "
                "이 줄만으로는 둘 중 어느 쪽인지 아직 알 수 없습니다."
            ),
            whose_fault=FAULT_UNKNOWN,
            impact="AI는 살아 있고, 그 파일 작업 하나만 실패했습니다.",
            where_to_look=(
                "어떤 도구(tool_name)가 어떤 오류 번호(error_code)로 실패했는지, "
                "그리고 그 경로가 실제로 있는지를 확인합니다."
            ),
            severity=SEVERITY_DEGRADED,
            rule_id="R5",
            confidence=CONFIDENCE_HEURISTIC,
        )

    return ErrorExplanation(
        title="도구가 헛손질했어요",
        what_happened=(
            "AI가 도구(파일 읽기, 검색 같은 것)를 쓰려다 실패했습니다. "
            "AI 자체는 살아 있고, 그 도구 하나만 헛손질했습니다."
        ),
        why=(
            "이 줄만으로는 도구 안쪽에서 무엇이 잘못됐는지까지는 알 수 없습니다. "
            "권한 문제인지, 파일 문제인지, 도구 자체의 버그인지는 아직 가려지지 않았습니다."
        ),
        whose_fault=FAULT_UNKNOWN,
        impact="대답은 나왔지만 일부가 비었거나 틀렸을 수 있습니다.",
        where_to_look=(
            "어떤 도구(tool_name)가 어떤 오류 번호(error_code)로 실패했는지를 먼저 봅니다. "
            "같은 도구가 반복해서 실패하면 그 도구를 따로 파야 합니다."
        ),
        severity=SEVERITY_DEGRADED,
        rule_id="R5",
        confidence=CONFIDENCE_HEURISTIC,
    )


def _build_r6(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="옛 대화 찾기가 늦었어요",
        what_happened=(
            "예전 대화를 찾아보려 했는데, 저장소가 정해진 시간 안에 답을 주지 못해서 "
            "찾기를 포기했습니다."
        ),
        why=(
            "찾는 방식이 느려서 제한 시간을 넘겼습니다. 이 찾기 기능은 우리가 만든 것이라 "
            "우리 쪽 문제입니다. 다만 '예전에 알려진 검색 느림 문제와 같은 뿌리인지'는 "
            "아직 확인되지 않았습니다. 같다고 단정하지 마십시오."
        ),
        whose_fault=FAULT_OURS,
        impact=(
            "AI는 계속 동작합니다. 대신 과거 대화를 참고하지 못한 채로 답했기 때문에 "
            "'그건 지난번에 얘기했잖아'가 통하지 않았을 수 있습니다."
        ),
        where_to_look=(
            "무엇을 몇 글자로 찾았는지, 그때 저장소가 얼마나 바빴는지를 봅니다. "
            "같은 검색어에서 반복되는지도 확인합니다."
        ),
        severity=SEVERITY_DEGRADED,
        rule_id="R6",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r7(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="바깥 프로그램 연결이 끊김",
        what_happened=(
            "우리가 실행시킨 바깥 프로그램의 입력 연결선이 정리될 때 나는 소리입니다."
        ),
        why=(
            "shell 실행기가 입력 연결선을 닫고 그 마감을 기다리다가, 기다림이 시간 초과나 취소로 끊기면 "
            "asyncio가 공유하는 마감 표시(future)까지 취소됐습니다. 그 뒤 진짜 끊김 알림이 오면 "
            "이미 취소된 표시에 결과를 쓰려다 이 오류가 납니다. 2026-09-04에 실제 프로세스로 재현해 확인했고, "
            "이제 실행기는 마감을 기다리지 않습니다."
        ),
        whose_fault=FAULT_OURS,
        impact=(
            "명령 결과에는 피해가 없었습니다. 2026-09-03 사례에서 같은 시각의 shell 도구 호출은 정상 완료했습니다. "
            "수정 뒤에도 이 줄이 보이면 옛 코드로 도는 워커이거나 새 원인입니다."
        ),
        where_to_look=(
            "먼저 워커가 수정 이후 시작됐는지 봅니다. 그래도 나면 tools/handlers/terminal/command_runner.py의 "
            "_close_subprocess_stdin_writer 밖에서 누가 stdin.wait_closed()를 기다리는지 찾습니다."
        ),
        severity=SEVERITY_WATCH,
        rule_id="R7",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r8(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="도구 조립에 실패했어요",
        what_happened=(
            "도구 하나가 부품이 빠져서 조립이 안 된 상태였습니다. 그 도구는 통째로 사용할 수 없었습니다."
        ),
        why=(
            "도구를 불러오는 중에 필요한 파일이나 이름을 찾지 못했습니다. "
            "07-26 사례는 파일을 고치던 도중에 잠깐 깨졌던 것입니다."
        ),
        whose_fault=FAULT_OURS,
        impact=(
            "그 도구가 필요한 작업은 전부 실패합니다. "
            "다만 파일을 고치고 다시 켜면 스스로 정상으로 돌아옵니다."
        ),
        where_to_look=(
            f"{_seen_window(incident)} 가장 먼저 볼 것은 '지금도 나는가, 옛날에만 났는가'입니다. "
            "마지막 발생 시각이 오래됐으면 이미 나은 것이고, 오늘 것이면 지금 깨져 있는 것입니다."
        ),
        severity=SEVERITY_BLOCKING,
        rule_id="R8",
        confidence=CONFIDENCE_CONFIRMED,
    )


def _build_r9(incident: ErrorIncident, haystack: str) -> ErrorExplanation:
    return ErrorExplanation(
        title="말한 내용 저장 실패",
        what_happened=(
            "AI가 한 말을 저장하려다 실패했습니다. 화면에는 보였는데 기록에는 안 남았을 수 있습니다."
        ),
        why="저장하는 쪽은 전부 우리가 만든 부분입니다. 우리 잘못입니다.",
        whose_fault=FAULT_OURS,
        impact=(
            "겉으로는 멀쩡해 보이는 유형이라 눈에 잘 띄지 않습니다. "
            "그래서 개수가 적어도 우선순위는 높게 봐야 합니다. "
            "다만 이 줄이 실제로 대화 유실로 이어졌는지는 아직 확인되지 않았습니다."
        ),
        where_to_look=(
            "그 대화방을 열어서 해당 차례가 실제로 남아 있는지 눈으로 확인합니다. "
            "화면에는 있었는데 다시 들어가니 없다면, 그게 유실의 증거입니다."
        ),
        severity=SEVERITY_DEGRADED,
        rule_id="R9",
        confidence=CONFIDENCE_CONFIRMED,
    )


# ---------------------------------------------------------------------------
# rule table
# ---------------------------------------------------------------------------


_R5_ACCESS_DENIED = re.compile(r"access denied", re.IGNORECASE)
_R5_FILE_ERROR = re.compile(r"error_code\s*=\s*[\"']?FS", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _ExplanationRule:
    """One ordered matcher. `levels` narrows a rule to a log tier when the rule
    pack declares it as a tier-specific signal (R10/R11 are WARNING-tier)."""

    rule_id: str
    pattern: re.Pattern[str]
    build: Callable[[ErrorIncident, str], ErrorExplanation]
    levels: frozenset[str] | None = None


# 순서가 계약이다.
# - R10/R11은 WARNING 티어 전용 선행 경보라 레벨 게이트로 먼저 걸러 낸다. 같은 문장이
#   ERROR로 올라오면 그건 이미 죽은 것이므로 아래 R1이 잡는다.
# - R3은 R2보다 구체적인 신호라 R2보다 앞에 둔다.
_RULES: tuple[_ExplanationRule, ...] = (
    _ExplanationRule(
        rule_id="R10",
        pattern=re.compile(
            r"distributed lock wait=|waited .*? for a search concurrency slot",
            re.IGNORECASE,
        ),
        build=_build_r10,
        levels=frozenset({"WARNING"}),
    ),
    _ExplanationRule(
        rule_id="R11",
        pattern=re.compile(
            r"Retrying after provider API error|Reconnecting stream transport",
            re.IGNORECASE,
        ),
        build=_build_r11,
        levels=frozenset({"WARNING"}),
    ),
    _ExplanationRule(
        rule_id="R1",
        pattern=re.compile(
            r"_ResponsesStreamProviderError"
            r"|An error occurred while processing your request"
            r"|help\.openai\.com",
        ),
        build=_build_r1,
    ),
    _ExplanationRule(
        rule_id="R3",
        pattern=re.compile(r"startup_history_block_exceeds_prompt_budget", re.IGNORECASE),
        build=_build_r3,
    ),
    _ExplanationRule(
        rule_id="R2",
        pattern=re.compile(
            r"Pre-call prompt overflow recovery unavailable|EXCEEDS budget",
            re.IGNORECASE,
        ),
        build=_build_r2,
    ),
    _ExplanationRule(
        rule_id="R4",
        pattern=re.compile(r"Recursion cancelled by system/user", re.IGNORECASE),
        build=_build_r4,
    ),
    _ExplanationRule(
        rule_id="R5",
        pattern=re.compile(
            r"stage=tool_execution_failed|Error executing tool ",
            re.IGNORECASE,
        ),
        build=_build_r5,
    ),
    _ExplanationRule(
        rule_id="R6",
        pattern=re.compile(r"\[Session Search\] Failed", re.IGNORECASE),
        build=_build_r6,
    ),
    _ExplanationRule(
        rule_id="R7",
        pattern=re.compile(r"SubprocessStreamProtocol\.pipe_connection_lost"),
        build=_build_r7,
    ),
    _ExplanationRule(
        rule_id="R8",
        pattern=re.compile(
            r"\[Native\] Failed to import module|Failed to load UTCP manual",
            re.IGNORECASE,
        ),
        build=_build_r8,
    ),
    _ExplanationRule(
        rule_id="R9",
        pattern=re.compile(
            r"Failed to upsert assistant message|Journal projection failed",
            re.IGNORECASE,
        ),
        build=_build_r9,
    ),
)

RULE_IDS: tuple[str, ...] = tuple(rule.rule_id for rule in _RULES)


# ---------------------------------------------------------------------------
# fallback
# ---------------------------------------------------------------------------


# 기계 분류(ErrorCategory)를 사람 말로 옮긴 것. 이건 '어느 서랍에 들어갔나'일 뿐이지
# 원인이 아니다. 그래서 아래 문장들은 전부 '아직 모른다'를 유지한다.
_CATEGORY_HINTS: dict[ErrorCategory, str] = {
    ErrorCategory.VALIDATION: "값이 규칙에 안 맞는다",
    ErrorCategory.TYPE_CHECK: "값의 종류가 안 맞는다",
    ErrorCategory.TIMEOUT: "기다리다 시간이 다 됐다",
    ErrorCategory.CANCELLATION: "도중에 그만뒀다",
    ErrorCategory.PERMISSION: "권한이 없다",
    ErrorCategory.RESOURCE: "필요한 것을 못 찾았다",
    ErrorCategory.CONFIGURATION: "설정이 빠졌거나 잘못됐다",
    ErrorCategory.CONCURRENCY: "동시에 쓰려다 부딪혔다",
    ErrorCategory.DATABASE: "저장소 쪽에서 났다",
    ErrorCategory.NETWORK: "연결이 안 됐거나 끊겼다",
    ErrorCategory.PROVIDER: "AI 회사 쪽과의 통신에서 났다",
    ErrorCategory.SERIALIZATION: "저장할 수 있는 형태로 바꾸다가 실패했다",
    ErrorCategory.UNKNOWN: "어느 갈래인지도 아직 모른다",
}


def _coerce_category(category: str | None) -> ErrorCategory:
    if not category:
        return ErrorCategory.UNKNOWN
    try:
        return ErrorCategory(str(category).strip().lower())
    except ValueError:
        return ErrorCategory.UNKNOWN


def _build_unclassified(incident: ErrorIncident, category: str | None) -> ErrorExplanation:
    """No rule matched. 숨기지 않고, 모른다고 그대로 올린다."""

    resolved = _coerce_category(category)
    hint = _CATEGORY_HINTS.get(resolved, _CATEGORY_HINTS[ErrorCategory.UNKNOWN])
    layer = str(incident.layer or "").strip() or "알 수 없는 곳"
    logger_name = str(incident.root_logger or "").strip() or "이름 없는 기록기"

    return ErrorExplanation(
        title="아직 설명이 없는 에러",
        what_happened=(
            "무언가 잘못됐다는 것은 확실합니다. 그런데 이 에러에 대해서는 "
            "아직 아무도 사람이 읽을 설명을 써 두지 않았습니다."
        ),
        why=(
            f"자동 분류로는 '{hint}' 쪽으로 보입니다. 하지만 이건 기계가 붙인 꼬리표일 뿐이고, "
            "진짜 원인은 아직 아무도 확인하지 않았습니다. 그래서 여기서는 추측을 쓰지 않습니다."
        ),
        whose_fault=FAULT_UNKNOWN,
        impact=(
            "무엇이 영향을 받았는지 아직 모릅니다. 모른다는 것 자체가 이 줄을 "
            "목록에 남겨 두는 이유입니다."
        ),
        where_to_look=(
            f"{layer} 쪽 '{logger_name}'가 남긴 원본 줄과 오류 추적을 그대로 읽는 것이 "
            "가장 빠릅니다. 원인을 알아내면 이 에러에도 규칙을 하나 만들어 두십시오."
        ),
        severity=SEVERITY_WATCH,
        rule_id=UNCLASSIFIED_RULE_ID,
        confidence=CONFIDENCE_HEURISTIC,
    )


__all__ = [
    "CONFIDENCE_CONFIRMED",
    "CONFIDENCE_HEURISTIC",
    "ErrorExplanation",
    "FAULT_OURS",
    "FAULT_PROVIDER",
    "FAULT_UNKNOWN",
    "FAULT_USER",
    "RULE_IDS",
    "SEVERITY_BENIGN",
    "SEVERITY_BLOCKING",
    "SEVERITY_DEGRADED",
    "SEVERITY_WATCH",
    "UNCLASSIFIED_RULE_ID",
    "explain",
]
