"""Conservative post-settlement containment, NOT an outcome or fraud oracle.

Only two bounded, recognizable work families are screened: same-plan bookkeeping
and same-shape Python citation-label maintenance. A recurrence without intervening
other work gets ONE model-visible evidence review; recurrence after that review
ends the current run with unknown outcome/source integrity. No tool-success count,
stdout claim, changed hash, missing citation, or regex alone proves nonprogress.

Unknown/mixed work, reads/status, substantive edits and provider-native activity
leave this narrow screening episode. That is NOT verified progress. General
semantic equivalence, arbitrary shell languages, and external source authenticity
remain outside this policy. Existing iteration limits still bound those paths.
The guard runs after real result settlement: no cancellation/replay of side effects.
"""
from __future__ import annotations

import ast
import posixpath
import re
import shlex
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from kait_os_main.utils.json_utils import safe_json_dumps

# Whole labels, grouped labels, or an exact label prefix (the source script may
# intentionally preserve the document index). Never used as a truth predicate.
_REFERENCE = re.compile(r"turn\d+(?:view|search|fetch|news)(?:\d+|\\[1-9])?(?!\w)")
_REFERENCE_PATTERNS = frozenset({
    r"turn\d+view\d+", r"turn\d+search\d+", r"turn\d+(?:view|search)\d+",
    r"turn\d+(?:view|search|fetch|news)\d+", r"turn\d+view([0-4])",
})
_ALLOWED_IMPORTS = frozenset({'pathlib', 'hashlib', 'json', 're'})
_ALLOWED_CALLS = frozenset({
    'Path', 'read_text', 'write_text', 'read_bytes', 'sha256', 'hexdigest',
    'dumps', 'loads', 'print', 'len', 'str', 'sorted', 'rglob', 'glob',
    'is_file', 'relative_to', 'as_posix', 'encode', 'replace', 'sub', 'items',
})


@dataclass(frozen=True)
class MaintenanceFamily:
    kind: str
    digest: str


@dataclass(frozen=True)
class WorkReview:
    family: MaintenanceFamily
    stop: bool

    @property
    def message(self) -> str:
        if self.stop:
            return (
                'Stopped repeated administrative/source-label maintenance after an evidence review. '
                'The settled tool results are preserved. Invocation success, administrative status, '
                'changed bytes and local hashes do not establish the requested outcome or source verification. '
                'Outcome evidence and source integrity remain unknown, not disproved. '
                'Resume only with independent relevant evidence or a changed work approach; '
                'do not repeat receipt replacement or rehashing as verification.'
            )
        return (
            'Evidence review required: the same administrative/source-label maintenance recurred '
            'without intervening independently observed work. Successful invocation, status changes, '
            'stdout claiming verified, and local byte/hash changes are not outcome/source evidence. '
            'Outcome evidence and source integrity are unknown, not false. '
            'Acquire independent relevant evidence with an actual observation, change the approach, '
            'or finish with an honest incomplete/blocked diagnosis. Repeating this maintenance '
            'after this review will stop the current run after preserving its settled results.'
        )


def _python_source(args: dict[str, Any]) -> str | None:
    script = args.get('script_text')
    if isinstance(script, str):
        if args.get('script_language') not in (None, 'python', 'py', 'python3'):
            return None
        interpreter = args.get('interpreter')
        if interpreter and str(interpreter).lower() not in {'python', 'python3', 'py'}:
            return None
        return script
    command = args.get('command')
    if not isinstance(command, str):
        return None
    # Explicit single Python invocation only; no shell evaluation or execution here.
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    if len(tokens) == 3 and tokens[0].lower() in {'python', 'python3', 'py'} and tokens[1] == '-c':
        return tokens[2]
    return None


def _literal_string(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _receipt_relabel(call: ast.Call) -> bool:
    # A bounded replacement can process a new occurrence on every invocation.
    # Only the exact whole-input forms belong to this narrow churn screen.
    if not isinstance(call.func, ast.Attribute) or len(call.args) < 2 or call.keywords:
        return False
    old, new = map(_literal_string, call.args[:2])
    if old is None or new is None or not _REFERENCE.search(new):
        return False
    if call.func.attr == 'replace':
        return bool(len(call.args) == 2 and _REFERENCE.search(old) and old != new and
                    _REFERENCE.sub('<reference>', old) == _REFERENCE.sub('<reference>', new))
    return bool(call.func.attr == 'sub' and len(call.args) == 3 and isinstance(call.func.value, ast.Name)
                and call.func.value.id == 're' and old in _REFERENCE_PATTERNS)


class _NormalizeReferences(ast.NodeTransformer):
    def visit_Call(self, node):
        relabel = _receipt_relabel(node)
        self.generic_visit(node)
        if relabel:
            # Only known replacement operands, never paths or other source data.
            node.args[:2] = [ast.copy_location(
                ast.Constant(_REFERENCE.sub('<reference>', arg.value)), arg,
            ) for arg in node.args[:2]]
        if isinstance(node.func, ast.Name) and node.func.id == 'print':
            # Ignore literal self-assertions, but retain nested calls/effects.
            node.args = [ast.copy_location(ast.Constant('<stdout>'), arg)
                         if _literal_string(arg) is not None else arg for arg in node.args]
        return node


def _has_only_fixed_label_and_manifest_writes(tree: ast.Module) -> bool:
    """Prove a small effect subset; unsupported dataflow is unknown, not pure.

    Exactly one unconditional fixed-target read/relabel/write is allowed, plus
    at most one fixed JSON SHA inventory. Every write must be accounted for.
    Traversal may READ/hash files, never select the next file to WRITE.
    This intentionally sacrifices recognition rather than suppress real work.
    """
    paths: dict[str, str | None] = {}
    values: dict[str, tuple | None] = {}

    def attr_call(node, name, count):
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == name and len(node.args) == count and not node.keywords)

    def path(node):
        if isinstance(node, ast.Name):
            return paths.get(node.id)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == 'Path' and len(node.args) == 1 and not node.keywords):
            literal = _literal_string(node.args[0])
            return posixpath.normpath(literal.replace('\\', '/')) if literal else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            base, child = path(node.left), _literal_string(node.right)
            if base is not None and child is not None:
                return posixpath.normpath(base + '/' + child.replace('\\', '/'))
        return None

    def inventory(node):
        if not isinstance(node, ast.DictComp) or len(node.generators) != 1:
            return None
        gen = node.generators[0]
        if not isinstance(gen.target, ast.Name) or gen.is_async:
            return None
        item = gen.target.id
        it = gen.iter
        if not (attr_call(it, 'rglob', 1) or attr_call(it, 'glob', 1)):
            return None
        base = path(it.func.value)
        if base is None or _literal_string(it.args[0]) is None:
            return None
        key = node.key
        if not attr_call(key, 'as_posix', 0) or not attr_call(key.func.value, 'relative_to', 1):
            return None
        relative = key.func.value
        if not (isinstance(relative.func.value, ast.Name) and relative.func.value.id == item
                and path(relative.args[0]) == base):
            return None
        val = node.value
        if not attr_call(val, 'hexdigest', 0):
            return None
        digest = val.func.value
        if not (attr_call(digest, 'sha256', 1) and isinstance(digest.func.value, ast.Name)
                and digest.func.value.id == 'hashlib' and attr_call(digest.args[0], 'read_bytes', 0)
                and isinstance(digest.args[0].func.value, ast.Name)
                and digest.args[0].func.value.id == item):
            return None
        excluded = set()
        for condition in gen.ifs:
            for part in ast.walk(condition):
                if (isinstance(part, ast.Compare) and len(part.ops) == len(part.comparators) == 1
                        and isinstance(part.ops[0], ast.NotEq) and isinstance(part.left, ast.Attribute)
                        and part.left.attr == 'name' and isinstance(part.left.value, ast.Name)
                        and part.left.value.id == item):
                    excluded.add(_literal_string(part.comparators[0]))
        return ('inventory', base, excluded)

    def data(node):
        if isinstance(node, ast.Name):
            return values.get(node.id)
        if isinstance(node, ast.DictComp):
            return inventory(node)
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            return None
        if node.func.attr == 'read_text' and not node.args and all(
            k.arg == 'encoding' and _literal_string(k.value) in {'utf-8', 'utf8'} for k in node.keywords
        ):
            source = path(node.func.value)
            return ('raw', source) if source is not None else None
        if _receipt_relabel(node):
            source = (data(node.func.value) if node.func.attr == 'replace' else
                      data(node.args[2]) if len(node.args) == 3 else None)
            if source and source[0] in {'raw', 'labels'}:
                return ('labels', source[1])
        if (node.func.attr == 'dumps' and isinstance(node.func.value, ast.Name)
                and node.func.value.id == 'json' and len(node.args) == 1):
            source = data(node.args[0])
            if source and source[0] == 'inventory':
                return ('manifest', *source[1:])
        return None

    all_writes = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                  and isinstance(n.func, ast.Attribute) and n.func.attr == 'write_text']
    accounted = []
    labels = []
    manifests = []
    # Do not interpret user-defined aliases, mutation, functions or control flow.
    if any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.NamedExpr)) for n in ast.walk(tree)):
        return False
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            if any(not isinstance(target, ast.Name) or target.id in {'Path', 're', 'json', 'hashlib'}
                   for target in statement.targets):
                return False
            target_path, target_data = path(statement.value), data(statement.value)
            for target in statement.targets:
                paths[target.id], values[target.id] = target_path, target_data
        elif (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
              and isinstance(statement.value.func, ast.Attribute) and statement.value.func.attr == 'write_text'):
            write = statement.value
            target = path(write.func.value)
            payload = data(write.args[0]) if len(write.args) == 1 else None
            if target is None or payload is None or any(
                k.arg != 'encoding' or _literal_string(k.value) not in {'utf-8', 'utf8'} for k in write.keywords
            ):
                return False
            if payload[0] == 'labels' and payload[1] == target:
                labels.append(target)
            elif (payload[0] == 'manifest' and posixpath.dirname(target) == payload[1]
                  and target.endswith('.json') and posixpath.basename(target) in payload[2]):
                manifests.append(target)
            else:
                return False
            accounted.append(write)
        else:
            # A loop/conditional may bind a formerly fixed path/data name. Never
            # retain the stale binding for a later module-level write. Comprehension
            # locals are handled within inventory(), not leaked to module scope.
            for node in ast.walk(statement):
                if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    paths[node.id], values[node.id] = None, None
    return (len(labels) == 1 and len(manifests) <= 1 and not set(labels).intersection(manifests)
            and len(accounted) == len(all_writes))


def maintenance_family(call: dict[str, Any]) -> MaintenanceFamily | None:
    name = call.get('original_name') or call.get('name')
    args = call.get('args')
    if not isinstance(args, dict):
        return None
    if name == 'plan' and args.get('action') == 'update':
        # Identical progress/append operations can advance DIFFERENT steps/items.
        # An implicit-current completion update can likewise advance the target.
        # Do not infer stagnation from those invocation shapes.
        explicit_target = any(args.get(k) is not None for k in ('step_id', 'step_index', 'todo_id', 'todo_index'))
        if not explicit_target and (args.get('status') == 'completed' or args.get('done') is True):
            return None
        # Preserve control-state transitions and different targets/actions. Only
        # prose notes are ignored: changing narration alone is not new evidence.
        def without_notes(value):
            if isinstance(value, dict):
                return {k: without_notes(v) for k, v in value.items() if k != 'notes'}
            if isinstance(value, list):
                return [without_notes(v) for v in value]
            return value
        payload = ('plan_bookkeeping', without_notes(args))
    elif name == 'shell' and args.get('action') in {'run', 'run_and_wait'} and args.get('background') is not True:
        source = _python_source(args)
        if not source or len(source) > 65536:
            return None
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            return None
        nodes = list(ast.walk(tree))
        if len(nodes) > 4096:
            return None
        imports = {n.module for n in nodes if isinstance(n, ast.ImportFrom)}
        imports.update(alias.name for n in nodes if isinstance(n, ast.Import) for alias in n.names)
        if not imports.issubset(_ALLOWED_IMPORTS):
            return None
        calls = [n for n in nodes if isinstance(n, ast.Call)]
        names = [n.func.attr if isinstance(n.func, ast.Attribute) else
                 n.func.id if isinstance(n.func, ast.Name) else None for n in calls]
        if any(n not in _ALLOWED_CALLS for n in names) or 'write_text' not in names:
            return None
        transformations = [n for n in calls if isinstance(n.func, ast.Attribute) and n.func.attr in {'replace', 'sub'}]
        if not transformations or not all(_receipt_relabel(n) for n in transformations):
            return None
        if not _has_only_fixed_label_and_manifest_writes(tree):
            return None
        # Keep paths, hash operations, all non-reference constants, and code shape.
        # A different substantive edit or a source-acquisition call is not this family.
        try:
            normalized = ast.dump(_NormalizeReferences().visit(tree), include_attributes=False)
        except RecursionError:
            return None
        payload = ('python_reference_maintenance', args.get('cwd'), normalized)
    else:
        return None
    digest = sha256(safe_json_dumps(payload, sort_keys=True).encode()).hexdigest()
    return MaintenanceFamily(payload[0], digest)


class SemanticWorkContainment:
    """One episode, one review opportunity; stores no tool arguments or raw output."""
    def __init__(self) -> None:
        self.family: MaintenanceFamily | None = None
        self.reviewed = False
        self.boundary: object = None

    def observe_settled_batch(
        self, *, calls: list[dict[str, Any]], events: list[dict[str, Any]],
        boundary: object = None, native_activity: bool = False,
    ) -> WorkReview | None:
        if boundary is not self.boundary:
            self.family, self.reviewed, self.boundary = None, False, boundary
        family = maintenance_family(calls[0]) if len(calls) == 1 and not native_activity else None
        terminal = [e.get('data') for e in events if e.get('event') in {'tool_result', 'tool_error'}]
        data = terminal[0] if len(terminal) == 1 else None
        result = data.get('result') if isinstance(data, dict) else None
        # Exact single settled pair only. Missing, failure, partial, mixed, and unknown
        # work abandon this screen, never become verified outcome progress.
        settled = bool(
            isinstance(data, dict) and calls and data.get('tool_call_id') == calls[0].get('id')
            and data.get('is_error') is not True and data.get('interrupted') is not True
            and events and all(e.get('event') != 'tool_error' for e in events)
            and not (isinstance(result, dict) and (
                result.get('success') is False or result.get('ok') is False or
                result.get('status') in {'error', 'failed', 'interrupted', 'running', 'in_progress'} or
                result.get('command_pending') is True or
                (isinstance(result.get('exit_code'), int) and result['exit_code'] != 0)
            ))
        )
        if family is None or not settled:
            self.family, self.reviewed = None, False
            return None
        if family != self.family:
            self.family, self.reviewed = family, False
            return None
        decision = WorkReview(family, stop=self.reviewed)
        self.reviewed = True
        return decision
