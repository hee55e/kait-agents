"""런처 모바일 — PC 라이브러리를 폰에서 보는 표면.

런처(WPF)는 Windows 앱이라 폰에서 돌릴 수 없다. 대신 런처가 읽는 라이브러리 정본
(`local-apps.json`, `external-library.json`, `library-state.json`)을 그대로 읽어
폰 화면에 맞는 목록으로 보여준다. 데이터를 복제하지 않으므로 런처에서 카드를 추가하면
이 페이지에도 그대로 나타난다.

정직한 경계: 폰에서 실제로 되는 일만 버튼으로 만든다.
- APK 항목        → 다운로드 페이지
- 공개 http(s) 웹앱 → 새 탭
- Windows 실행 파일·바로가기·루프백 웹앱 → 'PC 전용' 표시

루프백 웹앱(`127.0.0.1:4200` 같은)은 폰에서 열면 폰 자신의 루프백이라 깨진다.
누를 수 있게 위장하지 않고 PC 전용으로 표시한다.
"""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from kait_os_main.contracts.api_routes import (
    DOWNLOADS_PATH,
    LAUNCHER_COVER_PATH,
    LAUNCHER_MOBILE_PATH,
)

_COVER_HASH = re.compile(r"^[a-f0-9]{64}\.png$")
_ART_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}\.png$")
_LOOPBACK = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?", re.IGNORECASE)
_THUMB_WIDTH = 480

# tailnet 호스트명은 프로세스 수명 동안 안정적이므로 한 번만 읽는다.
_TAILNET: dict[str, str | None] = {}


def _tailnet_host() -> str | None:
    """폰이 닿는 tailnet 호스트명.

    Studio는 `127.0.0.1:3001`에만 바인딩되어 tailnet IP로는 안 열리지만,
    `tailscale serve`가 `https://<host>/` → 3001로 중계하고 있어 폰에서 실제로 열린다.
    그 주소를 코드에 박으면 tailnet 이름이 바뀔 때 낡으므로 런타임에 읽는다.
    """
    if "host" in _TAILNET:
        return _TAILNET["host"]
    host = (os.environ.get("KAIT_TAILNET_HOST") or "").strip().rstrip(".")
    if not host:
        try:
            done = subprocess.run(
                ["tailscale", "status", "--json"],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
            )
            if done.returncode == 0:
                self_node = (json.loads(done.stdout) or {}).get("Self") or {}
                host = str(self_node.get("DNSName") or "").strip().rstrip(".")
        except Exception:
            host = ""
    _TAILNET["host"] = host or None
    return _TAILNET["host"]


def _launcher_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "KAIT" / "Launcher"


def _assets_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "platforms" / "launcher" / "native_windows" / "assets"


def _read_json(path: Path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def collect_library() -> list[dict]:
    """런처 라이브러리를 폰 표면용 제품 목록으로 만든다."""
    launcher = _launcher_dir()
    state = _read_json(launcher / "library-state.json") or {}
    favorites = state.get("Favorites") or {}
    recent = state.get("Recent") or {}

    products: list[dict] = []

    # 1. 내장 제품 — 런처가 코드로 소유한다.
    for pid, name, art, kind, action, label, status in (
        ("android-app", "KAIT Chat (Android)", "android-portrait-concept.png", "app", "downloads", "다운로드", "버전별 APK"),
        ("user-app", "KAIT Chat", "chat-portrait-concept.png", "app", "none", "PC 전용", "Windows 앱"),
        ("studio", "KAIT Studio", "studio-portrait-concept.png", "tool", "none", "PC 전용", "Windows 앱"),
    ):
        products.append(
            {
                "id": pid,
                "name": name,
                "kind": kind,
                "cover": art,
                "action": action,
                "actionLabel": label,
                "status": status,
                "category": "",
                "tags": [],
            }
        )

    # 2. 로컬 앱 (런처가 직접 등록한 실행 항목)
    local = _read_json(launcher / "local-apps.json") or {}
    for app in local.get("apps") or []:
        products.append(
            {
                "id": app.get("id") or "",
                "name": app.get("name") or app.get("id") or "",
                "kind": "game",
                "cover": None,
                "action": "none",
                "actionLabel": "PC 전용",
                "status": app.get("descriptionKo") or "PC 앱",
                "category": "",
                "tags": [],
            }
        )

    # 3. 외부 앱 (런처 라이브러리에 등록된 바로가기·실행 파일·웹앱)
    ext = _read_json(launcher / "external-library.json") or {}
    for app in ext.get("Apps") or []:
        target = app.get("Target") or ""
        kind = (app.get("Type") or "").lower()
        if kind == "website" and target.lower().startswith(("http://", "https://")) and not _LOOPBACK.match(target):
            action, label, status = "open", "열기", "웹앱"
        elif kind == "website":
            action, label, status = "none", "PC 전용", "PC 전용 웹앱"
        else:
            action, label, status = "none", "PC 전용", "Windows 앱"
        products.append(
            {
                "id": app.get("Id") or "",
                "name": app.get("Name") or "",
                "kind": "external",
                "cover": app.get("Cover") or None,
                "action": action,
                "target": target if action == "open" else None,
                "actionLabel": label,
                "status": status,
                "category": app.get("Category") or "",
                "tags": app.get("Tags") or [],
            }
        )

    for product in products:
        product["favorite"] = bool(favorites.get(product["id"]))
        product["recent"] = int(recent.get(product["id"]) or 0)

    # Studio는 웹앱이라 폰에서도 열린다. 위 내장 목록의 기본값은 'PC 전용'이므로
    # tailnet 주소가 확인된 경우에만 실제로 열 수 있는 링크로 승격한다.
    tailnet = _tailnet_host()
    if tailnet:
        for product in products:
            if product["id"] == "studio":
                product["action"] = "open"
                product["target"] = f"https://{tailnet}/"
                product["actionLabel"] = "열기"
                product["status"] = "웹앱 · 폰에서 열림"

    products.sort(key=lambda p: (not p["favorite"], -p["recent"], p["name"].lower()))
    return products


def _resolve_cover(name: str) -> Path | None:
    """커버 파일을 화이트리스트로만 해석한다. 경로 탈출 불가."""
    if _COVER_HASH.match(name):
        path = _launcher_dir() / "external-covers" / name
        return path if path.is_file() else None
    if _ART_NAME.match(name):
        path = _assets_dir() / name
        return path if path.is_file() else None
    return None


def _thumb_path(source: Path) -> Path | None:
    """폰에서 7MB 커버를 그대로 받지 않도록 축소본을 만든다. PIL 없으면 원본."""
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        cache = Path(tempfile.gettempdir()) / "kait-launcher-thumbs"
        key = f"{source.stem}-{int(source.stat().st_mtime)}-{_THUMB_WIDTH}.png"
        out = cache / key
        if out.is_file():
            return out
        cache.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as im:
            im = im.convert("RGB")
            if im.width > _THUMB_WIDTH:
                height = max(1, int(im.height * (_THUMB_WIDTH / im.width)))
                im = im.resize((_THUMB_WIDTH, height), Image.LANCZOS)
            im.save(out, "PNG", optimize=True)
        return out
    except Exception:
        return None


def _card(product: dict) -> str:
    cover = product.get("cover")
    img = (
        f'<img src="{LAUNCHER_COVER_PATH}/{html.escape(cover)}" loading="lazy" decoding="async" alt="">'
        if cover
        else '<div class="cover-blank"></div>'
    )
    star = '<span class="star" aria-label="즐겨찾기">★</span>' if product.get("favorite") else ""
    name = html.escape(product.get("name") or "")
    status = html.escape(product.get("status") or "")
    kind = html.escape(product.get("kind") or "")

    if product["action"] == "downloads":
        return (
            f'<a class="card" href="{DOWNLOADS_PATH}" data-name="{name}" data-kind="{kind}">'
            f'<div class="cover">{img}</div>'
            f'<div class="meta"><div class="name">{name}{star}</div>'
            f'<div class="status">{status}</div>'
            f'<div class="cta">{html.escape(product["actionLabel"])}</div></div></a>'
        )
    if product["action"] == "open":
        target = html.escape(product.get("target") or "")
        return (
            f'<a class="card" href="{target}" target="_blank" rel="noreferrer" data-name="{name}" data-kind="{kind}">'
            f'<div class="cover">{img}</div>'
            f'<div class="meta"><div class="name">{name}{star}</div>'
            f'<div class="status">{status}</div>'
            f'<div class="cta">{html.escape(product["actionLabel"])}</div></div></a>'
        )
    return (
        f'<div class="card is-static" data-name="{name}" data-kind="{kind}">'
        f'<div class="cover">{img}</div>'
        f'<div class="meta"><div class="name">{name}{star}</div>'
        f'<div class="status">{status}</div>'
        f'<div class="cta is-muted">{html.escape(product["actionLabel"])}</div></div></div>'
    )


_STYLE = """
:root{
  --bg:#faf9f7; --surface:#fff; --ink:#16161a; --muted:#71717a;
  --line:#e8e6e2; --chip:#f1efeb; --chip-on:#16161a; --chip-on-ink:#fff;
}
@media (prefers-color-scheme:dark){
  :root{ --bg:#0e0e11; --surface:#17171b; --ink:#f4f4f5; --muted:#9d9da7;
         --line:#26262c; --chip:#1f1f25; --chip-on:#f4f4f5; --chip-on-ink:#0e0e11; }
}
*{box-sizing:border-box; -webkit-tap-highlight-color:transparent}
html{-webkit-text-size-adjust:100%}
body{
  margin:0; background:var(--bg); color:var(--ink);
  font-family:system-ui,-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif;
  font-size:16px; line-height:1.5; letter-spacing:0;
  -webkit-font-smoothing:antialiased;
  padding-bottom:calc(28px + env(safe-area-inset-bottom));
}
header{
  position:sticky; top:0; z-index:10;
  padding:calc(14px + env(safe-area-inset-top)) 18px 10px;
  background:color-mix(in srgb, var(--bg) 88%, transparent);
  backdrop-filter:saturate(180%) blur(14px);
  -webkit-backdrop-filter:saturate(180%) blur(14px);
  border-bottom:1px solid transparent;
}
header.scrolled{border-bottom-color:var(--line)}
.brand{font-size:11px; font-weight:700; letter-spacing:.16em; color:var(--muted); text-transform:uppercase}
h1{margin:6px 0 0; font-size:28px; line-height:1.2; font-weight:700; letter-spacing:-0.02em}
.count{margin-top:3px; color:var(--muted); font-size:13px; font-variant-numeric:tabular-nums}
.search{margin-top:12px; position:relative}
.search input{
  width:100%; height:44px; padding:0 14px 0 38px;
  border:1px solid var(--line); border-radius:12px;
  background:var(--surface); color:var(--ink);
  font-size:16px; font-family:inherit; outline:none;
}
.search input:focus{border-color:var(--ink)}
.search svg{position:absolute; left:12px; top:13px; width:18px; height:18px; stroke:var(--muted); fill:none; stroke-width:2}
.chips{display:flex; gap:8px; overflow-x:auto; padding:12px 18px 4px; scrollbar-width:none}
.chips::-webkit-scrollbar{display:none}
.chip{
  flex:none; height:44px; padding:0 16px; border-radius:999px;
  background:var(--chip); color:var(--ink); border:0;
  font-size:14px; font-weight:600; font-family:inherit;
  display:inline-flex; align-items:center; cursor:pointer;
  transition:background .15s, color .15s;
}
.chip[aria-pressed="true"]{background:var(--chip-on); color:var(--chip-on-ink)}
.grid{
  display:grid; grid-template-columns:repeat(2,minmax(0,1fr));
  gap:14px; padding:14px 18px 0;
}
@media (min-width:620px){ .grid{grid-template-columns:repeat(3,minmax(0,1fr))} }
@media (min-width:900px){ .grid{grid-template-columns:repeat(4,minmax(0,1fr))} }
.card{
  display:flex; flex-direction:column; text-decoration:none; color:inherit;
  background:var(--surface); border:1px solid var(--line);
  border-radius:16px; overflow:hidden;
  transition:transform .12s ease, opacity .12s ease;
}
.card:active{transform:scale(.975); opacity:.9}
.card.is-static{opacity:1}
.cover{position:relative; aspect-ratio:3/4; background:var(--chip); overflow:hidden; flex:none}
.cover img{width:100%; height:100%; object-fit:cover; display:block}
.cover-blank{width:100%; height:100%; background:linear-gradient(150deg,var(--chip),var(--surface))}
.meta{padding:10px 12px 12px; display:flex; flex-direction:column; flex:1}
.name{
  font-size:14px; font-weight:600; line-height:1.35; letter-spacing:-0.01em;
  display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;
  word-break:keep-all;
}
.star{color:#e8b23a; margin-left:4px; font-size:12px}
.status{
  margin-top:3px; margin-bottom:9px; color:var(--muted); font-size:12px;
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
}
.cta{
  margin-top:auto; align-self:flex-start;
  display:inline-flex; align-items:center; justify-content:center;
  min-height:44px; padding:0 14px; border-radius:10px;
  background:var(--ink); color:var(--bg); font-size:13px; font-weight:700;
}
.cta.is-muted{background:var(--chip); color:var(--muted); font-weight:600}
.empty{padding:60px 18px; text-align:center; color:var(--muted); font-size:14px; word-break:keep-all}
footer{padding:34px 18px 0; color:var(--muted); font-size:11.5px; line-height:1.6; word-break:keep-all}
"""

_SCRIPT = """
(function(){
  var input = document.getElementById('q');
  var chips = Array.prototype.slice.call(document.querySelectorAll('.chip'));
  var cards = Array.prototype.slice.call(document.querySelectorAll('.card'));
  var empty = document.getElementById('empty');
  var filter = 'all';

  function apply(){
    var q = (input.value || '').trim().toLowerCase();
    var shown = 0;
    cards.forEach(function(c){
      var name = (c.getAttribute('data-name') || '').toLowerCase();
      var kind = c.getAttribute('data-kind') || '';
      var okText = !q || name.indexOf(q) >= 0;
      var okKind = filter === 'all' || (filter === 'favorite' ? c.querySelector('.star') !== null : kind === filter);
      var ok = okText && okKind;
      c.style.display = ok ? '' : 'none';
      if (ok) shown++;
    });
    empty.style.display = shown ? 'none' : '';
  }

  input.addEventListener('input', apply);
  chips.forEach(function(chip){
    chip.addEventListener('click', function(){
      filter = chip.getAttribute('data-filter');
      chips.forEach(function(c){ c.setAttribute('aria-pressed', String(c === chip)); });
      apply();
    });
  });
  addEventListener('scroll', function(){
    document.querySelector('header').classList.toggle('scrolled', scrollY > 4);
  }, {passive:true});
})();
"""


def render_launcher_html(products: list[dict]) -> str:
    kinds = []
    if any(p["kind"] == "app" for p in products):
        kinds.append(("app", "앱"))
    if any(p["kind"] == "game" for p in products):
        kinds.append(("game", "게임"))
    if any(p["kind"] == "tool" for p in products):
        kinds.append(("tool", "도구"))
    if any(p["kind"] == "external" for p in products):
        kinds.append(("external", "외부앱"))

    chips = ['<button class="chip" data-filter="all" aria-pressed="true">전체</button>',
             '<button class="chip" data-filter="favorite" aria-pressed="false">즐겨찾기</button>']
    chips += [
        f'<button class="chip" data-filter="{html.escape(key)}" aria-pressed="false">{html.escape(label)}</button>'
        for key, label in kinds
    ]

    if products:
        grid = "".join(_card(product) for product in products)
        empty = '<p class="empty" id="empty" style="display:none">조건에 맞는 항목이 없습니다.</p>'
    else:
        grid = ""
        empty = '<p class="empty" id="empty">라이브러리를 읽지 못했습니다.</p>'

    return (
        "<!DOCTYPE html>"
        '<html lang="ko">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        '<meta name="theme-color" content="#faf9f7" media="(prefers-color-scheme:light)">'
        '<meta name="theme-color" content="#0e0e11" media="(prefers-color-scheme:dark)">'
        '<meta name="apple-mobile-web-app-capable" content="yes">'
        "<title>라이브러리 · KAIT</title>"
        f"<style>{_STYLE}</style>"
        "</head><body>"
        "<header>"
        '<div class="brand">KAIT</div>'
        "<h1>라이브러리</h1>"
        f'<div class="count">{len(products)}개 제품</div>'
        '<div class="search">'
        '<svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>'
        '<input id="q" type="search" placeholder="이름 검색" autocomplete="off" enterkeyhint="search">'
        "</div>"
        "</header>"
        f'<div class="chips">{"".join(chips)}</div>'
        f'<div class="grid">{grid}</div>'
        f"{empty}"
        "<footer>런처 라이브러리와 같은 데이터를 읽습니다. PC 전용 항목은 Windows 앱이라 휴대폰에서 실행되지 않습니다.</footer>"
        f"<script>{_SCRIPT}</script>"
        "</body></html>"
    )


def setup_launcher_mobile(app: FastAPI, logger) -> None:
    """`/launcher` — 런처 라이브러리의 모바일 표면."""

    @app.get(LAUNCHER_MOBILE_PATH, response_class=HTMLResponse, include_in_schema=False)
    def launcher_mobile():
        try:
            products = collect_library()
        except Exception as exc:
            logger.warning("Launcher mobile library read failed: %s", exc)
            products = []
        return HTMLResponse(content=render_launcher_html(products))

    @app.get(LAUNCHER_COVER_PATH + "/{name}", include_in_schema=False)
    def launcher_cover(name: str):
        source = _resolve_cover(name)
        if source is None:
            raise HTTPException(status_code=404)
        served = _thumb_path(source) or source
        return FileResponse(
            served,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )
