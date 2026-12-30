"""Compile bound UTCP tools and the latest observation into one System One tick.

Pure and provider-free: no I/O, no TypeSafe call, no decision thresholds. The
System One tool loop owns observing, calling TypeSafe, confidence policy and
executing through the tool gate. This module only

1. builds one speculative fan-out request per tick (docs.typesafe.ai/patterns/fan-out):
   the next operation, every argument any feasible operation may need, whether the
   goal is done and whether the previous step worked, all in one parallel call; and
2. decodes the answers back into a ``{"name", "args"}`` tool call.

Tools opt in through model-agnostic UTCP extensions. The ``x-kait-`` prefix is
stripped from provider-facing schemas (``llm_direct.utils.contracts.tool_schema``),
so LLM processors never see them.

- ``metadata["x-kait-choice-actions"]``: ``{action: {"description", "optional"?,
  "group"?, "idle"?}}`` allowlist for flat-action tools, or ``{"description"}`` for
  single-shape tools. ``group`` names the ``required_any`` group to bind (default:
  the first fully sourced one); ``idle`` marks an operation that only waits for the
  world to change (the loop budgets it separately and never counts it as a stall).
  A tool without it offers nothing (default deny).
- ``metadata["x-kait-choice-observation"]``: ``{"action"?, "args"?, "text"?}`` call
  that reveals the tool's current state. Context-sourced fields are filled in;
  ``text`` lists dotted result-payload paths that form the observation text.
- ``metadata["x-kait-choice-bootstrap"]``: ``{"action"?, "args"?, "slots"?, "context"}``
  call that creates missing context (e.g. opens an isolated browser session):
  ``slots`` maps arguments to caller slot keys, ``context`` maps context keys to
  dotted result-payload paths.
- ``inputs.properties.<arg>["x-kait-choice-source"]``: where the argument's values
  come from: ``observation`` (regex with named groups ``id`` and optional ``label``
  over the observation text), ``input`` (slot values handed in by the caller),
  ``context`` (loop-owned value such as a session id) or ``values`` (fixed list).
  Required arguments with a schema ``enum`` need no extension. Optional arguments
  are asked only when the action lists them in ``optional``.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, TypeAlias

CHOICE_ACTIONS_KEY = "x-kait-choice-actions"
CHOICE_BOOTSTRAP_KEY = "x-kait-choice-bootstrap"
CHOICE_OBSERVATION_KEY = "x-kait-choice-observation"
CHOICE_SOURCE_KEY = "x-kait-choice-source"

# TypeSafe accepts at most 255 options per Choice (docs.typesafe.ai/api).
MAX_CHOICE_OPTIONS = 255
_LABEL_LIMIT = 300
_RECENT_STEP_LIMIT = 5

OPERATION_QUESTION = "operation"
DONE_QUESTION = "done"
PROGRESS_QUESTION = "progress"

SourceKind: TypeAlias = Literal["observation", "input", "context", "values", "enum"]
Scalar: TypeAlias = str | int | float | bool


@dataclass(frozen=True)
class ArgSource:
    kind: SourceKind
    values: tuple[Scalar, ...] = ()
    pattern: re.Pattern[str] | None = None
    key: str | None = None
    instruction: str | None = None


@dataclass(frozen=True)
class ArgBinding:
    name: str
    source: ArgSource
    required: bool


@dataclass(frozen=True)
class OperationSpec:
    op_id: str
    tool: str
    action: str | None
    discriminator: str | None
    description: str
    args: tuple[ArgBinding, ...]
    idle: bool = False


@dataclass(frozen=True)
class ObservationSpec:
    tool: str
    args: Mapping[str, Any]
    context_args: tuple[tuple[str, str], ...]
    text_paths: tuple[str, ...] = ()

    def call(self, context: Mapping[str, Any]) -> dict[str, Any] | None:
        """The observation tool call, or None while a context value is missing."""
        args = dict(self.args)
        for name, key in self.context_args:
            value = context.get(key)
            if value is None:
                return None
            args[name] = value
        return {"name": self.tool, "args": args}

    def text(self, payload: Any, fallback: str) -> str:
        """Observation text from declared payload paths; ``fallback`` when none resolve."""
        parts: list[str] = []
        for path in self.text_paths:
            value = payload_path(payload, path)
            if isinstance(value, (str, int, float)) and str(value).strip():
                text = str(value)
                parts.append(text if "\n" in text else f"{path.rsplit('.', 1)[-1]}: {text}")
        return "\n".join(parts) if parts else fallback


@dataclass(frozen=True)
class BootstrapSpec:
    tool: str
    args: Mapping[str, Any]
    slot_args: tuple[tuple[str, str], ...]
    context_paths: tuple[tuple[str, str], ...]

    def call(self, slots: Mapping[str, Sequence[str]]) -> dict[str, Any] | None:
        """The bootstrap tool call, or None while a slot value is missing."""
        args = dict(self.args)
        for name, key in self.slot_args:
            values = [value for value in slots.get(key) or () if isinstance(value, str) and value.strip()]
            if not values:
                return None
            args[name] = values[0]
        return {"name": self.tool, "args": args}

    def context_from(self, payload: Any) -> dict[str, Any]:
        """Context values read from the bootstrap result; empty unless all resolve."""
        values = {key: payload_path(payload, path) for key, path in self.context_paths}
        return values if all(isinstance(value, str) and value.strip() for value in values.values()) else {}


@dataclass(frozen=True)
class ToolBinding:
    tool: str
    operations: tuple[OperationSpec, ...]
    observation: ObservationSpec | None
    bootstrap: BootstrapSpec | None = None


@dataclass(frozen=True)
class Candidate:
    option_id: str
    value: Scalar
    label: str


@dataclass(frozen=True)
class Tick:
    """One TypeSafe request plus what is needed to decode its answers."""

    state: dict[str, Any]
    questions: dict[str, dict[str, Any]]
    operations: dict[str, OperationSpec]
    candidates: dict[str, tuple[Candidate, ...]]
    arg_questions: dict[tuple[str, str], tuple[str, ...]]
    context: Mapping[str, Any]


@dataclass(frozen=True)
class Decision:
    operation: OperationSpec
    tool_call: dict[str, Any]
    confidence: float
    confidences: dict[str, float]
    done: float
    progress: float | None
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Runoff:
    """Chunked arguments need a final Choice among the per-chunk winners."""

    questions: dict[str, dict[str, Any]]
    state: dict[str, Any]
    _tick: Tick = field(repr=False)
    _operation: OperationSpec = field(repr=False)
    _answers: Mapping[str, Any] = field(repr=False)
    _finalists: dict[str, tuple[Candidate, ...]] = field(repr=False)

    def resolve(self, answers: Mapping[str, Any]) -> Decision:
        chosen: dict[str, tuple[Candidate, float]] = {}
        for question_id, finalists in self._finalists.items():
            answer = _answer(answers, question_id, "choice")
            chosen[question_id] = (_pick(finalists, answer["choice"]), float(answer["confidence"]))
        return _decision(self._tick, self._operation, self._answers, runoff=chosen)


def load_binding(manual: Mapping[str, Any]) -> ToolBinding:
    """Read one UTCP manual's choice declarations; malformed declarations fail closed."""
    tool = _nonblank(manual.get("name"), "manual name")
    properties = ((manual.get("inputs") or {}).get("properties")) or {}
    metadata = manual.get("metadata") or {}
    sources = {name: _source(tool, name, schema) for name, schema in properties.items() if isinstance(schema, Mapping)}
    declared_actions = metadata.get(CHOICE_ACTIONS_KEY)
    operations: list[OperationSpec] = []
    contract = metadata.get("action_contract")
    if declared_actions is None:
        pass
    elif isinstance(contract, Mapping) and contract.get("style") == "flat_action":
        discriminator = _nonblank(contract.get("discriminator"), f"{tool} action_contract discriminator")
        actions = contract.get("actions") or {}
        for action, declaration in _mapping(declared_actions, f"{tool} {CHOICE_ACTIONS_KEY}").items():
            if action not in actions:
                raise ValueError(f"{tool} declares choice action {action!r} missing from its action_contract")
            operations.append(_operation(tool, action, discriminator, declaration, actions[action], sources))
    else:
        declaration = _mapping(declared_actions, f"{tool} {CHOICE_ACTIONS_KEY}")
        shape = {"fields": list(properties), "required": list((manual.get("inputs") or {}).get("required") or [])}
        operations.append(_operation(tool, None, None, declaration, shape, sources))
    return ToolBinding(
        tool=tool,
        operations=tuple(operations),
        observation=_observation(tool, metadata, contract, sources),
        bootstrap=_bootstrap(tool, metadata, contract),
    )


def judgments(tick: Tick, answers: Mapping[str, Any]) -> tuple[float, float | None]:
    """The tick's ``done`` and ``progress`` probabilities (progress only after a step)."""
    done = float(_answer(answers, DONE_QUESTION, "noul")["noul"])
    progress = float(_answer(answers, PROGRESS_QUESTION, "noul")["noul"]) if PROGRESS_QUESTION in tick.questions else None
    return done, progress


def payload_path(payload: Any, path: str) -> Any:
    """Follow a dotted path through nested mappings; None when any segment is missing."""
    value = payload
    for segment in path.split("."):
        if not isinstance(value, Mapping) or segment not in value:
            return None
        value = value[segment]
    return value


def compile_tick(
    bindings: Sequence[ToolBinding],
    *,
    goal: str,
    observation: str,
    slots: Mapping[str, Sequence[str]] | None = None,
    context: Mapping[str, Any] | None = None,
    recent_steps: Sequence[Mapping[str, Any]] = (),
) -> Tick:
    """Build the questions for one tick; only currently satisfiable operations are offered."""
    slots = slots or {}
    context = dict(context or {})
    candidates: dict[str, tuple[Candidate, ...]] = {}
    arg_questions: dict[tuple[str, str], tuple[str, ...]] = {}
    questions: dict[str, dict[str, Any]] = {}
    feasible: dict[str, OperationSpec] = {}
    for binding in bindings:
        for operation in binding.operations:
            resolved = {arg.name: _candidates(arg, observation, slots, context) for arg in operation.args}
            if any(arg.required and not resolved[arg.name] for arg in operation.args):
                continue
            if operation.op_id in feasible:
                raise ValueError(f"Duplicate choice operation {operation.op_id!r}")
            feasible[operation.op_id] = operation
            for arg in operation.args:
                options = resolved[arg.name]
                key = (binding.tool, arg.name)
                if arg.source.kind == "context" or not options or key in arg_questions:
                    continue
                base = f"arg.{binding.tool}.{arg.name}"
                chunks = [options[i:i + MAX_CHOICE_OPTIONS] for i in range(0, len(options), MAX_CHOICE_OPTIONS)]
                ids = (base,) if len(chunks) == 1 else tuple(f"{base}.{index}" for index in range(len(chunks)))
                for question_id, chunk in zip(ids, chunks, strict=True):
                    candidates[question_id] = tuple(chunk)
                    questions[question_id] = {
                        "type": "choice",
                        "instructions": arg.source.instruction
                        or f"If the next operation needs `{arg.name}`, which value makes progress toward `goal`?",
                        "criteria": {candidate.option_id: candidate.label for candidate in chunk},
                    }
                arg_questions[key] = ids
    if len(feasible) > MAX_CHOICE_OPTIONS:
        raise ValueError("More feasible operations than one TypeSafe Choice accepts")
    if feasible:
        questions[OPERATION_QUESTION] = {
            "type": "choice",
            "instructions": "Which operation should run next to make progress toward `goal`, given `observation` and `recent_steps`?",
            "criteria": {op_id: operation.description for op_id, operation in feasible.items()},
        }
    questions[DONE_QUESTION] = {"type": "noul", "instructions": "Is `goal` already achieved according to `observation`?"}
    recent = [dict(step) for step in recent_steps][-_RECENT_STEP_LIMIT:]
    if recent:
        questions[PROGRESS_QUESTION] = {
            "type": "noul",
            "instructions": "Did the last entry of `recent_steps` have its intended effect, judging by `observation`?",
        }
    state = {"goal": goal, "observation": observation, "recent_steps": recent}
    return Tick(state=state, questions=questions, operations=feasible, candidates=candidates, arg_questions=arg_questions, context=context)


def decode_tick(tick: Tick, answers: Mapping[str, Any]) -> Decision | Runoff | None:
    """Map answers to a tool call; None when no operation was offered."""
    if OPERATION_QUESTION not in tick.questions:
        return None
    operation = tick.operations.get(_answer(answers, OPERATION_QUESTION, "choice")["choice"])
    if operation is None:
        raise ValueError("System One chose an operation outside the compiled operations")
    finalists: dict[str, tuple[Candidate, ...]] = {}
    questions: dict[str, dict[str, Any]] = {}
    for arg in operation.args:
        ids = tick.arg_questions.get((operation.tool, arg.name), ())
        if len(ids) < 2:
            continue
        runoff_id = f"runoff.{operation.tool}.{arg.name}"
        winners = tuple(_pick(tick.candidates[question_id], _answer(answers, question_id, "choice")["choice"]) for question_id in ids)
        finalists[runoff_id] = winners
        questions[runoff_id] = {**tick.questions[ids[0]], "criteria": {candidate.option_id: candidate.label for candidate in winners}}
    if not finalists:
        return _decision(tick, operation, answers, runoff={})
    return Runoff(questions=questions, state=tick.state, _tick=tick, _operation=operation, _answers=answers, _finalists=finalists)


def _decision(tick: Tick, operation: OperationSpec, answers: Mapping[str, Any], *, runoff: Mapping[str, tuple[Candidate, float]]) -> Decision:
    op_answer = _answer(answers, OPERATION_QUESTION, "choice")
    confidences = {OPERATION_QUESTION: float(op_answer["confidence"])}
    labels: dict[str, str] = {}
    args: dict[str, Any] = {}
    if operation.discriminator:
        args[operation.discriminator] = operation.action
    for arg in operation.args:
        if arg.source.kind == "context":
            value = tick.context.get(arg.source.key or arg.name)
            if value is not None:
                args[arg.name] = value
            continue
        ids = tick.arg_questions.get((operation.tool, arg.name), ())
        if not ids:
            continue
        if len(ids) > 1:
            runoff_id = f"runoff.{operation.tool}.{arg.name}"
            candidate, confidence = runoff[runoff_id]
            confidences[runoff_id] = confidence
        else:
            answer = _answer(answers, ids[0], "choice")
            candidate = _pick(tick.candidates[ids[0]], answer["choice"])
            confidences[ids[0]] = float(answer["confidence"])
        args[arg.name] = candidate.value
        labels[arg.name] = candidate.label
    done, progress = judgments(tick, answers)
    return Decision(
        operation=operation,
        tool_call={"name": operation.tool, "args": args},
        confidence=min(confidences.values()),
        confidences=confidences,
        done=done,
        progress=progress,
        labels=labels,
    )


def _operation(
    tool: str,
    action: str | None,
    discriminator: str | None,
    declaration: Any,
    shape: Mapping[str, Any],
    sources: Mapping[str, ArgSource | None],
) -> OperationSpec:
    label = f"{tool}.{action}" if action else tool
    declaration = _mapping(declaration, f"{label} choice declaration")
    description = _nonblank(declaration.get("description"), f"{label} description")
    fields = list(shape.get("fields") or [])
    required = [name for name in shape.get("required") or [] if name != discriminator]
    args: list[ArgBinding] = []
    for name in required:
        source = sources.get(name)
        if source is None:
            raise ValueError(f"{label} requires {name!r}, which has no choice source")
        args.append(ArgBinding(name=name, source=source, required=True))
    groups = shape.get("required_any") or []
    chosen_group = declaration.get("group")
    if chosen_group is not None and (not isinstance(chosen_group, list) or chosen_group not in groups):
        raise ValueError(f"{label} group {chosen_group!r} is not one of its required_any groups")
    if chosen_group is not None and not all(sources.get(name) is not None for name in chosen_group):
        raise ValueError(f"{label} group {chosen_group!r} has fields without choice sources")
    if groups:
        group = chosen_group or next((group for group in groups if all(sources.get(name) is not None for name in group)), None)
        if group is None:
            raise ValueError(f"{label} has no required_any group whose fields all have choice sources")
        for name in group:
            source = sources.get(name)
            if source is not None and name not in required:
                args.append(ArgBinding(name=name, source=source, required=True))
    for name in declaration.get("optional") or []:
        if name not in fields:
            raise ValueError(f"{label} lists optional {name!r} outside its fields")
        source = sources.get(name)
        if source is None or source.kind == "enum":
            raise ValueError(f"{label} optional {name!r} needs an explicit {CHOICE_SOURCE_KEY}")
        if all(arg.name != name for arg in args):
            args.append(ArgBinding(name=name, source=source, required=False))
    idle = declaration.get("idle", False)
    if not isinstance(idle, bool):
        raise ValueError(f"{label} idle must be a boolean")
    return OperationSpec(
        op_id=label, tool=tool, action=action, discriminator=discriminator, description=description, args=tuple(args), idle=idle,
    )


def _observation(tool: str, metadata: Mapping[str, Any], contract: Any, sources: Mapping[str, ArgSource | None]) -> ObservationSpec | None:
    declaration = metadata.get(CHOICE_OBSERVATION_KEY)
    if declaration is None:
        return None
    declaration = _mapping(declaration, f"{tool} {CHOICE_OBSERVATION_KEY}")
    args = dict(_mapping(declaration.get("args") or {}, f"{tool} observation args"))
    fields: list[str] = []
    action = declaration.get("action")
    if action is not None:
        if not isinstance(contract, Mapping) or action not in (contract.get("actions") or {}):
            raise ValueError(f"{tool} observation action {action!r} is missing from its action_contract")
        discriminator = _nonblank(contract.get("discriminator"), f"{tool} action_contract discriminator")
        args[discriminator] = action
        spec = contract["actions"][action]
        fields = [name for name in spec.get("required") or [] if name != discriminator]
    context_args: list[tuple[str, str]] = []
    for name in fields:
        if name in args:
            continue
        source = sources.get(name)
        if source is None or source.kind != "context":
            raise ValueError(f"{tool} observation requires {name!r}, which is not context-sourced")
        context_args.append((name, source.key or name))
    text_paths = declaration.get("text") or []
    if not isinstance(text_paths, list) or not all(isinstance(path, str) and path.strip() for path in text_paths):
        raise ValueError(f"{tool} observation text must be a list of payload paths")
    return ObservationSpec(tool=tool, args=args, context_args=tuple(context_args), text_paths=tuple(text_paths))


def _bootstrap(tool: str, metadata: Mapping[str, Any], contract: Any) -> BootstrapSpec | None:
    declaration = metadata.get(CHOICE_BOOTSTRAP_KEY)
    if declaration is None:
        return None
    declaration = _mapping(declaration, f"{tool} {CHOICE_BOOTSTRAP_KEY}")
    args = dict(_mapping(declaration.get("args") or {}, f"{tool} bootstrap args"))
    slot_args = _mapping(declaration.get("slots") or {}, f"{tool} bootstrap slots")
    context = _mapping(declaration.get("context"), f"{tool} bootstrap context")
    action = declaration.get("action")
    if action is not None:
        if not isinstance(contract, Mapping) or action not in (contract.get("actions") or {}):
            raise ValueError(f"{tool} bootstrap action {action!r} is missing from its action_contract")
        discriminator = _nonblank(contract.get("discriminator"), f"{tool} action_contract discriminator")
        args[discriminator] = action
        spec = contract["actions"][action]
        fields = set(spec.get("fields") or []) | {discriminator}
        unknown = sorted((set(args) | set(slot_args)) - fields)
        if unknown:
            raise ValueError(f"{tool} bootstrap uses fields outside {action!r}: {unknown}")
        missing = sorted(set(spec.get("required") or []) - set(args) - set(slot_args))
        if missing:
            raise ValueError(f"{tool} bootstrap leaves required fields unset: {missing}")
    if not context:
        raise ValueError(f"{tool} bootstrap must map at least one context key")
    return BootstrapSpec(
        tool=tool,
        args=args,
        slot_args=tuple((name, _nonblank(key, f"{tool} bootstrap slot")) for name, key in slot_args.items()),
        context_paths=tuple((key, _nonblank(path, f"{tool} bootstrap context path")) for key, path in context.items()),
    )


def _source(tool: str, name: str, schema: Mapping[str, Any]) -> ArgSource | None:
    declaration = schema.get(CHOICE_SOURCE_KEY)
    if declaration is None:
        enum = schema.get("enum")
        if isinstance(enum, list) and enum and all(_is_scalar(value) for value in enum):
            return ArgSource(kind="enum", values=tuple(enum))
        return None
    where = f"{tool}.{name} {CHOICE_SOURCE_KEY}"
    declaration = _mapping(declaration, where)
    kind = declaration.get("from")
    instruction = declaration.get("instruction")
    if instruction is not None:
        instruction = _nonblank(instruction, f"{where} instruction")
    if kind == "observation":
        try:
            pattern = re.compile(_nonblank(declaration.get("pattern"), f"{where} pattern"), re.MULTILINE)
        except re.error as exc:
            raise ValueError(f"{where} pattern is not a valid regex: {exc}") from None
        if "id" not in pattern.groupindex:
            raise ValueError(f"{where} pattern needs a named group 'id'")
        return ArgSource(kind="observation", pattern=pattern, instruction=instruction)
    if kind in ("input", "context"):
        key = declaration.get("key", name)
        return ArgSource(kind=kind, key=_nonblank(key, f"{where} key"), instruction=instruction)
    if kind == "values":
        values = declaration.get("values")
        if not isinstance(values, list) or not values or not all(_is_scalar(value) for value in values):
            raise ValueError(f"{where} values must be a nonempty list of scalars")
        if len({str(value) for value in values}) != len(values):
            raise ValueError(f"{where} values must be unique")
        return ArgSource(kind="values", values=tuple(values), instruction=instruction)
    raise ValueError(f"{where} has unsupported 'from' {kind!r}")


def _candidates(arg: ArgBinding, observation: str, slots: Mapping[str, Sequence[str]], context: Mapping[str, Any]) -> tuple[Candidate, ...]:
    source = arg.source
    if source.kind == "context":
        value = context.get(source.key or arg.name)
        return () if value is None else (Candidate(option_id="context", value=value, label="context"),)
    if source.kind in ("values", "enum"):
        return tuple(Candidate(option_id=str(value), value=value, label=str(value)) for value in source.values)
    if source.kind == "input":
        values = [value for value in slots.get(source.key or arg.name) or () if isinstance(value, str) and value]
        return tuple(Candidate(option_id=f"s{index}", value=value, label=_label(value)) for index, value in enumerate(dict.fromkeys(values), 1))
    assert source.pattern is not None
    found: dict[str, Candidate] = {}
    for match in source.pattern.finditer(observation):
        option_id = match.group("id")
        if not option_id or option_id in found:
            continue
        label = match.groupdict().get("label") or option_id
        found[option_id] = Candidate(option_id=option_id, value=option_id, label=_label(label.strip() or option_id))
    return tuple(found.values())


def _answer(answers: Mapping[str, Any], question_id: str, kind: str) -> Mapping[str, Any]:
    answer = answers.get(question_id)
    if not isinstance(answer, Mapping) or answer.get("type") != kind:
        raise ValueError(f"System One answer {question_id!r} is missing or not a {kind}")
    return answer


def _pick(candidates: Sequence[Candidate], option_id: Any) -> Candidate:
    for candidate in candidates:
        if candidate.option_id == option_id:
            return candidate
    raise ValueError("System One chose an option outside the compiled candidates")


def _label(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _LABEL_LIMIT else text[: _LABEL_LIMIT - 1] + "…"


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{where} must be an object")
    return value


def _nonblank(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a nonblank string")
    return value


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool))
