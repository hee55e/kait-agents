# 파일명: tools/processing/search_formatter.py
"""
검색 결과 요약기 (LLM용)

⚠️ 주의: 이것은 프레젠테이션 로직이 아닌, LLM을 위한 데이터 변환입니다.
목적: 검색 API의 복잡한 JSON을 LLM이 이해하기 쉬운 텍스트로 요약
책임: 데이터 정제 및 요약 (프론트엔드 렌더링용 ❌)
"""

import json
import logging

logger = logging.getLogger(__name__)


class SearchFormatter:
    """
    검색 결과 요약 서비스 (LLM용 데이터 변환)

    목적: 검색 API의 복잡한 JSON을 LLM이 이해하기 쉬운 텍스트로 변환
    책임: 데이터 정제 및 요약 (프레젠테이션 ❌)
    """

    def format_results(self, content: str, provider_type: str) -> str:
        """
        검색 결과를 제공자별로 포맷팅

        Args:
            content: 원본 검색 결과 (JSON 문자열)
            provider_type: 검색 제공자 타입

        Returns:
            포맷팅된 검색 결과
        """
        # 동적 포맷터 매핑 - 하드코딩 제거
        formatters = {
            "google": self.format_google_results,
            "bing": self.format_bing_results,
            "duckduckgo": self.format_duckduckgo_results,
            "generic": self._format_generic_results,
        }

        formatter = formatters.get(provider_type, self._format_generic_results)
        return formatter(content)

    def format_google_results(self, content: str) -> str:
        """Google Custom Search API 결과 포맷팅"""
        try:
            data = json.loads(content)

            if not isinstance(data, dict) or "items" not in data:
                return content

            results = []
            search_info = data.get("searchInformation", {})

            # 검색 정보
            total_results = search_info.get("formattedTotalResults", "N/A")
            search_time = search_info.get("formattedSearchTime", "N/A")
            results.append(f"검색 결과: {total_results}개 (검색 시간: {search_time}초)\n")

            # 검색 결과 항목
            for i, item in enumerate(data.get("items", []), 1):
                title = item.get("title", "제목 없음")
                link = item.get("link", "")
                snippet = item.get("snippet", "설명 없음")

                results.append(f"{i}. {title}")
                results.append(f"   URL: {link}")
                results.append(f"   {snippet}\n")

            return "\n".join(results) if results else content

        except Exception as e:
            logger.error(f"Failed to format Google search results: {e}")
            return content

    def format_bing_results(self, content: str) -> str:
        """Bing Search API 결과 포맷팅"""
        try:
            data = json.loads(content)

            if not isinstance(data, dict) or "webPages" not in data:
                return content

            results = []
            web_pages = data.get("webPages", {})

            # 검색 정보
            total_matches = web_pages.get("totalEstimatedMatches", "N/A")
            results.append(f"검색 결과: {total_matches}개\n")

            # 검색 결과 항목
            for i, item in enumerate(web_pages.get("value", []), 1):
                name = item.get("name", "제목 없음")
                url = item.get("url", "")
                snippet = item.get("snippet", "설명 없음")

                results.append(f"{i}. {name}")
                results.append(f"   URL: {url}")
                results.append(f"   {snippet}\n")

            return "\n".join(results) if results else content

        except Exception as e:
            logger.error(f"Failed to format Bing search results: {e}")
            return content

    def format_duckduckgo_results(self, content: str) -> str:
        """DuckDuckGo 검색 결과 포맷팅 (이미 포맷팅된 경우가 많음)"""
        # DuckDuckGo는 보통 이미 포맷팅되어 있음
        return content

    def _format_generic_results(self, content: str) -> str:
        """
        범용 검색 결과 포맷팅

        JSON 또는 텍스트 형식의 검색 결과를 자동으로 감지하고 포맷팅합니다.
        """
        try:
            # JSON 형식 시도
            data = json.loads(content)

            # 일반적인 검색 결과 구조 감지
            if isinstance(data, dict):
                # results, items, entries 등 일반적인 키 확인
                for key in ["results", "items", "entries", "data", "webPages", "value"]:
                    if key in data and isinstance(data[key], list):
                        return self._format_result_list(data[key])

            elif isinstance(data, list):
                return self._format_result_list(data)

        except json.JSONDecodeError:
            pass

        # 텍스트 형식 그대로 반환
        return content

    def _format_result_list(self, results: list) -> str:
        """
        검색 결과 리스트를 범용 포맷으로 변환
        """
        formatted = []

        for i, result in enumerate(results[:10], 1):  # 최대 10개
            if isinstance(result, dict):
                # 일반적인 필드명 매핑
                title = result.get("title") or result.get("name") or result.get("headline") or ""
                url = result.get("url") or result.get("link") or result.get("href") or ""
                snippet = result.get("snippet") or result.get("description") or result.get("body") or ""

                if title or url:
                    formatted.append(f"{i}. **{title}**")
                    if url:
                        formatted.append(f"   URL: {url}")
                    if snippet:
                        formatted.append(f"   {snippet}")
                    formatted.append("")

        return "\n".join(formatted) if formatted else str(results)

    def parse_search_results(self, content: str, provider_type: str) -> list[dict[str, str]]:
        """
        검색 결과를 파싱하여 구조화된 데이터로 변환

        Args:
            content: 검색 결과 내용
            provider_type: 검색 제공자

        Returns:
            구조화된 검색 결과 리스트
        """
        # 파서 매핑 - 동적 처리
        parsers = {
            "google": self._parse_google_results,
            "bing": self._parse_bing_results,
            "duckduckgo": self._parse_duckduckgo_results,
            "generic": self._parse_generic_results,
        }

        parser = parsers.get(provider_type, self._parse_generic_results)
        return parser(content)

    def _parse_google_results(self, content: str) -> list[dict[str, str]]:
        """Google 검색 결과 파싱"""
        results = []
        try:
            data = json.loads(content)
            for item in data.get("items", []):
                results.append(
                    {"title": item.get("title", ""), "url": item.get("link", ""), "snippet": item.get("snippet", "")}
                )
        except Exception as e:
            logger.error(f"Failed to parse Google search results: {e}")
        return results

    def _parse_bing_results(self, content: str) -> list[dict[str, str]]:
        """Bing 검색 결과 파싱"""
        results = []
        try:
            data = json.loads(content)
            for item in data.get("webPages", {}).get("value", []):
                results.append(
                    {"title": item.get("name", ""), "url": item.get("url", ""), "snippet": item.get("snippet", "")}
                )
        except Exception as e:
            logger.error(f"Failed to parse Bing search results: {e}")
        return results

    def _parse_duckduckgo_results(self, content: str) -> list[dict[str, str]]:
        """DuckDuckGo 검색 결과 파싱"""
        results = []
        try:
            # 텍스트 형식의 DuckDuckGo 결과 파싱
            lines = content.split("\n")
            current_result = {}

            for line in lines:
                line = line.strip()
                if not line:
                    continue

                if line.startswith("URL:"):
                    url = line[4:].strip()
                    if url and url.startswith("http"):
                        current_result["url"] = url
                elif line[0:1].isdigit() and ". " in line:
                    if current_result and "url" in current_result:
                        results.append(current_result)
                    title = line.split(". ", 1)[1] if len(line.split(". ", 1)) > 1 else line
                    current_result = {"title": title}
                elif line and current_result and "title" in current_result and "snippet" not in current_result:
                    current_result["snippet"] = line

            if current_result and "url" in current_result:
                results.append(current_result)
        except Exception as e:
            logger.error(f"Failed to parse DuckDuckGo search results: {e}")
        return results

    def _parse_generic_results(self, content: str) -> list[dict[str, str]]:
        """범용 검색 결과 파싱"""
        results = []
        try:
            # JSON 형식 시도
            data = json.loads(content)

            if isinstance(data, dict):
                # 일반적인 검색 결과 키 확인
                for key in ["results", "items", "entries", "data", "webPages", "value"]:
                    if key in data and isinstance(data[key], list):
                        for item in data[key]:
                            if isinstance(item, dict):
                                results.append(
                                    {
                                        "title": item.get("title") or item.get("name") or item.get("headline", ""),
                                        "url": item.get("url") or item.get("link") or item.get("href", ""),
                                        "snippet": item.get("snippet")
                                        or item.get("description")
                                        or item.get("body", ""),
                                    }
                                )
                        break
            elif isinstance(data, list):
                for item in data:
                    if isinstance(item, dict):
                        results.append(
                            {
                                "title": item.get("title") or item.get("name", ""),
                                "url": item.get("url") or item.get("link", ""),
                                "snippet": item.get("snippet") or item.get("description", ""),
                            }
                        )
        except json.JSONDecodeError:
            # 텍스트 형식으로 처리
            logger.debug("Content is not JSON, treating as text")
        except Exception as e:
            logger.error(f"Failed to parse generic search results: {e}")

        return results
