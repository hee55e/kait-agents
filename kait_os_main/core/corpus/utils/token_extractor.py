import re

# 정규식 패턴
# [[문서]] 또는 [[문서|표시텍스트]]
WIKILINK_PATTERN = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")

# #태그 (단어 중간에 있는 #은 제외)
TAG_PATTERN = re.compile(r"(?<!\w)#([a-zA-Z가-힣][a-zA-Z0-9가-힣_-]*)(?!\w)")


class TokenExtractor:
    """
    텍스트에서 의미론적 토큰(Wikilink, Hashtag)을 추출하는 순수 로직 클래스.
    External Dependencies (DB 등)가 전혀 없습니다.
    """

    @staticmethod
    def extract_wikilinks(content: str) -> list[str]:
        """[[문서이름]] 형태의 위키링크를 추출합니다."""
        if not content:
            return []
        matches = WIKILINK_PATTERN.findall(content)
        # 중복 제거, 공백 정리
        return list(set(m.strip() for m in matches if m.strip()))

    @staticmethod
    def extract_tags(content: str) -> list[str]:
        """#태그 형태의 태그를 추출합니다."""
        if not content:
            return []
        matches = TAG_PATTERN.findall(content)
        # 중복 제거, 소문자 정규화
        return list(set(m.lower() for m in matches if m))
