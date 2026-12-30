"""Shared read admission and exact-element scripts for browser form controls.

No selector/active-element fallback after resolution: a replaced DOM node must not
inherit permission to consume local files or receive select mutations.

Upload sources are either local file paths (filesystem read policy) or explicit
remote references: public ``http(s)://`` URLs and KAIT ``assets://`` /
``runtime-asset://`` references. Remote references are fetched on the browser
owner through the asset source resolver (public-network guard, owner check), into
a non-served per-session temporary directory removed when the session closes.
"""
from __future__ import annotations

import json
import logging
import mimetypes
import re
import shutil
import tempfile
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from kait_os_main.core.common.sensitive_file_source import (
    is_sensitive_upload_source as is_sensitive_upload_source,
)
from kait_os_main.core.common.sensitive_file_source import (
    sensitive_upload_source_reason,
)

logger = logging.getLogger(__name__)

_REMOTE_UPLOAD_SOURCE_PREFIXES = ("https://", "http://", "assets://", "runtime-asset://")
REMOTE_UPLOAD_MAX_SOURCES_PER_CALL = 5
REMOTE_UPLOAD_MAX_BYTES = 50 * 1024 * 1024
REMOTE_UPLOAD_TIMEOUT_SECONDS = 30.0
_REMOTE_UPLOAD_MAX_FILES_PER_SESSION = 50
_UPLOAD_DIR_ATTRIBUTE = "_browser_upload_temp_dir"
_UPLOAD_COUNT_ATTRIBUTE = "_browser_upload_temp_count"
_UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


_EDITABLE_LINE_BREAK_RUN = re.compile(r"[ \t]*\r?\n(?:[ \t]*\r?\n)+")


def normalize_editable_text(value: Any) -> str | None:
    """Fallback for a layout-only reading, never for measured paragraph boundaries.

    Layout gaps and intentional blank lines cannot be distinguished in innerText.
    Normalizing this view is lossy; prefer a structural reading whenever available.
    """
    if not isinstance(value, str):
        return None
    unified = value.replace("\r\n", "\n").replace("\r", "\n")
    collapsed = _EDITABLE_LINE_BREAK_RUN.sub("\n", unified)
    return "\n".join(line.rstrip() for line in collapsed.split("\n")).strip()


def editable_values_match(actual: Any, expected: Any) -> bool:
    """Exact equality first; otherwise compare the normalized editing shape."""
    if actual == expected:
        return True
    normalized_actual = normalize_editable_text(actual)
    normalized_expected = normalize_editable_text(expected)
    if normalized_actual is None or normalized_expected is None:
        return False
    return normalized_actual == normalized_expected


def fill_observation_receipt(
    expected: Any, actual: Any, *, observed: bool, dispatched: bool | None, editable_host: bool = False,
) -> dict[str, Any]:
    """Separate a single mutation from its measurement; this never retries input.

    An absent measurement is not a value mismatch. Even on mismatch the setter
    may have run application handlers, so recovery must observe before replay.

    ``editable_host`` allows a layout-only fallback. Ordinary value fields and
    reconstructed paragraph text both keep exact equality.
    """
    if observed:
        status = 'verified' if (actual == expected or (editable_host and editable_values_match(actual, expected))) else 'mismatch'
    else:
        status = 'unverified'
    verification: dict[str, Any] = {'status': status, 'verified': status == 'verified',
                                    'expected': expected, 'actual': actual}
    if editable_host:
        verification['expected_normalized'] = normalize_editable_text(expected)
        verification['actual_normalized'] = normalize_editable_text(actual)
    return {
        'dispatch': {'status': 'dispatched' if dispatched else 'not_dispatched' if dispatched is False else 'unknown'},
        'side_effect_started': dispatched,
        'verification': verification,
        'recovery': {'safe_retry': dispatched is False,
                     'next_action': 'observe_state_before_retry'},
    }


def editable_observation_receipt(expected: str, views: object) -> dict[str, Any]:
    """Verify an already dispatched edit. Never substitute layout for a measured line."""
    readings = views if isinstance(views, Mapping) else {}
    if 'paragraph_text' in readings:
        actual = readings['paragraph_text']
        # Browser paragraph separators are LF, including empty first/last blocks.
        canonical = expected.replace('\r\n', '\n').replace('\r', '\n')
        receipt = fill_observation_receipt(canonical, actual, observed=isinstance(actual, str), dispatched=True)
        receipt['verification']['expected'] = expected
        return receipt
    text = readings.get('text')
    actual = text if text == expected else readings.get('rendered')
    # Legacy/complex hosts may only expose the two lossy views. Do not collapse
    # a requested blank line, or silently trim a single-line replacement.
    layout_only = ('\n' in expected and not _EDITABLE_LINE_BREAK_RUN.search(expected)
                   and not expected.startswith(('\r', '\n')) and not expected.endswith(('\r', '\n')))
    return fill_observation_receipt(expected, actual, observed=isinstance(actual, str), dispatched=True,
                                    editable_host=layout_only)


def is_remote_upload_source(source: object) -> bool:
    return isinstance(source, str) and source.strip().lower().startswith(_REMOTE_UPLOAD_SOURCE_PREFIXES)


SENSITIVE_UPLOAD_SOURCE_ERROR_CODE = "browser_upload_source_sensitive"


def refuse_sensitive_upload_source(source: str | Path) -> None:
    """Raise ``PermissionError`` (``.error_code``/``.reason`` set) for credential material.

    Call contract: safe to call before any filesystem work; returns None when the
    path may be uploaded, so a caller reads it as a guard rather than a predicate.
    """
    reason = sensitive_upload_source_reason(source)
    if reason is None:
        return
    error = PermissionError(
        f"Refusing to send credential material to a page ({reason}): {Path(source).name}"
    )
    error.error_code = SENSITIVE_UPLOAD_SOURCE_ERROR_CODE
    error.reason = reason
    raise error


def _iter_upload_source_containers(args: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """Yield every request shape the browser manager admits upload sources from."""
    containers: list[Mapping[str, Any]] = [args]
    for key in ("request", "params"):
        nested = args.get(key)
        if isinstance(nested, Mapping):
            containers.append(nested)
    for container in tuple(containers):
        steps = container.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, Mapping):
                continue
            containers.append(step)
            step_request = step.get("request")
            if isinstance(step_request, Mapping):
                containers.append(step_request)
    yield from containers


def iter_upload_source_claims(args: Mapping[str, Any]) -> Iterator[str]:
    for container in _iter_upload_source_containers(args):
        sources = container.get("sources")
        if isinstance(sources, (str, bytes)) or not isinstance(sources, (list, tuple)):
            continue
        for source in sources:
            if isinstance(source, str) and source.strip() and not is_remote_upload_source(source):
                yield source


def call_uses_local_filesystem(args: Mapping[str, Any]) -> bool:
    """Tool-policy activation gate: any local upload path is a host file read."""
    return any(True for _source in iter_upload_source_claims(args))


async def admit_local_filesystem_resources(args: Mapping[str, Any], context: dict[str, Any]) -> None:
    from kait_os_main.core.filesystem import FileService

    service = FileService.from_context(context)
    for source in iter_upload_source_claims(args):
        await service.admit_path(source, operation="read")


@dataclass(frozen=True, slots=True)
class BrowserUploadAdmission:
    """Exact read-admitted files, reconstructed only by the authenticated owner hop.

    Not a filesystem policy or a directory grant. Never deserialize from public
    tool arguments or ambient request context.
    """

    user_id: str
    sources: tuple[str, ...]


async def admit_upload_sources(sources: Sequence[str], *, context: dict[str, Any] | None = None) -> tuple[str, ...]:
    from kait_os_main.core.filesystem import FileService

    if not sources or isinstance(sources, (str, bytes)):
        raise ValueError("Upload requires a non-empty list of file sources")
    service = FileService.from_context(context)
    admitted: list[str] = []
    remote_count = 0
    for source in sources:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Upload sources must be non-empty file path or URL strings")
        if is_remote_upload_source(source):
            remote_count += 1
            if remote_count > REMOTE_UPLOAD_MAX_SOURCES_PER_CALL:
                raise ValueError(f"Upload accepts at most {REMOTE_UPLOAD_MAX_SOURCES_PER_CALL} URL/asset sources per call")
            if len(source) > 4096 or any(ch.isspace() or ord(ch) < 32 for ch in source.strip()):
                raise ValueError("Upload URL/asset source must be a single well-formed reference")
            # Remote references carry no host-file authority; the owner fetches them.
            admitted.append(source.strip())
            continue
        refuse_sensitive_upload_source(source)
        admission = (context or {}).get("_browser_upload_admission")
        if admission is not None:
            if not isinstance(admission, BrowserUploadAdmission) or not admission.user_id or admission.user_id != str((context or {}).get("user_id") or ""):
                raise PermissionError("Browser upload admission owner mismatch")
            path = Path(source).expanduser().resolve()
            if source not in admission.sources or str(path) != source:
                raise PermissionError("Browser upload source does not match admitted file")
            if not path.is_file():
                raise ValueError("Upload source must be an existing regular file")
            # The owner hop is the authoritative boundary: never inherit the caller's
            # judgement about what the file is, only its ACL admission.
            refuse_sensitive_upload_source(path)
            admitted.append(str(path))
            continue
        path = await service.admit_path(source, operation="read")
        if not await service.is_file(path):
            raise ValueError("Upload source must be an existing regular file")
        refuse_sensitive_upload_source(path)
        admitted.append(str(path))
    return tuple(admitted)


def _safe_upload_filename(filename: object, mime_type: object) -> str:
    name = _UNSAFE_FILENAME_CHARS.sub("_", Path(str(filename or "")).name).strip(" .")[:128] or "upload"
    if not Path(name).suffix:
        guessed = mimetypes.guess_extension(str(mime_type or "").split(";", 1)[0].strip()) or ""
        name = f"{name}{guessed}"
    return name


async def materialize_upload_sources(
    session: object,
    sources: Sequence[str],
    *,
    context: dict[str, Any],
) -> tuple[str, ...]:
    """Fetch remote upload references into this session's non-served temp directory.

    Runs on the browser owner (where the browser reads files). Local paths pass
    through unchanged; they were admitted against filesystem policy already.
    """
    from kait_os_main.services.assets.access_control import assert_asset_owner_access_allowed
    from kait_os_main.services.assets.contracts import (
        SOURCE_KIND_HTTP_URL,
        SOURCE_KIND_RUNTIME_ASSET_URL,
        infer_asset_source_kind,
        parse_asset_uri,
    )
    from kait_os_main.services.assets.source_resolver import resolve_source

    materialized: list[str] = []
    for source in sources:
        if not is_remote_upload_source(source):
            materialized.append(source)
            continue
        value = source.strip()
        parsed_uri = parse_asset_uri(value)
        source_kind, source_value = parsed_uri if parsed_uri is not None else (infer_asset_source_kind(value), value)
        # Served /files/ and attachment URLs have no per-user scoping here: never upload them.
        if source_kind not in {SOURCE_KIND_HTTP_URL, SOURCE_KIND_RUNTIME_ASSET_URL}:
            raise PermissionError(
                "Upload URL sources must be public http(s) URLs or KAIT runtime asset references"
            )
        count = int(getattr(session, _UPLOAD_COUNT_ATTRIBUTE, 0) or 0)
        if count >= _REMOTE_UPLOAD_MAX_FILES_PER_SESSION:
            raise ValueError(
                f"This browser session already holds {_REMOTE_UPLOAD_MAX_FILES_PER_SESSION} fetched upload files; close it to release them"
            )
        resolved = await resolve_source(
            source_kind=source_kind,
            source_value=source_value,
            context=context,
            max_bytes=REMOTE_UPLOAD_MAX_BYTES,
            download_timeout_seconds=REMOTE_UPLOAD_TIMEOUT_SECONDS,
        )
        if source_kind == SOURCE_KIND_RUNTIME_ASSET_URL:
            assert_asset_owner_access_allowed(
                canonical_url=str(resolved.canonical_url or source_value),
                asset_metadata=resolved.metadata,
                context=context,
            )
        root = getattr(session, _UPLOAD_DIR_ATTRIBUTE, None)
        if not isinstance(root, str) or not Path(root).is_dir():
            root = tempfile.mkdtemp(prefix="kait-browser-upload-")
            setattr(session, _UPLOAD_DIR_ATTRIBUTE, root)
        # One directory per file keeps the original basename, which the browser
        # FileList verification compares, without collisions.
        target_dir = Path(root) / uuid.uuid4().hex
        target_dir.mkdir()
        target = target_dir / _safe_upload_filename(resolved.filename, resolved.mime_type)
        target.write_bytes(resolved.payload_bytes)
        setattr(session, _UPLOAD_COUNT_ATTRIBUTE, count + 1)
        materialized.append(str(target))
    return tuple(materialized)


def close_session_upload_files(session: object) -> None:
    """Remove fetched upload files; call when the browser session closes."""
    root = getattr(session, _UPLOAD_DIR_ATTRIBUTE, None)
    if isinstance(root, str):
        try:
            shutil.rmtree(root)
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("Browser upload temp directory cleanup failed: %s", root, exc_info=True)
    for attribute in (_UPLOAD_DIR_ATTRIBUTE, _UPLOAD_COUNT_ATTRIBUTE):
        if hasattr(session, attribute):
            delattr(session, attribute)


def upload_target_waives_geometry(payload: Mapping[str, object]) -> bool:
    """True when an upload resolved to the file input itself.

    A file input is routinely ``display:none`` behind a styled label, so it has no
    box to measure. Nothing is clicked at its coordinates - the files are set on the
    element - so an empty rectangle is not a reason to refuse. Every other element
    and every other action keeps the geometry check.
    """
    control = payload.get("upload_control")
    if not isinstance(control, Mapping):
        return False
    token = payload.get("element_token")
    return isinstance(token, str) and bool(token) and control.get("element_token") == token


def exact_element_expression(token: str | None) -> str:
    # The registry is the existing snapshot owner; never mint another identity.
    return "window.__KAIT_BROWSER_ELEMENT_TOKENS__?.byToken?.get(" + json.dumps(token) + ")"


def build_editable_observation_script(token: str) -> str:
    """Read the original host once, without touching selection or editor-owned nodes."""
    return "(() => { const el = " + exact_element_expression(token) + ";" + r"""
      if (!el?.isConnected || el.ownerDocument !== document || !el.isContentEditable) return null;
      const slate = el.matches('[data-slate-editor]');
      if (slate && el.querySelector('[data-slate-zero-width]') && !el.querySelector('[data-slate-string]')) {
        return {text: '', rendered: ''};
      }
      // A lone BR holds the caret in an empty block. Other BRs, nested blocks,
      // non-editable islands and editor-specific sentinels are not flat lines.
      const flatBlock = node => {
        if (!node.matches?.('p,div') || node.hasAttribute('contenteditable')) return false;
        if (node.childNodes.length === 1 && node.firstChild.nodeName === 'BR') return true;
        return !node.querySelector(':not(span,b,i,em,strong,u,s,code,a,mark),[contenteditable],[data-slate-zero-width]');
      };
      const nodes = Array.from(el.childNodes);
      if (!slate && nodes.length && nodes.every((node, i) => flatBlock(node) ||
          (i === 0 && node.nodeType === Node.TEXT_NODE && nodes[1]?.nodeName === 'DIV'))) {
        return {paragraph_text: nodes.map(node => node.textContent).join('\n')};
      }
      return {text: el.textContent, rendered: el.innerText};
    })()"""


def build_file_input_object_script(token: str, count: int) -> str:
    return "(() => { const el = " + exact_element_expression(token) + ";" + r"""
      if (!(el instanceof HTMLInputElement) || !el.isConnected || el.type !== 'file') return null;
      if (el.webkitdirectory || el.hasAttribute('webkitdirectory')) return null;
      if (el.matches(':disabled') || el.closest('[inert], [aria-disabled="true"]')) return null;
""" + f"if (!el.multiple && {count} > 1) return null; return el; }})()"


#: Why ``build_file_input_object_script`` refused, in the vocabulary both runtimes
#: report. Read only after that script returned no object, so the failing upload
#: names a cause instead of one catch-all "unverified".
FILE_INPUT_REJECTION_REASONS = ("stale", "not_file_input", "directory", "disabled", "multiple")


def build_file_input_rejection_reason_script(token: str, count: int) -> str:
    return "(() => { const el = " + exact_element_expression(token) + ";" + r"""
      if (!(el instanceof Element) || !el.isConnected) return {reason: 'stale'};
      if (!(el instanceof HTMLInputElement) || el.type !== 'file') return {reason: 'not_file_input', tag: el.tagName.toLowerCase()};
      if (el.webkitdirectory || el.hasAttribute('webkitdirectory')) return {reason: 'directory'};
      if (el.matches(':disabled') || el.closest('[inert], [aria-disabled="true"]')) return {reason: 'disabled'};
""" + f"if (!el.multiple && {count} > 1) return {{reason: 'multiple'}};" + r"""
      return {reason: null};
    })()
"""


def build_file_input_change_watch_script(token: str) -> str:
    """Install one capture-phase change/input listener before files are set.

    Pages that let the owner pick the same file twice clear ``input.value`` in their
    own change handler, so the FileList read afterwards is empty even though the
    upload worked. What the page itself saw is the honest postcondition.
    """
    return "(() => { const el = " + exact_element_expression(token) + ";" + r"""
      if (!(el instanceof HTMLInputElement) || !el.isConnected || el.type !== 'file')
        return {ok:false, error_code:'browser_snapshot_ref_stale'};
      if (!el.__kaitUploadWatch) {
        const seen = [];
        const record = () => {
          try { seen.push(Array.from(el.files || []).map((f) => f.name)); } catch (_error) { seen.push(null); }
        };
        el.addEventListener('change', record, true);
        el.addEventListener('input', record, true);
        Object.defineProperty(el, '__kaitUploadWatch', {value: seen, enumerable: false, configurable: true});
      }
      el.__kaitUploadWatch.length = 0;
      return {ok:true, watching:true};
    })()
"""


def build_file_input_verification_script(token: str, names: list[str]) -> str:
    return "(() => { const el = " + exact_element_expression(token) + ";" + r"""
      if (!(el instanceof HTMLInputElement) || !el.isConnected || el.type !== 'file')
        return {ok:false, error:'File input was replaced', error_code:'browser_snapshot_ref_stale'};
      const files = Array.from(el.files || []).map(f => f.name);
""" + f"const expected = {json.dumps(names)};" + r"""
      const same = (list) => Array.isArray(list) && list.length === expected.length && list.every((v, i) => v === expected[i]);
      const observed = Array.isArray(el.__kaitUploadWatch) ? el.__kaitUploadWatch.slice(-4) : [];
      // The page clearing input.value in its own change handler is not a failed upload.
      const delivered = observed.some(same);
      const ok = same(files) || delivered;
      return {ok, files, expected, observed_change: delivered || undefined,
        error: ok ? undefined : 'FileList verification failed'};
    })()
"""


#: ``Runtime.callFunctionOn`` body for a file input reached through a chooser event's
#: ``backendNodeId``: there is no element token to compare, so the node answers for
#: itself. Declared once so both the isolated runtime and its tests use one string.
FILE_CHOOSER_INPUT_CHECK_FUNCTION = r"""function (multiple, count) {
  if (!(this instanceof HTMLInputElement) || !this.isConnected || this.type !== 'file')
    return {ok: false, reason: 'not_file_input'};
  if (this.webkitdirectory || this.hasAttribute('webkitdirectory')) return {ok: false, reason: 'directory'};
  if (this.matches(':disabled') || this.closest('[inert], [aria-disabled="true"]')) return {ok: false, reason: 'disabled'};
  if (!this.multiple && count > 1) return {ok: false, reason: 'multiple'};
  if (!this.__kaitUploadWatch) {
    const seen = [];
    const record = () => {
      try { seen.push(Array.from(this.files || []).map((f) => f.name)); } catch (_error) { seen.push(null); }
    };
    this.addEventListener('change', record, true);
    this.addEventListener('input', record, true);
    Object.defineProperty(this, '__kaitUploadWatch', {value: seen, enumerable: false, configurable: true});
  }
  this.__kaitUploadWatch.length = 0;
  const accept = String(this.getAttribute('accept') || '').trim();
  // Same registry the snapshot resolver mints refs in, so the caller can target
  // this input directly instead of clicking the control a second time.
  const win = this.ownerDocument.defaultView;
  const root = win.__KAIT_BROWSER_ELEMENT_TOKENS__ || (win.__KAIT_BROWSER_ELEMENT_TOKENS__ = {
    document_token: `kait-doc-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`,
    next: 1, byElement: new WeakMap(), byToken: new Map(),
  });
  if (!(root.byElement instanceof WeakMap)) root.byElement = new WeakMap();
  if (!(root.byToken instanceof Map)) root.byToken = new Map();
  if (!Number.isInteger(root.next) || root.next < 1) root.next = 1;
  let token = root.byElement.get(this);
  if (!token) {
    token = `${root.document_token}-el-${root.next++}`;
    root.byElement.set(this, token);
    root.byToken.set(token, this);
  }
  return {ok: true, multiple: Boolean(this.multiple), accept: accept || undefined,
    element_token: token, is_top: win === win.top, frame_url: String(win.location.href || ''),
    selector: this.id ? '#' + this.id : undefined, chooser_multiple: Boolean(multiple)};
}"""


FILE_CHOOSER_INPUT_VERIFY_FUNCTION = r"""function (expected) {
  if (!(this instanceof HTMLInputElement) || !this.isConnected || this.type !== 'file')
    return {ok: false, error_code: 'browser_snapshot_ref_stale'};
  const files = Array.from(this.files || []).map((f) => f.name);
  const same = (list) => Array.isArray(list) && list.length === expected.length && list.every((v, i) => v === expected[i]);
  const observed = Array.isArray(this.__kaitUploadWatch) ? this.__kaitUploadWatch.slice(-4) : [];
  const delivered = observed.some(same);
  return {ok: same(files) || delivered, files, expected, observed_change: delivered || undefined};
}"""


#: Global the drop probe keeps its live event objects on. Installed in an isolated
#: world so the page cannot read or rewrite what KAIT uses as its evidence.
DROP_PROBE_GLOBAL = "__KAIT_UPLOAD_DROP_PROBE__"


def build_drop_probe_install_script(x: int, y: int) -> str:
    """Watch dragenter/dragover/dragleave/drop in this document and its same-origin frames.

    The event objects are kept, not just their names: ``defaultPrevented`` is what
    says a drop zone claimed the drag, and it is only true after the handler ran.
    """
    return "(() => { const POINT = " + json.dumps({"x": int(x), "y": int(y)}) + ";" + r"""
      const state = {log: [], last_dragover: null, last_dragenter: null, drop_event: null,
        dragleave: false, drop_names: null, documents: 0, cross_origin_frame: false};
""" + f"globalThis.{DROP_PROBE_GLOBAL} = state;" + r"""
      const attach = (doc) => {
        if (!doc || typeof doc.addEventListener !== 'function') return;
        for (const type of ['dragenter', 'dragover', 'dragleave', 'drop']) {
          doc.addEventListener(type, (event) => {
            if (state.log.length < 40) state.log.push(type);
            if (type === 'dragover') state.last_dragover = event;
            if (type === 'dragenter') state.last_dragenter = event;
            if (type === 'dragleave') state.dragleave = true;
            if (type === 'drop') {
              state.drop_event = event;
              try { state.drop_names = Array.from(event.dataTransfer?.files || []).map((f) => f.name); }
              catch (_error) { state.drop_names = null; }
            }
          }, true);
        }
        state.documents += 1;
      };
      const visit = (doc, depth) => {
        attach(doc);
        if (depth > 3 || !doc || typeof doc.querySelectorAll !== 'function') return;
        for (const frame of Array.from(doc.querySelectorAll('iframe, frame'))) {
          let inner = null;
          try { inner = frame.contentDocument; } catch (_error) { inner = null; }
          if (inner) visit(inner, depth + 1);
        }
      };
      visit(document, 0);
      const hit = document.elementFromPoint(POINT.x, POINT.y);
      if (hit && (hit.localName === 'iframe' || hit.localName === 'frame')) {
        let inner = null;
        try { inner = hit.contentDocument; } catch (_error) { inner = null; }
        state.cross_origin_frame = !inner;
      }
      return {ok: true, documents: state.documents, cross_origin_frame: state.cross_origin_frame};
    })()
"""


def build_drop_probe_read_script() -> str:
    return "(() => {" + f"const state = globalThis.{DROP_PROBE_GLOBAL};" + r"""
      if (!state) return {ok: false, reason: 'probe_missing'};
      return {
        ok: true,
        drop_log: state.log.slice(-20),
        last_dragover_prevented: state.last_dragover ? state.last_dragover.defaultPrevented === true : null,
        last_dragenter_prevented: state.last_dragenter ? state.last_dragenter.defaultPrevented === true : null,
        dragleave_seen: state.dragleave === true,
        drop_received: state.drop_event !== null,
        drop_prevented: state.drop_event ? state.drop_event.defaultPrevented === true : null,
        drop_names: state.drop_names,
      };
    })()
"""


def build_drop_probe_release_script() -> str:
    return "(() => {" + f"delete globalThis.{DROP_PROBE_GLOBAL};" + " return {ok: true}; })()"


def build_select_script(token: str | None, values: Sequence[str]) -> str:
    return "(() => { const el = " + exact_element_expression(token) + ";" + r"""
      if (!(el instanceof HTMLSelectElement) || !el.isConnected)
        return {ok:false, error:'Select target is stale or not a native select', error_code:'browser_snapshot_ref_stale'};
      if (el.matches(':disabled') || el.closest('[inert], [aria-disabled="true"]'))
        return {ok:false, error:'Select is disabled or inert', error_code:'browser_target_not_actionable'};
""" + f"const values = {json.dumps(list(values))};" + r"""
      if (!el.multiple && values.length !== 1)
        return {ok:false, error:'Single select requires exactly one value', error_code:'browser_invalid_request'};
      const options = Array.from(el.options);
      const enabled = o => !o.disabled && !o.closest('optgroup:disabled');
      const missing = values.filter(v => !options.some(o => o.value === v && enabled(o)));
      if (missing.length) {
        // select takes exact option values; a label is named back, never guessed.
        const labelOf = o => String(o.label || o.textContent || '').replace(/\s+/g, ' ').trim();
        const labelled = missing.map(v => options.find(o => enabled(o) && labelOf(o) === String(v).trim()));
        const available_options = options.filter(enabled).slice(0, 25).map(o => ({label: labelOf(o), value: o.value}));
        const error = labelled.every(Boolean)
          ? `Requested option is a label; select takes option values: ${JSON.stringify(labelled.map(o => o.value))}`
          : 'Requested option is missing or disabled';
        return {ok:false, error, error_code:'browser_target_not_actionable', missing, available_options, total_options: options.length};
      }
      for (const option of options) option.selected = values.includes(option.value);
      el.dispatchEvent(new Event('input', {bubbles:true}));
      el.dispatchEvent(new Event('change', {bubbles:true}));
      const actual = Array.from(el.selectedOptions).map(o => o.value);
      const expected = Array.from(new Set(values));
      const ok = el.isConnected && actual.length === expected.length && expected.every(v => actual.includes(v));
      return {ok, value:el.value, values:actual, verification:{verified:ok, expected, actual},
        error:ok ? undefined : 'Select postcondition failed', error_code:ok ? undefined : 'browser_action_verification_failed'};
    })()
"""
