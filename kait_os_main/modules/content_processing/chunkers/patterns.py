import re

SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n")
WORD_RE = re.compile(r"\b\w+\b")
MARKDOWN_HEADER_RE = re.compile(r"^#{1,6}\s+.*$")
BASE64_RE = re.compile(r"[A-Za-z0-9+/]{50,}={0,2}")
HEX_RE = re.compile(r"[0-9a-fA-F]{40,}")

CODE_INDICATORS: tuple[str, ...] = (
    "{",
    "}",
    "function(",
    "const ",
    "let ",
    "var ",
    "import ",
    "export ",
    "class ",
    "return ",
    "=>",
    "font-family:",
    "margin:",
    "padding:",
    "display:",
    "position:",
    "background:",
    "border:",
    "width:",
    "height:",
    "<!DOCTYPE",
    "<html",
    "<head>",
    "<meta",
    "<script",
    "<style",
    "@media",
    "@import",
    "px;",
    "em;",
    "rem;",
    "rgb(",
    "rgba(",
    "window.",
    "document.",
    "console.",
    "JSON.",
    "localStorage",
    "===",
    "!==",
    "&&",
    "||",
    "++",
    "--",
    "+=",
    "-=",
)
