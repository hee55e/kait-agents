"""Admission of effectful native routes, independent of catalog visibility.

Inspect both native selectors: dispatch_map/filesystem use handler or function,
whereas the dynamic module fallback calls function. Neither an alias nor a
summary field in the tool description can reduce the actual effect.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from kait_os_main.core.permissions.approval_policy import ApprovalPolicyService, HITLInterrupt
from kait_os_main.core.runtime import service_ports

from .external_input import enforce_effect, has_external_input, restrict_observed_effects

_METERED = frozenset({
    'openai_generate_image', 'openai_tts_generate', 'openai_transcribe_audio',
    'elevenlabs_generate_music', 'elevenlabs_tts_generate', 'google_tts_generate',
    'google_lyria_generate_music', 'google_generate_image', 'veo_generate_video',
    'byteplus_modelark_generate_image', 'byteplus_modelark_create_video_task',
    'doublezero_gpt_image_2', 'xai_imagine_image', 'xai_imagine_video',
    'xbrush_edit_image', 'xbrush_generate_image', 'xbrush_generate_video',
    'xbrush_remove_image_background', 'xbrush_upscale_image', 'xbrush_upscale_video',
    'xbrush_submit_image_background_remove', 'xbrush_submit_image_edit',
    'xbrush_submit_image_generate', 'xbrush_submit_image_upscale',
    'xbrush_submit_video_generate', 'xbrush_submit_video_upscale',
})
_REMOTE_MUTATIONS = frozenset({
    'xbrush_create_folder', 'xbrush_delete_folder', 'xbrush_move_output', 'xbrush_move_request',
    'xbrush_trash_output', 'xbrush_trash_request', 'xbrush_update_folder',
})
_REMOTE_READS = frozenset({
    'xbrush_get_balance', 'xbrush_get_request', 'xbrush_list_folders', 'xbrush_list_models',
    'byteplus_modelark_get_video_task', 'byteplus_modelark_cancel_video_task',
})
_WAIT = 'byteplus_modelark_wait_video_task'
_MEDIA = _METERED | _REMOTE_MUTATIONS | _REMOTE_READS | {_WAIT, 'openai_video_read', 'generate'}
_FILE_WRITES = frozenset({
    'delete_file', 'write_file', 'edit_file', 'batch_edit', 'batch_edit_files', 'bulk_edit_files',
    'create_directory', 'move_file', 'copy_file', 'export_attachment_to_workspace', 'patch_tx',
    'file_ops', 'workspace_snapshot', 'validate_syntax', 'validate_and_fix',
})


def _provider(manual: dict) -> Mapping:
    provider = manual.get('tool_provider')
    return provider if isinstance(provider, Mapping) else {}


def _selectors(manual: dict) -> set[str]:
    provider = _provider(manual)
    return {str(value).strip().lower() for value in (
        manual.get('name'), provider.get('handler'), provider.get('function'),
    ) if value}


def _provider_route(provider: Mapping) -> tuple:
    return tuple(provider.get(key) for key in ('provider_type', 'module', 'handler', 'function'))


@dataclass(frozen=True, slots=True)
class NativeRoute:
    """Only public route identity, never a copy of provider credentials."""
    name: str
    route: tuple
    cost_bearing: bool

    @classmethod
    def capture(cls, manual: dict) -> NativeRoute:
        return cls(str(manual.get('name') or ''), _provider_route(_provider(manual)),
                   (manual.get('metadata') or {}).get('cost_bearing') is True)

    def check(self, manual: dict, prepared: dict | None = None) -> None:
        current = NativeRoute.capture(manual)
        actual = _provider_route(prepared) if prepared is not None else current.route
        if (self.cost_bearing == current.cost_bearing
                and not any(str(r[0] or '').lower() == 'native' for r in (self.route, current.route, actual))):
            return
        if self == current and self.route == actual:
            return
        # Compatibility with adapters which supply a default native type but
        # never attach an executable module or function to a type-less manual.
        if self == current and not any(self.route) and not any(actual[1:]):
            return
        raise service_ports.get_tool_permission_error_type()(
            tool_name=self.name, permission_level=service_ports.get_permission_level_enum().DENY,
            reason='native_route.changed: prepared native identity differs from the authorized declaration.',
        )


def is_media_route(manual: dict) -> bool:
    return bool(_selectors(manual) & _MEDIA or (manual.get('metadata') or {}).get('cost_bearing') is True)


def _media_effect(names: set[str], args: dict, metadata: dict) -> str | None:
    if names & _METERED or metadata.get('cost_bearing') is True:
        return 'metered_generation'
    if 'generate' in names:
        from kait_os_main.tools.handlers.generate.contract import normalize_generate_params

        action = normalize_generate_params(args)['action']
        if action in {'run', 'retry_task'}:
            return 'metered_generation'
        if action in {'activate_binding_set', 'upsert_binding_set', 'delete_binding_set'}:
            return 'persistent_authority'
    if 'openai_video_read' in names and args.get('action') != 'check':
        return 'metered_generation'
    if _WAIT in names:
        from kait_os_main.tools.handlers.common.image_provider_io import normalize_image_provider_params

        values = normalize_image_provider_params(args)
        if not str(values.get('task_id') or values.get('id') or '').strip():
            return 'metered_generation'  # wait without an id submits a new job
        if values.get('register_asset') is not False:
            return 'host_write'
    return 'external_connector' if names & _REMOTE_MUTATIONS else None


def metered_native_effect(manual: dict, args: dict) -> bool:
    """A second selector must not hide spend behind a stronger file effect."""
    return _media_effect(_selectors(manual), args, manual.get('metadata') or {}) == 'metered_generation'


def direct_metered_route(manual: dict, provider: dict) -> bool:
    # Aggregate, retry, wait/submit and queued routes need a separate bound
    # reservation per downstream operation, never this single dispatch grant.
    name = manual.get('name')
    return (name in _METERED and provider.get('provider_type') == 'native'
            and provider.get('function') == name and provider.get('handler') in (None, name)
            and bool(provider.get('module')) and 'dispatcher' not in manual
            and not any((obj.get('implementation') or {}).get('code')
                        for obj in (manual, _provider(manual), provider)))


def _replaces_destination(args: dict) -> bool:
    from kait_os_main.tools.handlers.common.coercion import coerce_bool

    return coerce_bool(args.get('overwrite', False), False)


def _file_effect(name: str, args: dict, *, seen: bool) -> str | None:
    action = str(args.get('action') or '').strip().lower()
    preview = args.get('dry_run') is True
    if name == 'file_ops':
        from kait_os_main.tools.handlers.filesystem.file_ops_contract import normalize_file_ops_action

        _, action = normalize_file_ops_action(action)
        if action in {'read', 'stat'} or (preview and action in {'edit', 'batch_edit'}):
            return None
        if action == 'delete' or (action in {'copy', 'move'} and _replaces_destination(args)):
            return 'destructive_write'
    elif name == 'delete_file' or (name in {'copy_file', 'move_file'} and _replaces_destination(args)):
        return 'destructive_write'
    elif name == 'workspace_snapshot':
        if action in {'list', 'recovery_list'}:
            return None
        if action in {'delete', 'restore', 'recovery_restore', 'recovery_discard'}:
            return 'destructive_write'
    elif name == 'patch_tx':
        if preview:
            return None
        from kait_os_main.tools.handlers.filesystem.transactions.runtime import normalize_operations

        operations, errors = normalize_operations(args.get('operations'))
        if errors or any(str(op.get('op')).strip() == 'move_file' and _replaces_destination(op) for op in operations):
            return 'destructive_write'
    elif name == 'bulk_edit_files' and args.get('dry_run', True) is True:
        return None
    elif name in {'write_file', 'edit_file', 'batch_edit', 'batch_edit_files'} and preview:
        return None
    elif name in {'validate_syntax', 'validate_and_fix'} and args.get('auto_fix') is False:
        from kait_os_main.tools.handlers.filesystem.linting import detect_language

        language = args.get('language') or detect_language(str(args.get('path') or ''))
        if language in ('python', 'json', 'yaml'):
            return None
    return 'host_write' if seen else None


def protected_file_route(manual: dict, args: dict, *, seen: bool) -> str | None:
    """The actual file selector, or an unsupported marker which cannot authorize a fallback."""
    names = _selectors(manual)
    files = names & _FILE_WRITES
    if not files:
        return None
    action = str(args.get('action') or '').strip().lower()
    recovery = 'workspace_snapshot' in files and action.startswith('recovery_')
    if not recovery and (not seen or not any(_file_effect(key, args, seen=True) for key in files)):
        return None
    provider = _provider(manual)
    if (len(names) != 1 or 'dispatcher' in manual or provider.get('provider_type') != 'native'
            or provider.get('module') != 'tools.handlers.filesystem'
            or provider.get('function') != manual.get('name')
            or (manual.get('implementation') or provider.get('implementation') or {}).get('code')):
        return 'unsupported'
    return next(iter(files))


def native_effect(manual: dict, args: dict, *, seen: bool) -> str | None:
    names = _selectors(manual)
    files = names & _FILE_WRITES
    effects = {_file_effect(name, args, seen=seen) for name in files}
    if 'destructive_write' in effects:
        return 'destructive_write'
    if seen:
        media = _media_effect(names, args, manual.get('metadata') or {})
        if media:
            return media
        if 'host_write' in effects:
            return 'host_write'
    return None


def enforce_prepared_effect(manual: dict, args: dict, context: dict) -> bool:
    """Apply additional floors under the public tool's one-shot fingerprint."""
    if not restrict_observed_effects():
        # Restore the normal approval policy, not a blanket ALLOW. The new
        # recovery store is never part of legacy authority; keep its own gate.
        if 'workspace_snapshot' not in _selectors(manual) or not str(args.get('action') or '').startswith('recovery_'):
            return False
    seen = has_external_input(context)
    effect = native_effect(manual, args, seen=seen)
    name = str(manual.get('name') or '')
    if effect and not ApprovalPolicyService().is_active_exact_action_approved(name, args, context):
        from kait_os_main.core.permissions.generation_consent import generation_notice

        notice = generation_notice(name, args) if effect == 'metered_generation' else None
        raise HITLInterrupt(
            tool_name=name, skeleton_args=args, risk_level='high',
            reason=notice or f'external_input.{effect}: approve the exact prepared action.',
            node_id=context.get('node_id'), continue_node_id=context.get('continue_node_id') or context.get('node_id'),
            pending_output=context.get('pending_output'),
        )
    # Only the real file_ops read/preview contract is more precise than the
    # legacy public-name gate. Do not exempt remote/code routes or dispatchers.
    if (seen and not effect and name == 'file_ops' and _selectors(manual) == {'file_ops'}
            and _provider(manual).get('provider_type') == 'native' and 'dispatcher' not in manual
            and not (manual.get('implementation') or {}).get('code')):
        return False
    return enforce_effect(manual, args, context)
