"""Compact runtime freshness fingerprints for browser service code.

These helpers intentionally report the code loaded in the current Python
process, not only the bytes currently present on disk.  That distinction lets
live browser smoke tests tell stale-runtime evidence apart from code/test
evidence without adding public tool input knobs.
"""

from __future__ import annotations

import hashlib
from types import CodeType, FunctionType, ModuleType
from typing import Any, Callable, Protocol


class _Hasher(Protocol):
    def update(self, data: bytes, /) -> None: ...


def _stable_code_constant(value: Any) -> Any:
    if isinstance(value, CodeType):
        return {
            "co_code": value.co_code.hex(),
            "co_consts": tuple(_stable_code_constant(item) for item in value.co_consts),
            "co_names": tuple(value.co_names),
            "co_varnames": tuple(value.co_varnames),
        }
    if isinstance(value, (tuple, list)):
        return tuple(_stable_code_constant(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return {
            "__kind__": type(value).__name__,
            "items": tuple(sorted((_stable_code_constant(item) for item in value), key=repr)),
        }
    if isinstance(value, dict):
        return {
            "__kind__": "dict",
            "items": tuple(
                sorted(
                    ((_stable_code_constant(key), _stable_code_constant(item)) for key, item in value.items()),
                    key=repr,
                )
            ),
        }
    if isinstance(value, (str, int, float, bool, bytes, type(None))):
        return value.hex() if isinstance(value, bytes) else value
    return repr(value)


def _digest_code_object(code: CodeType, hasher: Any) -> None:
    hasher.update(code.co_code)
    hasher.update(repr(_stable_code_constant(code.co_consts)).encode("utf-8", errors="replace"))
    hasher.update(repr(code.co_names).encode("utf-8", errors="replace"))
    hasher.update(repr(code.co_varnames).encode("utf-8", errors="replace"))


def _digest_callable(fn: Callable[..., Any], hasher: Any) -> None:
    code = getattr(fn, "__code__", None)
    if isinstance(code, CodeType):
        hasher.update(str(getattr(fn, "__module__", "")).encode("utf-8", errors="replace"))
        hasher.update(str(getattr(fn, "__qualname__", "")).encode("utf-8", errors="replace"))
        _digest_code_object(code, hasher)


def _digest_class_methods(cls: type[Any], hasher: Any, method_names: tuple[str, ...]) -> None:
    hasher.update(str(getattr(cls, "__module__", "")).encode("utf-8", errors="replace"))
    hasher.update(str(getattr(cls, "__qualname__", "")).encode("utf-8", errors="replace"))
    for method_name in method_names:
        member = cls.__dict__.get(method_name)
        if isinstance(member, (staticmethod, classmethod)):
            member = member.__func__
        if isinstance(member, FunctionType):
            _digest_callable(member, hasher)


def _digest_browser_evaluate_owner(hasher: _Hasher, modules: tuple[ModuleType, ...], scanner: type[object]) -> None:
    """Digest the evaluate owner: module functions, scanner methods, tables and wrapper text."""

    for module in modules:
        for name in sorted(vars(module)):
            member = vars(module)[name]
            if isinstance(member, FunctionType) and getattr(member, "__module__", None) == module.__name__:
                _digest_callable(member, hasher)
    _digest_class_methods(scanner, hasher, tuple(sorted(name for name, value in vars(scanner).items() if isinstance(value, FunctionType))))


def browser_runtime_fingerprint() -> dict[str, str]:
    """Return a compact fingerprint of loaded browser runtime action code."""

    from kait_os_main.services.browser.authority import BrowserAuthorityService, BrowserSessionScopeMismatch
    from kait_os_main.services.browser.asset_capture import build_asset_point_probe_script
    from kait_os_main.services.browser.interaction import target_coordinates_are_suspect
    from kait_os_main.services.browser.runtime_scripts import build_browser_evaluate_script, build_browser_page_scroll_script
    from kait_os_main.services.browser import evaluate_scanner, evaluate_script, evaluate_source
    from kait_os_main.core.common import tool_result_literal_values, tool_result_presentation
    from kait_os_main.services.browser.navigation_guard import (
        assert_browser_navigation_allowed,
        assert_browser_navigation_final_url_allowed,
        evaluate_browser_navigation_route_request,
    )
    from kait_os_main.services.browser.observed_state import (
        append_browser_observed_event,
        compact_browser_observed_state,
        normalize_browser_observed_state,
    )
    from kait_os_main.services.browser.runtime_adapters.browser_use import BrowserUseRuntimeAdapter
    from kait_os_main.services.browser.runtime_adapters import browser_use_navigation_guard
    from kait_os_main.services.browser.runtime_adapters import browser_use_action_settle
    from kait_os_main.services.browser import form_controls
    from kait_os_main.services.browser.snapshot.dom import build_browser_viewport_metrics_script, build_find_browser_targets_script
    from kait_os_main.services.browser.runtime_artifacts import (
        _materialize_browser_screenshot_region_pixels,
        materialize_browser_screenshot_region,
    )
    from kait_os_main.services.browser.runtime_adapters.browser_use_features import BrowserUseFeatures
    from kait_os_main.services.browser.runtime_adapters import browser_use_emulation
    from kait_os_main.contracts.browser import emulation as emulation_contract
    from kait_os_main.services.browser.video_recording import BrowserVideoRecorder
    from kait_os_main.core.viewport.slots.chromium_browser.session import ChromiumBrowserViewportSession
    from kait_os_main.core.viewport.slots.chromium_browser.controller import ChromiumBrowserController, ChromiumBrowserControllerRegistry
    from kait_os_main.services.browser.runtime_adapters.remote_browser_use import (
        RemoteBrowserUseRuntimeAdapter,
        RemoteChromiumRuntimeAdapter,
        _RemoteReadTargetScope,
        _build_remote_browser_use_evaluate_execution_request,
        _normalize_legacy_noneditable_printable_key_result,
    )
    from kait_os_main.services.browser.runtime_adapters.chromium_attached import (
        CHROMIUM_ATTACHED_UNSUPPORTED_ACTION_KINDS,
        ChromiumAttachedBrowserRuntimeAdapter,
    )
    from kait_os_main.services.browser.runtime_adapters import (
        browser_use_chooser_guard,
        browser_use_file_chooser,
        browser_use_upload_drop,
        chromium_attached_upload,
    )
    from kait_os_main.services.browser.snapshot import build_dispatch_browser_target_script
    from kait_os_main.tools.handlers.browser import manager as browser_manager_module
    from kait_os_main.tools.handlers.browser.dispatcher import (
        _apply_discovery_live_health_probe,
        _attach_discovery_page_identity,
        _extract_discovery_page_state,
        _handle_browser_discover_action,
        _normalize_chromium_viewport_for_browser_discover,
        _merge_chromium_viewport_discovery_sessions,
        _collect_chromium_viewport_discovery_sessions,
        _augment_browser_discover_response_with_chromium_viewports,
        _annotate_discovered_sessions,
        dispatch_browser_tool_action,
    )
    from kait_os_main.tools.handlers.browser.response_compaction import (
        _DUPLICATE_KEYS_BY_PAGE_FIELD,
        _PAGE_STATE_FIELD_ALIASES,
        _PAGE_STATE_IDENTITY_FIELDS,
        _PAGE_STATE_SOURCE_PATHS,
        _active_page_state_source_for_inactive_target,
        _compact_default_browser_response,
        _compact_overview_artifact_reference,
        _drop_state_when_page_state_is_owner,
        _duplicate_page_state_field_for_key,
        _extract_page_state,
        _page_state_sources,
        _project_browser_public_payload,
        _prune_browser_null_values,
        _remove_page_state_duplicates,
        finalize_browser_tool_response,
    )

    hasher = hashlib.sha256()
    hasher.update(b"browser-runtime-fingerprint-v5")
    _digest_class_methods(BrowserAuthorityService, hasher, ("_fetch_api_runtime_session",))
    _digest_class_methods(BrowserSessionScopeMismatch, hasher, ("to_browser_error_payload",))
    hasher.update(repr(CHROMIUM_ATTACHED_UNSUPPORTED_ACTION_KINDS).encode("utf-8", errors="replace"))
    _digest_callable(target_coordinates_are_suspect, hasher)
    _digest_callable(materialize_browser_screenshot_region, hasher)
    # The public entry only marks element-route side effects; the region math it
    # delegates to has to move this fingerprint too.
    _digest_callable(_materialize_browser_screenshot_region_pixels, hasher)
    hasher.update(build_browser_viewport_metrics_script().encode("utf-8"))
    hasher.update(build_find_browser_targets_script(target={"text": "__browser_runtime_fingerprint__"}).encode("utf-8"))
    _digest_class_methods(BrowserUseFeatures, hasher, ("dispatch", "start", "_event", "_body", "_emulate",
                                                       "_emulation_side_effects", "_ensure_user_agent_baseline",
                                                       "dispose"))
    # Contract C5: the fact names and the verdict rule, so a stale runtime is visible.
    hasher.update(browser_use_emulation.EMULATION_PROBE.encode("utf-8"))
    hasher.update(repr(sorted(emulation_contract.EMULATION_VERIFIED_FACTS)).encode("utf-8"))
    hasher.update(repr(sorted(emulation_contract.EMULATION_OBSERVED_ONLY_FACTS)).encode("utf-8"))
    # The UA-CH half of C5. A phone whose navigator.userAgentData stayed empty is a phone
    # no site believes in, so the probe the page answers, the label saying where the brands
    # came from, and the Android bundle's own constants all belong in freshness evidence.
    hasher.update(browser_use_emulation.USER_AGENT_BRANDS_PROBE.encode("utf-8"))
    hasher.update(repr(sorted((browser_use_emulation.BRANDS_FROM_PAGE,
                               browser_use_emulation.BRANDS_FROM_BROWSER_VERSION,
                               browser_use_emulation.BRANDS_UNAVAILABLE))).encode("utf-8"))
    hasher.update(emulation_contract.ANDROID_USER_AGENT_TEMPLATE.encode("utf-8"))
    hasher.update(repr(dict(emulation_contract.MOBILE_DEFAULT)).encode("utf-8"))
    hasher.update(repr(dict(emulation_contract.MOBILE_USER_AGENT_METADATA)).encode("utf-8"))
    for helper in (browser_use_emulation.verify_emulation, browser_use_emulation.fact_matches,
                   browser_use_emulation.mobile_bundle_overrides,
                   browser_use_emulation.read_user_agent_brands,
                   browser_use_emulation.read_user_agent_baseline,
                   browser_use_emulation.observe_user_agent_metadata,
                   browser_use_emulation.chrome_full_version,
                   emulation_contract.chrome_major_version,
                   emulation_contract.android_mobile_user_agent,
                   emulation_contract.mobile_user_agent_metadata):
        _digest_callable(helper, hasher)
    _digest_class_methods(BrowserVideoRecorder, hasher, ("start", "status", "stop", "close_session"))
    _digest_class_methods(ChromiumBrowserViewportSession, hasher, ("bind_action_target", "_cache_runtime_state", "handle_action", "start", "stop", "_sync_runtime_status", "get_state_snapshot"))
    _digest_class_methods(ChromiumBrowserController, hasher, (
        "__init__", "set_send_callback", "note_session_started", "note_session_stopped",
        "discovery_connection_metadata", "_observe_discovery_response", "raw_browser_command", "get_state", "list_targets",
    ))
    _digest_class_methods(ChromiumBrowserControllerRegistry, hasher, ("get_connected_viewport_metadata",))
    _digest_callable(_normalize_chromium_viewport_for_browser_discover, hasher)
    _digest_callable(_merge_chromium_viewport_discovery_sessions, hasher)
    _digest_callable(_collect_chromium_viewport_discovery_sessions, hasher)
    _digest_callable(_augment_browser_discover_response_with_chromium_viewports, hasher)
    _digest_callable(_annotate_discovered_sessions, hasher)
    for helper in (form_controls.fill_observation_receipt, form_controls.admit_upload_sources, form_controls.exact_element_expression,
                   form_controls.build_editable_observation_script, form_controls.editable_observation_receipt,
                   form_controls.editable_values_match, form_controls.normalize_editable_text,
                   form_controls.build_file_input_object_script, form_controls.build_file_input_verification_script,
                   form_controls.build_file_input_rejection_reason_script, form_controls.build_file_input_change_watch_script,
                   form_controls.build_drop_probe_install_script, form_controls.build_drop_probe_read_script,
                   form_controls.upload_target_waives_geometry, form_controls.build_select_script):
        _digest_callable(helper, hasher)
    # The upload family runs from its own owner modules; the adapters only bind ports.
    for helper in (browser_use_file_chooser.execute_upload, browser_use_file_chooser.guard_action,
                   browser_use_file_chooser.merge_annotations,
                   browser_use_chooser_guard.arm_sessions, browser_use_chooser_guard.release_arming,
                   browser_use_chooser_guard.arm_with_retry, browser_use_chooser_guard.arming_outcome_of,
                   browser_use_chooser_guard.guard_state,
                   browser_use_chooser_guard.chooser_click_control,
                   browser_use_chooser_guard._upload_probe_request,
                   browser_use_chooser_guard.guard_refusal,
                   browser_use_upload_drop.execute_drop,
                   chromium_attached_upload.build_input_upload_params,
                   chromium_attached_upload.build_file_chooser_upload_params,
                   chromium_attached_upload.build_drop_upload_params,
                   chromium_attached_upload.pointer_basis_params,
                   chromium_attached_upload.project_upload_result,
                   chromium_attached_upload.file_chooser_annotations):
        _digest_callable(helper, hasher)
    for script in (form_controls.FILE_CHOOSER_INPUT_CHECK_FUNCTION, form_controls.FILE_CHOOSER_INPUT_VERIFY_FUNCTION):
        hasher.update(script.encode("utf-8", errors="replace"))
    # Contract C3's guard vocabulary: the words that ride on every guarded action, and the
    # two kinds that can be refused before the input. The helpers above reference these by
    # name, so only naming them here makes a changed word visible to a freshness check.
    hasher.update(repr(sorted((
        browser_use_chooser_guard.FILE_CHOOSER_GUARD_KEY,
        browser_use_chooser_guard.GUARD_STATE_ARMED,
        browser_use_chooser_guard.GUARD_STATE_UNAVAILABLE,
        browser_use_chooser_guard.GUARD_SCOPE_ALWAYS_ON,
        browser_use_chooser_guard.GUARD_SCOPE_ACTION_SCOPED,
        browser_use_chooser_guard.GUARD_REASON_ON,
        browser_use_chooser_guard.GUARD_REASON_UNSUPPORTED,
        browser_use_chooser_guard.GUARD_REASON_CDP_UNAVAILABLE,
        browser_use_chooser_guard.GUARD_REASON_ARM_FAILED,
        browser_use_chooser_guard.GUARD_REFUSAL_ERROR_CODE,
        browser_use_chooser_guard.GUARD_REFUSAL_MESSAGE,
    ))).encode("utf-8", errors="replace"))
    hasher.update(
        repr(sorted(str(kind) for kind in browser_use_chooser_guard.CHOOSER_TARGET_ACTION_KINDS)).encode("utf-8")
    )
    _digest_callable(assert_browser_navigation_allowed, hasher)
    _digest_callable(assert_browser_navigation_final_url_allowed, hasher)
    _digest_callable(evaluate_browser_navigation_route_request, hasher)
    _digest_callable(browser_use_navigation_guard.install_navigation_route_guard, hasher)
    _digest_callable(browser_use_navigation_guard.handle_navigation_route_request_paused, hasher)
    _digest_callable(browser_use_action_settle.build_reduced_post_action_payload, hasher)
    _digest_callable(browser_use_action_settle.probe_signature, hasher)
    _digest_callable(browser_use_action_settle.probe_change_signature, hasher)
    _digest_callable(browser_use_action_settle.wait_for_post_action_settle, hasher)
    _digest_callable(append_browser_observed_event, hasher)
    _digest_callable(compact_browser_observed_state, hasher)
    _digest_callable(normalize_browser_observed_state, hasher)
    _digest_callable(build_dispatch_browser_target_script, hasher)
    _digest_callable(build_asset_point_probe_script, hasher)
    _digest_callable(build_browser_evaluate_script, hasher)
    _digest_browser_evaluate_owner(
        hasher, (evaluate_scanner, evaluate_source, evaluate_script, tool_result_literal_values), evaluate_scanner.StatementScanner,
    )
    hasher.update(evaluate_source.evaluate_source_scanner_signature().encode("utf-8", errors="replace"))
    hasher.update(evaluate_script.browser_evaluate_script_signature().encode("utf-8", errors="replace"))
    _digest_class_methods(RemoteBrowserUseRuntimeAdapter, hasher, ("execute_action", "_execute_remote_evaluate", "capture_snapshot", "extract", "list_tabs"))
    _digest_class_methods(RemoteChromiumRuntimeAdapter, hasher, ("capture_snapshot", "extract", "list_tabs"))
    # asynccontextmanager stores its loaded implementation on __wrapped__.
    _digest_callable(_RemoteReadTargetScope.explicit_target_scope.__wrapped__, hasher)
    _digest_callable(_RemoteReadTargetScope._read_operation, hasher)
    # Model-visible projection of evaluate values (compact card; UTCP literal path via tool_result_literal_values).
    for helper in (
        tool_result_presentation._compact_card_detail_lines,
        tool_result_presentation._compact_card_detail_text,
        tool_result_presentation._compact_card_should_preserve_rendered_length,
        tool_result_presentation._prune_null_values_normalized,
    ):
        _digest_callable(helper, hasher)
    _digest_callable(build_browser_page_scroll_script, hasher)
    _digest_callable(_normalize_legacy_noneditable_printable_key_result, hasher)

    _digest_callable(_build_remote_browser_use_evaluate_execution_request, hasher)
    _digest_callable(finalize_browser_tool_response, hasher)
    # page_state decides what the model is told about the page it just acted on:
    # which document owns the body, which tab identity is promoted, and which
    # duplicate keys are stripped from the payload. Digesting only the finalizer
    # left all of that invisible, so a change here reported a stale fingerprint
    # value and made live-vs-code freshness evidence misleading.
    _digest_callable(_extract_page_state, hasher)
    _digest_callable(_page_state_sources, hasher)
    _digest_callable(_remove_page_state_duplicates, hasher)
    _digest_callable(_duplicate_page_state_field_for_key, hasher)
    _digest_callable(_active_page_state_source_for_inactive_target, hasher)
    _digest_callable(_drop_state_when_page_state_is_owner, hasher)
    hasher.update(repr(sorted(_PAGE_STATE_FIELD_ALIASES.items())).encode("utf-8", errors="replace"))
    hasher.update(repr(sorted(_PAGE_STATE_IDENTITY_FIELDS)).encode("utf-8", errors="replace"))
    hasher.update(repr(_PAGE_STATE_SOURCE_PATHS).encode("utf-8", errors="replace"))
    hasher.update(
        repr(sorted((field, tuple(sorted(keys))) for field, keys in _DUPLICATE_KEYS_BY_PAGE_FIELD.items())).encode(
            "utf-8", errors="replace"
        )
    )
    _digest_callable(browser_manager_module.browser, hasher)
    _digest_callable(dispatch_browser_tool_action, hasher)
    _digest_callable(_extract_discovery_page_state, hasher)
    _digest_callable(_attach_discovery_page_identity, hasher)
    _digest_callable(_apply_discovery_live_health_probe, hasher)
    _digest_callable(_handle_browser_discover_action, hasher)
    _digest_callable(_project_browser_public_payload, hasher)
    _digest_callable(_prune_browser_null_values, hasher)
    _digest_callable(_compact_default_browser_response, hasher)
    _digest_callable(_compact_overview_artifact_reference, hasher)
    point_probe_script = build_asset_point_probe_script(12.5, 24.25)
    evaluate_script = build_browser_evaluate_script("(() => ({ok: true}))()")
    hasher.update(point_probe_script.encode("utf-8", errors="replace"))
    hasher.update(evaluate_script.encode("utf-8", errors="replace"))
    dispatch_script = build_dispatch_browser_target_script(
        target={"role": "button", "name": "__browser_runtime_fingerprint__"},
        action="click",
    )
    hasher.update(dispatch_script.encode("utf-8", errors="replace"))
    _digest_class_methods(
        ChromiumAttachedBrowserRuntimeAdapter,
        hasher,
        (
            "_snapshot_ref_hint_payload",
            "_target_payload_from_drag_params",
            "_resolve_action_xy",
            "_resolve_drag_endpoint",
            "_execute_raw_action",
            "_execute_action_bound",
            "_execute_tab_action",
            "_execute_fill_action",
            "_set_target_value_dom_direct",
            "_execute_resize_action",
            "_execute_dom_semantic_target_action",
            "_execute_target_action",
            "_execute_upload_action",
            "_fill_desktop_chooser_token",
            "_fail_after_dispatch",
            "_apply_visible_dispatch_verification",
            "_execute_screenshot_action",
            "manage_network",
            "manage_recording",
            "_unsupported_action",
            "record_observed_event",
            "_observed_state_summary",
            "_ingest_observed_state_from_bridge",
            "_execute_state_action",
            "_execute_evaluate_action",
            "execute_action",
        ),
    )
    _digest_class_methods(
        BrowserUseRuntimeAdapter,
        hasher,
        (
            "_focus_page_for_key_action",
            "_ensure_pointer_target_renders",
            "_observe_document_visibility",
            "_observe_render_state",
            "_execute_printable_press_key",
            "_execute_raw_key",
            "_execute_upload",
            "_click_live_target",
            "_file_chooser_ports",
            "_execute_action_guarding_file_choosers",
            "_execute_target_fill",
            "_replace_active_text_exact",
            "_execute_target_select",
            "_execute_tab_action",
            "_open_new_tab",
            "_execute_resize",
            "_dispatch_mouse_click",
            "_automation_feature",
            "_ensure_target_observation",
            "_cdp_history_action",
            "_execute_history_action",
            "_wait_for_target_load",
            "_read_action_probe",
            "list_tabs",
            "manage_network",
            "manage_recording",
            "_navigation_guard_runtime",
            "_action_settle_runtime",
            "_send_cdp",
            "_assert_pointer_target_visible",
            "_execute_browser_evaluate",
            "_execute_runtime_expression",
            "_format_runtime_evaluate_exception",
            "_execute_action_in_scope",
            "execute_action",
        ),
    )
    return {
        "name": "browser_runtime_fingerprint",
        "algorithm": "sha256_loaded_code_v5",
        "value": hasher.hexdigest()[:16],
    }
