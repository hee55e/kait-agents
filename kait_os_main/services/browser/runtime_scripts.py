from __future__ import annotations

import json
from typing import Any

# Evaluate wrapper/serializer owner lives in evaluate_script; these names stay
# importable from here for existing callers.
from kait_os_main.services.browser.evaluate_script import (  # noqa: F401
    build_browser_evaluate_script,
    unwrap_browser_evaluate_result,
)

_FETCH_ROUTE_SCRIPT_TEMPLATE = r"""
(() => {
  const route = __ROUTE_JSON__;
  const ROUTES_KEY = '__kait_browser_fetch_routes__';
  const ORIGINAL_KEY = '__kait_browser_original_fetch__';
  const escapeRegExp = (text) => String(text).replace(/[|\\{}()[\]^$+?.]/g, '\\$&');
  const globToRegExp = (glob) => {
    let pattern = '^';
    const text = String(glob || '');
    for (let index = 0; index < text.length; index += 1) {
      const char = text[index];
      if (char === '*') {
        if (text[index + 1] === '*') {
          pattern += '.*';
          index += 1;
        } else {
          pattern += '[^/]*';
        }
      } else {
        pattern += escapeRegExp(char);
      }
    }
    pattern += '$';
    return new RegExp(pattern);
  };
  const routeMatches = (url, candidate) => {
    if (candidate.match_mode === 'glob') return globToRegExp(candidate.pattern).test(url);
    return String(url).includes(String(candidate.pattern || ''));
  };
  if (!window[ORIGINAL_KEY]) window[ORIGINAL_KEY] = window.fetch.bind(window);
  const originalFetch = window[ORIGINAL_KEY];
  const routes = Array.isArray(window[ROUTES_KEY]) ? window[ROUTES_KEY].filter((item) => item.route_id !== route.route_id) : [];
  routes.push(route);
  window[ROUTES_KEY] = routes;
  window.fetch = function(input, init) {
    const url = String(typeof input === 'string' ? input : (input && input.url) || '');
    const matched = (window[ROUTES_KEY] || []).find((candidate) => routeMatches(url, candidate));
    if (matched) return Promise.resolve(new Response(matched.body, { status: matched.status, headers: matched.headers }));
    return originalFetch.apply(this, arguments);
  };
  return { ok: true, route: { route_id: route.route_id, pattern: route.pattern, match_mode: route.match_mode } };
})();
""".strip()

_FETCH_UNROUTE_SCRIPT_TEMPLATE = r"""
(() => {
  const routeId = __ROUTE_ID_JSON__;
  const pattern = __PATTERN_JSON__;
  const ROUTES_KEY = '__kait_browser_fetch_routes__';
  const routes = Array.isArray(window[ROUTES_KEY]) ? window[ROUTES_KEY] : [];
  const kept = routes.filter((route) => !((routeId && route.route_id === routeId) || (pattern && route.pattern === pattern)));
  window[ROUTES_KEY] = kept;
  return { ok: true, count: kept.length };
})();
""".strip()


def coerce_cdp_remote_object(result: Any) -> Any:
    """Convert a CDP Runtime.evaluate remote object into a JSON value or bounded preview."""

    if not isinstance(result, dict):
        return result
    if "value" in result:
        return result.get("value")
    if result.get("type") == "undefined":
        return None
    if "unserializableValue" in result:
        return {
            "type": result.get("type") or "unknown",
            "description": str(result.get("unserializableValue")),
            "unserializable": True,
        }
    description = result.get("description") or result.get("className") or result.get("subtype") or result.get("type")
    return {
        "type": result.get("type") or "object",
        "description": str(description or "unserializable value")[:500],
        "unserializable": True,
    }


def build_browser_page_scroll_script(delta_x: int, delta_y: int) -> str:
    """Scroll the document once and report measured/clamped CSS-pixel movement."""
    return r"""
(() => {
  const root = document.scrollingElement;
  if (!root) return {error: 'Document scrolling element is unavailable', error_code: 'browser_scroll_unavailable'};
  const delta = __DELTA__;
  const before = {x: window.scrollX, y: window.scrollY};
  const maxX = Math.max(0, root.scrollWidth - window.innerWidth);
  const maxY = Math.max(0, root.scrollHeight - window.innerHeight);
  const expected = {x: Math.max(0, Math.min(maxX, before.x + delta.x)), y: Math.max(0, Math.min(maxY, before.y + delta.y))};
  window.scrollBy({left: delta.x, top: delta.y, behavior: 'instant'});
  const after = {x: window.scrollX, y: window.scrollY};
  const changed = after.x !== before.x || after.y !== before.y;
  const verified = Math.abs(after.x - expected.x) <= 1 && Math.abs(after.y - expected.y) <= 1;
  return {
    dispatch_method: 'dom_document_scroll', delta_x: delta.x, delta_y: delta.y,
    before, after, expected, effect_observed: changed, boundary_reached: !changed && verified,
    ...(verified ? {} : {error: 'Document scroll did not reach the requested clamped position', error_code: 'browser_scroll_not_observed'}),
  };
})()
""".strip().replace("__DELTA__", json.dumps({"x": int(delta_x), "y": int(delta_y)}))


def resolve_network_match_mode(pattern: str, requested_mode: str | None = None) -> str:
    """Resolve URL route match semantics while preserving substring behavior for plain patterns."""

    normalized = str(requested_mode or "").strip().lower().replace("-", "_")
    if normalized in {"substring", "contains", "literal"}:
        return "substring"
    if normalized in {"glob", "playwright", "playwright_glob"}:
        return "glob"
    return "glob" if "*" in str(pattern or "") else "substring"


def build_fetch_route_script(
    *,
    route_id: str,
    pattern: str,
    match_mode: str,
    body: str,
    status: int,
    headers: dict[str, Any],
) -> str:
    route = {
        "route_id": route_id,
        "pattern": pattern,
        "match_mode": match_mode,
        "body": body,
        "status": int(status),
        "headers": headers,
    }
    return _FETCH_ROUTE_SCRIPT_TEMPLATE.replace("__ROUTE_JSON__", json.dumps(route, ensure_ascii=False))


def build_fetch_unroute_script(*, route_id: str | None = None, pattern: str | None = None) -> str:
    return (
        _FETCH_UNROUTE_SCRIPT_TEMPLATE.replace("__ROUTE_ID_JSON__", json.dumps(route_id))
        .replace("__PATTERN_JSON__", json.dumps(pattern))
    )
