"""OpenAI voice transforms: no request credentials, endpoint overrides or OAuth fallbacks."""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from kait_os_main.core.generate_direct.credential_requirements import encrypted_owner, take_dependency_key
from kait_os_main.core.tts_direct.providers.openai_realtime.provider import (
    DEFAULT_MODEL, DEFAULT_VOICE, MAX_SCRIPT_CHARS, SUPPORTED_VOICES, synthesize_wav,
)
from kait_os_main.tools.handlers.common.handler_io import tool_error, tool_success

from .transcription import MODEL, OpenAISpeechTranscriptionError, transcribe_audio

logger = logging.getLogger(__name__)


async def _audio_result(ctx: dict[str, Any], uid: UUID, wav: bytes) -> dict[str, Any]:
    from kait_os_main.modules.audio_manager.services.storage import StorageService

    def optional_id(name: str) -> str | None:
        return str(ctx[name]) if ctx.get(name) else None

    saved = await StorageService().save_audio_bytes(
        audio_bytes=wav, source='openai_tts', title='OpenAI · AI-generated speech',
        model=DEFAULT_MODEL, mime_type='audio/wav', user_id=str(uid),
        owner_ai_instance_id=optional_id('ai_instance_id'), created_by_ai_instance_id=optional_id('ai_instance_id'),
        session_id=optional_id('session_id'), source_execution_id=optional_id('execution_id'),
    )
    if not saved.get('success') or not saved.get('url') or not saved.get('audio_id'):
        return tool_error('openai_tts_generate', 'audio_storage_failed',
                          'Speech could not be saved; synthesis may already have been billed.', status_code=500)
    return tool_success('openai_tts_generate', {
        'model': DEFAULT_MODEL, 'audio_id': saved['audio_id'], 'audio_url': saved['url'], 'mime_type': 'audio/wav',
    }, summary='AI-generated speech (WAV)', warnings=['AI-generated voice. Disclose this to listeners.'])


async def _run(action: str, params: dict[str, Any] | None, context: dict[str, Any] | None) -> dict[str, Any]:
    ctx, args = dict(context or {}), dict(params or {})
    uid = encrypted_owner(ctx)
    if uid is None:
        return tool_error(action, 'owner_context_required', 'A single authenticated user is required.', status_code=403)
    is_tts = action == 'openai_tts_generate'
    model = DEFAULT_MODEL if is_tts else MODEL
    allowed = {'model', 'prompt', 'voice', 'instructions'} if is_tts else {'model', 'source', 'language'}
    if args.keys() - allowed or args.get('model', model) != model:
        return tool_error(action, 'invalid_configuration', 'Use only supported speech settings. Store your key in KAIT.')
    if is_tts:
        script, voice, style = args.get('prompt'), args.get('voice', DEFAULT_VOICE), args.get('instructions', '')
        if not isinstance(script, str) or not script.strip() or len(script) > MAX_SCRIPT_CHARS:
            return tool_error(action, 'invalid_source_shape', 'Provide a non-empty script of up to 8000 characters.')
        if voice not in SUPPORTED_VOICES or not isinstance(style, str) or len(style) > 1000:
            return tool_error(action, 'invalid_configuration', 'Check voice and delivery instructions.')
    try:
        key = take_dependency_key(uid, action)
        if not isinstance(key, str) or not key.strip():
            return tool_error(action, 'required_env_missing', 'Save OPENAI_API_KEY for this KAIT account first.', status_code=401)
        if is_tts:
            wav = await synthesize_wav(api_key=key, text=script, voice=voice, instructions=style)
            return await _audio_result(ctx, uid, wav)
        result = await transcribe_audio(api_key=key, source=args.get('source'), context={**ctx, 'user_id': uid},
                                        language=args.get('language', ''))
        return tool_success(action, result, summary='Audio transcribed' if result['text'] else 'No speech detected')
    except OpenAISpeechTranscriptionError as exc:
        return tool_error(action, exc.error_code, str(exc), status_code=exc.status_code)
    except TimeoutError:
        return tool_error(action, 'speech_timeout', 'No completed speech result before timeout.', status_code=504)
    except Exception as exc:
        # Never log upstream text or raw request/response content.
        logger.warning('Speech operation failed (%s, %s)', action, type(exc).__name__)
        return tool_error(action, 'speech_failed', 'No completed result. Check project access and quota before retrying.', status_code=502)


async def openai_tts_generate(params=None, context=None):
    return await _run('openai_tts_generate', params, context)


async def openai_transcribe_audio(params=None, context=None):
    return await _run('openai_transcribe_audio', params, context)
