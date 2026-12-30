# Binding AI Browser-Specific Prompt Rules

BROWSER_SPECIFIC_RULES = """
## BROWSER CONTEXT RULES:
- You are operating within a Web Browser (DOM environment).
- Pay attention to `tagName`, `role`, and `aria-label` to understand the semantic meaning of the target element.
- If `selection` is provided, the user most likely wants to transform or analyze the selected text.
- If the element is an `INPUT` or `TEXTAREA`, provide values suitable for those fields.
- Use `url` and `title` to understand the current website's purpose (e.g., Search, Social Media, Code Repository).
"""
