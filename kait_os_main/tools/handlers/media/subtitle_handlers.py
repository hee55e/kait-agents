from __future__ import annotations

import re
from typing import Dict, Any, List

def _error(code: str, message: str) -> Dict[str, Any]:
    return {"success": False, "error": {"code": code, "message": message}}


def subtitle_parser(params: Dict[str, Any], context: Dict[str, Any] = None) -> Dict[str, Any]:
    """Parse SRT subtitle file into chunks"""
    content = params.get('file_content', '')
    chunk_size = params.get('chunk_size', 10)
    if type(chunk_size) is not int or not 1 <= chunk_size <= 50:
        return _error("invalid_chunk_size", "chunk_size must be an integer from 1 to 50")
    if not isinstance(content, str):
        return _error("invalid_content", "file_content must be a string")

    # SRT 정규식: ID, 타임코드, 텍스트 (개행 포함)
    pattern = r'(\d+)\s*\r?\n([\d:,]+ --> [\d:,]+)\s*\r?\n((?:.*(?:\r?\n(?!\d+\s*\r?\n[\d:,]+ -->))?)+)'
    matches = re.findall(pattern, content, re.MULTILINE)

    if not matches:
        return {
            'success': False,
            'error': {'code': 'invalid_srt', 'message': 'No valid SRT subtitles found in content'},
            'total_chunks': 0,
            'total_subtitles': 0,
            'chunks': []
        }

    # 청크로 분할
    chunks = []
    for i in range(0, len(matches), chunk_size):
        batch = matches[i:i+chunk_size]
        chunks.append({
            'chunk_id': i // chunk_size,
            'start_index': i,
            'end_index': min(i + chunk_size, len(matches)),
            'subtitles': [
                {
                    'id': int(m[0]),
                    'timecode': m[1],
                    'text': m[2].strip()
                }
                for m in batch
            ]
        })

    # Context의 run_cache에 직접 저장 (그래프 전역 상태)
    if context and 'run_cache' in context:
        context['run_cache']['subtitle_chunks'] = chunks
        context['run_cache']['current_chunk_index'] = 0
        context['run_cache']['translated_chunks'] = []
        context['run_cache']['total_subtitles'] = len(matches)

    # 출력에도 chunks 포함 (노드 출력으로 직접 참조 가능)
    return {
        'success': True,
        'total_chunks': len(chunks),
        'total_subtitles': len(matches),
        'chunk_size': chunk_size,
        'chunks': chunks
    }

def subtitle_chunk_manager(params: Dict[str, Any], context: Dict[str, Any] = None) -> Dict[str, Any]:
    """Manage subtitle chunk state (stateless version - uses parameters)"""
    action = params.get('action')

    if action == 'get_next':
        # 파라미터로 청크 데이터와 인덱스를 받음
        chunks = params.get('chunks', [])
        current_index = params.get('current_index', 0)
        if type(current_index) is not int or current_index < 0:
            return _error("invalid_current_index", "current_index must be a non-negative integer")
        if not isinstance(chunks, list):
            return _error("invalid_chunks", "chunks must be a list")

        if not chunks or current_index >= len(chunks):
            return {
                'has_more': False,
                'current_index': current_index,
                'progress': f"{len(chunks)}/{len(chunks)}",
                'completion_rate': 1.0
            }

        current_chunk = chunks[current_index]
        next_index = current_index + 1

        return {
            'has_more': next_index < len(chunks),
            'chunk': current_chunk,
            'current_index': next_index,
            'progress': f"{next_index}/{len(chunks)}",
            'completion_rate': next_index / max(len(chunks), 1)
        }

    elif action == 'store':
        # 번역 저장 (현재 저장 목록에 추가)
        translated_text = params.get('translated_text', '')
        chunk_id = params.get('chunk_id', 0)
        translations = params.get('translations', [])

        if type(chunk_id) is not int or chunk_id < 0:
            return _error("invalid_chunk_id", "chunk_id must be a non-negative integer")
        if not isinstance(translations, list):
            return _error("invalid_translations", "translations must be a list")
        # Retrying a chunk replaces its prior translation, without mutating input.
        new_translations = [item for item in translations if not isinstance(item, dict) or item.get('chunk_id') != chunk_id] + [{
            'chunk_id': chunk_id,
            'translated': translated_text
        }]

        return {
            'success': True,
            'translations': new_translations,
            'stored_count': len(new_translations)
        }

    elif action == 'check_complete':
        chunks = params.get('chunks', [])
        translations = params.get('translations', [])

        if not isinstance(chunks, list) or not isinstance(translations, list):
            return _error("invalid_chunks", "chunks and translations must be lists")
        required_values = [item.get('chunk_id', index) if isinstance(item, dict) else index for index, item in enumerate(chunks)]
        translated_values = [item.get('chunk_id', index) if isinstance(item, dict) else index for index, item in enumerate(translations)]
        if any(type(value) is not int or value < 0 for value in required_values + translated_values):
            return _error("invalid_chunk_id", "chunk_id must be a non-negative integer")
        required_ids = set(required_values)
        translated_ids = set(translated_values)
        completed = len(required_ids & translated_ids)
        return {
            'is_complete': required_ids <= translated_ids,
            'translated_count': completed,
            'total_count': len(required_ids),
            'completion_rate': completed / len(required_ids) if required_ids else 1.0
        }

    return _error("invalid_action", "Use get_next, store, or check_complete")

def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default

def _normalize_chunks(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, dict):
        if isinstance(raw.get('chunks'), list):
            raw = raw.get('chunks')
        elif isinstance(raw.get('subtitles'), list):
            raw = [raw]
        else:
            return []

    if not isinstance(raw, list):
        return []

    normalized: List[Dict[str, Any]] = []
    for idx, chunk in enumerate(raw):
        if isinstance(chunk, dict) and isinstance(chunk.get('subtitles'), list):
            chunk_id = _to_int(chunk.get('chunk_id', idx), idx)
            subtitles: List[Dict[str, Any]] = []
            for s_idx, sub in enumerate(chunk.get('subtitles') or []):
                if isinstance(sub, dict):
                    subtitles.append({
                        'id': _to_int(sub.get('id', s_idx + 1), s_idx + 1),
                        'timecode': str(sub.get('timecode', '')).strip(),
                        'text': str(sub.get('text', '')).strip(),
                    })
                else:
                    subtitles.append({'id': s_idx + 1, 'timecode': '', 'text': str(sub).strip()})
            normalized.append({'chunk_id': chunk_id, 'subtitles': subtitles})
            continue

        if isinstance(chunk, dict) and 'timecode' in chunk:
            normalized.append({
                'chunk_id': idx,
                'subtitles': [{
                    'id': _to_int(chunk.get('id', idx + 1), idx + 1),
                    'timecode': str(chunk.get('timecode', '')).strip(),
                    'text': str(chunk.get('text', '')).strip(),
                }],
            })

    return normalized

def _normalize_translations(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, dict):
        if isinstance(raw.get('translations'), list):
            raw = raw.get('translations')
        elif isinstance(raw.get('translated_chunks'), list):
            raw = raw.get('translated_chunks')
        elif raw.get('translated') is not None or raw.get('text') is not None or raw.get('translation') is not None:
            raw = [raw]
        else:
            return []

    if isinstance(raw, str):
        return [{'chunk_id': 0, 'translated': raw}]

    if not isinstance(raw, list):
        return []

    normalized: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            normalized.append({'chunk_id': idx, 'translated': item})
            continue

        if isinstance(item, dict):
            translated = item.get('translated')
            if translated is None:
                translated = item.get('text')
            if translated is None:
                translated = item.get('translation')
            if translated is None:
                continue
            normalized.append({
                'chunk_id': _to_int(item.get('chunk_id', idx), idx),
                'translated': str(translated),
            })

    return normalized

def subtitle_reassembler(params: Dict[str, Any], context: Dict[str, Any] = None) -> Dict[str, Any]:
    """Reassemble translated chunks into SRT file with tolerant input normalization."""
    run_cache = context.get('run_cache', {}) if context else {}
    warnings: List[str] = []

    raw_chunks_param = params.get('chunks')
    raw_chunks_cache = run_cache.get('subtitle_chunks', [])
    original_chunks = _normalize_chunks(raw_chunks_param)

    if not original_chunks:
        original_chunks = _normalize_chunks(raw_chunks_cache)
        if raw_chunks_param not in (None, [], '') and original_chunks:
            warnings.append('Invalid params.chunks structure. Fallback to run_cache.subtitle_chunks.')

    if not original_chunks:
        return {
            'success': False,
            'error': {'code': 'invalid_chunks', 'message': 'No valid subtitle chunks found (params.chunks or run_cache.subtitle_chunks).'},
            'file_content': '',
            'received_chunks_type': type(raw_chunks_param).__name__,
        }

    raw_trans_param = params.get('translations')
    raw_trans_cache = run_cache.get('translated_chunks', [])
    translated_chunks = _normalize_translations(raw_trans_param)

    if not translated_chunks:
        translated_chunks = _normalize_translations(raw_trans_cache)
        if raw_trans_param not in (None, [], '') and translated_chunks:
            warnings.append('Invalid params.translations structure. Fallback to run_cache.translated_chunks.')

    if not translated_chunks:
        return {
            'success': False,
            'error': {'code': 'invalid_translations', 'message': 'No valid translated chunks found (params.translations or run_cache.translated_chunks).'},
            'file_content': '',
            'received_translations_type': type(raw_trans_param).__name__,
        }

    translated_map = {
        _to_int(item.get('chunk_id', idx), idx): str(item.get('translated', ''))
        for idx, item in enumerate(translated_chunks)
        if isinstance(item, dict)
    }

    output_lines: List[str] = []
    subtitle_counter = 1

    for chunk in original_chunks:
        chunk_id = _to_int(chunk.get('chunk_id', 0), 0)
        subtitles = chunk.get('subtitles') or []
        if not isinstance(subtitles, list):
            subtitles = [subtitles]

        translated_text = translated_map.get(chunk_id)
        if translated_text is None:
            translations = [
                str(sub.get('text', '')).strip() if isinstance(sub, dict) else str(sub).strip()
                for sub in subtitles
            ]
            warnings.append(f'Chunk {chunk_id}: translation missing, using original')
        else:
            translations = [t.strip() for t in str(translated_text).split('|||')]

        if len(translations) < len(subtitles):
            missing = len(subtitles) - len(translations)
            for i in range(len(translations), len(subtitles)):
                source = subtitles[i]
                source_text = str(source.get('text', '')).strip() if isinstance(source, dict) else str(source).strip()
                translations.append(source_text)
            warnings.append(f'Chunk {chunk_id}: {missing} translations missing, filled with original')
        elif len(translations) > len(subtitles):
            extra = len(translations) - len(subtitles)
            warnings.append(f'Chunk {chunk_id}: {extra} extra translations ignored')
            translations = translations[:len(subtitles)]

        for i, sub in enumerate(subtitles):
            if isinstance(sub, dict):
                timecode = str(sub.get('timecode', '')).strip()
                source_text = str(sub.get('text', '')).strip()
            else:
                timecode = ''
                source_text = str(sub).strip()

            if not timecode:
                warnings.append(f'Chunk {chunk_id} subtitle {i}: missing timecode, skipped')
                continue

            text = translations[i] if i < len(translations) and translations[i] else source_text
            output_lines.append(str(subtitle_counter))
            output_lines.append(timecode)
            output_lines.append(text)
            output_lines.append('')
            subtitle_counter += 1

    if not output_lines:
        return {
            'success': False,
            'error': {'code': 'missing_timecodes', 'message': 'No valid subtitle entries to write (all entries missing timecode).'},
            'file_content': '',
            'warnings': warnings,
        }

    result = {
        'success': True,
        'file_content': '\n'.join(output_lines),
        'subtitle_count': subtitle_counter - 1,
        'total_chunks': len(original_chunks),
        'translated_chunks': len(translated_chunks),
    }

    if warnings:
        result['warnings'] = warnings

    return result

