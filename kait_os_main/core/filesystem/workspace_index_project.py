"""Explicit single-project lifecycle helpers owned by WorkspaceIndexService.

One OS writer lock; private SQLite generation -> atomic pointer publication.
Readers open immutable generations read-only. No query produces or scans source.
The lock file is never unlinked (avoids split-lock inode races across processes).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import time
import zlib
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .exclude_matching import build_exclude_matcher
from .exclude_policy import DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS
from .workspace_index_python import MAX_SOURCE_BYTES, PARSER_VERSION, BoundedParser, resolve_project

SCHEMA = 'workspace_project_python.2'
MAX_FILES = 10_000
MAX_ENTRIES = 100_000
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_FACTS = 1_000_000

# Source extensions this indexer cannot parse.
#
# The scan below only admits ``.py`` files, so pointing the index at a JS/TS/Go
# repository produced zero files and still reported ``status=ready,
# complete=true``: a silent success that looks identical to an empty project and
# leaves every later symbol query answering "not found" with no hint why. These
# suffixes exist only to detect that case and say so; they are never indexed.
_OTHER_SOURCE_SUFFIXES = frozenset({
    '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts', '.vue', '.svelte',
    '.go', '.rs', '.java', '.kt', '.kts', '.scala', '.rb', '.php', '.cs', '.fs',
    '.c', '.h', '.cc', '.cpp', '.cxx', '.hpp', '.m', '.mm', '.swift', '.dart',
    '.lua', '.pl', '.r', '.jl', '.ex', '.exs', '.erl', '.hs', '.clj', '.zig', '.nim',
})
# Source-only inventory. Ingested user data, credentials and generated copies are
# never evidence of canonical project ownership. No include_all escape here.
EXCLUDED_ROOTS = {'files', 'user_data', 'storage', 'recordings', 'AI_Workspace', 'reference',
                  'builtin_assets', 'assets', 'chroma_data', 'mcp_state'}
SECRET_PARTS = {'credentials', 'secrets', 'private_keys'}
POLICY = hashlib.sha256(json.dumps([SCHEMA, PARSER_VERSION, sorted(EXCLUDED_ROOTS),
    sorted(SECRET_PARTS), list(DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS)]).encode()).hexdigest()


def excluded(root: Path, path: Path, matcher=None) -> bool:
    rel = path.relative_to(root)
    if any(p.startswith('.') or p.casefold() in SECRET_PARTS for p in rel.parts):
        return True
    if rel.parts and rel.parts[0] in EXCLUDED_ROOTS:
        return True
    # File names likely to hold private settings; ordinary source implementing
    # credential handling remains indexable, literals are never persisted.
    if path.name.casefold() in {'secrets.py', 'credentials.py', 'local_settings.py'}:
        return True
    return bool(matcher and matcher.matches(path))


@contextmanager
def writer_lock(storage: Path, *, create=False):
    path = storage / 'writer.lock'
    if create:
        storage.mkdir(parents=True, exist_ok=True)
    if not path.exists() and not create:
        yield None
        return
    handle = os.fdopen(os.open(path, os.O_RDWR | (os.O_CREAT if create else 0), 0o600), 'r+b')
    locked = False
    try:
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            yield False
            return
        yield handle
    finally:
        if locked:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def write_attempt(handle, result):
    handle.seek(0)
    handle.write(b' ' + json.dumps(result, separators=(',', ':')).encode())
    handle.truncate()
    handle.flush()


def read_attempt(storage):
    try:
        with (storage / 'writer.lock').open('rb') as stream:
            stream.seek(1)
            return json.loads(stream.read(16_384))
    except (OSError, ValueError):
        return {}


def open_snapshot(service):
    connection = None
    try:
        pointer = json.loads((service.project_storage / 'current.json').read_text())
        name = pointer['generation']
        if not isinstance(name, str) or len(name) != 32 or any(c not in '0123456789abcdef' for c in name):
            return None
        path = service.project_storage / f'{name}.sqlite3'
        connection = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=.1)
        connection.row_factory = sqlite3.Row
        meta = json.loads(connection.execute('SELECT payload FROM metadata').fetchone()[0])
        if meta['root'] != str(service.project_root) or meta['policy'] != POLICY or meta['schema'] != SCHEMA:
            connection.close()
            return None
        return connection, meta
    except (OSError, ValueError, KeyError, sqlite3.Error):
        if connection is not None:
            connection.close()
        return None


def project_status(service):
    opened = open_snapshot(service)
    if opened:
        connection, meta = opened
        connection.close()
        result = {**meta, 'status': 'ready' if meta['complete'] else 'partial',
                  'freshness': 'snapshot_only', 'age_seconds': round((time.time_ns() - meta['built_at_ns']) / 1e9, 2)}
        # An empty index over a repository full of other-language source is not a
        # ready index; it is a scope mismatch. Without this, a JS/TS/Go repo
        # reports ``ready`` with zero files and every later symbol query answers
        # "not found" as if the code did not exist. ``status`` stays whatever the
        # snapshot says (it is a factual record of the build); ``scope_warning``
        # carries the reason the zero is not an answer.
        if not meta.get('python_files') and int(meta.get('other_source_files') or 0) > 0:
            result['scope_warning'] = {
                'reason': 'no_python_source_in_scope',
                'other_source_files': int(meta.get('other_source_files') or 0),
                'examples': list(meta.get('other_source_examples') or [])[:5],
                'message': ('This indexer parses Python only. The project root contains '
                            f"{int(meta.get('other_source_files') or 0)} source files in other languages "
                            'and no Python, so an empty index here is a scope mismatch, not an empty project.'),
            }
    else:
        result = {'status': 'missing', 'root': str(service.project_root), 'complete': False,
                  'freshness': 'unknown'}
    with writer_lock(service.project_storage) as lock:
        if lock is False:
            result['status'] = 'building'
        else:
            attempt = read_attempt(service.project_storage)
            if attempt.get('status') in {'error', 'partial', 'building'}:
                result['last_attempt'] = {**attempt, 'status': 'interrupted' if attempt['status'] == 'building' else attempt['status']}
                if not opened:
                    result['status'] = result['last_attempt']['status']
    if opened:
        try:
            result['storage_bytes'] = Path(meta['storage_path']).stat().st_size
        except OSError:
            pass
    result.pop('policy', None)
    result.pop('schema', None)
    return result


async def admit_project(service, fs, root, *, exact=False):
    resolved = await fs.resolve_path_checked(str(root), require_exists=True, require_dir=True, operation='read')
    await fs.admit_path(str(resolved), operation='read')
    if resolved != service.project_root and (exact or not resolved.is_relative_to(service.project_root)):
        raise ValueError('Only the configured single project root is admitted for indexing')
    if service.project_root.parent == service.project_root:
        raise ValueError('A drive/filesystem root is not a project')
    if service.project_storage.resolve() != service.project_storage:
        raise ValueError('Project index storage must not traverse symlinks or junctions')
    return resolved


async def request_project_index(service, *, file_service, root, operation, time_budget_ms=120_000, user_id=None):
    if operation not in {'build', 'refresh', 'status'}:
        raise ValueError('operation must be build, refresh or status')
    await admit_project(service, file_service, root, exact=True)
    if operation == 'status':
        if service._project_task is not None and not service._project_task.done():
            return {'status': 'building', 'root': str(service.project_root)}
        return await asyncio.to_thread(project_status, service)
    if service._closed:
        raise ValueError('Index service is closed')
    await file_service.admit_path(str(service.project_storage), operation='write')
    if service._project_task is not None and not service._project_task.done():
        return {'status': 'busy', 'root': str(service.project_root), 'next_action': 'index status'}
    # Explicit lifecycle requests only. Work runs in a bounded background thread;
    # queries never invoke this function. Cross-process exclusion lives below.
    service._project_task = asyncio.create_task(asyncio.to_thread(
        _build_project, service, file_service, max(1, min(300_000, int(time_budget_ms)))))
    # The repo scope's vector layer is refreshed from the snapshot this build
    # publishes, so it runs as a continuation of the build rather than inside it:
    # the build is synchronous sqlite work in a worker thread, while embedding is
    # async network I/O, and a provider outage must never turn a published
    # snapshot into a failed build.
    service._project_task.add_done_callback(
        lambda task: _schedule_repo_vectors_after_build(service, user_id, task))
    return {'status': 'building', 'root': str(service.project_root),
            'next_action': 'index status', 'time_budget_ms': max(1, min(300_000, int(time_budget_ms)))}


# Strong references to the post-build embedding tasks. ``loop.create_task`` keeps
# only a weak reference, so a scheduled pass can be collected mid-flight.
_REPO_VECTOR_TASKS: set[asyncio.Task] = set()


async def _index_repo_vectors_after_build(service, user_id):
    """Embed the snapshot the build just published. Returns vectors written."""
    from kait_os_main.core.common.repo_code_search_embedding import (
        index_repo_code_search_embeddings_safely,
        repo_code_entries_from_snapshot,
    )

    def load():
        opened = open_snapshot(service)
        if not opened:
            return []
        connection, _meta = opened
        try:
            return repo_code_entries_from_snapshot(connection)
        finally:
            connection.close()

    # Snapshot decode is sqlite work over ~4.5k rows; keep it off the loop.
    entries = await asyncio.to_thread(load)
    if not entries:
        return 0
    return await index_repo_code_search_embeddings_safely(entries, user_id=user_id)


def _schedule_repo_vectors_after_build(service, user_id, task):
    """Start repo vector indexing only when this build actually published.

    A busy lock, a partial build or an error all leave the previous snapshot in
    place; embedding in those cases would index a generation nobody can query.
    """
    if not user_id:
        return
    try:
        result = task.result()
    except Exception:  # noqa: BLE001 - the build already recorded its own failure
        return
    if not isinstance(result, dict) or not result.get('published'):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    scheduled = loop.create_task(_index_repo_vectors_after_build(service, user_id))
    _REPO_VECTOR_TASKS.add(scheduled)
    scheduled.add_done_callback(_REPO_VECTOR_TASKS.discard)


def _build_project(service, fs, time_budget_ms):
    with writer_lock(service.project_storage, create=True) as lock:
        if lock is False:
            return
        started = {'status': 'building', 'started_at_ns': time.time_ns()}
        write_attempt(lock, started)
        # Progress is reported as counters, not as a percentage.
        #
        # A percentage needs a denominator, and the only way to get one is a
        # pre-pass that walks the whole tree before the real walk — measured at
        # roughly double the build cost for a number nobody acts on. Counters are
        # honest with no pre-pass: they say what has been done so far and stop.
        # Throttled to ~1s because each write takes the same OS lock the build
        # itself holds, and a per-file write would be pure overhead.
        last_progress_at = [0.0]

        def report_progress(**counters):
            now = time.monotonic()
            if now - last_progress_at[0] < 1.0:
                return
            last_progress_at[0] = now
            write_attempt(lock, {**started, 'progress': counters})

        try:
            result = asyncio.run(_build_admitted(service, fs, time_budget_ms, progress=report_progress))
        except Exception as exc:
            # No traceback/source text or SQL internals in the public status.
            result = {'status': 'error', 'reason': type(exc).__name__, 'completed_at_ns': time.time_ns()}
        write_attempt(lock, result)
    # Returned so the caller can tell a published snapshot from a failed build.
    # Without it the only way to learn the outcome is to re-read the attempt file,
    # and a follow-up step (repo vector indexing) would have to guess.
    return result


async def _build_admitted(service, fs, budget, *, progress=None):
    start = time.monotonic()
    deadline = start + budget / 1000
    root, storage = service.project_root, service.project_storage
    # Recover only our own abandoned staging files under the OS producer lock.
    for candidate in storage.iterdir():
        stem = candidate.name.split('.')[0]
        if (len(stem) == 32 and all(c in '0123456789abcdef' for c in stem)
                and candidate.name.endswith(('.tmp', '.tmp-journal'))):
            candidate.unlink(missing_ok=True)
    matcher = build_exclude_matcher(DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS, root)
    old = open_snapshot(service)
    old_db = old[0] if old else None
    models, signatures, omissions = {}, {}, {}
    omission_examples = {}
    directories, queue = {}, [root]
    parser = BoundedParser()
    examined = entries_seen = total_bytes = reused = parsed = 0
    other_source_files = 0
    other_source_examples: list[str] = []
    old_paths = set(row[0] for row in old_db.execute('SELECT path FROM files')) if old_db else set()
    def omit(reason, path=None):
        omissions[reason] = omissions.get(reason, 0) + 1
        examples = omission_examples.setdefault(reason, [])
        if path is not None and len(examples) < 5:
            examples.append(str(Path(path).relative_to(root)))
    try:
        while queue:
            if time.monotonic() >= deadline or service._closed:
                omit('time_budget_or_closed')
                break
            if examined >= MAX_ENTRIES or len(models) >= MAX_FILES or total_bytes >= MAX_TOTAL_BYTES:
                omit('inventory_limit')
                break
            path = queue.pop()
            examined += 1
            if progress is not None:
                progress(examined=examined, entries_seen=entries_seen, parsed=parsed,
                         reused=reused, source_bytes=total_bytes, files_indexed=len(models))
            if path != root and excluded(root, path, matcher):
                continue
            try:
                # Admission for EVERY candidate, not just the root. No symlink /
                # junction traversal, including inward aliases of canonical paths.
                await fs.admit_path(str(path), operation='read')
                if path.is_symlink() or getattr(path, 'is_junction', lambda: False)() or not path.resolve().is_relative_to(root):
                    omit('symlink_or_out_of_root')
                    continue
                stat = path.stat(follow_symlinks=False)
                if path.is_dir():
                    with os.scandir(path) as entries:
                        children = []
                        for entry in entries:
                            entries_seen += 1
                            if entries_seen >= MAX_ENTRIES or time.monotonic() >= deadline:
                                omit('inventory_or_time_limit')
                                break
                            child = Path(entry.path)
                            is_dir = entry.is_dir(follow_symlinks=False)
                            if not excluded(root, child, matcher) and (is_dir or child.suffix == '.py'):
                                children.append(child)
                            elif not is_dir and child.suffix.casefold() in _OTHER_SOURCE_SUFFIXES:
                                other_source_files += 1
                                if len(other_source_examples) < 5:
                                    other_source_examples.append(child.relative_to(root).as_posix())
                    directories[str(path)] = (stat.st_mtime_ns, tuple(sorted(p.name for p in children)))
                    queue.extend(sorted(children, reverse=True))
                    continue
                if path.suffix != '.py' or not path.is_file():
                    continue
                if stat.st_size > MAX_SOURCE_BYTES:
                    omit('file_size_limit')
                    continue
                rel = path.relative_to(root).as_posix()
                if total_bytes + stat.st_size > MAX_TOTAL_BYTES:
                    omit('source_byte_limit')
                    break
                total_bytes += stat.st_size
                # Always hash on refresh: same-size/mtime edits are observable;
                # reuse AST facts, never trust timestamp alone as content truth.
                async with fs.fs.open_stream(path, 'rb') as stream:
                    source = await stream.read(MAX_SOURCE_BYTES + 1)
                if len(source) > MAX_SOURCE_BYTES:
                    omit('file_size_limit')
                    continue
                after = path.stat(follow_symlinks=False)
                if (path.is_symlink() or path.resolve() != path or
                        (stat.st_mtime_ns, stat.st_size) != (after.st_mtime_ns, after.st_size)):
                    omit('changed_during_build', path)
                    continue
                digest = hashlib.sha256(source).hexdigest()
                previous = old_db.execute('SELECT digest, model FROM files WHERE path=?', (rel,)).fetchone() if old_db else None
                if previous and previous['digest'] == digest:
                    model = json.loads(zlib.decompress(previous['model']))
                    reused += 1
                else:
                    model = parser.parse(source, rel, root.name, deadline - time.monotonic())
                    parsed += 1
                models[rel] = model
                signatures[rel] = (stat.st_mtime_ns, stat.st_size, digest)
            except (OSError, ValueError, SyntaxError, RecursionError) as exc:
                omit('parse_error' if isinstance(exc, (SyntaxError, RecursionError, ValueError)) else 'access_or_io_error')
        for directory, (mtime, names) in directories.items():
            try:
                if Path(directory).stat().st_mtime_ns != mtime:
                    with os.scandir(directory) as entries:
                        observed_names = []
                        for entry in entries:
                            entries_seen += 1
                            if entries_seen >= MAX_ENTRIES or time.monotonic() >= deadline:
                                omit('inventory_or_time_limit')
                                break
                            if (not excluded(root, Path(entry.path), matcher)
                                    and (entry.is_dir(follow_symlinks=False) or Path(entry.path).suffix == '.py')):
                                observed_names.append(entry.name)
                        current_names = tuple(sorted(observed_names))
                    if current_names != names:
                        omit('changed_during_build', directory)
                        break
            except OSError:
                omit('changed_during_build')
                break
        # Recheck scanned files too: directory mtimes cannot detect content edits.
        for relative, signature in signatures.items():
            if time.monotonic() >= deadline:
                omit('time_limit')
                break
            try:
                current = (root / relative).stat()
                if (current.st_mtime_ns, current.st_size) != signature[:2]:
                    omit('changed_during_build', root / relative)
                    break
            except OSError:
                omit('changed_during_build')
                break
        try:
            definitions, refs = resolve_project(models, deadline=deadline, max_facts=MAX_FACTS)
        except ValueError:
            return {'status': 'partial', 'reason': 'relation_resolution_limit', 'published': False}
        if len(definitions) + len(refs) > MAX_FACTS or time.monotonic() >= deadline:
            return {'status': 'partial', 'reason': 'fact_or_time_limit', 'published': False}
        generation = uuid4().hex
        temporary = storage / (generation + '.tmp')
        published = storage / (generation + '.sqlite3')
        connection = sqlite3.connect(temporary)
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        try:
            connection.executescript('''
                CREATE TABLE metadata(payload TEXT NOT NULL);
                CREATE TABLE files(path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, digest TEXT, model BLOB);
                CREATE TABLE definitions(symbol TEXT, name TEXT, path TEXT, payload TEXT);
                CREATE INDEX definitions_symbol ON definitions(symbol);
                CREATE INDEX definitions_name ON definitions(name);
                CREATE TABLE refs(target TEXT, path TEXT, payload TEXT);
                CREATE INDEX refs_target ON refs(target);
            ''')
            connection.executemany('INSERT INTO files VALUES (?,?,?,?,?)',
                ((path, *signatures[path], zlib.compress(json.dumps(model, separators=(',', ':')).encode(), 3)) for path, model in models.items()))
            connection.executemany('INSERT INTO definitions VALUES (?,?,?,?)',
                ((r['symbol'], r['name'], r['path'], json.dumps(r, separators=(',', ':'))) for r in definitions))
            connection.executemany('INSERT INTO refs VALUES (?,?,?)',
                ((target, r['path'], json.dumps(r, separators=(',', ':'))) for r in refs for target in r['targets']))
            meta = dict(schema=SCHEMA, root=str(root), generation=generation, policy=POLICY,
                built_at_ns=time.time_ns(), complete=not omissions, omissions=omissions,
                omission_examples=omission_examples,
                python_files=len(models), definition_count=len(definitions), reference_count=len(refs),
                reused_files=reused, parsed_files=parsed, deleted_files=len(old_paths - models.keys()),
                source_bytes=total_bytes, build_ms=round((time.monotonic()-start)*1000),
                other_source_files=other_source_files,
                other_source_examples=other_source_examples,
                scope='Python source excluding hidden/generated/dependencies/ingested data/credential paths',
                storage_path=str(published))
            connection.execute('INSERT INTO metadata VALUES (?)', (json.dumps(meta),))
            connection.commit()
        except Exception:
            connection.close()
            temporary.unlink(missing_ok=True)
            raise
        finally:
            connection.close()
        if time.monotonic() >= deadline or temporary.stat().st_size > 256 * 1024 * 1024:
            temporary.unlink(missing_ok=True)
            return {'status': 'partial', 'reason': 'publication_time_or_size_limit', 'published': False}
        os.replace(temporary, published)
        pointer = storage / (generation + '.pointer.tmp')
        try:
            with pointer.open('w', encoding='utf-8') as stream:
                json.dump({'generation': generation}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pointer, storage / 'current.json')
        finally:
            pointer.unlink(missing_ok=True)
        # Keep previous generation for readers that observed its pointer just
        # before publication. Open handles prevent unlink on Windows; ignore and
        # retry on the next explicit build. Never query-time maintenance.
        keep = {published.name}
        if old_db:
            old_db.close()
            old_db = None
        if old:
            keep.add(old[1]['generation'] + '.sqlite3')
        for candidate in storage.glob('*.sqlite3'):
            if candidate.name not in keep and len(candidate.stem) == 32:
                try:
                    candidate.unlink()
                except OSError:
                    pass
        return {'status': 'ready' if not omissions else 'partial', 'generation': generation,
                'published': True, 'omissions': omissions}
    finally:
        parser.close()
        if old_db:
            old_db.close()


async def query_relations(service, *, file_service, root, symbol, limit=12, time_budget_ms=1500, user_id=None):
    requested = await admit_project(service, file_service, root)
    symbol = str(symbol).strip()
    if not symbol or len(symbol) > 300 or not all(p.isidentifier() for p in symbol.split('.')):
        raise ValueError('symbol must be a Python name or dotted qualified name')
    if symbol.startswith(service.project_root.name + '.'):
        symbol = symbol[len(service.project_root.name) + 1:]
    limit = max(1, min(100, int(limit)))
    # SQLite reads off the event loop; source validation uses the same admitted
    # FileService per returned row/dependency. No full-tree stat or source scan.
    result = await asyncio.to_thread(lambda: asyncio.run(_query_admitted(
        service, file_service, requested, symbol, limit, max(1, min(10_000, int(time_budget_ms))))))
    # Additive vector arm for the repo scope.
    #
    # The snapshot answers "where is X defined" exactly and cannot answer "where
    # is retry handled" at all, because that question shares no identifier with
    # the code. When the exact lookup found no definition, the repo scope's
    # vector layer contributes candidate files to look at next. It writes a
    # separate key and never touches ``definitions``, so an exact hit is
    # structurally unaffected.
    #
    # Deliberately awaited here rather than inside the worker thread: the vector
    # store's cache lock is module-level, and running it under a second event
    # loop (``asyncio.run`` in a thread) would hand that lock to a loop that is
    # about to close.
    if user_id and not result.get('definitions'):
        candidates = await _repo_semantic_candidates(user_id, symbol, limit)
        if candidates:
            result['semantic_candidates'] = candidates
            result['semantic_candidates_note'] = (
                'Vector recall over indexed repo files. These are files whose identifiers and '
                'paths are near the query, not definitions of it; confirm with a read before '
                'relying on them.')
    return result


async def _repo_semantic_candidates(user_id, query, limit):
    """Repo-scope vector candidates for a query the exact index could not resolve."""
    from kait_os_main.core.common.repo_code_search_embedding import (
        repo_code_embedding_search_enabled,
        search_repo_code_embeddings,
    )

    if not repo_code_embedding_search_enabled():
        return []
    hits = await search_repo_code_embeddings(query, user_id=user_id, top_k=limit)
    return [
        {'path': hit['path'], 'score': round(float(hit.get('score') or 0.0), 4),
         'definition_count': int(hit.get('definition_count') or 0)}
        for hit in hits if hit.get('path')
    ]


async def _query_admitted(service, fs, requested, symbol, limit, budget):
    start = time.monotonic()
    deadline = start + budget / 1000
    result = dict(symbol=symbol, definitions=[], references=[], tests=[], counts={},
                  absence_proven=False, result_exhaustive=False, truncated=False)
    if requested != service.project_root and excluded(service.project_root, requested,
            build_exclude_matcher(DEFAULT_BROAD_DISCOVERY_EXCLUDE_PATTERNS, service.project_root)):
        result['index'] = {'status': 'scope_not_covered', 'freshness': 'unknown', 'complete': False}
        result['next_action'] = 'Use names/content with explicit scope; this path is excluded from the source index'
        return result
    opened = open_snapshot(service)
    if not opened:
        result['index'] = {'status': 'missing', 'freshness': 'unknown', 'complete': False}
        result['next_action'] = 'index build at the configured project root'
        return result
    connection, meta = opened
    try:
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        root = service.project_root
        prefix = requested.relative_to(root).as_posix() if requested != root else ''
        prefix = prefix + '/' if prefix else ''
        where = 'symbol=?' if '.' in symbol else 'name=?'
        rows = connection.execute('SELECT payload FROM definitions WHERE ' + where, (symbol,)).fetchall()
        definitions = [json.loads(r[0]) for r in rows]
        definitions = [r for r in definitions if r['path'].startswith(prefix)]
        result['resolution'] = 'resolved' if len(definitions) == 1 else ('ambiguous' if definitions else 'unresolved')
        result['counts']['definitions'] = len(definitions)
        targets = sorted({r['symbol'] for r in definitions})
        references = {}
        for target in targets[:100]:
            for row in connection.execute('SELECT payload FROM refs WHERE target=? LIMIT 10001', (target,)):
                ref = json.loads(row[0])
                if ref['path'].startswith(prefix):
                    references[(ref['path'], ref['line'], ref['column'], ref['kind'])] = ref
                if len(references) >= 10_000:
                    result['truncated'] = True
                    break
        def is_test(row):
            path = Path(row['path'])
            return 'tests' in path.parts or path.name.startswith('test_') or path.name.endswith('_test.py')
        def rank(row):
            return (row.get('resolution') == 'ambiguous', row.get('kind') == 'import',
                    row['path'].startswith('scripts/'), row['path'], row['line'])
        groups = {'definitions': definitions,
            'references': [r for r in references.values() if not is_test(r)],
            'tests': [r for r in references.values() if is_test(r)]}
        checked, stale, denied = {}, set(), set()
        read_bytes = 0
        async def validate(relative):
            nonlocal read_bytes
            if relative in checked:
                return checked[relative]
            path = root / relative
            if not path.resolve().is_relative_to(root) or path.is_symlink() or excluded(root, path):
                checked[relative] = False
                denied.add(relative)
                return False
            try:
                await fs.admit_path(str(path), operation='read')
                stored = connection.execute('SELECT mtime_ns,size,digest FROM files WHERE path=?', (relative,)).fetchone()
                stat = path.stat()
                valid = stored is not None and (stat.st_mtime_ns, stat.st_size) == (stored['mtime_ns'], stored['size'])
                if valid:
                    if read_bytes + stat.st_size > 4 * 1024 * 1024 or time.monotonic() > deadline:
                        result['truncated'] = True
                        checked[relative] = False
                        return False
                    async with fs.fs.open_stream(path, 'rb') as stream:
                        source = await stream.read(MAX_SOURCE_BYTES + 1)
                    read_bytes += len(source)
                    after = path.stat()
                    valid = (path.resolve() == path and not path.is_symlink() and
                             hashlib.sha256(source).hexdigest() == stored['digest'] and
                             (after.st_mtime_ns, after.st_size) == (stat.st_mtime_ns, stat.st_size))
                checked[relative] = valid
                if not valid:
                    stale.add(relative)
                return valid
            except OSError as error:
                checked[relative] = False
                (denied if isinstance(error, PermissionError) else stale).add(relative)
                return False
        for group, candidates in groups.items():
            result['counts'][group] = len(candidates)
            result['truncated'] |= len(candidates) > limit
            for row in sorted(candidates, key=rank)[:limit]:
                if time.monotonic() > deadline:
                    result['truncated'] = True
                    break
                valid = True
                for dependency in row.get('dependencies', [row['path']]):
                    if not await validate(dependency):
                        valid = False
                        break
                if not valid:
                    continue
                public = {k: v for k, v in row.items() if k not in {'dependencies', 'targets'}}
                public.update(path=str(root / row['path']), priority=len(result[group]) + 1)
                if 'targets' in row and (len(targets) != 1 or row.get('resolution') == 'ambiguous'):
                    public['targets'] = row['targets']
                public.setdefault('resolution', 'resolved')
                if group == 'tests':
                    public['test_location'] = 'function' if any(p.startswith('test_') for p in row['scope'].split('.')) else 'file'
                    public['test_classification'] = 'heuristic_test_path'  # relation resolution is separate
                result[group].append(public)
        result['index'] = dict(status='ready' if meta['complete'] else 'partial', generation=meta['generation'],
            root=str(root), complete=meta['complete'], omissions=meta['omissions'],
            freshness='stale' if stale else 'partial', live_verified_files=len(checked),
            stale_files=len(stale), denied_files=len(denied), built_at_ns=meta['built_at_ns'],
            validated_at_ns=time.time_ns(), age_seconds=round((time.time_ns()-meta['built_at_ns'])/1e9, 2),
            coverage='Returned files and import-chain dependencies validated; new files and unreturned files not checked')
        result['limit_per_group'] = limit
        result['query_ms'] = round((time.monotonic()-start)*1000)
        result['source_read_bytes'] = read_bytes
        result['known_limits'] = 'Function/class definitions with static lexical/import bindings, not a runtime call graph. Dynamic attributes, star imports, assignment aliases, comprehension/lambda references and indirect test calls omitted.'
        if stale or not meta['complete']:
            result['next_action'] = 'index refresh at the project root; stale evidence withheld'
        return result
    except sqlite3.OperationalError:
        result['index'] = {'status': 'unavailable', 'freshness': 'unknown', 'complete': False}
        result['truncated'] = True
        result['next_action'] = 'narrow symbol or increase query budget; no build was started'
        return result
    finally:
        connection.close()
