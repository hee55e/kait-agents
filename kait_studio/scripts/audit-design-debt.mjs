#!/usr/bin/env node
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';

const ROOT = process.cwd();
const SRC = join(ROOT, 'src');
const ALLOWED_EXT = new Set(['.css', '.tsx', '.ts', '.jsx', '.js']);
const SKIP_PARTS = new Set(['node_modules', 'dist', 'dist_types', '.git']);

const checks = [
  {
    id: 'raw-white-black',
    re: /(#(?:fff|ffffff|000|000000)\b|\b(?:color|background(?:-color)?|border-color)\s*:\s*(?:white|black)\b|\b(?:text-white|bg-white)\b)/gi,
    reason: 'Use semantic foreground/background or on-* role tokens instead of raw white/black.',
  },
  {
    id: 'wide-side-stripe',
    re: /border-(?:left|right)\s*:\s*(?:[2-9]|\d{2,})px\b/gi,
    reason: 'Side-stripe borders are a hard blocker; use tone, icon, status surface, or full containment.',
  },
  {
    id: 'heavy-border-width',
    re: /border(?:-(?:top|right|bottom|left))?\s*:\s*(?:[2-9]|\d{2,})px\b/gi,
    reason: 'Heavy outlines flatten the product shell; use edge role tokens and tonal elevation.',
  },
  {
    id: 'literal-rgba-white-black',
    re: /rgba\(\s*(?:255\s*,\s*255\s*,\s*255|0\s*,\s*0\s*,\s*0)\s*,/gi,
    reason: 'Prefer OKLCH/color-mix with semantic tokens so themes and accents remain coherent.',
  },
];

function walk(dir, out = []) {
  for (const name of readdirSync(dir, { withFileTypes: true })) {
    if (SKIP_PARTS.has(name.name)) continue;
    const path = join(dir, name.name);
    if (name.isDirectory()) walk(path, out);
    else if (ALLOWED_EXT.has(path.slice(path.lastIndexOf('.')).toLowerCase())) out.push(path);
  }
  return out;
}

/**
 * `color-mix()` accepts exactly two color stops. A third stop makes the whole
 * declaration invalid at computed-value time, so the property silently falls
 * back to `transparent` — no build error, no warning, no test failure. This
 * once collapsed the entire surface token ladder (--surface-layer-1..4,
 * --surface-panel, --surface-panel-raised, --surface-dock) to transparent.
 *
 * Fold extra stops into nested two-stop mixes instead:
 *   color-mix(in oklab, A 84%, B 10%, C 6%)
 *   -> color-mix(in oklab, A 84%, color-mix(in oklab, B 62.5%, C 37.5%) 16%)
 */
function findMultiStopColorMix(text) {
  const hits = [];
  const open = /color-mix\(/gi;
  let match;
  while ((match = open.exec(text)) !== null) {
    let i = open.lastIndex;
    let depth = 1;
    const innerStart = i;
    while (i < text.length && depth > 0) {
      if (text[i] === '(') depth += 1;
      else if (text[i] === ')') depth -= 1;
      i += 1;
    }
    if (depth !== 0) continue;
    const inner = text.slice(innerStart, i - 1);
    // count top-level commas: args[0] is the interpolation method, the rest are stops
    let commas = 0;
    let paren = 0;
    for (const ch of inner) {
      if (ch === '(') paren += 1;
      else if (ch === ')') paren -= 1;
      else if (ch === ',' && paren === 0) commas += 1;
    }
    const stops = commas; // method + stops => commas === stops
    if (stops > 2) hits.push({ offset: match.index, stops });
  }
  return hits;
}

const findings = [];
for (const file of walk(SRC)) {
  const text = readFileSync(file, 'utf8');
  const lines = text.split(/\r?\n/);
  for (const check of checks) {
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      check.re.lastIndex = 0;
      if (!check.re.test(line)) continue;
      findings.push({
        check: check.id,
        file: relative(ROOT, file).replaceAll('\\', '/'),
        line: i + 1,
        snippet: line.trim().slice(0, 180),
        reason: check.reason,
      });
    }
  }

  for (const hit of findMultiStopColorMix(text)) {
    const line = text.slice(0, hit.offset).split('\n').length;
    findings.push({
      check: 'color-mix-multi-stop',
      file: relative(ROOT, file).replaceAll('\\', '/'),
      line,
      snippet: (lines[line - 1] ?? '').trim().slice(0, 180),
      reason: `color-mix() takes exactly 2 color stops; ${hit.stops} stops make the declaration invalid and it silently computes to transparent. Fold the extra stops into a nested two-stop mix.`,
    });
  }
}

const byCheck = findings.reduce((acc, item) => {
  acc[item.check] = (acc[item.check] ?? 0) + 1;
  return acc;
}, {});

console.log(JSON.stringify({
  total: findings.length,
  byCheck,
  findings,
}, null, 2));

if (process.argv.includes('--fail-on-findings') && findings.length > 0) {
  process.exitCode = 1;
}
