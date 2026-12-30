"""
CodeValidator - Multi-language syntax validator for filesystem operations.

Best Practices (2024-2025):
- Run linters and static analyzers on all generated code (Claude Code, Cursor)
- Validate inputs early - return errors at earliest point of failure
- Pattern B: Write file + include validation warnings (non-blocking)
- AI sees validation errors and can self-correct

Supported Languages:
- Python: ast.parse() for syntax checking
- JavaScript/TypeScript/JSX/TSX: existing TypeScript parser (syntax only, no execution)
- JSON: json.loads() for strict validation
- YAML: yaml.safe_load() if available
- HTML/XML: Tag matching

Usage:
    validator = CodeValidator()
    result = validator.validate("print('hello'", "python")
    # result = {"valid": False, "errors": [...], "language": "python"}
"""

import ast
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Source arrives only on stdin. Parse an AST; never emit, import or execute it.
_TYPESCRIPT_PARSE_SCRIPT = r"""
const fs = require('node:fs');
const ts = require(process.argv[1]);
const source = fs.readFileSync(0, 'utf8');
const file = ts.createSourceFile('input', source, ts.ScriptTarget.Latest, true, ts.ScriptKind[process.argv[2]]);
process.stdout.write(JSON.stringify(file.parseDiagnostics.slice(0, 20).map(d => {
  const pos = file.getLineAndCharacterOfPosition(d.start || 0);
  return {line: pos.line + 1, column: pos.character + 1,
    message: ts.flattenDiagnosticMessageText(d.messageText, '\n').slice(0, 512), severity: 'error'};
})));
"""


# Extension to language mapping
EXTENSION_MAP = {
    # Python
    ".py": "python",
    ".pyw": "python",
    ".pyi": "python",
    # JavaScript/TypeScript
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    # Data formats
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    # Web
    ".html": "html",
    ".htm": "html",
    ".xml": "xml",
    ".svg": "xml",
    # Config
    ".env": "env",
    ".ini": "ini",
    ".cfg": "ini",
    # Shell
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    # CSS
    ".css": "css",
    ".scss": "scss",
    ".less": "less",
    # Other
    ".sql": "sql",
    ".md": "markdown",
    ".rst": "rst",
    ".txt": "text",
}


class CodeValidator:
    """
    Multi-language code validator.

    Returns validation results without blocking file operations.
    Errors are informational - file is still written.
    """

    def __init__(self):
        self._yaml_available = self._check_yaml()
        self._toml_available = self._check_toml()

    def _check_yaml(self) -> bool:
        """Check if PyYAML is available."""
        try:
            import yaml

            return True
        except ImportError:
            return False

    def _check_toml(self) -> bool:
        """Check if tomllib/toml is available."""
        try:
            import tomllib

            return True
        except ImportError:
            try:
                import toml

                return True
            except ImportError:
                return False

    def detect_language(self, filepath: str) -> str | None:
        """Detect language from file extension."""
        ext = Path(filepath).suffix.lower()
        return EXTENSION_MAP.get(ext)

    def validate(self, content: str, language: str | None = None, filepath: str | None = None) -> dict[str, Any]:
        """
        Validate code content.

        Args:
            content: Source code to validate
            language: Language identifier (auto-detected from filepath if not provided)
            filepath: File path for language detection and error context

        Returns:
            {
                "valid": bool,
                "language": str or None,
                "errors": List[{line, column, message, suggestion, severity}],
                "warnings": List[...],
                "checked": bool  # Whether validation was actually performed
            }
        """
        # Auto-detect language if not provided
        if not language and filepath:
            language = self.detect_language(filepath)

        result = {"valid": True, "language": language, "errors": [], "warnings": [], "checked": False}

        if not language:
            # Unknown language - skip validation
            return result

        # Dispatch to language-specific validator
        validator_map = {
            "python": self._validate_python,
            "javascript": lambda text: self._validate_javascript(text, language="javascript", filepath=filepath),
            "typescript": lambda text: self._validate_javascript(text, language="typescript", filepath=filepath),
            "json": self._validate_json,
            "yaml": self._validate_yaml,
            "toml": self._validate_toml,
            "html": self._validate_html,
            "xml": self._validate_xml,
            "css": self._validate_css,
            "scss": self._validate_css,
            "shell": self._validate_shell,
        }

        validator = validator_map.get(language)
        if validator:
            try:
                errors, warnings = validator(content)
                result["errors"] = errors
                result["warnings"] = warnings
                result["checked"] = not any(w.get("code") == "syntax_parser_unavailable" for w in warnings)
                result["valid"] = len(errors) == 0 if result["checked"] else None
            except Exception as e:
                logger.debug(f"Validation error for {language}: {e}")
                result["warnings"].append(
                    {"line": 0, "column": 0, "message": f"Validation failed: {str(e)}", "severity": "warning"}
                )

        return result

    def _validate_python(self, content: str) -> tuple[list[dict], list[dict]]:
        """Validate Python syntax using ast.parse()."""
        errors = []
        warnings = []

        try:
            ast.parse(content)
        except SyntaxError as e:
            errors.append(
                {
                    "line": e.lineno or 1,
                    "column": e.offset or 1,
                    "message": f"SyntaxError: {e.msg}",
                    "suggestion": "Check syntax around this line",
                    "severity": "error",
                }
            )
        except Exception as e:
            errors.append({"line": 1, "column": 1, "message": f"Parse error: {str(e)}", "severity": "error"})

        # Additional checks (warnings)
        lines = content.split("\n")

        # Check for common issues
        for i, line in enumerate(lines, 1):
            # Trailing whitespace (minor)
            if line.rstrip() != line and line.strip():
                pass  # Too noisy, skip

            # print() without parentheses (Python 2 style)
            if re.search(r'\bprint\s+["\']', line) and "print(" not in line:
                warnings.append(
                    {
                        "line": i,
                        "column": line.find("print") + 1,
                        "message": "Possible Python 2 print statement. Use print() in Python 3.",
                        "severity": "warning",
                    }
                )

        return errors, warnings

    @staticmethod
    def _script_parser_paths() -> tuple[str, Path] | None:
        """Use the trusted repository toolchain, never packages under an edited path."""
        node = shutil.which("node")
        compiler = Path(__file__).resolve().parents[5] / "kait_studio/node_modules/typescript/lib/typescript.js"
        return (node, compiler) if node and compiler.is_file() else None

    def _validate_javascript(
        self, content: str, *, language: str = "javascript", filepath: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """Parse script syntax; unavailable tooling is not a syntax pass or failure."""
        def unavailable(reason: str) -> tuple[list[dict], list[dict]]:
            return [], [{"line": 0, "column": 0, "severity": "warning",
                         "code": "syntax_parser_unavailable",
                         "message": "Script syntax was not checked: " + reason}]

        paths = self._script_parser_paths()
        if not paths:
            return unavailable("the existing Node/TypeScript toolchain is unavailable")
        if len(content) > 2_000_000:
            return unavailable("source exceeds the bounded parser input limit")
        node, compiler = paths
        suffix = Path(filepath or "").suffix.lower()
        kind = {".tsx": "TSX", ".jsx": "JSX", ".ts": "TS"}.get(suffix, "TS" if language == "typescript" else "JS")
        try:
            parsed = subprocess.run(
                [node, "-e", _TYPESCRIPT_PARSE_SCRIPT, str(compiler), kind],
                input=content, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=5, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if parsed.returncode:
                return unavailable("the parser process did not complete successfully")
            errors = json.loads(parsed.stdout)
            if not isinstance(errors, list) or not all(isinstance(item, dict) for item in errors):
                return unavailable("the parser returned an invalid diagnostic result")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return unavailable("the parser could not return diagnostics within its execution boundary")
        warnings = []
        lines = content.split("\n")

        # Common JavaScript patterns
        for i, line in enumerate(lines, 1):
            # var instead of let/const
            if re.search(r"\bvar\s+\w+\s*=", line):
                warnings.append(
                    {
                        "line": i,
                        "column": line.find("var") + 1,
                        "message": "Consider using 'let' or 'const' instead of 'var'",
                        "severity": "warning",
                    }
                )

            # == instead of ===
            if re.search(r"[^=!]==[^=]", line) and "===" not in line:
                warnings.append(
                    {
                        "line": i,
                        "column": line.find("==") + 1,
                        "message": "Consider using '===' for strict equality",
                        "severity": "warning",
                    }
                )

            # Missing closing paren pattern (setInterval/setTimeout)
            if re.search(r"\},\s*\d+\s*;(?!\))", line):
                match = re.search(r"\},\s*(\d+)\s*;", line)
                if match:
                    errors.append(
                        {
                            "line": i,
                            "column": match.start() + 1,
                            "message": f"Missing closing parenthesis: '}}, {match.group(1)};' should be '}}, {match.group(1)});'",
                            "suggestion": "Add ')' before ';' - likely setInterval/setTimeout",
                            "severity": "error",
                        }
                    )

        return errors, warnings

    def _validate_json(self, content: str) -> tuple[list[dict], list[dict]]:
        """Validate JSON syntax."""
        errors = []
        warnings = []

        try:
            json.loads(content)
        except json.JSONDecodeError as e:
            errors.append(
                {
                    "line": e.lineno,
                    "column": e.colno,
                    "message": f"JSONDecodeError: {e.msg}",
                    "suggestion": "Check JSON syntax at this position",
                    "severity": "error",
                }
            )

        # Check for trailing commas (common error)
        lines = content.split("\n")
        for i, line in enumerate(lines, 1):
            if re.search(r",\s*[\]\}]", line):
                warnings.append(
                    {
                        "line": i,
                        "column": line.find(",") + 1,
                        "message": "Trailing comma before closing bracket (not valid in strict JSON)",
                        "severity": "warning",
                    }
                )

        return errors, warnings

    def _validate_yaml(self, content: str) -> tuple[list[dict], list[dict]]:
        """Validate YAML syntax."""
        errors = []
        warnings = []

        if not self._yaml_available:
            return errors, warnings

        try:
            import yaml

            yaml.safe_load(content)
        except yaml.YAMLError as e:
            line = getattr(e, "problem_mark", None)
            line_num = line.line + 1 if line else 1
            col_num = line.column + 1 if line else 1

            errors.append(
                {
                    "line": line_num,
                    "column": col_num,
                    "message": f"YAML Error: {str(e).split(chr(10))[0]}",
                    "severity": "error",
                }
            )

        return errors, warnings

    def _validate_toml(self, content: str) -> tuple[list[dict], list[dict]]:
        """Validate TOML syntax."""
        errors = []
        warnings = []

        if not self._toml_available:
            return errors, warnings

        try:
            try:
                import tomllib

                tomllib.loads(content)
            except ImportError:
                import toml

                toml.loads(content)
        except Exception as e:
            errors.append({"line": 1, "column": 1, "message": f"TOML Error: {str(e)}", "severity": "error"})

        return errors, warnings

    def _validate_html(self, content: str) -> tuple[list[dict], list[dict]]:
        """Tokenize HTML before checking structure; never parse raw script as markup.

        This is a lightweight structural check, not a full HTML5 conformance
        validator. HTMLParser owns comments, quoted attributes and raw text.
        """
        from html.parser import HTMLParser

        errors: list[dict] = []
        warnings: list[dict] = []
        tag_stack: list[tuple[str, int, int]] = []
        diagnostic_count = 0

        def report(line: int, column: int, message: str) -> None:
            nonlocal diagnostic_count
            diagnostic_count += 1
            if len(errors) < 20:
                errors.append({"line": line, "column": column, "message": message, "severity": "error"})

        # Self-closing tags
        void_tags = {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }

        class StructuralParser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag not in void_tags:
                    line, column = self.getpos()
                    tag_stack.append((tag, line, column + 1))

            def handle_startendtag(self, tag, attrs):
                # A slash closes foreign content, not ordinary HTML elements.
                foreign = tag in {"svg", "math"} or any(item[0] in {"svg", "math"} for item in tag_stack)
                if not foreign:
                    self.handle_starttag(tag, attrs)

            def handle_endtag(self, tag):
                if tag in void_tags:
                    return
                line, column = self.getpos()
                if not tag_stack:
                    report(line, column + 1, f"Unexpected closing tag </{tag}>")
                elif tag_stack[-1][0] == tag:
                    tag_stack.pop()
                else:
                    report(line, column + 1, f"Mismatched tag: expected </{tag_stack[-1][0]}> but found </{tag}>")
                    # Resynchronize at an existing ancestor to avoid cascades.
                    for index in range(len(tag_stack) - 1, -1, -1):
                        if tag_stack[index][0] == tag:
                            del tag_stack[index:]
                            break

        parser = StructuralParser(convert_charrefs=True)
        parser.feed(content)
        parser.close()
        for tag, line, column in tag_stack:
            report(line, column, f"Unclosed tag <{tag}>")
        if diagnostic_count > len(errors):
            warnings.append({"line": 0, "column": 0, "message": f"{diagnostic_count - len(errors)} additional HTML diagnostics omitted", "severity": "warning"})
        return errors, warnings

    def _validate_xml(self, content: str) -> tuple[list[dict], list[dict]]:
        """XML has strict case-sensitive names and no HTML raw-text rules."""
        from xml.parsers import expat

        parser = expat.ParserCreate()
        try:
            parser.Parse(content, True)
        except expat.ExpatError as exc:
            return [{"line": exc.lineno, "column": exc.offset + 1, "message": f"XML Error: {expat.ErrorString(exc.code)}", "severity": "error"}], []
        return [], []

    def _validate_css(self, content: str) -> tuple[list[dict], list[dict]]:
        """Validate CSS brace matching."""
        errors = []
        warnings = []

        # Check brace matching
        lines = content.split("\n")
        bracket_errors = self._check_brackets(content, lines, brackets_only=True)
        errors.extend(bracket_errors)

        return errors, warnings

    def _validate_shell(self, content: str) -> tuple[list[dict], list[dict]]:
        """Validate shell script basics."""
        errors = []
        warnings = []
        lines = content.split("\n")

        # Check for shebang
        if lines and not lines[0].startswith("#!"):
            warnings.append(
                {"line": 1, "column": 1, "message": "Missing shebang (e.g., #!/bin/bash)", "severity": "warning"}
            )

        # Check quote matching
        for i, line in enumerate(lines, 1):
            # Skip comments
            if line.strip().startswith("#"):
                continue

            # Count unescaped quotes
            single_quotes = len(re.findall(r"(?<!\\)'", line))
            double_quotes = len(re.findall(r'(?<!\\)"', line))

            if single_quotes % 2 != 0:
                warnings.append({"line": i, "column": 1, "message": "Unmatched single quote", "severity": "warning"})

            if double_quotes % 2 != 0:
                warnings.append({"line": i, "column": 1, "message": "Unmatched double quote", "severity": "warning"})

        return errors, warnings

    def _check_brackets(self, content: str, lines: list[str], brackets_only: bool = False) -> list[dict]:
        """Check bracket/parenthesis/brace matching."""
        errors = []
        stack = []

        if brackets_only:
            pairs = {"{": "}"}
        else:
            pairs = {"(": ")", "[": "]", "{": "}"}

        openers = set(pairs.keys())
        closers = set(pairs.values())

        in_string = False
        string_char = None
        in_block_comment = False

        for line_num, line in enumerate(lines, 1):
            i = 0
            while i < len(line):
                char = line[i]
                prev_char = line[i - 1] if i > 0 else ""
                next_char = line[i + 1] if i < len(line) - 1 else ""

                # Skip escaped
                if prev_char == "\\" and not in_block_comment:
                    i += 1
                    continue

                # Comments
                if not in_string:
                    if char == "/" and next_char == "/":
                        break
                    if char == "/" and next_char == "*":
                        in_block_comment = True
                        i += 2
                        continue
                    if char == "*" and next_char == "/" and in_block_comment:
                        in_block_comment = False
                        i += 2
                        continue

                if in_block_comment:
                    i += 1
                    continue

                # Strings
                if char in ('"', "'", "`") and not in_string:
                    in_string = True
                    string_char = char
                    i += 1
                    continue
                elif char == string_char and in_string:
                    in_string = False
                    string_char = None
                    i += 1
                    continue

                if in_string:
                    i += 1
                    continue

                # Brackets
                if char in openers:
                    stack.append((char, line_num, i + 1))
                elif char in closers:
                    if not stack:
                        errors.append(
                            {
                                "line": line_num,
                                "column": i + 1,
                                "message": f"Unexpected closing bracket '{char}'",
                                "severity": "error",
                            }
                        )
                    else:
                        opener, _, _ = stack.pop()
                        expected = pairs[opener]
                        if char != expected:
                            errors.append(
                                {
                                    "line": line_num,
                                    "column": i + 1,
                                    "message": f"Mismatched bracket: expected '{expected}' but found '{char}'",
                                    "severity": "error",
                                }
                            )

                i += 1

        for opener, line_num, col in stack:
            errors.append(
                {"line": line_num, "column": col, "message": f"Unclosed bracket '{opener}'", "severity": "error"}
            )

        return errors

    def format_for_ai(self, result: dict[str, Any], content: str = "") -> str:
        """Format validation result as readable message for AI."""
        if result["valid"] and not result["warnings"]:
            return ""

        parts = []
        lines = content.split("\n") if content else []

        if result["errors"]:
            parts.append(f"## Syntax Errors ({result['language']})\n")
            for err in result["errors"][:5]:  # Limit to 5
                line_num = err.get("line", 0)
                msg = err.get("message", "Unknown error")
                parts.append(f"- **Line {line_num}**: {msg}")

                if lines and 0 < line_num <= len(lines):
                    parts.append("  ```")
                    parts.append(f"  {line_num}: {lines[line_num - 1]}")
                    parts.append("  ```")

        if result["warnings"]:
            parts.append(f"\n## Warnings ({len(result['warnings'])})\n")
            for warn in result["warnings"][:3]:  # Limit to 3
                line_num = warn.get("line", 0)
                msg = warn.get("message", "")
                parts.append(f"- Line {line_num}: {msg}")

        if result["errors"]:
            parts.append("\n**Consider fixing these errors.**")

        return "\n".join(parts)


# Singleton instance
_validator = None


def get_code_validator() -> CodeValidator:
    """Get or create singleton CodeValidator instance."""
    global _validator
    if _validator is None:
        _validator = CodeValidator()
    return _validator
