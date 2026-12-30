# Markdown Remark/Rehype Pipeline Setup

## Install

```bash
cd kait_studio
npm install react-markdown remark-gfm remark-math remark-deflist remark-github-blockquote-alert remark-sub-super rehype-raw rehype-sanitize rehype-katex katex
```

## Optional

```bash
cd kait_studio
npm install remark-breaks
```

Use `remark-breaks` if you want every single newline to become `<br>`.

## Feature Mapping

- Definition Lists: `remark-deflist`
- Alerts (`> [!NOTE]`): `remark-github-blockquote-alert`
- Subscript/Superscript: `remark-sub-super`
- Math/LaTeX: `remark-math` + `rehype-katex` + `katex`
- HTML compatibility + safety: `rehype-raw` + `rehype-sanitize`
- Footnotes / tables / task lists / strikethrough / autolink: `remark-gfm`

## Notes

- Escape Characters (`\*`, `\_`, `\[`, etc.): core markdown behavior (no plugin required)
- ASCII Art in code blocks: default behavior (rendered as preformatted text)
- Current renderer auto-falls back to deprecated parser when packages are not installed.
