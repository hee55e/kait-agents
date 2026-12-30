"""Thin owner CLI for the canonical AI Manager and connector action surfaces.

The CLI never accesses database rows directly. Assembly uses canonical AI Manager;
resource management uses authenticated SDK/REST owners through the common registry.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from kait_os_main import ai_management_operations as management


def KAITClient(**kwargs: Any) -> Any:
    """Lazy SDK factory; offline discovery must not import SDK/backend resources."""
    from kait_os_main.kait_sdk.client import KAITClient as Client
    return Client(**kwargs)


class JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise management.ManagementError("invalid_arguments", "Invalid command arguments; use --help or schema.")

DEFAULT_BASE_URL = "http://localhost:17801"
DEFAULT_SMOKE_OUTPUT = "AI_READY"
AI_MANAGER_TOOL = "ai_manager"
CONNECTOR_TOOLS_TOOL = "connector_tools"


class AIManagerCLIError(RuntimeError):
    """The CLI could not form or execute one canonical request."""


def _add_auth_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--base-url",
        default=os.getenv("KAIT_BASE_URL", DEFAULT_BASE_URL),
        help=f"KAIT API base URL (default: KAIT_BASE_URL or {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("KAIT_TOKEN"),
        help="JWT/AI/API token (default: KAIT_TOKEN)",
    )
    parser.add_argument(
        "--email",
        default=os.getenv("KAIT_EMAIL"),
        help="Login email (default: KAIT_EMAIL)",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("KAIT_PASSWORD"),
        help="Login password (prefer KAIT_PASSWORD or --password-stdin; never prompts).",
    )
    parser.add_argument("--token-stdin", action="store_true")
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--request-timeout", type=float, default=190)
    parser.add_argument("--allow-insecure-http", action="store_true", help="Explicitly allow non-loopback HTTP; HTTPS is preferred.")
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Print compact JSON instead of indented JSON.",
    )


def _add_target_arguments(
    parser: argparse.ArgumentParser,
    *,
    include_processor: bool,
) -> None:
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--self", action="store_true", help="Target the authenticated caller AI.")
    target.add_argument("--ai-id", dest="target_ai_id", help="Target one authenticated user-owned AI UUID.")
    if include_processor:
        parser.add_argument("--processor-id", help="Select one processor when the target graph has multiple processors.")


def build_parser() -> argparse.ArgumentParser:
    parser = JSONArgumentParser(
        prog="kait-ai",
        description=(
            "Agent-friendly KAIT AI management CLI. Offline discover/schema and typed "
            "named operations share authenticated owner dispatch with future MCP."
        ),
    )
    _add_auth_arguments(parser)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "template",
        help="Read the live server-owned default AI creation template.",
    )

    catalog = subparsers.add_parser("catalog", help="Query the bounded AI Manager catalog.")
    catalog.add_argument(
        "--kind",
        dest="kinds",
        action="append",
        choices=("provider", "model", "auth_readiness", "context_filter", "tool", "skill", "ai"),
        help="Catalog kind; repeat to select more than one.",
    )
    catalog.add_argument("--query")
    catalog.add_argument("--limit", type=int, default=50)
    catalog.add_argument("--cursor")

    create = subparsers.add_parser(
        "create",
        help="Provision and smoke-test one AI through the canonical AI Manager workflow.",
    )
    create.add_argument("--name", required=True, help="AI display name.")
    create.add_argument("--description")
    create.add_argument("--purpose")
    create.add_argument("--category")
    create.add_argument("--processor-name")
    create.add_argument("--processor-description")
    create.add_argument("--processor-category")
    create.add_argument("--provider", default=os.getenv("KAIT_AI_PROVIDER"))
    create.add_argument("--model", default=os.getenv("KAIT_AI_MODEL"))
    create.add_argument("--auth-mode", default=os.getenv("KAIT_AI_AUTH_MODE", "oauth"))
    tool_mode = create.add_mutually_exclusive_group()
    tool_mode.add_argument(
        "--add-tool",
        action="append",
        help="Add a tool to the live server default baseline; repeat as needed.",
    )
    tool_mode.add_argument(
        "--exact-tool",
        action="append",
        help="Use an exact replacement tool set; repeat as needed.",
    )
    tool_mode.add_argument(
        "--no-tools",
        action="store_true",
        help="Use an explicit empty hard-bound tool set.",
    )
    create.add_argument("--skill", action="append", help="Bind one resolved Skill name; repeat as needed.")
    create.add_argument(
        "--native-tool",
        action="append",
        help="Bind one explicit native tool name; repeat as needed.",
    )
    create.add_argument(
        "--idempotency-key",
        help="Stable provision identity. Omit to derive one deterministically from the request.",
    )
    create.add_argument(
        "--smoke-output",
        default=DEFAULT_SMOKE_OUTPUT,
        help=f"Exact text requested from the new AI during smoke (default: {DEFAULT_SMOKE_OUTPUT}).",
    )
    create.add_argument("--smoke-timeout", type=int, default=120)
    create.add_argument("--no-smoke", action="store_true")
    create.add_argument("--kit", help="Use a reviewed requirements JSON as the exact tool/Skill set (no default tools).")
    create.add_argument("--preview", action="store_true", help="With --kit: validate and show the request offline. No creation or execution.")

    check = subparsers.add_parser("check", help="Check one owned processor against a requirements kit without executing a model.")
    _add_target_arguments(check, include_processor=True)
    check.add_argument("--kit", required=True, help="Path to a verification.requires JSON object, or - for stdin.")

    call = subparsers.add_parser(
        "call",
        help="Send an exact AI Manager action JSON object from a file or stdin (-).",
    )
    call.add_argument("request", help="JSON file path or '-' for stdin.")

    inspect = subparsers.add_parser("inspect", help="Inspect one owned AI through AI Manager.")
    _add_target_arguments(inspect, include_processor=True)
    inspect.add_argument(
        "--view",
        choices=("summary", "profile", "processor", "graph", "tools", "skills", "readiness"),
        default="summary",
    )

    test = subparsers.add_parser("test", help="Run one bounded AI Manager smoke execution.")
    _add_target_arguments(test, include_processor=False)
    test.add_argument("--input", required=True)
    test.add_argument("--timeout", type=int, default=120)
    test.add_argument("--max-output-chars", type=int, default=4000)

    connector = subparsers.add_parser(
        "connector",
        help="Discover or bind one connector action through Connector Tools.",
    )
    connector_subparsers = connector.add_subparsers(dest="connector_command", required=True)
    connector_list = connector_subparsers.add_parser("list")
    connector_list.add_argument("--query")
    connector_list.add_argument("--limit", type=int, default=100)
    connector_list.add_argument("--processor-id", help="Project bindings for one processor UUID.")
    connector_inspect = connector_subparsers.add_parser("inspect")
    connector_inspect.add_argument("connector_id")
    connector_inspect.add_argument("--processor-id", help="Project bindings for one processor UUID.")
    for action in ("bind", "unbind"):
        action_parser = connector_subparsers.add_parser(action)
        action_parser.add_argument("connector_id")
        action_parser.add_argument("connector_action")
        action_parser.add_argument("processor_id")

    discover = subparsers.add_parser("discover", help="Offline operation inventory; no SDK/auth required.")
    discover.add_argument("--domain")
    discover.add_argument("--skip", type=int, default=0)
    discover.add_argument("--limit", type=int, default=100)
    schema = subparsers.add_parser("schema", help="Offline shared CLI/MCP input/output schema.")
    schema.add_argument("operation", nargs="?")
    run = subparsers.add_parser("run", help="Execute a named shared operation.")
    run.add_argument("operation", choices=[op.name for op in management.operations()])
    for named in [run, *[subparsers.add_parser(op.name, help=op.description) for op in management.operations()]]:
        if named is not run: named.set_defaults(operation=named.prog.split()[-1])
        named.add_argument("--json", dest="json_text")
        named.add_argument("--input", dest="json_input", help="JSON file or '-' for stdin.")
        named.add_argument("--yes", action="store_true", help="Explicit destructive operation confirmation.")
    return parser


def _read_json_object(locator: str) -> dict[str, Any]:
    if locator == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(locator).read_text(encoding="utf-8")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AIManagerCLIError("Invalid JSON request.") from exc
    if not isinstance(value, dict):
        raise AIManagerCLIError("The request JSON must be an object.")
    return value


def _canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _derived_idempotency_key(request: Mapping[str, Any]) -> str:
    digest = hashlib.sha256(_canonical_json(request).encode("utf-8")).hexdigest()
    return f"kait-ai-create-{digest[:32]}"


def _target_payload(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "self", False):
        payload: dict[str, Any] = {"target_scope": "self"}
    else:
        payload = {"target_scope": "user_owned", "target_ai_id": args.target_ai_id}
    if getattr(args, "processor_id", None):
        payload["processor_id"] = args.processor_id
    return payload


def _prepare_kit(args: argparse.Namespace) -> dict[str, Any]:
    if args.kit == "-" and (args.token_stdin or args.password_stdin):
        raise AIManagerCLIError("Kit stdin and secret stdin cannot be combined.")
    needs = _read_json_object(args.kit)
    verification = {"requires": needs}
    if args.command == "check":
        request = {**_target_payload(args), "verification": verification}
        management.validate_arguments("ai.verify", request)
        return request

    # Read the kit once. Never let external JSON supply a target, credentials, prompt or action.
    management.validate_arguments("ai.verify", {"verification": verification})
    if not needs.get("tool_names") or any((args.no_tools, args.add_tool, args.exact_tool, args.native_tool,
                                          args.skill, args.no_smoke)):
        raise AIManagerCLIError("create --kit requires tool_names and cannot mix tool/Skill flags or --no-smoke.")
    assembly = argparse.Namespace(**vars(args))
    assembly.exact_tool = needs["tool_names"]
    assembly.native_tool = needs.get("native_tool_names", [])
    assembly.skill = needs.get("skill_names", [])
    request = build_create_request(assembly)
    request["verification"].pop("views")
    request["verification"].update(verification)
    request.pop("idempotency_key")
    request["idempotency_key"] = args.idempotency_key or _derived_idempotency_key(request)
    management.validate_arguments("ai.provision", {k: v for k, v in request.items() if k != "action"})
    return request


def build_create_request(
    args: argparse.Namespace,
    *,
    default_template: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    provider = str(args.provider or "").strip()
    model = str(args.model or "").strip()
    auth_mode = str(args.auth_mode or "").strip()
    if not provider:
        raise AIManagerCLIError("--provider or KAIT_AI_PROVIDER is required.")
    if not model:
        raise AIManagerCLIError("--model or KAIT_AI_MODEL is required.")
    if not auth_mode:
        raise AIManagerCLIError("--auth-mode or KAIT_AI_AUTH_MODE is required.")

    profile = {"name": args.name}
    for key in ("description", "purpose", "category"):
        value = getattr(args, key, None)
        if value is not None:
            profile[key] = value

    processor: dict[str, Any] = {
        "name": args.processor_name or f"{args.name} Processor",
        "processor_type": "llm",
        "provider_ref": provider,
        "model_ref": model,
        "auth_mode": auth_mode,
    }
    if args.processor_description is not None:
        processor["description"] = args.processor_description
    if args.processor_category is not None:
        processor["category"] = args.processor_category

    if args.no_tools:
        processor["tool_names"] = []
    elif args.exact_tool is not None:
        processor["tool_names"] = list(dict.fromkeys(args.exact_tool))
    elif args.add_tool is not None:
        if not isinstance(default_template, Mapping):
            raise AIManagerCLIError("The live default template is required for --add-tool.")
        baseline = default_template.get("allowed_tools")
        if not isinstance(baseline, list):
            raise AIManagerCLIError("The live default template did not contain allowed_tools.")
        processor["tool_names"] = list(
            dict.fromkeys([*(str(item) for item in baseline), *args.add_tool])
        )

    if args.skill is not None:
        processor["skill_names"] = list(dict.fromkeys(args.skill))
    if args.native_tool is not None:
        processor["native_tool_names"] = list(dict.fromkeys(args.native_tool))

    request: dict[str, Any] = {
        "action": "provision",
        "operation": "create",
        "target_scope": "user_owned",
        "spec": {
            "profile": profile,
            "processor": processor,
            "graph_mode": "simple",
        },
    }
    if not args.no_smoke:
        smoke_output = str(args.smoke_output or "").strip()
        if not smoke_output:
            raise AIManagerCLIError("--smoke-output must not be empty when smoke is enabled.")
        request["verification"] = {
            "views": ["summary", "processor", "tools", "skills", "readiness"],
            "smoke_cases": [
                {
                    "name": "creation-ready",
                    "input": f"Reply with exactly {smoke_output} and nothing else.",
                    "timeout_seconds": max(1, min(int(args.smoke_timeout), 120)),
                    "max_output_chars": 4000,
                }
            ],
            "stop_on_failure": True,
            "max_total_timeout_seconds": 180,
        }
    else:
        request["verification"] = {"views": ["summary", "processor", "readiness"], "smoke_cases": []}
    request["idempotency_key"] = args.idempotency_key or _derived_idempotency_key(request)
    return request


def build_connector_request(args: argparse.Namespace) -> dict[str, Any]:
    action = args.connector_command
    if action == "list":
        payload: dict[str, Any] = {"action": "list", "limit": args.limit}
        if args.query:
            payload["query"] = args.query
        if args.processor_id:
            payload["processor_id"] = args.processor_id
        return payload
    if action == "inspect":
        payload = {"action": "inspect", "connector_id": args.connector_id}
        if args.processor_id:
            payload["processor_id"] = args.processor_id
        return payload
    if action in {"bind", "unbind"}:
        return {
            "action": action,
            "connector_id": args.connector_id,
            "connector_action": args.connector_action,
            "processor_id": args.processor_id,
        }
    raise AIManagerCLIError(f"Unsupported connector command: {action}")


def _unwrap_utcp_response(response: Mapping[str, Any]) -> dict[str, Any]:
    output = response.get("output")
    if isinstance(output, Mapping):
        return dict(output)
    return dict(response)


async def _execute_tool(client: Any, tool_name: str, parameters: dict[str, Any]) -> dict[str, Any]:
    response = await client.utcp_tools.execute(tool_name, parameters)
    if not isinstance(response, Mapping):
        raise AIManagerCLIError("KAIT returned a non-object UTCP response.")
    return _unwrap_utcp_response(response)


async def _fetch_default_template(client: Any) -> dict[str, Any]:
    result = await _execute_tool(
        client,
        AI_MANAGER_TOOL,
        {"action": "catalog", "kinds": ["provider"], "limit": 1},
    )
    data = result.get("data") if isinstance(result, Mapping) else None
    template = data.get("default_template") if isinstance(data, Mapping) else None
    if not isinstance(template, Mapping):
        raise AIManagerCLIError(
            "The live AI Manager catalog did not expose default_template. "
            "Confirm the no-restart handler contract is current."
        )
    return dict(template)


def _resolve_password(args: argparse.Namespace) -> str | None:
    if args.token:
        return None
    if not args.email:
        raise AIManagerCLIError("Provide --token/KAIT_TOKEN or --email/KAIT_EMAIL.")
    if args.password:
        return args.password
    raise AIManagerCLIError("Provide KAIT_TOKEN, KAIT_PASSWORD or --token-stdin/--password-stdin; prompting is disabled.")


def prepare_command(args: argparse.Namespace) -> dict[str, Any]:
    """Validate local input before authentication or any network traffic."""
    if args.command == "create" and args.no_smoke and args.idempotency_key:
        raise AIManagerCLIError("--no-smoke uses plan/apply/inspect, not idempotent provision. Use ai.plan/ai.apply handles for resumable no-smoke creation.")
    if args.command == "discover":
        if args.skip < 0 or not 1 <= args.limit <= 1000:
            raise management.ManagementError("invalid_arguments", "Discovery bounds invalid.")
        ops = [op for op in management.operations() if not args.domain or op.name.startswith(args.domain + ".")]
        page = ops[args.skip:args.skip + args.limit]
        end = args.skip + len(page)
        return {"success": True, "schema": management.VERSION, "total": len(ops),
                "next_skip": end if end < len(ops) else None,
                "operations": [{"name": op.name, "description": op.description,
                                "confirmation_required": op.destructive} for op in page]}
    if args.command == "schema":
        ops = [management.get_operation(args.operation)] if args.operation else management.operations()
        return {"success": True, "schema": management.VERSION, "operations": [op.discovery() for op in ops]}
    request = {}
    if args.command == "create" and args.preview and not args.kit:
        raise AIManagerCLIError("Offline --preview requires --kit.")
    if args.command == "check" or (args.command == "create" and args.kit):
        request = _prepare_kit(args)
        if args.command == "create" and args.preview:
            return {"success": True, "preview": request, "executed": False}
    elif hasattr(args, "operation"):
        if args.json_text is not None and args.json_input is not None:
            raise AIManagerCLIError("Use only one of --json and --input.")
        if args.json_input == "-" and (args.token_stdin or args.password_stdin):
            raise AIManagerCLIError("Request stdin and secret stdin cannot be combined; use a request file.")
        if args.json_input:
            request = _read_json_object(args.json_input)
        else:
            try: request = json.loads(args.json_text) if args.json_text is not None else {}
            except json.JSONDecodeError as exc: raise AIManagerCLIError("Invalid JSON request.") from exc
            if not isinstance(request, dict): raise AIManagerCLIError("Request JSON must be an object.")
        management.validate_arguments(args.operation, request, confirm=args.yes)
    elif args.command == "call":
        if args.request == "-" and (args.token_stdin or args.password_stdin):
            raise AIManagerCLIError("Request stdin and secret stdin cannot be combined.")
        request = _read_json_object(args.request)
        management.validate_arguments("ai." + str(request.get("action")), {k: v for k, v in request.items() if k != "action"})
    if args.token_stdin and args.password_stdin: raise AIManagerCLIError("Choose one secret stdin source.")
    if args.token_stdin: args.token = sys.stdin.read().strip()
    if args.password_stdin: args.password = sys.stdin.read().rstrip("\r\n")
    if not 0 < args.request_timeout <= 600: raise AIManagerCLIError("--request-timeout must be in (0,600].")
    from urllib.parse import urlsplit
    parsed = urlsplit(args.base_url)
    if parsed.username or parsed.password or parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.query or parsed.fragment:
        raise AIManagerCLIError("Use an HTTP(S) base URL without userinfo, query or fragment.")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"} and not args.allow_insecure_http:
        raise AIManagerCLIError("Non-loopback HTTP requires explicit --allow-insecure-http; prefer HTTPS.")
    return request


async def execute_command(
    args: argparse.Namespace,
    *,
    client_factory: Callable[..., Any] = KAITClient,
) -> dict[str, Any]:
    prepared = prepare_command(args)
    if args.command in {"discover", "schema"} or (args.command == "create" and args.preview):
        return prepared
    password = _resolve_password(args)
    async with client_factory(
        base_url=args.base_url,
        token=args.token,
        email=args.email,
        password=password,
        timeout=args.request_timeout,
        max_retries=1,
    ) as client:
        if hasattr(args, "operation"):
            return await management.dispatch(client, args.operation, prepared, confirm=args.yes, timeout=args.request_timeout)
        if args.command == "check":
            return await management.dispatch(client, "ai.verify", prepared, timeout=args.request_timeout)
        if args.command == "create" and args.kit:
            return await management.dispatch(client, "ai.provision", {k: v for k, v in prepared.items() if k != "action"},
                                             timeout=args.request_timeout)
        if args.command == "template":
            return {"success": True, "default_template": await _fetch_default_template(client)}
        if args.command == "catalog":
            payload: dict[str, Any] = {"action": "catalog", "limit": args.limit}
            if args.kinds:
                payload["kinds"] = args.kinds
            if args.query:
                payload["query"] = args.query
            if args.cursor:
                payload["cursor"] = args.cursor
            return await _execute_tool(client, AI_MANAGER_TOOL, payload)
        if args.command == "create":
            template = await _fetch_default_template(client) if args.add_tool is not None else None
            request = build_create_request(args, default_template=template)
            if args.no_smoke:
                plan_args = {k: v for k, v in request.items() if k not in {"action", "idempotency_key", "verification"}}
                return await management.dispatch(client, "ai.create-unverified", plan_args, timeout=args.request_timeout)
            return await _execute_tool(client, AI_MANAGER_TOOL, request)
        if args.command == "call":
            return await _execute_tool(client, AI_MANAGER_TOOL, prepared)
        if args.command == "inspect":
            return await _execute_tool(
                client,
                AI_MANAGER_TOOL,
                {"action": "inspect", **_target_payload(args), "view": args.view},
            )
        if args.command == "test":
            return await _execute_tool(
                client,
                AI_MANAGER_TOOL,
                {
                    "action": "test",
                    **_target_payload(args),
                    "input": args.input,
                    "timeout_seconds": args.timeout,
                    "max_output_chars": args.max_output_chars,
                },
            )
        if args.command == "connector":
            return await _execute_tool(client, CONNECTOR_TOOLS_TOOL, build_connector_request(args))
    raise AIManagerCLIError(f"Unsupported command: {args.command}")


def _result_succeeded(result: Mapping[str, Any]) -> bool:
    return result.get("success") is not False and not management.verification_failed(result)


def _write_json_output(value: Mapping[str, Any], *, compact: bool) -> None:
    indent = None if compact else 2
    rendered = json.dumps(value, ensure_ascii=False, indent=indent, sort_keys=not compact) + "\n"
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(rendered.encode("utf-8"))
        buffer.flush()
        return
    sys.stdout.write(rendered)
    sys.stdout.flush()


def result_exit_code(result: Mapping[str, Any]) -> int:
    if _result_succeeded(result): return 0
    code = (result.get("error") or {}).get("code")
    if code in {"invalid_arguments", "unknown_operation", "confirmation_required", "kait_ai_cli_error"}: return 2
    if code in {"authentication_failed", "permission_denied"}: return 3
    if code in {"transport_error", "timeout"}: return 4
    return 1


async def _async_main(argv: Sequence[str] | None = None) -> int:
    args = None
    try:
        args = build_parser().parse_args(argv)
        async with asyncio.timeout(args.request_timeout):
            result = await execute_command(args)
    except management.ManagementError as exc:
        result = management.failure("cli", exc.code, str(exc))
    except AIManagerCLIError as exc:
        result = management.failure("cli", "kait_ai_cli_error", str(exc))
    except (OSError, UnicodeError, ValueError):
        result = management.failure("cli", "invalid_arguments", "Unable to read valid command input.")
    except TimeoutError:
        result = management.failure("cli", "timeout", "Command observation timed out; read back before retrying mutations.")
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        code = "authentication_failed" if status == 401 or type(exc).__name__ in {"AuthenticationError", "TokenExpiredError"} else "permission_denied" if status == 403 else "transport_error" if type(exc).__name__ in {"NetworkError", "KAITTimeoutError"} else "execution_failed"
        result = management.failure("cli", code, "Management command failed; no raw exception is emitted.")
    secrets = tuple(str(v) for v in (getattr(args, "token", None), getattr(args, "password", None)) if v)
    result = management.redact(result, secrets)
    _write_json_output(result, compact=bool(getattr(args, "compact", False)))
    return result_exit_code(result)


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "AIManagerCLIError",
    "AI_MANAGER_TOOL",
    "CONNECTOR_TOOLS_TOOL",
    "build_connector_request",
    "build_create_request",
    "build_parser",
    "execute_command",
    "_write_json_output",
    "main",
]
