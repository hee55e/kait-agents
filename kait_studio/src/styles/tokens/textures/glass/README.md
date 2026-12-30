# Glass texture CSS

`../glass.css` is the stable texture entrypoint imported by `textures/index.css`.
It should stay small and only compose the real implementation files below.

## File roles
- `00-tokens.css` — glass-only tokens, surface recipes, semantic mappings
- `10-shell-and-panels.css` — app shell, panel chrome, header/menu finishes
- `20-canvas-and-controls.css` — canvas tabs, controls, list selection, graph edge accent
- `30-backdrop-effects.css` — pseudo-element backdrop layers and solid fallbacks
- `40-light-theme.css` — light-theme token/component overrides
- `50-accessibility.css` — reduced transparency and high-contrast behavior
- `60-responsive.css` — mobile simplification

## Rule
If a rule is not specifically expressing the **glass texture appearance**, it should not live in this folder.
Move shared structure to generic component CSS or token layers instead of growing this texture pack again.
