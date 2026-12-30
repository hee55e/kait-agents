import { type ComponentType } from 'react'
import { Boxes, Brain, Sparkles } from 'lucide-react'

/**
 * Provider visual identity — single source of truth.
 *
 * Both the LLM processor node ([LLMProcessor]) and the processor editor modal
 * ([ProcessorEditor]) previously defined provider icons + theme maps
 * independently, only for openai/anthropic/google. This module centralizes the
 * brand mark, accent colour, and surface classes for every provider so the two
 * surfaces stay consistent and new providers are a one-line addition.
 *
 * Brand marks are single-path SVGs (24×24, `currentColor`) sourced to match each
 * vendor's official logo. The accent colour is applied to the wrapping element;
 * the icon inherits it via `currentColor`.
 *
 * NOTE: every accent class below must be a *literal* string so Tailwind's JIT
 * scanner emits it. Do not build these class names dynamically.
 */

export type ProviderIconComponent = ComponentType<{ size?: number; className?: string }>

interface BrandSvgProps {
  size?: number
  className?: string
  d: string
}

function BrandSvg({ size = 24, className, d }: BrandSvgProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      className={className}
      aria-hidden="true"
    >
      <path d={d} />
    </svg>
  )
}

const OPENAI_D =
  'M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.18a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.911 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.997-2.9 6.056 6.056 0 0 0-.747-7.073zM13.26 22.43a4.476 4.476 0 0 1-2.876-1.04l.141-.081 4.779-2.758a.795.795 0 0 0 .392-.681v-6.737l2.02 1.168a.071.071 0 0 1 .038.052v5.583a4.504 4.504 0 0 1-4.494 4.494zM3.6 18.304a4.47 4.47 0 0 1-.535-3.014l.142.085 4.783 2.759a.771.771 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646zM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.676l5.815 3.355-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.896zm16.597 3.855l-5.833-3.387L15.119 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667zm2.01-3.023l-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.409 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135l-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453l-.142.08-4.778 2.758a.795.795 0 0 0-.393.681zm1.097-2.365l2.602-1.5 2.607 1.5v2.999l-2.597 1.5-2.607-1.5z'

const ANTHROPIC_D =
  'M17.3041 3.541h-3.6718l6.696 16.918H24Zm-10.6082 0L0 20.459h3.7442l1.3693-3.5527h7.0052l1.3693 3.5528h3.7442L10.5363 3.5409Zm-.3712 10.2232 2.2914-5.9456 2.2914 5.9456Z'

const GEMINI_D =
  'M11.04 19.32Q12 21.51 12 24q0-2.49.93-4.68.96-2.19 2.58-3.81t3.81-2.55Q21.51 12 24 12q-2.49 0-4.68-.93a12.3 12.3 0 0 1-3.81-2.58 12.3 12.3 0 0 1-2.58-3.81Q12 2.49 12 0q0 2.49-.96 4.68-.93 2.19-2.55 3.81a12.3 12.3 0 0 1-3.81 2.58Q2.49 12 0 12q2.49 0 4.68.96 2.19.93 3.81 2.55t2.55 3.81'

const GROK_D =
  'M9.27 15.29l7.978-5.897c.391-.29.95-.177 1.137.272.98 2.369.542 5.215-1.41 7.169-1.951 1.954-4.667 2.382-7.149 1.406l-2.711 1.257c3.889 2.661 8.611 2.003 11.562-.953 2.341-2.344 3.066-5.539 2.388-8.42l.006.007c-.983-4.232.242-5.924 2.75-9.383.06-.082.12-.164.179-.248l-3.301 3.305v-.01L9.267 15.292M7.623 16.723c-2.792-2.67-2.31-6.801.071-9.184 1.761-1.763 4.647-2.483 7.166-1.425l2.705-1.25a7.808 7.808 0 00-1.829-1A8.975 8.975 0 005.984 5.83c-2.533 2.536-3.33 6.436-1.962 9.764 1.022 2.487-.653 4.246-2.34 6.022-.599.63-1.199 1.259-1.682 1.925l7.62-6.815'

const DEEPSEEK_D =
  'M23.748 4.651c-.254-.124-.364.113-.512.233-.051.04-.094.09-.137.137-.372.397-.806.657-1.373.626-.829-.046-1.537.214-2.163.848-.133-.782-.575-1.248-1.247-1.548-.352-.155-.708-.311-.955-.65-.172-.24-.219-.509-.305-.774-.055-.16-.11-.323-.293-.35-.2-.031-.278.136-.356.276-.313.572-.434 1.202-.422 1.84.027 1.436.633 2.58 1.838 3.393.137.094.172.187.129.323-.082.28-.18.553-.266.833-.055.179-.137.218-.328.14a5.5 5.5 0 0 1-1.737-1.179c-.857-.828-1.631-1.743-2.597-2.46a12 12 0 0 0-.689-.47c-.985-.957.13-1.743.387-1.836.27-.098.094-.433-.778-.428-.872.003-1.67.295-2.687.685a3 3 0 0 1-.465.136 9.6 9.6 0 0 0-2.883-.101c-1.885.21-3.39 1.1-4.497 2.622C.082 8.776-.231 10.854.152 13.02c.403 2.284 1.568 4.175 3.36 5.653 1.857 1.533 3.997 2.284 6.438 2.14 1.482-.085 3.132-.284 4.994-1.86.47.234.962.328 1.78.398.629.058 1.235-.031 1.705-.129.735-.155.684-.836.418-.961-2.155-1.004-1.682-.595-2.112-.926 1.095-1.295 2.768-3.598 3.284-6.733.05-.346.115-.834.108-1.114-.004-.171.035-.238.23-.257a4.2 4.2 0 0 0 1.545-.475c1.397-.763 1.96-2.016 2.093-3.517.02-.23-.004-.467-.247-.588M11.58 18.168c-2.088-1.642-3.101-2.183-3.52-2.16-.39.024-.32.472-.234.763.09.288.207.487.371.74.114.167.192.416-.113.603-.673.416-1.842-.14-1.897-.168-1.361-.801-2.5-1.86-3.301-3.306-.775-1.393-1.225-2.888-1.299-4.482-.02-.385.094-.522.477-.592a4.7 4.7 0 0 1 1.53-.038c2.131.311 3.946 1.264 5.467 2.774.868.86 1.525 1.887 2.202 2.89.72 1.066 1.494 2.082 2.48 2.915.348.291.626.513.892.677-.802.09-2.14.109-3.055-.615zm1.001-6.44a.306.306 0 0 1 .415-.287.3.3 0 0 1 .113.074.3.3 0 0 1 .086.214c0 .17-.136.307-.308.307a.303.303 0 0 1-.306-.307m3.11 1.596c-.2.081-.4.151-.591.16a1.25 1.25 0 0 1-.798-.254c-.274-.23-.47-.358-.551-.758a1.7 1.7 0 0 1 .015-.588c.07-.327-.007-.537-.238-.727-.188-.156-.426-.199-.689-.199a.6.6 0 0 1-.254-.078.253.253 0 0 1-.114-.358a1 1 0 0 1 .192-.21c.356-.202.767-.136 1.146.016.352.144.618.408 1.001.782.392.451.462.576.685.915.176.264.336.536.446.848.066.194-.02.353-.25.45'

const MOONSHOT_D =
  'm1.053 16.91 9.538 2.55a21 20.981 0 0 0 .06 2.031l5.956 1.592a12 11.99 0 0 1-15.554-6.172m-1.02-5.79 11.352 3.035a21 20.981 0 0 0-.469 2.01l10.817 2.89a12 11.99 0 0 1-1.845 2.004L.658 15.918a12 11.99 0 0 1-.625-4.796m1.593-5.146L13.573 9.17a21 20.981 0 0 0-1.01 1.874l11.297 3.02a21 20.981 0 0 1-.67 2.362l-11.55-3.087L.125 10.26a12 11.99 0 0 1 1.499-4.285ZM6.067 1.58l11.285 3.016a21 20.981 0 0 0-1.688 1.719l7.824 2.091a21 20.981 0 0 1 .513 2.664L2.107 5.218a12 11.99 0 0 1 3.96-3.638M21.68 4.866 7.222 1.003A12 11.99 0 0 1 21.68 4.866'

const OpenAIIcon: ProviderIconComponent = (props) => <BrandSvg {...props} d={OPENAI_D} />
const AnthropicIcon: ProviderIconComponent = (props) => <BrandSvg {...props} d={ANTHROPIC_D} />
const GeminiIcon: ProviderIconComponent = (props) => <BrandSvg {...props} d={GEMINI_D} />
const GrokIcon: ProviderIconComponent = (props) => <BrandSvg {...props} d={GROK_D} />
const DeepSeekIcon: ProviderIconComponent = (props) => <BrandSvg {...props} d={DEEPSEEK_D} />
const MoonshotIcon: ProviderIconComponent = (props) => <BrandSvg {...props} d={MOONSHOT_D} />

interface ProviderBrand {
  displayName: string
  Icon: ProviderIconComponent
  /** text-* accent applied to the icon wrapper. */
  iconColor: string
  /** gradient stops for the header (from/to). */
  headerGradient: string
  /** border-* for the selected node outline. */
  nodeBorder: string
  /** ring-* for the editor selected outline. */
  ringBorder: string
  /** full bg-gradient utility for the node await section. */
  awaitBackground: string
  /** border-* for the node await section. */
  awaitBorder: string
  /** colored shadow for the editor primary action. */
  glowShadow: string
  /** LightToggle glow family (constrained to its supported set). */
  toggleGlow: 'green' | 'blue' | 'purple' | 'amber' | 'red'
  /** true when Icon is an authentic vendor logo (not a generic/monogram stand-in). */
  realLogo?: boolean
}

const BRANDS: Record<string, ProviderBrand> = {
  openai: {
    displayName: 'OpenAI',
    Icon: OpenAIIcon,
    realLogo: true,
    iconColor: 'text-emerald-400',
    headerGradient: 'from-emerald-500/10 to-emerald-500/5',
    nodeBorder: 'border-emerald-500/50',
    ringBorder: 'ring-emerald-500/50',
    awaitBackground: 'bg-gradient-to-b from-emerald-500/10 to-transparent',
    awaitBorder: 'border-emerald-500/20',
    glowShadow: '',
    toggleGlow: 'green',
  },
  anthropic: {
    displayName: 'Anthropic',
    Icon: AnthropicIcon,
    realLogo: true,
    iconColor: 'text-orange-400',
    headerGradient: 'from-orange-500/10 to-orange-500/5',
    nodeBorder: 'border-orange-500/50',
    ringBorder: 'ring-orange-500/50',
    awaitBackground: 'bg-gradient-to-b from-orange-500/10 to-transparent',
    awaitBorder: 'border-orange-500/20',
    glowShadow: '',
    toggleGlow: 'amber',
  },
  google: {
    displayName: 'Google Gemini',
    Icon: GeminiIcon,
    realLogo: true,
    iconColor: 'text-blue-400',
    headerGradient: 'from-blue-500/10 to-blue-500/5',
    nodeBorder: 'border-blue-500/50',
    ringBorder: 'ring-blue-500/50',
    awaitBackground: 'bg-gradient-to-b from-blue-500/10 to-transparent',
    awaitBorder: 'border-blue-500/20',
    glowShadow: '',
    toggleGlow: 'blue',
  },
  grok: {
    displayName: 'xAI Grok',
    Icon: GrokIcon,
    realLogo: true,
    iconColor: 'text-ide-text',
    headerGradient: 'from-slate-500/10 to-slate-500/5',
    nodeBorder: 'border-slate-400/50',
    ringBorder: 'ring-slate-400/50',
    awaitBackground: 'bg-gradient-to-b from-slate-500/10 to-transparent',
    awaitBorder: 'border-slate-500/20',
    glowShadow: '',
    toggleGlow: 'blue',
  },
  deepseek: {
    displayName: 'DeepSeek',
    Icon: DeepSeekIcon,
    realLogo: true,
    iconColor: 'text-indigo-400',
    headerGradient: 'from-indigo-500/10 to-indigo-500/5',
    nodeBorder: 'border-indigo-500/50',
    ringBorder: 'ring-indigo-500/50',
    awaitBackground: 'bg-gradient-to-b from-indigo-500/10 to-transparent',
    awaitBorder: 'border-indigo-500/20',
    glowShadow: '',
    toggleGlow: 'purple',
  },
  kimi: {
    displayName: 'Moonshot Kimi',
    Icon: MoonshotIcon,
    realLogo: true,
    iconColor: 'text-violet-400',
    headerGradient: 'from-violet-500/10 to-violet-500/5',
    nodeBorder: 'border-violet-500/50',
    ringBorder: 'ring-violet-500/50',
    awaitBackground: 'bg-gradient-to-b from-violet-500/10 to-transparent',
    awaitBorder: 'border-violet-500/20',
    glowShadow: '',
    toggleGlow: 'purple',
  },
  kait: {
    displayName: 'KAIT',
    Icon: Sparkles,
    iconColor: 'text-teal-400',
    headerGradient: 'from-teal-500/10 to-teal-500/5',
    nodeBorder: 'border-teal-500/50',
    ringBorder: 'ring-teal-500/50',
    awaitBackground: 'bg-gradient-to-b from-teal-500/10 to-transparent',
    awaitBorder: 'border-teal-500/20',
    glowShadow: '',
    toggleGlow: 'green',
  },
  custom: {
    displayName: 'Custom',
    Icon: Boxes,
    iconColor: 'text-ide-accent',
    headerGradient: 'from-ide-accent/10 to-ide-accent/5',
    nodeBorder: 'border-ide-accent/50',
    ringBorder: 'ring-ide-accent/35',
    awaitBackground: 'bg-gradient-to-b from-ide-accent/10 to-transparent',
    awaitBorder: 'border-ide-accent/20',
    glowShadow: '',
    toggleGlow: 'blue',
  },
}

const FALLBACK: ProviderBrand = {
  displayName: 'Provider',
  Icon: Brain,
  iconColor: 'text-ide-accent',
  headerGradient: 'from-ide-accent/10 to-ide-accent/5',
  nodeBorder: 'border-ide-accent/50',
  ringBorder: 'ring-ide-accent/35',
  awaitBackground: 'bg-gradient-to-b from-ide-accent/10 to-transparent',
  awaitBorder: 'border-ide-accent/20',
  glowShadow: '',
  toggleGlow: 'blue',
}

/**
 * Resolve a provider key to its brand. Handles the canonical keys plus the
 * profile/gateway variants (e.g. `claude_code`, `openai-codex`,
 * `google-gemini-cli`, `antigravity`) by aliasing to their base vendor.
 */
export function resolveProviderBrand(provider?: string): ProviderBrand {
  const key = (provider || '').trim().toLowerCase()
  if (!key) return FALLBACK

  const direct = BRANDS[key]
  if (direct) return direct

  if (/anthropic|claude/.test(key)) return BRANDS.anthropic
  if (/openai|codex|gpt|chatgpt/.test(key)) return BRANDS.openai
  if (/gemini|google|antigravity|vertex|palm/.test(key)) return BRANDS.google
  if (/grok|xai/.test(key)) return BRANDS.grok
  if (/deepseek/.test(key)) return BRANDS.deepseek
  if (/kimi|moonshot/.test(key)) return BRANDS.kimi
  if (/kait/.test(key)) return BRANDS.kait
  if (/custom/.test(key)) return BRANDS.custom

  return { ...FALLBACK, displayName: provider || FALLBACK.displayName }
}

export interface ProviderNodeInfo {
  providerDisplay: string
  providerClass: string
  ProviderIcon: ProviderIconComponent
  bgGradient: string
  activeBorder: string
  awaitBackground: string
  awaitBorder: string
}

export interface ProviderEditorTheme {
  providerDisplay: string
  providerClass: string
  ProviderIcon: ProviderIconComponent
  bgGradient: string
  activeBorder: string
  accentColor: 'green' | 'blue' | 'purple' | 'amber' | 'red'
  glowShadow: string
}

/** Node-shaped theme (selected outline is a solid border, plus await surfaces). */
export function providerNodeInfo(provider?: string): ProviderNodeInfo {
  const brand = resolveProviderBrand(provider)
  return {
    providerDisplay: brand.displayName,
    providerClass: brand.iconColor,
    ProviderIcon: brand.Icon,
    bgGradient: brand.headerGradient,
    activeBorder: brand.nodeBorder,
    awaitBackground: brand.awaitBackground,
    awaitBorder: brand.awaitBorder,
  }
}

/** Editor-shaped theme (selected outline is a ring, plus the action glow). */
export function providerEditorTheme(provider?: string): ProviderEditorTheme {
  const brand = resolveProviderBrand(provider)
  return {
    providerDisplay: brand.displayName,
    providerClass: brand.iconColor,
    ProviderIcon: brand.Icon,
    bgGradient: brand.headerGradient,
    activeBorder: brand.ringBorder,
    accentColor: brand.toggleGlow,
    glowShadow: brand.glowShadow,
  }
}

/**
 * Real vendor logo for a provider, or null when there is no authentic mark
 * (callers fall back to a monogram). Handles profile/gateway variants via
 * [resolveProviderBrand].
 */
export function providerLogoFor(provider?: string): ProviderIconComponent | null {
  const brand = resolveProviderBrand(provider)
  return brand.realLogo ? brand.Icon : null
}
