"""Single-request OpenAI adapter for explicitly provisioned project credentials."""

import asyncio
import json
import os
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx

from kait_os_main.services.system.project_spend import BoundedProjectCall

_ENDPOINT = 'https://api.openai.com/v1/chat/completions'
_MAX_OUTPUT = 256
_MAX_RESPONSE_BYTES = 65536
_SNAPSHOT = re.compile(r'[a-z0-9][a-z0-9.-]{1,80}-20[0-9]{2}-[0-9]{2}-[0-9]{2}', re.ASCII)


class ProjectProviderError(Exception):
    """Sanitized provider transport/response failure."""


def resolve_openai_call(project_id: UUID, graph: dict, input_text: str) -> BoundedProjectCall | None:
    """No shared/personal credential or public model/price override is supported.

    Trusted operator settings are bound to one project. The verified rate card
    must include a provider-enforced input window and expire within seven days.
    Reserve the entire input window rather than guessing chat framing overhead.
    """
    if graph != {'kind': 'paid_text_pipeline'} or os.environ.get('KAIT_PROJECT_PAID_RUNS') != '1':
        return None
    if len(input_text) > 4096 or not input_text.strip():
        return None
    env = f'KAIT_PROJECT_OPENAI_{project_id.hex.upper()}_'
    secret = os.environ.get(env + 'API_KEY', '')
    provider_project = os.environ.get(env + 'PROJECT', '')
    model = os.environ.get(env + 'MODEL', '')
    if (not re.fullmatch(r'sk-proj-[A-Za-z0-9_-]{16,256}', secret)
            or not re.fullmatch(r'proj_[A-Za-z0-9_-]{6,128}', provider_project) or not _SNAPSHOT.fullmatch(model)):
        return None
    try:
        expiry = datetime.fromisoformat(os.environ.get(env + 'RATE_EXPIRES_AT', ''))
        now = datetime.now(UTC)
        if expiry.tzinfo is None or not now < expiry <= now + timedelta(days=7):
            return None
        window = int(os.environ.get(env + 'INPUT_WINDOW_TOKENS', ''))
        input_price = int(os.environ.get(env + 'INPUT_MICROUSD_PER_MTOK', ''))
        output_price = int(os.environ.get(env + 'OUTPUT_MICROUSD_PER_MTOK', ''))
        if not 4096 <= window <= 10_000_000 or not all(0 < x <= 1_000_000_000 for x in (input_price, output_price)):
            return None
    except (ValueError, OverflowError):
        return None
    hold = (window * input_price + _MAX_OUTPUT * output_price + 999999) // 1000000

    async def invoke(text: str) -> str:
        payload = {'model': model, 'messages': [{'role': 'user', 'content': text}], 'n': 1,
                   'max_completion_tokens': _MAX_OUTPUT, 'service_tier': 'default', 'store': False, 'stream': False}
        failure = False
        try:
            async with asyncio.timeout(25):
                async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=20,
                                             transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False)) as client:
                    async with client.stream('POST', _ENDPOINT, json=payload, headers={
                        'Authorization': f'Bearer {secret}', 'OpenAI-Project': provider_project,
                    }) as response:
                        if response.status_code != 200:
                            raise ProjectProviderError('Provider rejected request')
                        data = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(data) + len(chunk) > _MAX_RESPONSE_BYTES:
                                raise ProjectProviderError('Provider response exceeded limit')
                            data.extend(chunk)
                        body = json.loads(data)
                        result = body['choices'][0]['message']['content']
                        if not isinstance(result, str) or body.get('model') != model:
                            raise ProjectProviderError('Unexpected provider response')
                        return result
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            failure = True
        if failure:
            raise ProjectProviderError('Provider request failed')
        raise ProjectProviderError('Provider request produced no result')

    return BoundedProjectCall(project_id, hold, invoke)
