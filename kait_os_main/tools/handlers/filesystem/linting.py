"""
Linting and Auto-Fix Utilities for AI-Friendly File Operations.

This module implements the "Lint-Correction Loop" pattern from advanced AI coding agents.
It provides:
1. Post-write syntax validation (Python, TypeScript, etc.)
2. Automatic Quick-Fixes for deterministic errors (formatting)
3. Structured error feedback for LLM self-correction

Reference: BitsAI-Fix, Claude Code Best Practices
"""

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from kait_os_main.core.common.sensitive_file_source import private_recovery_path
from kait_os_main.core.filesystem import FileService
from kait_os_main.utils.subprocess_text import run_subprocess_text

from .contracts import filesystem_public_handler
from .core.params import coerce_bool

logger = logging.getLogger(__name__)


# ============================================================================
# Language Detection
# ============================================================================


def detect_language(file_path: str) -> str | None:
    """Detect programming language from file extension."""
    ext_map = {
        ".py": "python",
        ".pyw": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
        ".rs": "rust",
        ".go": "go",
        ".java": "java",
        ".kt": "kotlin",
        ".swift": "swift",
        ".c": "c",
        ".cpp": "cpp",
        ".h": "c",
        ".hpp": "cpp",
    }
    ext = Path(file_path).suffix.lower()
    return ext_map.get(ext)


# ============================================================================
# Syntax Validators
# ============================================================================


def validate_python_syntax(file_path: str) -> tuple[bool, str | None]:
    """
    Validate Python syntax without producing bytecode side effects.

    Returns:
        (is_valid, error_message)
    """
    try:
        source = Path(file_path).read_text(encoding="utf-8")
        compile(source, file_path, "exec")
        return True, None
    except SyntaxError as e:
        return False, f"SyntaxError at line {e.lineno}, column {e.offset}: {e.msg}"
    except UnicodeDecodeError as e:
        return False, f"Python source decode failed: {e}"
    except OSError as e:
        return False, str(e)
    except Exception as e:
        return False, f"Syntax check failed: {e}"


def validate_json_syntax(file_path: str) -> tuple[bool, str | None]:
    """Validate JSON syntax."""
    import json

    try:
        with open(file_path, encoding="utf-8") as f:
            json.load(f)
        return True, None
    except json.JSONDecodeError as e:
        return False, f"JSON Error at line {e.lineno}, column {e.colno}: {e.msg}"
    except Exception as e:
        return False, f"JSON validation failed: {e}"


def validate_yaml_syntax(file_path: str) -> tuple[bool, str | None]:
    """Validate YAML syntax if PyYAML is available."""
    try:
        import yaml

        with open(file_path, encoding="utf-8") as f:
            yaml.safe_load(f)
        return True, None
    except ImportError:
        return True, None  # Skip if PyYAML not installed
    except yaml.YAMLError as e:
        return False, f"YAML Error: {e}"
    except Exception as e:
        return False, f"YAML validation failed: {e}"


def validate_typescript_syntax(file_path: str) -> tuple[bool, str | None]:
    """Validate TypeScript/JavaScript syntax using tsc or node."""
    # Check for tsc
    tsc_path = shutil.which("tsc")
    if tsc_path:
        try:
            result = run_subprocess_text(
                [tsc_path, "--noEmit", "--allowJs", "--checkJs", file_path],
                capture_output=True,
                timeout=30,
            )
            if result.returncode == 0:
                return True, None
            return False, result.stdout.strip() or result.stderr.strip()
        except Exception:
            return True, None  # Skip on error

    # Fallback: No tsc available
    return True, None


VALIDATORS = {
    "python": validate_python_syntax,
    "json": validate_json_syntax,
    "yaml": validate_yaml_syntax,
    "typescript": validate_typescript_syntax,
    "javascript": validate_typescript_syntax,  # Use same validator
}


# ============================================================================
# Auto-Fixers (Quick Fix)
# ============================================================================


def auto_fix_python(file_path: str) -> tuple[bool, str | None]:
    """
    Auto-fix Python formatting using available tools.
    Priority: ruff > black > autopep8

    Returns:
        (was_fixed, tool_used)
    """
    tools = [
        (["ruff", "format", file_path], "ruff"),
        (["black", "--quiet", file_path], "black"),
        (["autopep8", "--in-place", file_path], "autopep8"),
    ]

    for cmd, tool_name in tools:
        if shutil.which(cmd[0]):
            try:
                result = subprocess.run(cmd, capture_output=True, timeout=30)
                if result.returncode == 0:
                    return True, tool_name
            except Exception:
                continue

    return False, None


def auto_fix_javascript(file_path: str) -> tuple[bool, str | None]:
    """Auto-fix JavaScript/TypeScript using prettier or eslint."""
    tools = [
        (["prettier", "--write", file_path], "prettier"),
        (["eslint", "--fix", file_path], "eslint"),
    ]

    for cmd, tool_name in tools:
        if shutil.which(cmd[0]):
            try:
                result = subprocess.run(cmd, capture_output=True, timeout=30)
                if result.returncode == 0:
                    return True, tool_name
            except Exception:
                continue

    return False, None


AUTO_FIXERS = {
    "python": auto_fix_python,
    "javascript": auto_fix_javascript,
    "typescript": auto_fix_javascript,
}


# ============================================================================
# Main API: Post-Write Validation Hook
# ============================================================================


@filesystem_public_handler(
    allowed_params=("path", "auto_fix", "language", "max_output_chars"),
)
async def validate_and_fix(
    params: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Post-write validation hook for AI file operations.

    This is the main entry point for the Lint-Correction Loop.

    Args:
        params:
            - path: Path to the file to validate
            - auto_fix: Whether to attempt auto-fixing formatting issues
            - language: Override language detection
        context: Optional execution context

    Returns:
        {
            "valid": bool,
            "language": str,
            "error": Optional[str],  # Present if valid=False
            "auto_fixed": bool,
            "fix_tool": Optional[str],
            "hint": Optional[str],  # AI-friendly suggestion
        }
    """
    file_path = params.get("path")
    auto_fix = coerce_bool(params.get("auto_fix", True), True)
    language = params.get("language")
    if not file_path:
        return {"error": "path is required", "error_code": "FS_VALIDATION_FAILED"}

    result = {
        "valid": True,
        "language": None,
        "error": None,
        "auto_fixed": False,
        "fix_tool": None,
        "hint": None,
    }

    resolved_path, path_error = await _resolve_validation_path(file_path, context)
    if path_error:
        result.update(path_error)
        return result
    file_path = resolved_path

    lang = language or detect_language(file_path)
    result["language"] = lang
    validator = VALIDATORS.get(lang) if lang else None
    if not validator:
        return result

    is_valid, error = await _run_blocking_validator(validator, file_path)
    if is_valid:
        return result

    result["valid"] = False
    result["error"] = error
    auto_fix_ok, tool = await _try_auto_fix(
        lang=lang,
        file_path=file_path,
        auto_fix=auto_fix,
        validator=validator,
    )
    if auto_fix_ok:
        result["valid"] = True
        result["auto_fixed"] = True
        result["fix_tool"] = tool
        result["error"] = None
        return result

    result["hint"] = _generate_hint(lang, error)
    return result


async def _resolve_validation_path(
    file_path: str,
    context: dict[str, Any] | None,
) -> tuple[str, dict[str, Any] | None]:
    if not context:
        return str(file_path), None

    try:
        file_service = FileService.from_context(context)
        resolved = await file_service.resolve_path(file_path)
        if not await file_service.exists(resolved):
            return str(file_path), {
                "valid": False,
                "error": f"File not found: {resolved}",
                "hint": "Check the path and allowed directories.",
            }
        if not await file_service.is_file(resolved):
            return str(file_path), {
                "valid": False,
                "error": f"Not a file: {resolved}",
                "hint": "Provide a file path (not a directory).",
            }
        return str(resolved), None
    except PermissionError as e:
        return str(file_path), {
            "valid": False,
            "error": str(e),
            "hint": "Access denied. Use list_allowed_directories to find permitted paths.",
        }
    except Exception as e:
        return str(file_path), {
            "valid": False,
            "error": f"Failed to resolve path: {e}",
            "hint": "Check the path format and permissions.",
        }


async def _run_blocking_validator(validator, file_path: str) -> tuple[bool, str | None]:
    try:
        import anyio

        def _run() -> tuple[bool, str | None]:
            return validator(file_path)

        return await anyio.to_thread.run_sync(_run)
    except Exception as e:
        return False, f"Syntax check failed: {e}"


async def _try_auto_fix(
    *,
    lang: str,
    file_path: str,
    auto_fix: bool,
    validator,
) -> tuple[bool, str | None]:
    if not auto_fix or lang not in AUTO_FIXERS:
        return False, None

    fixer = AUTO_FIXERS[lang]
    try:
        import anyio

        def _run_fixer() -> tuple[bool, str | None]:
            return fixer(file_path)

        was_fixed, tool = await anyio.to_thread.run_sync(_run_fixer)
    except Exception:
        return False, None
    if not was_fixed:
        return False, None

    try:
        def _run_validator() -> tuple[bool, str | None]:
            return validator(file_path)

        is_valid_after, _ = await anyio.to_thread.run_sync(_run_validator)
    except Exception:
        return False, None
    if is_valid_after:
        return True, tool
    return False, None


def _generate_hint(language: str, error: str) -> str:
    """Generate an AI-friendly hint based on error."""
    hints = []

    error_lower = error.lower()

    # Common Python errors
    if language == "python":
        if "syntaxerror" in error_lower:
            if "unexpected indent" in error_lower:
                hints.append("Check indentation - likely mixed tabs/spaces or wrong indent level.")
            elif "expected ':'" in error_lower:
                hints.append("Missing colon after function/class/if/for/while definition.")
            elif "invalid syntax" in error_lower:
                hints.append("Check for missing parentheses, brackets, or typos.")
        if "indentationerror" in error_lower:
            hints.append("Indentation is inconsistent. Use 4 spaces per level.")

    # Common JavaScript/TypeScript errors
    if language in ("javascript", "typescript"):
        if "unexpected token" in error_lower:
            hints.append("Check for missing semicolons, brackets, or typos.")
        if "cannot find module" in error_lower:
            hints.append("Import path might be incorrect or module not installed.")

    if not hints:
        hints.append("Review the error message and fix the syntax issue.")

    return " ".join(hints)


# ============================================================================
# Utility: Batch Validation
# ============================================================================


async def validate_directory(
    directory: str,
    extensions: list[str] | None = None,
    auto_fix: bool = False,
) -> dict[str, Any]:
    """
    Validate all files in a directory.

    Returns:
        {
            "total": int,
            "valid": int,
            "invalid": int,
            "fixed": int,
            "errors": [{"file": str, "error": str}, ...]
        }
    """
    extensions = extensions or [".py", ".js", ".ts", ".json"]

    results = {
        "total": 0,
        "valid": 0,
        "invalid": 0,
        "fixed": 0,
        "errors": [],
    }

    if private_recovery_path(directory) or private_recovery_path(Path(directory).resolve()):
        raise PermissionError('Private file recovery storage is not a workspace resource')
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if not private_recovery_path(d)]
        for file in files:
            if not private_recovery_path(file) and any(file.endswith(ext) for ext in extensions):
                file_path = os.path.join(root, file)
                results["total"] += 1

                validation_env = await validate_and_fix({"path": file_path, "auto_fix": auto_fix})
                if validation_env.get("success"):
                    validation = validation_env.get("data") or {}
                else:
                    validation = {
                        "valid": False,
                        "error": validation_env.get("error_message"),
                        "hint": None,
                        "auto_fixed": False,
                    }

                if validation.get("valid"):
                    results["valid"] += 1
                    if validation.get("auto_fixed"):
                        results["fixed"] += 1
                else:
                    results["invalid"] += 1
                    results["errors"].append(
                        {
                            "file": file_path,
                            "error": validation.get("error"),
                            "hint": validation.get("hint"),
                        }
                    )

    return results
