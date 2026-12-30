"""다운로드 페이지 — 실제 APK 디렉터리를 읽어 버전별 목록을 만든다.

버전을 코드에 박으면 다음 빌드에서 목록이 낡는다. 그래서 이 페이지는 요청마다
`files/assets/imported`를 스캔해 최신 버전을 대표로 세우고 이전 버전을 아래에 둔다.
`/files`는 StaticFiles 마운트라 디렉터리 목록이 없으므로, 목록을 보려면 이 라우트가 필요하다.
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from kait_os_main.contracts.api_routes import DOWNLOADS_PATH, FILES_PATH

# KAIT-Chat-1.1.4.apk / colorflow-1.1.1-493840710985.apk / Gyeopgeul-0.5.1-preview-arm64.apk
_APK_PATTERN = re.compile(
    r"^(?P<name>.+?)-(?P<version>\d+\.\d+\.\d+)(?P<suffix>[-.].*)?\.apk$",
    re.IGNORECASE,
)

# 주력 제품을 먼저 보여준다. 나머지는 이름순.
_PRODUCT_ORDER = ("KAIT-Chat",)


def _apk_directory() -> Path:
    from kait_os_main.core.config import Config as CoreConfig

    return CoreConfig.FILES_DIR / "assets" / "imported"


def _human_name(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").strip()


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _size_label(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{max(num_bytes, 0) / 1024:.0f} KB"


def _date_label(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d")


def collect_releases() -> list[dict]:
    """제품별로 묶인 릴리스 목록. 최신 버전이 [0]."""
    directory = _apk_directory()
    if not directory.is_dir():
        return []

    grouped: dict[str, list[dict]] = {}
    for path in directory.glob("*.apk"):
        match = _APK_PATTERN.match(path.name)
        if not match:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        grouped.setdefault(match.group("name"), []).append(
            {
                "version": match.group("version"),
                "name": path.name,
                "url": f"{FILES_PATH}/assets/imported/{path.name}",
                "bytes": stat.st_size,
                "date": _date_label(stat.st_mtime),
                "mtime": stat.st_mtime,
            }
        )

    products: list[dict] = []
    for slug, releases in grouped.items():
        releases.sort(key=lambda item: (_version_key(item["version"]), item["mtime"]), reverse=True)
        products.append({"slug": slug, "name": _human_name(slug), "releases": releases})

    def order(product: dict) -> tuple[int, str]:
        slug = product["slug"]
        if slug in _PRODUCT_ORDER:
            return (_PRODUCT_ORDER.index(slug), "")
        return (len(_PRODUCT_ORDER), product["name"].lower())

    products.sort(key=order)
    return products


def _render_older_rows(releases: list[dict]) -> str:
    rows = []
    for release in releases:
        rows.append(
            '<li class="row">'
            f'<span class="row-version">{html.escape(release["version"])}</span>'
            f'<span class="row-date">{html.escape(release["date"])}</span>'
            f'<span class="row-size">{_size_label(release["bytes"])}</span>'
            f'<a class="row-link" href="{html.escape(release["url"])}" download>받기</a>'
            "</li>"
        )
    return "".join(rows)


def _render_product(product: dict) -> str:
    latest = product["releases"][0]
    older = product["releases"][1:]
    parts = [
        '<section class="product">',
        '<div class="product-head">',
        f'<h2>{html.escape(product["name"])}</h2>',
        f'<span class="count">{len(product["releases"])}개 버전</span>',
        "</div>",
        '<article class="latest">',
        '<div class="latest-copy">',
        '<span class="tag">최신</span>',
        f'<div class="version">{html.escape(latest["version"])}</div>',
        f'<div class="meta">{html.escape(latest["date"])} · {_size_label(latest["bytes"])} · Android APK</div>',
        "</div>",
        f'<a class="download" href="{html.escape(latest["url"])}" download>다운로드</a>',
        "</article>",
    ]
    if older:
        parts.extend(
            [
                '<details class="older">',
                f"<summary>이전 버전 {len(older)}개</summary>",
                '<ul class="rows">',
                _render_older_rows(older),
                "</ul>",
                "</details>",
            ]
        )
    parts.append("</section>")
    return "".join(parts)


_STYLE = """
:root{
  --bg:#faf9f7; --surface:#ffffff; --ink:#17171a; --muted:#6d6d75;
  --line:#e7e5e1; --tag:#f0eeea;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{
  margin:0; background:var(--bg); color:var(--ink);
  font-family:system-ui,-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif;
  font-size:16px; line-height:1.6; letter-spacing:0;
  -webkit-font-smoothing:antialiased;
}
main{max-width:720px; margin:0 auto; padding:56px 20px 96px}
.masthead{margin-bottom:44px}
.wordmark{
  font-size:13px; font-weight:700; letter-spacing:.14em;
  color:var(--muted); text-transform:uppercase;
}
h1{
  margin:14px 0 0; font-size:34px; line-height:1.25; font-weight:700;
  letter-spacing:-0.01em; word-break:keep-all;
}
.lede{margin:10px 0 0; color:var(--muted); font-size:15px; word-break:keep-all}
.product{margin-bottom:44px}
.product:last-of-type{margin-bottom:0}
.product-head{display:flex; align-items:baseline; justify-content:space-between; gap:12px; margin-bottom:14px}
h2{margin:0; font-size:19px; font-weight:700; letter-spacing:-0.005em; word-break:keep-all}
.count{color:var(--muted); font-size:13px; font-variant-numeric:tabular-nums; white-space:nowrap}
.latest{
  display:flex; align-items:center; justify-content:space-between; gap:20px;
  background:var(--surface); border:1px solid var(--line); border-radius:16px;
  padding:22px 24px;
}
.latest-copy{min-width:0}
.tag{
  display:inline-block; background:var(--tag); color:var(--muted);
  font-size:11px; font-weight:700; letter-spacing:.1em; text-transform:uppercase;
  padding:4px 9px; border-radius:999px;
}
.version{
  margin-top:10px; font-size:30px; font-weight:700; line-height:1.1;
  letter-spacing:-0.02em; font-variant-numeric:tabular-nums;
}
.meta{margin-top:6px; color:var(--muted); font-size:13px; font-variant-numeric:tabular-nums}
.download{
  flex:none; display:inline-flex; align-items:center; justify-content:center;
  min-height:48px; padding:0 26px; border-radius:12px;
  background:var(--ink); color:#fff; text-decoration:none;
  font-size:15px; font-weight:600; letter-spacing:0;
}
.download:hover{opacity:.86}
.download:active{opacity:.72}
.older{margin-top:10px}
.older summary{
  cursor:pointer; list-style:none; padding:11px 4px;
  color:var(--muted); font-size:13px; font-weight:600;
}
.older summary::-webkit-details-marker{display:none}
.older summary::before{content:"＋ "; font-weight:400}
.older[open] summary::before{content:"－ "}
.rows{list-style:none; margin:2px 0 0; padding:0; border-top:1px solid var(--line)}
.row{
  display:grid; grid-template-columns:1fr auto auto auto; align-items:center;
  gap:14px; padding:13px 4px; border-bottom:1px solid var(--line);
}
.row-version{font-weight:600; font-size:14px; font-variant-numeric:tabular-nums}
.row-date,.row-size{color:var(--muted); font-size:13px; font-variant-numeric:tabular-nums; white-space:nowrap}
.row-link{
  color:var(--ink); font-size:13px; font-weight:600; text-decoration:none;
  border-bottom:1px solid var(--line); padding-bottom:1px; white-space:nowrap;
}
.row-link:hover{border-bottom-color:var(--ink)}
.empty{
  background:var(--surface); border:1px solid var(--line); border-radius:16px;
  padding:28px 24px; color:var(--muted); font-size:14px; word-break:keep-all;
}
footer{margin-top:56px; padding-top:22px; border-top:1px solid var(--line); color:var(--muted); font-size:12px}
@media (max-width:520px){
  main{padding:40px 16px 72px}
  h1{font-size:28px}
  .latest{flex-direction:column; align-items:stretch; gap:16px; padding:20px}
  .version{font-size:26px}
  .download{width:100%}
  .row{grid-template-columns:1fr auto auto; gap:10px}
  .row-date{display:none}
}
"""


def render_downloads_html(products: list[dict]) -> str:
    if products:
        body = "".join(_render_product(product) for product in products)
    else:
        body = '<p class="empty">아직 배포된 APK가 없습니다. 앱을 빌드하면 이 목록에 자동으로 나타납니다.</p>'

    total = sum(len(product["releases"]) for product in products)
    footer = f"APK {total}개 · 최신 버전이 위에 표시됩니다" if total else "APK 0개"

    return (
        "<!DOCTYPE html>"
        '<html lang="ko">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>다운로드 · KAIT</title>"
        f"<style>{_STYLE}</style>"
        "</head>"
        "<body><main>"
        '<header class="masthead">'
        '<div class="wordmark">KAIT</div>'
        "<h1>다운로드</h1>"
        '<p class="lede">최신 버전을 바로 받고, 이전 버전은 아래에서 고를 수 있습니다.</p>'
        "</header>"
        f"{body}"
        f"<footer>{html.escape(footer)}</footer>"
        "</main></body></html>"
    )


def setup_downloads_page(app: FastAPI, logger) -> None:
    """`/downloads` — 버전별 APK 목록 페이지."""

    @app.get(DOWNLOADS_PATH, response_class=HTMLResponse, include_in_schema=False)
    def downloads_page():
        try:
            products = collect_releases()
        except Exception as exc:  # 디스크 문제로 페이지 전체가 죽지 않게 한다.
            logger.warning("Downloads page scan failed: %s", exc)
            products = []
        return HTMLResponse(content=render_downloads_html(products))
