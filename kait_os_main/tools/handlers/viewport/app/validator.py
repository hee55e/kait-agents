import re
from typing import Any


class ArtifactValidator:
    """
    Lightweight JavaScript/JSX syntax validator.

    Catches common errors without external dependencies.
    Returns structured error info for AI auto-correction.
    """

    @staticmethod
    def validate_js(content: str, artifact_type: str = "react") -> tuple[bool, list[dict[str, Any]]]:
        """
        Validate JavaScript/JSX code and return errors.

        Args:
            content: Source code to validate
            artifact_type: Type of artifact (react, html, etc.)

        Returns:
            (is_valid, errors) - errors contain line, column, message, suggestion
        """
        if artifact_type == "html":
            from .html_validation import validate_html_scripts

            return validate_html_scripts(content)

        errors = []
        lines = content.split("\n")

        # 1. Bracket/Parenthesis matching
        bracket_errors = ArtifactValidator._check_brackets(content, lines)
        errors.extend(bracket_errors)

        # 2. Common syntax patterns
        pattern_errors = ArtifactValidator._check_common_patterns(content, lines)
        errors.extend(pattern_errors)

        # 3. React-specific checks
        if artifact_type == "react":
            react_errors = ArtifactValidator._check_react_patterns(content, lines)
            errors.extend(react_errors)

        return len(errors) == 0, errors

    @staticmethod
    def _check_brackets(content: str, lines: list[str]) -> list[dict[str, Any]]:
        """Check for mismatched brackets/parentheses."""
        errors = []
        stack = []
        pairs = {"(": ")", "[": "]", "{": "}"}
        openers = set(pairs.keys())
        closers = set(pairs.values())

        # Track positions for error reporting
        in_string = False
        string_char = None
        in_template = False
        in_block_comment = False

        for line_num, line in enumerate(lines, 1):
            i = 0
            while i < len(line):
                char = line[i]
                prev_char = line[i - 1] if i > 0 else ""
                next_char = line[i + 1] if i < len(line) - 1 else ""

                # Skip escaped characters
                if prev_char == "\\" and not in_block_comment:
                    i += 1
                    continue

                # Handle comments
                if not in_string and not in_template:
                    if char == "/" and next_char == "/":
                        break  # Rest of line is comment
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

                # Handle strings
                if char in ('"', "'", "`") and not in_string:
                    in_string = True
                    string_char = char
                    if char == "`":
                        in_template = True
                    i += 1
                    continue
                elif char == string_char and in_string:
                    in_string = False
                    in_template = False
                    string_char = None
                    i += 1
                    continue

                if in_string:
                    i += 1
                    continue

                # Check brackets
                if char in openers:
                    stack.append((char, line_num, i + 1))
                elif char in closers:
                    if not stack:
                        errors.append(
                            {
                                "line": line_num,
                                "column": i + 1,
                                "message": f"Unexpected closing bracket '{char}'",
                                "suggestion": f"Remove the extra '{char}' or add matching opener",
                                "severity": "error",
                            }
                        )
                    else:
                        opener, open_line, open_col = stack.pop()
                        expected = pairs[opener]
                        if char != expected:
                            errors.append(
                                {
                                    "line": line_num,
                                    "column": i + 1,
                                    "message": f"Mismatched bracket: expected '{expected}' but found '{char}'",
                                    "suggestion": f"Change '{char}' to '{expected}' or fix opening bracket at line {open_line}",
                                    "severity": "error",
                                }
                            )

                i += 1

        # Report unclosed brackets
        for opener, line_num, col in stack:
            errors.append(
                {
                    "line": line_num,
                    "column": col,
                    "message": f"Unclosed bracket '{opener}'",
                    "suggestion": f"Add closing '{pairs[opener]}' somewhere after this point",
                    "severity": "error",
                }
            )

        return errors

    @staticmethod
    def _check_common_patterns(content: str, lines: list[str]) -> list[dict[str, Any]]:
        """Check for common JavaScript syntax errors."""
        errors = []

        # Pattern 1: }, number; instead of }, number);
        # Common in setInterval/setTimeout
        pattern1 = re.compile(r"\},\s*(\d+)\s*;(?!\))")
        for line_num, line in enumerate(lines, 1):
            match = pattern1.search(line)
            if match:
                num = match.group(1)
                errors.append(
                    {
                        "line": line_num,
                        "column": match.start() + 1,
                        "message": f"Missing closing parenthesis: '}}, {num};' should likely be '}}, {num});'",
                        "suggestion": "Add ')' before ';' - this looks like setInterval/setTimeout with missing closing paren",
                        "severity": "error",
                        "auto_fix": {"pattern": r"\},\s*(\d+)\s*;", "replacement": r"}, \1);"},
                    }
                )

        # Pattern 2: Double semicolons
        pattern2 = re.compile(r";;(?!\s*$)")
        for line_num, line in enumerate(lines, 1):
            match = pattern2.search(line)
            if match:
                errors.append(
                    {
                        "line": line_num,
                        "column": match.start() + 1,
                        "message": "Double semicolon ';;' detected",
                        "suggestion": "Remove one semicolon",
                        "severity": "warning",
                    }
                )

        return errors

    @staticmethod
    def _check_react_patterns(content: str, lines: list[str]) -> list[dict[str, Any]]:
        """Check for React/JSX specific errors."""
        errors = []

        # Pattern 1: class= instead of className=
        pattern1 = re.compile(r"<[^>]*\bclass\s*=")
        for line_num, line in enumerate(lines, 1):
            if pattern1.search(line):
                errors.append(
                    {
                        "line": line_num,
                        "column": line.find("class=") + 1,
                        "message": "Use 'className' instead of 'class' in JSX",
                        "suggestion": "Replace 'class=' with 'className='",
                        "severity": "error",
                        "auto_fix": {"pattern": r"\bclass\s*=", "replacement": "className="},
                    }
                )

        # Pattern 2: for= instead of htmlFor=
        pattern2 = re.compile(r"<label[^>]*\bfor\s*=")
        for line_num, line in enumerate(lines, 1):
            if pattern2.search(line):
                errors.append(
                    {
                        "line": line_num,
                        "column": line.find("for=") + 1,
                        "message": "Use 'htmlFor' instead of 'for' in JSX labels",
                        "suggestion": "Replace 'for=' with 'htmlFor='",
                        "severity": "error",
                        "auto_fix": {"pattern": r"\bfor\s*=", "replacement": "htmlFor="},
                    }
                )

        # Pattern 3: style="..." instead of style={{...}}
        pattern3 = re.compile(r'style\s*=\s*"[^"]*"')
        for line_num, line in enumerate(lines, 1):
            match = pattern3.search(line)
            if match:
                errors.append(
                    {
                        "line": line_num,
                        "column": match.start() + 1,
                        "message": "JSX style should be an object, not a string",
                        "suggestion": 'Use style={{...}} with camelCase properties instead of style="..."',
                        "severity": "warning",
                    }
                )

        # Pattern 4: onclick instead of onClick (event handlers)
        event_pattern = re.compile(
            r"\bon(click|change|submit|focus|blur|keydown|keyup|mouseover|mouseout)\s*=", re.IGNORECASE
        )
        for line_num, line in enumerate(lines, 1):
            match = event_pattern.search(line)
            if match and match.group(0)[2].islower():  # Check if first letter after 'on' is lowercase
                event_name = match.group(1)
                correct_name = "on" + event_name.capitalize()
                errors.append(
                    {
                        "line": line_num,
                        "column": match.start() + 1,
                        "message": f"Use '{correct_name}' instead of 'on{event_name}' in JSX",
                        "suggestion": f"Replace 'on{event_name}=' with '{correct_name}='",
                        "severity": "error",
                    }
                )

        # Pattern 5: Corrupted JSX fragment in ternary/inline expression (e.g. "</> =\"...\"")
        # This often happens when model output is truncated or malformed during patch edits.
        pattern5 = re.compile(r"</>\s*=")
        for line_num, line in enumerate(lines, 1):
            match = pattern5.search(line)
            if match:
                errors.append(
                    {
                        "line": line_num,
                        "column": match.start() + 1,
                        "message": "Malformed JSX detected near fragment close ('</> =').",
                        "suggestion": (
                            "Check ternary JSX branches and ensure each branch is a valid JSX node, "
                            "for example: {cond ? <A /> : <B />}"
                        ),
                        "severity": "error",
                    }
                )

        return errors

    @staticmethod
    def public_diagnostics(errors: list[dict[str, Any]]) -> dict[str, Any]:
        """One bounded, source-free diagnostic projection for public failures."""
        diagnostics = []
        failures = [error for error in errors if error.get("severity") == "error"]
        truncated = len(failures) > 8
        for error in failures[:8]:
            item: dict[str, Any] = {"severity": "error"}
            for key in ("line", "column", "script_index"):
                value = error.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2_147_483_647:
                    item[key] = value
            for key, limit in (("code", 80), ("script_kind", 20), ("message", 300), ("suggestion", 240)):
                value = error.get(key)
                if isinstance(value, str):
                    truncated = truncated or len(value) > limit
                    item[key] = value[:limit]
            diagnostics.append(item)
        return {
            "validation_errors": diagnostics,
            "validation_error_count": len(failures),
            "validation_errors_truncated": truncated,
        }

    @staticmethod
    def format_errors_for_ai(errors: list[dict[str, Any]], content: str) -> str:
        """Format errors as a readable message for AI to understand and fix."""
        if not errors:
            return ""

        lines = content.split("\n")
        parts = ["## Validation Errors Found\n"]

        for i, err in enumerate(errors, 1):
            line_num = err.get("line", 0)
            col = err.get("column", 0)
            msg = err.get("message", "Unknown error")
            suggestion = err.get("suggestion", "")
            severity = err.get("severity", "error")

            parts.append(f"### Error {i} ({severity})")
            parts.append(f"- **Line {line_num}, Column {col}**: {msg}")

            # Show context
            if 0 < line_num <= len(lines):
                context_line = lines[line_num - 1]
                parts.append("```javascript")
                parts.append(f"{line_num}: {context_line}")
                if col > 0:
                    parts.append(" " * (len(str(line_num)) + 1) + " " * col + "^")
                parts.append("```")

            if suggestion:
                parts.append(f"- **Suggestion**: {suggestion}")

            parts.append("")

        parts.append("\n**Please fix these errors and try again.**")
        return "\n".join(parts)
