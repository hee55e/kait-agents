"""Bounded Python syntax facts for the workspace index; never imports project code.

Resolution here means a static lexical/import binding, NOT a runtime call graph.
Dynamic attributes, exec, star imports and assignment-based aliasing are omitted.
"""
from __future__ import annotations

import ast
import io
import tokenize
import time
from collections import defaultdict
from pathlib import PurePosixPath

PARSER_VERSION = 4
MAX_SOURCE_BYTES = 1024 * 1024
MAX_AST_NODES = 100_000
MAX_AST_DEPTH = 120


def module_name(relative: str) -> str:
    parts = list(PurePosixPath(relative).with_suffix('').parts)
    if parts[-1] == '__init__':
        parts.pop()
    return '.'.join(parts)


def _join(*parts: str) -> str:
    return '.'.join(p for p in parts if p)


def parse_python(source: bytes, relative: str, project_name: str) -> dict:
    """Emit identifier-only evidence (no source literals/credentials in storage)."""
    if len(source) > MAX_SOURCE_BYTES:
        raise ValueError('file_size_limit')
    tree = ast.parse(source, filename=relative)
    encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
    lines = source.decode(encoding).splitlines()
    stack, nodes = [(tree, 0)], 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if depth > MAX_AST_DEPTH or nodes > MAX_AST_NODES:
            raise ValueError('ast_complexity_limit')
        stack.extend((child, depth + 1) for child in ast.iter_child_nodes(node))
    module = module_name(relative)
    package = module if relative.endswith('/__init__.py') or relative == '__init__.py' else module.rpartition('.')[0]
    scopes = {'': {'parent': None, 'kind': 'module', 'bindings': defaultdict(list)}}
    definitions, imports, references, pending = [], [], [], []

    def normalize(target):
        prefix = project_name + '.'
        return target[len(prefix):] if target.startswith(prefix) else ('' if target == project_name else target)

    def fact(node, scope, **extra):
        # AST columns are UTF-8 byte offsets; public columns are 1-based characters.
        column = len(lines[node.lineno - 1].encode('utf-8')[:node.col_offset].decode('utf-8')) + 1
        return dict(line=node.lineno, column=column, scope=scope, **extra)

    class Visitor(ast.NodeVisitor):
        scope = ''

        def bind(self, name, target):
            scopes[self.scope]['bindings'][name].append(target)

        def definition(self, node, kind):
            qualname = _join(self.scope, node.name)
            symbol = _join(module, qualname)
            self.bind(node.name, symbol)
            definitions.append(fact(node, self.scope, name=node.name, qualname=qualname, symbol=symbol,
                                    kind=kind, end_line=node.end_lineno,
                                    evidence=f'{kind} {node.name}'))
            # Decorators/defaults/bases evaluate in the enclosing scope.
            for field in ('decorator_list', 'bases', 'keywords'):
                for child in getattr(node, field, []):
                    self.visit(child)
            if hasattr(node, 'args'):
                for child in [*node.args.defaults, *node.args.kw_defaults]:
                    if child is not None:
                        self.visit(child)
            old = self.scope
            self.scope = qualname
            scopes[qualname] = {'parent': old, 'kind': kind, 'bindings': defaultdict(list)}
            if hasattr(node, 'args'):
                args = node.args
                for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                    if arg is not None:
                        self.bind(arg.arg, None)
            for child in node.body:
                self.visit(child)
            self.scope = old

        def visit_FunctionDef(self, node):
            self.definition(node, 'function')

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node):
            self.definition(node, 'class')

        def visit_Lambda(self, node):
            # Do not misresolve parameters as enclosing imported symbols.
            return

        def visit_ListComp(self, node):
            return  # comprehension scopes deliberately unsupported

        visit_SetComp = visit_ListComp
        visit_DictComp = visit_ListComp
        visit_GeneratorExp = visit_ListComp

        def visit_Import(self, node):
            for alias in node.names:
                target = normalize(alias.name)
                local = alias.asname or alias.name.split('.')[0]
                bound = target if alias.asname else normalize(local)
                self.bind(local, bound)
                imports.append(fact(alias, self.scope, alias=local, target=bound,
                                    evidence=f'import {alias.name}' + (f' as {alias.asname}' if alias.asname else '')))

        def visit_ImportFrom(self, node):
            if node.level:
                parts = package.split('.') if package else []
                if node.level > len(parts):
                    return
                base = '.'.join(parts[:len(parts) - node.level + 1])
                base = _join(base, node.module or '')
            else:
                base = normalize(node.module or '')
            for alias in node.names:
                if alias.name == '*':
                    continue
                target = _join(base, alias.name)
                local = alias.asname or alias.name
                self.bind(local, target)
                imports.append(fact(alias, self.scope, alias=local, target=target,
                                    evidence=f'from {"." * node.level}{node.module or ""} import {alias.name}' +
                                    (f' as {alias.asname}' if alias.asname else '')))

        def visit_Name(self, node):
            if isinstance(node.ctx, ast.Load):
                pending.append((node, self.scope, node.id, 'name'))
            else:
                self.bind(node.id, None)

        def visit_Attribute(self, node):
            parts, base = [node.attr], node.value
            while isinstance(base, ast.Attribute):
                parts.insert(0, base.attr)
                base = base.value
            if isinstance(base, ast.Name) and isinstance(node.ctx, ast.Load):
                pending.append((node, self.scope, '.'.join([base.id, *parts]), 'attribute'))
            else:
                self.generic_visit(node)

        def visit_Call(self, node):
            before = len(pending)
            self.visit(node.func)
            if len(pending) == before + 1:
                ref = pending[-1]
                pending[-1] = (*ref[:3], 'call')
            for child in [*node.args, *node.keywords]:
                self.visit(child)

        def visit_ExceptHandler(self, node):
            if node.name:
                self.bind(node.name, None)
            self.generic_visit(node)

        def visit_MatchAs(self, node):
            if node.name:
                self.bind(node.name, None)
            self.generic_visit(node)

        def visit_MatchStar(self, node):
            if node.name:
                self.bind(node.name, None)

        def visit_MatchMapping(self, node):
            if node.rest:
                self.bind(node.rest, None)
            self.generic_visit(node)

        def visit_Global(self, node):
            for name in node.names:
                self.bind(name, None)  # conservative: unsupported rebinding

        visit_Nonlocal = visit_Global

    Visitor().visit(tree)

    def lookup(scope, name):
        while scope is not None:
            current = scopes[scope]
            bindings = current['bindings']
            if name in bindings:
                values = bindings[name]
                return [] if None in values else sorted(set(values))
            parent = current['parent']
            # Methods do not inherit class-body lexical bindings.
            if current['kind'] == 'function' and parent is not None and scopes[parent]['kind'] == 'class':
                parent = scopes[parent]['parent']
            scope = parent
        return []

    for node, scope, expr, kind in pending:
        first, _, suffix = expr.partition('.')
        targets = [_join(target, suffix) for target in lookup(scope, first)]
        if targets:
            references.append(fact(node, scope, targets=targets, kind=kind, evidence=expr, attribute=bool(suffix)))
    for item in imports:
        references.append({**item, 'targets': [item['target']], 'kind': 'import'})
    blocked = [_join(module, name) for name, values in scopes['']['bindings'].items() if None in values]
    return {'module': module, 'definitions': definitions, 'imports': imports,
            'references': references, 'blocked_exports': blocked}


def resolve_project(files: dict[str, dict], *, deadline: float | None = None, max_facts: int = 1_000_000) -> tuple[list[dict], list[dict]]:
    """Resolve exact definitions and explicit reexports; no same-name edge guesses."""
    definitions, aliases = defaultdict(list), defaultdict(list)
    blocked = {name for model in files.values() for name in model.get('blocked_exports', [])}
    operations = 0
    def check():
        nonlocal operations
        operations += 1
        if operations > 10_000_000 or (operations % 256 == 0 and deadline is not None and time.monotonic() >= deadline):
            raise ValueError('relation_resolution_limit')
    for path, model in files.items():
        check()
        for definition in model['definitions']:
            row = {**definition, 'path': path}
            definitions[row['symbol']].append(row)
        for item in model['imports']:
            if not item['scope']:
                aliases[_join(model['module'], item['alias'])].append((item['target'], path))

    cache = {}
    def resolve(target, seen=frozenset()):
        check()
        if not seen and target in cache:
            return cache[target]
        if target in seen or target in blocked or len(seen) >= 12:
            return [], set()
        if target in definitions:
            return definitions[target], {r['path'] for r in definitions[target]}
        parts = target.split('.')
        found, dependencies = [], set()
        for cut in range(len(parts), 0, -1):
            prefix, suffix = '.'.join(parts[:cut]), '.'.join(parts[cut:])
            if prefix not in aliases:
                continue
            for dest, path in aliases[prefix]:
                resolved, deps = resolve(_join(dest, suffix), seen | {target})
                found.extend(resolved)
                dependencies.update(deps | {path})
            break
        unique = {(r['path'], r['line'], r['symbol']): r for r in found}
        answer = list(unique.values()), dependencies
        if not seen:
            cache[target] = answer
        return answer

    resolved_refs = []
    for path, model in files.items():
        for item in model['references']:
            check()
            if len(resolved_refs) >= max_facts:
                raise ValueError('relation_fact_limit')
            found, dependencies = [], {path}
            for target in item['targets']:
                if item.get('attribute'):
                    # Nested lexical functions are not attributes of their enclosing
                    # function. Also reject imported-function attribute guesses.
                    parts = target.split('.')
                    invalid = False
                    for cut in range(1, len(parts)):
                        prefix_defs, _ = resolve('.'.join(parts[:cut]))
                        if any(row['kind'] == 'function' for row in prefix_defs):
                            invalid = True
                            break
                    if invalid:
                        continue
                resolved, deps = resolve(target)
                found.extend(resolved)
                dependencies.update(deps)
            unique = {(r['path'], r['line'], r['symbol']): r for r in found}
            if not unique:
                continue
            targets = sorted({r['symbol'] for r in unique.values()})
            ambiguous = len(unique) != 1 or len(item['targets']) != 1
            resolved_refs.append({k: v for k, v in dict(
                path=path, line=item['line'], column=item['column'], scope=item['scope'],
                kind=item['kind'], evidence=item['evidence'], targets=targets,
                resolution='ambiguous' if ambiguous else 'resolved',
                dependencies=sorted(dependencies),
            ).items()})
    return [r for values in definitions.values() for r in values], resolved_refs


def _parser_worker(pipe):
    """Disposable child: a malformed AST must not take down the backend."""
    try:
        while True:
            request = pipe.recv()
            if request is None:
                break
            try:
                pipe.send((True, parse_python(*request)))
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                pipe.send((False, 'parse_or_complexity_error'))
    except (EOFError, BrokenPipeError):
        pass
    finally:
        pipe.close()


class BoundedParser:
    """One child per explicit build, one bounded file in flight, hard timeout."""
    def __init__(self):
        self.process = None
        self.pipe = None

    def parse(self, source, relative, project_name, timeout):
        if self.process is None:
            import multiprocessing
            context = multiprocessing.get_context('spawn')
            self.pipe, child = context.Pipe()
            self.process = context.Process(target=_parser_worker, args=(child,), daemon=True)
            self.process.start()
            child.close()
        try:
            self.pipe.send((source, relative, project_name))
            if not self.pipe.poll(max(.01, min(10, timeout))):
                self.close()
                raise ValueError('parser_timeout')
            ok, result = self.pipe.recv()
            if not ok:
                raise ValueError(result)
            return result
        except (EOFError, BrokenPipeError, OSError):
            self.close()
            raise ValueError('parser_process_failed') from None

    def close(self):
        if self.process is not None:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(timeout=2)
            self.process.close()
            self.pipe.close()
            self.process = self.pipe = None
