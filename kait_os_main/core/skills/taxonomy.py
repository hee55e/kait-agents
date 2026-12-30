"""Shared, non-authoritative work-domain discovery vocabulary.

One projection for REST, AI discovery and compact context. Package identity,
category, source priority, binding and invocation remain with their owners.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

TAXONOMY_VERSION = "work-domains-v1"
# Explicit portable metadata uses strings, not a new package-format field.
WORK_DOMAINS_METADATA_KEY = "kait.work-domains"

# Stable IDs are API values; translated labels never become invocation names.
WORK_DOMAINS = (
    ("game-development", "게임 제작", "Game development", "기획, 아트·에셋, 엔진 구현, 테스트와 출시", "Plan, create assets, implement, test and ship games"),
    ("video-production", "영상 제작", "Video production", "대본, 스토리보드, 영상 생성, 편집과 음향", "Scripts, storyboards, generation, editing and sound"),
    ("web-app-development", "웹·앱 제작", "Web & app development", "화면 설계, 코드 구현, 테스트와 배포", "Design, implement, test and deploy websites and apps"),
    ("documents-presentations", "문서·프레젠테이션", "Documents & presentations", "문서, 보고서, 슬라이드와 스프레드시트", "Documents, reports, slides and spreadsheets"),
    ("data-analysis", "데이터·분석", "Data & analysis", "데이터 정리, 조사, 분석과 시각화", "Prepare, research, analyze and visualize data"),
    ("ai-automation", "AI·자동화", "AI & automation", "에이전트, 스킬, 도구와 자동화 워크플로", "Agents, skills, tools and automation workflows"),
    ("design", "디자인·이미지", "Design & images", "캐릭터, 시각 디자인과 이미지 제작", "Characters, visual design and image production"),
    ("marketing-business", "마케팅·비즈니스", "Marketing & business", "브랜드, 영업, 마케팅과 사업 운영", "Branding, sales, marketing and business operations"),
    ("general", "기타·미분류", "Other & unclassified", "아직 작업 분야를 지정하지 않은 스킬", "Skills without a recognized work-domain assignment"),
)
DOMAIN_IDS = frozenset(row[0] for row in WORK_DOMAINS)
# Longest category prefix wins; no name/description guesses or source-folder rules.
_CATEGORY_DOMAINS = {
    "game": "game-development", "design.game": "game-development",
    "video": "video-production", "media.video": "video-production", "film": "video-production",
    "audio": "video-production", "media.audio": "video-production",
    "web": "web-app-development", "app": "web-app-development", "coding": "web-app-development",
    "software": "web-app-development", "development": "web-app-development", "engineering": "web-app-development",
    "marketing.web": "web-app-development",
    "document": "documents-presentations", "documents": "documents-presentations", "office": "documents-presentations",
    "presentation": "documents-presentations", "writing": "documents-presentations",
    "data": "data-analysis", "analysis": "data-analysis", "research": "data-analysis",
    "ai": "ai-automation", "ai_os": "ai-automation", "automation": "ai-automation",
    "skill": "ai-automation", "agent": "ai-automation", "docs.kait": "ai-automation", "docs.openai": "ai-automation",
    "design": "design", "image": "design", "media.image": "design", "art": "design",
    "marketing": "marketing-business", "business": "marketing-business", "sales": "marketing-business",
    "design.sales": "marketing-business",
}


def validate_work_domain(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    normalized = value.strip().lower()
    if normalized not in DOMAIN_IDS:
        raise ValueError(f"Unknown Skill work domain: {value}")
    return normalized


def skill_work_domains(manifest) -> list[str]:
    """Explicit metadata replaces compatibility classification; unknown stays other.

    Invalid explicit metadata does not silently certify a guessed classification.
    It never prevents package admission or changes existing runtime authority.
    """
    metadata = getattr(manifest, "standard_metadata", None) or {}
    if WORK_DOMAINS_METADATA_KEY in metadata:
        raw = metadata[WORK_DOMAINS_METADATA_KEY]
        keys = [v.strip().lower() for v in raw.split(",")] if isinstance(raw, str) else []
        if not keys or any(key not in DOMAIN_IDS for key in keys):
            return ["general"]
        return [row[0] for row in WORK_DOMAINS if row[0] in keys]
    category = str(getattr(manifest, "category", None) or "").lower()
    matches = [prefix for prefix in _CATEGORY_DOMAINS if category == prefix or category.startswith(prefix + ".")]
    return [_CATEGORY_DOMAINS[max(matches, key=len)]] if matches else ["general"]


def work_domain_facets(manifests: Iterable) -> list[dict]:
    counts = dict.fromkeys(DOMAIN_IDS, 0)
    for manifest in manifests:
        for domain in skill_work_domains(manifest):
            counts[domain] += 1
    return [dict(id=key, label=ko, label_en=en, description=desc, description_en=desc_en, count=counts[key])
            for key, ko, en, desc, desc_en in WORK_DOMAINS]


def _search_score(manifest, tokens: list[str]) -> int | None:
    name = str(manifest.name).casefold()
    title = str(getattr(manifest, "display_name", None) or "").casefold()
    category_tags = " ".join([str(getattr(manifest, "category", None) or ""), *getattr(manifest, "tags", [])]).casefold()
    domains = set(skill_work_domains(manifest))
    labels = " ".join(" ".join(row[:3]) for row in WORK_DOMAINS if row[0] in domains).casefold()
    summary = " ".join(str(getattr(manifest, field, None) or "") for field in ("description", "when_to_use", "argument_hint")).casefold()
    fields = ((name, 8), (title, 6), (category_tags, 4), (labels, 3), (summary, 1))
    score = 0
    for token in tokens:
        weights = [weight for text, weight in fields if token in text]
        if not weights:
            return None
        score += max(weights) + (8 if token == name else 0)
    return score


def filter_skill_manifests(manifests: Iterable, *, query: str | None = None,
                           work_domain: str | None = None, category: str | None = None,
                           tag: str | None = None) -> list:
    """AND token metadata search, exact facets, deterministic relevance ordering.

    Bodies, paths and creator UUIDs are intentionally not indexed. No embeddings,
    external API, model calls or persistent duplicate catalog are introduced.
    """
    from kait_os_main.core.skills.contracts import normalize_skill_category, normalize_skill_tags
    domain = validate_work_domain(work_domain)
    if query and len(query) > 500:
        raise ValueError("Skill search query must be at most 500 characters")
    tokens = re.findall(r"\S+", (query or "").casefold())
    category = normalize_skill_category(category) if category else None
    tags = set(normalize_skill_tags([tag])) if tag else set()
    ranked = []
    for manifest in manifests:
        if domain and domain not in skill_work_domains(manifest):
            continue
        if category and category != getattr(manifest, "category", None):
            continue
        if tags and tags.isdisjoint(getattr(manifest, "tags", [])):
            continue
        score = _search_score(manifest, tokens)
        if score is not None:
            ranked.append((-score, manifest.name.casefold(), manifest))
    ranked.sort(key=lambda row: row[:2])
    return [row[2] for row in ranked]
