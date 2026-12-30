"""ASK tool contract: question validation, question interrupt, answer normalization.

The ASK tool is a *question*, not an approval. It reuses the HITL interrupt
transport (registry, resume token, binding validation, heartbeat, checkpoint)
because that is the only path wired to the stream, but it carries its own
``interrupt_type`` so the approval surface and the question surface never share
a renderer or a resolution semantic.

Contract boundaries owned here:

- A malformed question set is a tool error, never an interrupt. Interrupting the
  turn to show the owner a broken modal is worse than telling the model it got
  the shape wrong.
- A selection must name an option that was actually offered, or land in the
  explicit ``other`` free-text slot. Silently accepting an unknown label would
  let a resolver put words in the owner's mouth.
"""

from __future__ import annotations

from typing import Any

from kait_os_main.core.permissions.approval_policy import HITLInterrupt

TOOL_NAME = "ask"

MIN_QUESTIONS = 1
MAX_QUESTIONS = 4
MIN_OPTIONS = 2
MAX_OPTIONS = 4
MAX_HEADER_CHARS = 12

RESOLUTION_ANSWERED = "answered"
RESOLUTION_CANCELLED = "cancelled"

INTERRUPT_TYPE_QUESTION = "question"


class AskContractError(Exception):
    """A question set or an answer payload that ASK refuses to act on."""

    def __init__(self, code: str, message: str, *, path: str | None = None) -> None:
        self.code = code
        self.message = message
        self.path = path
        super().__init__(message)

    def to_error(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.path:
            payload["path"] = self.path
        return payload


def _require_text(value: Any, *, code: str, path: str, max_chars: int | None = None) -> str:
    if not isinstance(value, str):
        raise AskContractError(code, f"{path} must be a string", path=path)
    text = value.strip()
    if not text:
        raise AskContractError(code, f"{path} must not be empty", path=path)
    if max_chars is not None and len(text) > max_chars:
        raise AskContractError(
            code,
            f"{path} must be at most {max_chars} characters (got {len(text)})",
            path=path,
        )
    return text


def _normalize_option(raw: Any, *, path: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise AskContractError("ASK_OPTION_INVALID", f"{path} must be an object", path=path)
    unknown = set(raw.keys()) - {"label", "description"}
    if unknown:
        raise AskContractError(
            "ASK_OPTION_INVALID",
            f"{path} has unsupported fields: {', '.join(sorted(unknown))}",
            path=path,
        )
    return {
        "label": _require_text(raw.get("label"), code="ASK_OPTION_INVALID", path=f"{path}.label"),
        "description": _require_text(
            raw.get("description"), code="ASK_OPTION_INVALID", path=f"{path}.description"
        ),
    }


def _normalize_question(raw: Any, *, index: int) -> dict[str, Any]:
    path = f"questions[{index}]"
    if not isinstance(raw, dict):
        raise AskContractError("ASK_QUESTION_INVALID", f"{path} must be an object", path=path)

    unknown = set(raw.keys()) - {"question", "header", "multi_select", "options"}
    if unknown:
        raise AskContractError(
            "ASK_QUESTION_INVALID",
            f"{path} has unsupported fields: {', '.join(sorted(unknown))}",
            path=path,
        )

    question_text = _require_text(
        raw.get("question"), code="ASK_QUESTION_INVALID", path=f"{path}.question"
    )
    header = _require_text(
        raw.get("header"),
        code="ASK_HEADER_INVALID",
        path=f"{path}.header",
        max_chars=MAX_HEADER_CHARS,
    )

    multi_select = raw.get("multi_select", False)
    if not isinstance(multi_select, bool):
        raise AskContractError(
            "ASK_QUESTION_INVALID",
            f"{path}.multi_select must be a boolean",
            path=f"{path}.multi_select",
        )

    raw_options = raw.get("options")
    if not isinstance(raw_options, list):
        raise AskContractError(
            "ASK_OPTIONS_INVALID", f"{path}.options must be an array", path=f"{path}.options"
        )
    if not (MIN_OPTIONS <= len(raw_options) <= MAX_OPTIONS):
        raise AskContractError(
            "ASK_OPTIONS_INVALID",
            f"{path}.options must hold {MIN_OPTIONS}-{MAX_OPTIONS} options (got {len(raw_options)})",
            path=f"{path}.options",
        )

    options = [
        _normalize_option(option, path=f"{path}.options[{option_index}]")
        for option_index, option in enumerate(raw_options)
    ]
    labels = [option["label"] for option in options]
    if len(set(labels)) != len(labels):
        raise AskContractError(
            "ASK_OPTIONS_INVALID",
            f"{path}.options must not repeat a label",
            path=f"{path}.options",
        )

    return {
        "question": question_text,
        "header": header,
        "multi_select": multi_select,
        "options": options,
    }


def normalize_questions(params: Any) -> list[dict[str, Any]]:
    """Validate the model-supplied question set into its canonical shape."""

    source = params if isinstance(params, dict) else {}
    unknown = set(source.keys()) - {"questions"}
    if unknown:
        raise AskContractError(
            "ASK_INPUT_INVALID",
            f"ask accepts only 'questions' (unsupported: {', '.join(sorted(unknown))})",
        )

    raw_questions = source.get("questions")
    if not isinstance(raw_questions, list):
        raise AskContractError("ASK_INPUT_INVALID", "questions must be an array", path="questions")
    if not (MIN_QUESTIONS <= len(raw_questions) <= MAX_QUESTIONS):
        raise AskContractError(
            "ASK_INPUT_INVALID",
            f"questions must hold {MIN_QUESTIONS}-{MAX_QUESTIONS} entries (got {len(raw_questions)})",
            path="questions",
        )

    questions = [
        _normalize_question(question, index=index) for index, question in enumerate(raw_questions)
    ]
    headers = [question["header"] for question in questions]
    if len(set(headers)) != len(headers):
        # The header is the answer key. Duplicates would make the resolved
        # selection ambiguous, so this has to fail before the owner ever sees it.
        raise AskContractError(
            "ASK_HEADER_INVALID", "questions must not repeat a header", path="questions"
        )
    return questions


class AskInterrupt(HITLInterrupt):
    """Question interrupt: pauses the tool loop to collect an owner decision.

    Subclasses HITLInterrupt so every layer that already re-raises or inspects a
    HITL interrupt keeps working unchanged, but reports its own interrupt_type so
    the approval renderer never receives a question.
    """

    def __init__(
        self,
        *,
        questions: list[dict[str, Any]],
        tool_call_id: str | None = None,
    ) -> None:
        self.questions = questions
        self.tool_call_id = tool_call_id
        super().__init__(
            tool_name=TOOL_NAME,
            skeleton_args={"questions": questions},
            reason=questions[0]["question"] if questions else "질문에 답해주세요.",
            risk_level="safe",
        )

    def to_interrupt_info(self) -> dict[str, Any]:
        info = dict(super().to_interrupt_info())
        info["interrupt_type"] = INTERRUPT_TYPE_QUESTION
        info["input_type"] = INTERRUPT_TYPE_QUESTION
        info["questions"] = self.questions
        # `choices` stays a flat string list because the approval surface already
        # reads it that way. It is a degraded projection for clients that have not
        # learned `questions`, never the authority for the question set.
        info["choices"] = [option["label"] for option in self.questions[0]["options"]] if self.questions else []
        if self.tool_call_id:
            info["tool_call_id"] = self.tool_call_id
        return info


def _coerce_selected(value: Any, *, path: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, list):
        selected: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise AskContractError(
                    "ASK_ANSWER_INVALID", f"{path} must hold strings", path=path
                )
            text = item.strip()
            if text:
                selected.append(text)
        return selected
    raise AskContractError(
        "ASK_ANSWER_INVALID", f"{path} must be a string or an array of strings", path=path
    )


def _optional_text(value: Any, *, path: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AskContractError("ASK_ANSWER_INVALID", f"{path} must be a string", path=path)
    text = value.strip()
    return text or None


def _answer_entries(raw_answer: Any) -> list[dict[str, Any]]:
    """Accept the several shapes a resolver may reasonably send."""

    payload = raw_answer
    if isinstance(payload, dict) and "answers" in payload:
        payload = payload.get("answers")

    if isinstance(payload, list):
        entries: list[dict[str, Any]] = []
        for index, item in enumerate(payload):
            if not isinstance(item, dict):
                raise AskContractError(
                    "ASK_ANSWER_INVALID",
                    f"answers[{index}] must be an object",
                    path=f"answers[{index}]",
                )
            entries.append(item)
        return entries

    if isinstance(payload, dict):
        entries = []
        for header, value in payload.items():
            if isinstance(value, dict):
                entries.append({**value, "header": header})
            else:
                entries.append({"header": header, "selected": value})
        return entries

    raise AskContractError("ASK_ANSWER_INVALID", "answer must be an object or an array", path="answer")


def normalize_answer(raw_answer: Any, questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bind a resolver payload to the questions that were actually asked."""

    entries = _answer_entries(raw_answer)
    by_header: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(entries):
        header = _require_text(
            entry.get("header"), code="ASK_ANSWER_INVALID", path=f"answers[{index}].header"
        )
        if header in by_header:
            raise AskContractError(
                "ASK_ANSWER_INVALID",
                f"answers repeats header '{header}'",
                path=f"answers[{index}].header",
            )
        by_header[header] = entry

    posed_headers = {question["header"] for question in questions}
    unknown_headers = set(by_header) - posed_headers
    if unknown_headers:
        raise AskContractError(
            "ASK_ANSWER_INVALID",
            f"answer names questions that were not asked: {', '.join(sorted(unknown_headers))}",
            path="answers",
        )

    resolved: list[dict[str, Any]] = []
    for question in questions:
        header = question["header"]
        entry = by_header.get(header)
        if entry is None:
            raise AskContractError(
                "ASK_ANSWER_INCOMPLETE",
                f"no answer for question '{header}'",
                path=f"answers.{header}",
            )

        path = f"answers.{header}"
        selected = _coerce_selected(entry.get("selected"), path=f"{path}.selected")
        other = _optional_text(entry.get("other"), path=f"{path}.other")
        notes = _optional_text(entry.get("notes"), path=f"{path}.notes")

        labels = {option["label"] for option in question["options"]}
        unknown_labels = [label for label in selected if label not in labels]
        if unknown_labels:
            # A resolver that wants to submit something outside the offered set
            # must say so explicitly through `other`; it must not be able to
            # invent an option label the owner never saw.
            raise AskContractError(
                "ASK_ANSWER_INVALID",
                (
                    f"{path}.selected holds labels that were not offered: "
                    f"{', '.join(unknown_labels)}. Free text belongs in 'other'."
                ),
                path=f"{path}.selected",
            )

        total = len(selected) + (1 if other else 0)
        if total == 0:
            raise AskContractError(
                "ASK_ANSWER_INCOMPLETE", f"{path} holds no selection", path=path
            )
        if not question["multi_select"] and total > 1:
            raise AskContractError(
                "ASK_ANSWER_INVALID",
                f"{path} is single-select but holds {total} selections",
                path=path,
            )

        # Absent optional fields are omitted, not emitted as null — the UTCP
        # output contract treats nullable declarations as schema noise.
        entry_out: dict[str, Any] = {
            "header": header,
            "question": question["question"],
            "selected": selected,
        }
        if other:
            entry_out["other"] = other
        if notes:
            entry_out["notes"] = notes
        resolved.append(entry_out)

    return resolved


__all__ = [
    "AskContractError",
    "AskInterrupt",
    "INTERRUPT_TYPE_QUESTION",
    "MAX_HEADER_CHARS",
    "MAX_OPTIONS",
    "MAX_QUESTIONS",
    "MIN_OPTIONS",
    "MIN_QUESTIONS",
    "RESOLUTION_ANSWERED",
    "RESOLUTION_CANCELLED",
    "TOOL_NAME",
    "normalize_answer",
    "normalize_questions",
]
