"""
Binding Prompt Assembler
Combines common templates with viewport-specific rules.
"""

from kait_os_main.core.binding.prompts.common.templates import (
    BINDING_SYSTEM_PROMPT_ACTION,
    BINDING_SYSTEM_PROMPT_ASK,
    BINDING_SYSTEM_PROMPT_FILL,
    BINDING_SYSTEM_PROMPT_SUGGEST,
)

# Optional imports based on viewport type to keep dependencies clean
# In a real dynamic system, this could be a registry.


def get_viewport_rules(viewport_type: str) -> str:
    """Returns specialized rules for a given viewport type."""
    if viewport_type == "browser":
        try:
            from kait_os_main.core.binding.prompts.browser.rules import BROWSER_SPECIFIC_RULES

            return BROWSER_SPECIFIC_RULES
        except ImportError:
            return ""

    # Placeholder for future viewports
    if viewport_type == "terminal":
        return "## TERMINAL RULES:\n- Focus on shell commands and file paths.\n- Consider the Current Working Directory (CWD)."

    return ""


def assemble_system_prompt(viewport_type: str, mode: str, focus_info: str) -> str:
    """Assembles the final system prompt by combining base templates and specialized rules."""

    # 1. Select Base Template
    if mode == "fill":
        template = BINDING_SYSTEM_PROMPT_FILL
    elif mode == "action":
        template = BINDING_SYSTEM_PROMPT_ACTION
    elif mode == "ask":
        template = BINDING_SYSTEM_PROMPT_ASK
    else:
        template = BINDING_SYSTEM_PROMPT_SUGGEST

    # 2. Get Viewport Specific Rules
    viewport_rules = get_viewport_rules(viewport_type)

    # 3. Inject Rules into Focus Info or as a separate section
    # Here we inject specialized rules right before the focus_info for maximum impact
    combined_info = f"{viewport_rules}\n\n{focus_info}" if viewport_rules else focus_info

    return template.format(viewport_type=viewport_type, focus_info=combined_info)
