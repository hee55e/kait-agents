import { useTranslation } from '../../../../locales'
import { ActiveBrowserLoginOffer } from '../../../chat/blocks/hitl_request/BrowserAuthCard'
import { readResponseLoginOrigin } from '../../../chat/contracts/responseLoginMedia'
import { surfaceTurnAnchor, type SurfaceComponentProps } from './surfaceContract'
import SurfaceSourceFallback from './SurfaceSourceFallback'

/**
 * `kait-login` surface: one protected sign-in card, anchored to one execution turn.
 *
 * The catalog entry declares `requiresLoginScope`, so an unanchored fence never reaches here.
 * It declares `selection: 'all'` because a reply may present several cards, one per site that
 * needs a sign-in. Each card reads its own committed offer, so the count is not a claim.
 *
 * The payload is a single `{origin}` key validated against a canonical HTTPS origin. Anything else
 * never becomes a card with a guessed destination; it stays inspectable as source, which is also
 * what keeps the reply readable while the origin is still arriving.
 */
function LoginSurface({ code, ctx }: SurfaceComponentProps) {
  const { locale } = useTranslation()
  const scope = ctx.loginScope
  // Unreachable through the catalog, which falls back before rendering when scope is absent.
  if (!scope) return null
  const anchor = surfaceTurnAnchor(ctx)
  if (!anchor) return null
  const origin = readResponseLoginOrigin(code)
  if (!origin) {
    return (
      <SurfaceSourceFallback
        marker="data-kait-login-invalid"
        label={locale === 'ko' ? '로그인 카드 원문 보기' : 'Show sign-in card source'}
        code={code}
      />
    )
  }
  return (
    <ActiveBrowserLoginOffer
      key={`${anchor.executionId}:${origin}`}
      sessionId={scope.sessionId}
      anchor={{ executionId: anchor.executionId, turnId: anchor.turnId, origin }}
    />
  )
}

export default LoginSurface
