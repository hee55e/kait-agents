import re

NOISE_PATTERNS: tuple[str, ...] = (
    r"\.{4,}",
    r"_{4,}",
    r"-{4,}",
    r"={4,}",
    r"\*{4,}",
    r"#{4,}",
    r"\|{3,}",
    r"(?:\r\n|\r|\n){3,}",
    r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]",
    r"(?:javascript|onclick|onerror|onload):.*?[;\"\']",
    r"data:image/[^;]+;base64,[A-Za-z0-9+/=]+",
)

CODE_TOKENS: tuple[str, ...] = (
    "function(",
    "var ",
    "const ",
    "let ",
    "import ",
    "export ",
    "return ",
    "if(",
    "for(",
    "while(",
    "{",
    "}",
    "[",
    "]",
    "=>",
    "===",
    "!==",
    "px;",
    "em;",
    "rem;",
    "rgb(",
    "rgba(",
    "#",
)


def clean_text(text: str) -> str:
    """Normalize extracted text and remove obvious noise."""
    for pattern in NOISE_PATTERNS:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)

    cleaned_lines: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue

        alnum_count = sum(1 for char in line if char.isalnum() or char.isspace())
        if len(line) > 20 and alnum_count < len(line) * 0.5:
            continue

        lower_line = line.lower()
        if any(token in lower_line for token in CODE_TOKENS):
            continue

        cleaned_lines.append(line)

    text = "\n".join(cleaned_lines)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\n\s*\n", "\n\n", text)
    return text.strip()
