"""Choose inspectable image candidates from a single provider response. No network I/O."""

from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlsplit

from kait_os_main.core.common.unicode_safety import strip_invisible_carriers


def _link(*values: object) -> str | None:
    # Shape check only. Dereferencing still requires the fetcher's URL policy.
    for value in values:
        if not isinstance(value, str):
            continue
        link = value.strip()
        try:
            parsed = urlsplit(link)
            if parsed.scheme in ('http', 'https') and parsed.hostname and parsed.username is None:
                return link
        except ValueError:
            continue
    return None


def _dimension(value: object) -> int | None:
    if isinstance(value, str) and len(value) <= 8 and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 < value < 100_000_000 else None


def _candidate(item: object, rank: int, provider: str) -> dict | None:
    if isinstance(item, str):
        item = {'image_url': item}
    if not isinstance(item, dict):
        return None
    thumb = _link(item.get('thumbnail_url'), item.get('thumbnail'))
    original = _link(item.get('image_url'), item.get('imageUrl'), item.get('original'), item.get('url'))
    url = original or thumb
    if not url:
        return None
    page = _link(item.get('source_url'), item.get('sourceUrl'), item.get('link'), item.get('page_url'))
    title = item.get('title') or (item.get('description') if provider == 'tavily' else None)
    row = {
        'ref_id': f'world_img_{rank}', 'provider_rank': rank,
        'title': strip_invisible_carriers(title) if isinstance(title, str) else None,
        'image_url': url, 'thumbnail_url': thumb,
        'source_url': page or (None if provider == 'brave' else url),
    }
    if not page or page == url:
        row['source_kind'] = 'image'
    if url == thumb:
        row['thumbnail_only'] = True
    else:
        for key in ('width', 'height'):
            size = _dimension(item.get(f'original_{key}')) or _dimension(item.get(key))
            if size is not None:
                row[key] = size
    return row


def _tier(row: dict) -> int:
    if row.get('thumbnail_only'):
        return 2
    # Missing dimensions are not evidence of low resolution. Never drop small originals.
    return int(bool(row.get('width') and row.get('height') and max(row['width'], row['height']) < 512))


def select_images(items: list[object], *, provider: str, limit: int, reference: bool) -> list[dict]:
    by_url: dict[str, dict] = {}
    for rank, item in enumerate(items, 1):
        row = _candidate(item, rank, provider)
        if row is None:
            continue
        # Keep query parameters: signed assets and different views can share a path.
        url = row['image_url']
        previous = by_url.get(url)
        if previous is None or (reference and _tier(row) < _tier(previous)):
            by_url[url] = row
        if not reference and len(by_url) == limit:
            break
    if not reference:
        return list(by_url.values())

    # Size breaks ties within a page: a small multiview sheet from another
    # page still deserves a slot. Direct links without pages spread by host.
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in by_url.values():
        group = urlsplit(row['image_url']).hostname if row.get('source_kind') else row['source_url']
        groups[group].append(row)
    # A gallery can supply complementary views. Keep the leading pair if
    # both survive sibling selection and at least half the slots remain for discovery.
    ranks = sorted(row['provider_rank'] for row in by_url.values() if not row.get('thumbnail_only'))
    leading = set(ranks[:2]) if limit >= 4 else set()
    choices = []
    for siblings in groups.values():
        siblings.sort(key=lambda row: (_tier(row), row['provider_rank']))
        for position, row in enumerate(siblings):
            if (position == 1 and not row.get('source_kind') and row['provider_rank'] in leading
                    and siblings[0]['provider_rank'] in leading):
                position = 0
            choices.append((bool(row.get('thumbnail_only')), position, row['provider_rank'], row))
    return [row for _, _, _, row in sorted(choices)[:limit]]
