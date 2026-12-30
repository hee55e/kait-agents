from typing import Any

from kait_os_main.utils.text_truncation import truncate_text_head_preview


_SUPPORTED_GENERATION_MODES = {"replace", "append", "ask"}


def normalize_generation_mode(mode: Any) -> str:
    """Normalize external generationMode into a safe internal enum."""
    if isinstance(mode, str):
        normalized = mode.strip().lower()
        if normalized in _SUPPORTED_GENERATION_MODES:
            return normalized
    return "replace"


def _normalize_selection_text(selection_text: str | None, max_length: int = 500) -> str:
    """Selection text for prompt safety: avoid None-string and oversized prompt injection."""
    if not selection_text:
        return ""
    text = selection_text.strip()
    if not text:
        return ""
    if len(text) <= max_length:
        return text
    return truncate_text_head_preview(text, visible_chars=max_length)


def get_generation_mode_instruction(mode: str | None, selection_text: str | None = None) -> str:
    """
    Generate specific instructions based on the Generation Mode.
    This enables the AI to understand the consequence of its output (Overwrite vs Append).
    Architecture: Mode-Based Prompt Strategy.
    """
    normalized_mode = normalize_generation_mode(mode)
    selection_preview = _normalize_selection_text(selection_text)

    if normalized_mode == "append":
        # Efficient Append Mode
        return (
            f"## MODE: APPEND (CONTINUE)\n"
            f"CONTEXT: User wants to APPEND text after the cursor/selection.\n"
            f'SELECTION: "{selection_preview}" (Reference only - DO NOT REPEAT)\n'
            f"TASK: Generate ONLY the new text to be added. Do NOT include original text."
        )

    if normalized_mode == "ask":
        return (
            "## MODE: ASK (ANALYSIS)\n"
            "CONTEXT: User is asking about the content/image.\n"
            "TASK: Provide a helpful answer or analysis. Act as an assistant."
        )

    # Default: Replace/Insertion Logic
    if selection_preview:
        return (
            f"## MODE: REPLACE (EDIT)\n"
            f'CONTEXT: User wants to REPLACE the selection: "{selection_preview}"\n'
            f"TASK: Output the replacement text. If answering a question, output the answer."
        )

    return "## MODE: INSERTION (CURSOR)\nCONTEXT: No selection. Cursor mode.\nTASK: Generate/Insert text at cursor."
