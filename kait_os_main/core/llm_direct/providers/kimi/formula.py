from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

import httpx


DEFAULT_MOONSHOT_BASE_URL = "https://api.moonshot.ai/v1"
FORMULA_PROVIDER_TYPE = "kimi_formula"


class KimiFormulaError(RuntimeError):
    """Base error for Kimi Formula declaration and Fiber contracts."""


class KimiFormulaContractError(KimiFormulaError):
    """Raised when a Formula URI, declaration, or response violates the contract."""


class KimiFormulaExecutionError(KimiFormulaError):
    """Raised when Moonshot returns a non-succeeded Fiber."""

    def __init__(
        self,
        message: str,
        *,
        status: str | None = None,
        fiber_id: str | None = None,
        error_detail: Any = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.fiber_id = fiber_id
        self.error_detail = error_detail


@dataclass(slots=True)
class FormulaDeclarationBundle:
    tools: list[dict[str, Any]]
    manuals: dict[str, dict[str, Any]]
    tool_to_uri: dict[str, str]


def normalize_formula_uri(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise KimiFormulaContractError("Formula URI must be a non-empty string")

    if "/" not in raw:
        raw = f"moonshot/{raw}"

    namespace, formula_ref = raw.split("/", 1)
    if namespace != "moonshot":
        raise KimiFormulaContractError(
            f"Unsupported Formula namespace '{namespace}'; only 'moonshot' is supported"
        )
    if not formula_ref or "/" in formula_ref:
        raise KimiFormulaContractError(f"Invalid Formula URI: {value!r}")

    if ":" not in formula_ref:
        formula_ref = f"{formula_ref}:latest"

    name, tag = formula_ref.rsplit(":", 1)
    if not name or not tag:
        raise KimiFormulaContractError(f"Invalid Formula URI: {value!r}")
    return f"moonshot/{name}:{tag}"


def coerce_formula_uris(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        raw_items = [item.strip() for item in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        raw_items = [str(item).strip() for item in value]
    else:
        raise KimiFormulaContractError("formula_uris must be a string or list of strings")

    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not item:
            continue
        uri = normalize_formula_uri(item)
        if uri not in seen:
            seen.add(uri)
            normalized.append(uri)
    return normalized


def _validate_tool_declaration(tool: Any, *, formula_uri: str) -> tuple[str, dict[str, Any]]:
    if not isinstance(tool, dict) or tool.get("type") != "function":
        raise KimiFormulaContractError(
            f"Formula '{formula_uri}' returned a non-function tool declaration"
        )
    function = tool.get("function")
    if not isinstance(function, dict):
        raise KimiFormulaContractError(
            f"Formula '{formula_uri}' returned a tool without a function object"
        )

    name = str(function.get("name") or "").strip()
    description = function.get("description")
    parameters = function.get("parameters")
    if not name:
        raise KimiFormulaContractError(f"Formula '{formula_uri}' returned a tool without a name")
    if not isinstance(description, str):
        raise KimiFormulaContractError(
            f"Formula tool '{name}' from '{formula_uri}' must include a string description"
        )
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        raise KimiFormulaContractError(
            f"Formula tool '{name}' from '{formula_uri}' must include object parameters"
        )
    return name, function


def _build_formula_manual(
    *,
    formula_uri: str,
    function_name: str,
    function: dict[str, Any],
) -> dict[str, Any]:
    return {
        "name": function_name,
        "description": function.get("description", ""),
        "inputs": function["parameters"],
        "tool_provider": {
            "provider_type": FORMULA_PROVIDER_TYPE,
            "formula_uri": formula_uri,
            "function_name": function_name,
        },
        "metadata": {
            "source": "kimi_formula",
            "formula_uri": formula_uri,
        },
    }


def merge_formula_manuals(
    existing_manuals: dict[str, dict[str, Any]] | None,
    formula_manuals: dict[str, dict[str, Any]],
    *,
    reserved_names: Iterable[str],
) -> dict[str, dict[str, Any]]:
    existing = dict(existing_manuals or {})
    reserved = {str(name).strip() for name in reserved_names if str(name).strip()}
    conflicts = sorted((set(existing) | reserved) & set(formula_manuals))
    if conflicts:
        raise KimiFormulaContractError(
            f"Formula function name collision: {', '.join(conflicts)}"
        )
    return {**existing, **formula_manuals}


class KimiFormulaService:
    """Owns Formula URI normalization, declarations, Fiber calls, and result semantics."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_MOONSHOT_BASE_URL,
        timeout_seconds: int | float = 30,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        normalized_key = str(api_key or "").strip()
        if not normalized_key:
            raise KimiFormulaContractError("Moonshot API key is required for Formula tools")
        self.api_key = normalized_key
        self.base_url = str(base_url or DEFAULT_MOONSHOT_BASE_URL).strip().rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._client = client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    async def _request_json(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout_seconds)
        try:
            response = await client.request(method, path, headers=self._headers(), json=json_body)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise KimiFormulaExecutionError(
                f"Formula API HTTP {exc.response.status_code}",
                status=f"http_{exc.response.status_code}",
                error_detail=exc.response.text[:1000],
            ) from exc
        except httpx.HTTPError as exc:
            raise KimiFormulaExecutionError(f"Formula API request failed: {exc}") from exc
        except ValueError as exc:
            raise KimiFormulaContractError("Formula API response must be valid JSON") from exc
        finally:
            if owns_client:
                await client.aclose()

        if not isinstance(payload, dict):
            raise KimiFormulaContractError("Formula API response must be a JSON object")
        return payload

    async def load_declarations(self, formula_uris: Any) -> FormulaDeclarationBundle:
        normalized_uris = coerce_formula_uris(formula_uris)
        tools: list[dict[str, Any]] = []
        manuals: dict[str, dict[str, Any]] = {}
        tool_to_uri: dict[str, str] = {}

        for formula_uri in normalized_uris:
            payload = await self._request_json("GET", f"/formulas/{formula_uri}/tools")
            raw_tools = payload.get("tools")
            if not isinstance(raw_tools, list):
                raise KimiFormulaContractError(
                    f"Formula '{formula_uri}' /tools response must contain a tools array"
                )

            for tool in raw_tools:
                function_name, function = _validate_tool_declaration(tool, formula_uri=formula_uri)
                previous_uri = tool_to_uri.get(function_name)
                if previous_uri is not None:
                    raise KimiFormulaContractError(
                        f"Formula function name '{function_name}' conflicts between "
                        f"'{previous_uri}' and '{formula_uri}'"
                    )
                tool_to_uri[function_name] = formula_uri
                tools.append(dict(tool))
                manuals[function_name] = _build_formula_manual(
                    formula_uri=formula_uri,
                    function_name=function_name,
                    function=function,
                )

        return FormulaDeclarationBundle(
            tools=tools,
            manuals=manuals,
            tool_to_uri=tool_to_uri,
        )

    async def execute(
        self,
        *,
        formula_uri: str,
        function_name: str,
        arguments: dict[str, Any],
    ) -> str:
        normalized_uri = normalize_formula_uri(formula_uri)
        normalized_name = str(function_name or "").strip()
        if not normalized_name:
            raise KimiFormulaContractError("Formula function name is required")
        if not isinstance(arguments, dict):
            raise KimiFormulaContractError("Formula function arguments must be an object")

        payload = await self._request_json(
            "POST",
            f"/formulas/{normalized_uri}/fibers",
            json_body={
                "name": normalized_name,
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        )
        status = str(payload.get("status") or "").strip()
        context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        fiber_id = str(payload.get("id") or "").strip() or None
        if status != "succeeded":
            error_detail = payload.get("error")
            if error_detail in (None, ""):
                error_detail = context.get("error") or context.get("output")
            raise KimiFormulaExecutionError(
                f"Formula Fiber did not succeed (status={status or 'unknown'})",
                status=status or None,
                fiber_id=fiber_id,
                error_detail=error_detail,
            )

        result = context.get("output")
        if result in (None, ""):
            result = context.get("encrypted_output")
        if result is None:
            raise KimiFormulaContractError(
                f"Succeeded Formula Fiber '{fiber_id or 'unknown'}' returned no output"
            )
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)
