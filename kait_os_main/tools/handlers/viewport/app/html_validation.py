"""HTML inline-JavaScript syntax admission; never execute submitted source.

HTML is not JavaScript. Only executable inline classic/module script bodies go
through Node's parser. External scripts, data blocks, CSS and markup are outside
this check. A compiler failure is not a source syntax error. This is not HTML
conformance checking, dependency linking, a security sandbox or runtime QA.
"""

import os
import re
import shutil
import subprocess
import time
from html.parser import HTMLParser
from typing import Any


_VALIDATION_TIMEOUT_SECONDS = 5.0
_JS_MIME_TYPES = {
    "application/ecmascript", "application/javascript", "application/x-ecmascript",
    "application/x-javascript", "text/ecmascript", "text/javascript",
    "text/javascript1.0", "text/javascript1.1", "text/javascript1.2",
    "text/javascript1.3", "text/javascript1.4", "text/javascript1.5",
    "text/jscript", "text/livescript", "text/x-ecmascript", "text/x-javascript",
}
# vm.Script compiles the Script grammar (unlike --check's CommonJS wrapper,
# which accepts top-level return). No run/evaluate/link method is called.
_CLASSIC_CHECK = """
const vm = require('node:vm');
const fs = require('node:fs');
try { new vm.Script(fs.readFileSync(0, 'utf8'), {filename: '[stdin]'}); }
catch (error) {
  if (!(error instanceof SyntaxError)) process.exit(2);
  process.stderr.write(String(error.stack));
  process.exit(1);
}
"""


class _InlineScripts(HTMLParser):
    """Extract independent script units with original document positions."""

    CDATA_CONTENT_ELEMENTS = (
        "script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes", "noscript", "plaintext",
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[tuple[str, str, int, int]] = []
        self._script: tuple[str, int, int] | None = None
        self._chunks: list[str] = []
        self._in_script = False
        self._inert: str | None = None
        self._template_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._inert:
            return
        if tag in {"textarea", "title", "xmp", "iframe", "noembed", "noframes", "noscript", "plaintext"}:
            self._inert = tag
            return
        if tag == "template":
            self._template_depth += 1
        if tag != "script":
            return
        self._in_script = True
        # HTML duplicate attributes are first-wins.
        attributes: dict[str, str | None] = {}
        for key, value in attrs:
            attributes.setdefault(key, value)
        kind = (attributes.get("type") or "").strip().lower()
        if "type" not in attributes and attributes.get("language"):
            kind = "text/" + str(attributes["language"]).lower()
        if "src" in attributes or self._template_depth or (kind and kind != "module" and kind not in _JS_MIME_TYPES):
            return
        line, column = self.getpos()
        opening = self.get_starttag_text() or ""
        line += opening.count("\n")
        column = len(opening.rsplit("\n", 1)[-1]) if "\n" in opening else column + len(opening)
        self._script = ("module" if kind == "module" else "classic", line, column)
        self._chunks = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A slash does not close non-void HTML script elements.
        self.handle_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        if self._in_script and self._script:
            self._chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._inert:
            if tag == self._inert and tag != "plaintext":
                self._inert = None
            return
        if tag == "template" and self._template_depth:
            self._template_depth -= 1
        if tag == "script":
            if self._script:
                kind, line, column = self._script
                self.scripts.append(("".join(self._chunks), kind, line, column))
            self._script = None
            self._chunks = []
            self._in_script = False


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "code": "APP_VALIDATION_UNAVAILABLE", "severity": "error",
        "message": f"Inline JavaScript syntax check unavailable: {reason}.",
        "suggestion": "Verify Node.js is available to the backend worker and retry the same app_id; this is not a source syntax diagnosis.",
    }


def validate_html_scripts(content: str) -> tuple[bool, list[dict[str, Any]]]:
    parser = _InlineScripts()
    parser.feed(content)
    parser.close()
    scripts = [unit for unit in parser.scripts if unit[0].strip()]
    if not scripts:
        return True, []
    node = shutil.which("node")
    if not node:
        return False, [_unavailable("Node.js was not found")]
    # Do not inherit preload/eval hooks into a compile-only child.
    environment = {key: value for key, value in os.environ.items() if key.upper() not in {"NODE_OPTIONS", "NODE_PATH"}}
    deadline = time.monotonic() + _VALIDATION_TIMEOUT_SECONDS
    errors: list[dict[str, Any]] = []
    for index, (source, kind, start_line, start_column) in enumerate(scripts, 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, [*errors, _unavailable("document compiler budget expired")]
        args = [node, "--check", "--input-type=module"] if kind == "module" else [node, "-e", _CLASSIC_CHECK]
        try:
            result = subprocess.run(
                args, input=source, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=remaining, env=environment, shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return False, [*errors, _unavailable("document compiler budget expired")]
        except OSError:
            return False, [*errors, _unavailable("Node.js could not be started")]
        if result.returncode == 0:
            continue
        message = re.search(r"^SyntaxError: (.+)$", result.stderr, re.MULTILINE)
        location = re.search(r"^\[stdin\]:(\d+)\r?\n[^\n]*\n([^\n]*)", result.stderr, re.MULTILINE)
        if result.returncode != 1 or not message or not location:
            return False, [*errors, _unavailable("compiler returned an unrecognized result")]
        local_line = int(location.group(1))
        caret = location.group(2).find("^")
        error: dict[str, Any] = {
            "code": "javascript_syntax_error", "severity": "error",
            "line": start_line + local_line - 1,
            "message": message.group(1)[:300],
            "suggestion": "Fix this inline script at the document location and retry the same app_id.",
            "script_index": index, "script_kind": kind,
        }
        if caret >= 0:
            # V8's caret column uses UTF-16 units; public document columns use
            # Unicode code points, matching the existing validator contract.
            source_lines = source.split("\n")
            prefix = source_lines[local_line - 1].encode("utf-16-le", errors="surrogatepass")[:caret * 2]
            column = len(prefix.decode("utf-16-le", errors="ignore")) + 1
            error["column"] = column + (start_column if local_line == 1 else 0)
        errors.append(error)
    return not errors, errors
