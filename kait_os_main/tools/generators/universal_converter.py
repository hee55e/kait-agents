# 파일명: tools/generators/universal_converter.py
"""
LLM 기반 범용 UTCP 변환기

OpenAPI, cURL, 자연어 API 설명 등 다양한 입력을
LLM을 활용하여 UTCP v4.1 매뉴얼로 변환합니다.

사용법:
    converter = UniversalConverter()
    result = await converter.convert('''
        curl -X POST https://api.openai.com/v1/chat/completions \\
        -H "Authorization: Bearer $OPENAI_API_KEY" \\
        -d '{"model": "gpt-4", "messages": [...]}'
    ''')
"""

import json
import logging
import re
from typing import Any

from .base import BaseConverter, ConversionResult, SourceType
from .curl_utcp_builder import build_utcp_from_parsed_curl
from .openapi_to_utcp import OpenAPIConverter

logger = logging.getLogger(__name__)

# LLM 프롬프트 템플릿
CONVERSION_PROMPT = """You are a UTCP (Universal Tool Calling Protocol) expert.
Convert the following API specification into a valid UTCP v4.1 JSON manual.

## UTCP v4.1 Schema Requirements:
- name: snake_case tool identifier
- display_name: Human-readable name
- description: What the tool does
- category: Tool category (utility, media, data, etc.)
- env_keys: List of required environment variable names (e.g., ["OPENAI_API_KEY"])
- inputs: JSON Schema for input parameters
- tool_provider:
  - provider_type: "http"
  - url_template: URL with path parameters as {param}
  - http_method: GET, POST, PUT, DELETE, etc.
  - headers: Including "${env.VAR_NAME}" for secrets
  - query: Query parameters as {"key": "${inputs.key}"}
  - body_template: Request body with "${inputs.field}" placeholders
- metadata: Object containing:
  - output_type: REQUIRED - "text" (default), "image", "video", or "audio"
  - tags: Array of search tags
  - examples: Array of usage examples

## Output Type Rules (CRITICAL for UI preview):
- If the API generates images (DALL-E, Midjourney, Stable Diffusion, etc.): output_type = "image"
- If the API generates videos (Sora, Veo, Runway, etc.): output_type = "video"
- If the API generates audio (TTS, music generation, etc.): output_type = "audio"
- Otherwise: output_type = "text"

## Preview Hints (REQUIRED for image/video/audio):
When output_type is "image", "video", or "audio", add preview_hints to metadata:
```
"metadata": {
  "output_type": "image",
  "preview_hints": {
    "dimensions_from_input": "size",  // Input field name for dimensions
    "default_dimensions": {"width": 1024, "height": 1024},
    "format": "png"  // or "mp4", "mp3", etc.
  }
}
```

For video, also include:
```
"preview_hints": {
  "dimensions_from_input": "size",
  "duration_from_input": "seconds",  // Input field name for duration
  "default_dimensions": {"width": 1280, "height": 720},
  "default_duration": 8,
  "format": "mp4"
},
"timing_hints": {
  "estimated_seconds": 120,  // Expected generation time
  "show_progress_bar": true
}
```

## Environment Variable Pattern:
- Use ${env.VAR_NAME} for API keys and secrets in headers
- Extract all API key references and add them to env_keys array
- Common patterns: API_KEY, TOKEN, SECRET, CREDENTIALS

## Input Source:
{source}

## Output:
Return ONLY valid JSON, no markdown code blocks, no explanation.
The JSON must be a complete UTCP manual that can be saved directly."""

CURL_PARSE_PROMPT = """Parse this cURL command and extract:
1. HTTP method
2. URL (with path parameters marked as {param})
3. Headers (especially Authorization)
4. Query parameters
5. Request body fields

cURL command:
{curl_command}

Return JSON:
{
  "method": "POST",
  "url": "https://api.example.com/endpoint",
  "headers": {"Authorization": "Bearer $API_KEY"},
  "query_params": {},
  "body": {},
  "detected_env_keys": ["API_KEY"]
}"""


class UniversalConverter(BaseConverter):
    """
    LLM 기반 범용 UTCP 변환기

    다양한 입력 형식을 자동 감지하고 적절한 변환 전략을 적용합니다.

    Features:
    - 소스 타입 자동 감지
    - OpenAPI/Swagger → 직접 파싱 (정확도 우선)
    - cURL → LLM 파싱 + 구조화 변환
    - 자연어 → LLM 완전 생성
    - 환경변수 자동 추출
    """

    def __init__(
        self,
        llm_provider: str = "openai",
        llm_model: str = "gpt-4o-mini",
        temperature: float = 0.1,
    ):
        """
        Args:
            llm_provider: LLM 제공자 (openai, anthropic, google)
            llm_model: 사용할 모델
            temperature: 생성 온도 (낮을수록 결정적)
        """
        super().__init__()
        self.llm_provider = llm_provider
        self.llm_model = llm_model
        self.temperature = temperature
        self._openapi_converter = OpenAPIConverter()

    async def convert(
        self,
        source: str,
        *,
        service_name: str | None = None,
        category: str | None = None,
        force_llm: bool = False,
    ) -> ConversionResult:
        """
        범용 변환

        Args:
            source: API 문서, cURL, 자연어 설명 등
            service_name: 서비스 이름 힌트
            category: 카테고리 힌트
            force_llm: True면 항상 LLM 사용 (테스트용)

        Returns:
            ConversionResult: 변환 결과
        """
        source = source.strip()
        if not source:
            return ConversionResult(success=False, errors=["Empty source provided"])

        # 소스 타입 감지
        source_type = self.detect_source_type(source)
        logger.info(f"Detected source type: {source_type.value}")

        # 타입별 변환 전략
        if not force_llm:
            if source_type == SourceType.OPENAPI:
                return await self._openapi_converter.convert(
                    source,
                    service_name=service_name,
                )

            if source_type == SourceType.SWAGGER:
                return await self._openapi_converter.convert(
                    source,
                    service_name=service_name,
                )

            if source_type == SourceType.CURL:
                return await self._convert_curl(source, service_name, category)

        # 자연어 또는 force_llm
        return await self._convert_with_llm(source, source_type, service_name, category)

    async def _convert_curl(
        self,
        source: str,
        service_name: str | None,
        category: str | None,
    ) -> ConversionResult:
        """cURL 명령어를 UTCP로 변환"""
        try:
            # cURL 파싱 (정규식 기반)
            parsed = self._parse_curl(source)

            if not parsed.get("url"):
                # 파싱 실패 시 LLM 사용
                return await self._convert_with_llm(source, SourceType.CURL, service_name, category)

            # UTCP 매뉴얼 생성
            manual = self._build_utcp_from_curl(parsed, service_name, category)

            # 유효성 검사
            errors = self.validate_utcp(manual)
            if errors:
                return ConversionResult(
                    success=False,
                    source_type=SourceType.CURL,
                    errors=errors,
                )

            return ConversionResult(
                success=True,
                utcp_manual=manual,
                source_type=SourceType.CURL,
                detected_env_keys=manual.get("env_keys", []),
            )

        except Exception:
            logger.exception("cURL conversion failed")
            # 실패 시 LLM 폴백
            return await self._convert_with_llm(source, SourceType.CURL, service_name, category)

    def _parse_curl(self, curl_command: str) -> dict[str, Any]:
        """cURL 명령어 파싱 (정규식 기반)"""
        result = {
            "method": "GET",
            "url": "",
            "headers": {},
            "query_params": {},
            "body": {},
            "env_keys": [],
        }

        # URL 추출 (여러 패턴 시도)
        # 1. 따옴표로 감싸진 URL
        url_match = re.search(r'["\']?(https?://[^\s\'"]+)["\']?', curl_command)
        if url_match:
            result["url"] = url_match.group(1)

        # 메서드 추출
        method_match = re.search(r"-X\s+(\w+)", curl_command)
        if method_match:
            result["method"] = method_match.group(1).upper()
        elif "-d" in curl_command or "--data" in curl_command:
            result["method"] = "POST"

        # 헤더 추출
        header_pattern = re.compile(r'-H\s+[\'"]([^:]+):\s*([^\'"]+)[\'"]')
        for match in header_pattern.finditer(curl_command):
            header_name = match.group(1).strip()
            header_value = match.group(2).strip()
            result["headers"][header_name] = header_value

            # 환경변수 추출
            env_match = re.search(r"\$\{?(\w+)\}?", header_value)
            if env_match:
                result["env_keys"].append(env_match.group(1))

        # Body 추출
        body_match = re.search(r"(?:-d|--data(?:-raw)?)\s+['\"](.+?)['\"](?:\s|$)", curl_command, re.DOTALL)
        if body_match:
            body_str = body_match.group(1)
            try:
                result["body"] = json.loads(body_str)
            except json.JSONDecodeError:
                # 폼 데이터로 시도
                if "=" in body_str:
                    for pair in body_str.split("&"):
                        if "=" in pair:
                            key, value = pair.split("=", 1)
                            result["body"][key] = value

        return result

    def _build_utcp_from_curl(
        self,
        parsed: dict[str, Any],
        service_name: str | None,
        category: str | None,
    ) -> dict[str, Any]:
        """파싱된 cURL에서 UTCP 매뉴얼 생성"""
        return build_utcp_from_parsed_curl(
            parsed=parsed,
            service_name=service_name,
            category=category,
            sanitize_name=self.sanitize_name,
        )

    async def _convert_with_llm(
        self,
        source: str,
        source_type: SourceType,
        service_name: str | None,
        category: str | None,
    ) -> ConversionResult:
        """LLM을 사용한 변환"""
        try:
            # LLM Provider 가져오기
            from kait_os_main.core.llm_direct import get_llm_provider

            provider = get_llm_provider(
                provider=self.llm_provider,
                model=self.llm_model,
            )

            # 프롬프트 구성
            prompt = CONVERSION_PROMPT.format(source=source)

            if service_name:
                prompt += f"\n\nService name hint: {service_name}"
            if category:
                prompt += f"\nCategory hint: {category}"

            # LLM 호출
            messages = [{"role": "user", "content": prompt}]
            response = await provider.ainvoke(
                messages=messages,
                temperature=self.temperature,
            )

            # 응답 파싱
            response_text = response.get("content", "")

            # JSON 추출
            json_match = re.search(r"\{[\s\S]*\}", response_text)
            if not json_match:
                return ConversionResult(
                    success=False, source_type=source_type, errors=["LLM did not return valid JSON"]
                )

            manual = json.loads(json_match.group())

            # 유효성 검사
            errors = self.validate_utcp(manual)
            if errors:
                return ConversionResult(
                    success=False,
                    source_type=source_type,
                    utcp_manual=manual,  # 참고용 반환
                    errors=errors,
                )

            # 환경변수 추출
            env_keys = set(manual.get("env_keys", []))
            env_keys.update(self.extract_env_keys(json.dumps(manual)))

            manual["env_keys"] = sorted(env_keys)

            return ConversionResult(
                success=True,
                utcp_manual=manual,
                source_type=source_type,
                detected_env_keys=manual["env_keys"],
            )

        except ImportError:
            return ConversionResult(
                success=False,
                source_type=source_type,
                errors=["LLM provider not available. Install required dependencies."],
            )
        except json.JSONDecodeError as e:
            return ConversionResult(
                success=False, source_type=source_type, errors=[f"Failed to parse LLM response as JSON: {e}"]
            )
        except Exception as e:
            logger.exception("LLM conversion failed")
            return ConversionResult(success=False, source_type=source_type, errors=[f"LLM conversion failed: {e}"])

    async def convert_from_url(
        self,
        url: str,
        service_name: str | None = None,
    ) -> ConversionResult:
        """
        URL에서 API 문서를 가져와 변환

        Args:
            url: OpenAPI 스펙 URL (JSON/YAML)
            service_name: 서비스 이름 힌트

        Returns:
            ConversionResult: 변환 결과
        """
        try:
            import aiohttp

            async with aiohttp.ClientSession() as session:
                async with session.get(url) as response:
                    if response.status != 200:
                        return ConversionResult(success=False, errors=[f"Failed to fetch URL: HTTP {response.status}"])

                    content = await response.text()

            return await self.convert(content, service_name=service_name)

        except ImportError:
            return ConversionResult(success=False, errors=["aiohttp required for URL fetching"])
        except Exception as e:
            return ConversionResult(success=False, errors=[f"Failed to fetch URL: {e}"])
