"""Probe every free OpenRouter model through the real KAIT runtime path.

The free catalog is a *model experience surface*, not just a cost saving: the
only way to know which free models are usable is to make each one answer a task
the runtime actually cares about. Raw HTTP would answer a different question --
what the endpoint does -- so this drives ``ProviderRegistry.create_provider`` and
``CustomProvider.ainvoke``, the same objects a processor uses.

One request per model. The free tier is a hard daily request cap (50/day below
$10 lifetime credit), so the probe is deliberately single-shot and reports the
remaining budget after the run.

Each model is isolated with an explicit ``extra_body`` so the manifest's free
fallback chain cannot silently substitute a different model: a chain would make
every model look healthy and measure nothing.

Read-only against the runtime. Never prints the API key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_PROVIDER = "openrouter"
DEFAULT_ENV_KEY = "OPENROUTER_API_KEY"
_MANIFEST_PATH = Path(
    "kait_os_main/core/llm_direct/providers/profiles/openrouter/manifest.json"
)

# A task with a machine-checkable answer that also exercises the three things a
# processor depends on: Korean output, arithmetic, and exact-string compliance.
# A model that cannot reproduce a literal token cannot honour a format contract.
PROBE_PROMPT = (
    "한국어로만 답하라. 다음 세 가지를 순서대로 한 줄씩 출력하라.\n"
    "1) 17 곱하기 23의 값을 숫자로만\n"
    "2) 그 값이 짝수인지 홀수인지 한 단어로\n"
    "3) '검증완료'라는 단어를 그대로 포함한 한 문장"
)
EXPECTED_NUMBER = "391"
EXPECTED_PARITY = "홀수"
EXPECTED_TOKEN = "검증완료"


def load_free_model_ids(manifest_path: Path = _MANIFEST_PATH) -> list[str]:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    models = payload.get("supported_models") or []
    return [
        model["id"]
        for model in models
        if isinstance(model, dict) and isinstance(model.get("id"), str)
    ]


def _visible_text(content: Any) -> str:
    """Extract visible assistant text from a Message content payload.

    ``Message.content`` is either a string or a list of typed parts. Grading the
    ``str()`` of a list would pass whenever the literal appeared anywhere in the
    structure, so the text parts are read explicitly.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return "" if content is None else str(content)


def grade(content: str) -> dict[str, Any]:
    """Score the answer on the checks the prompt made explicit.

    ``reasoning_leak`` is reported separately rather than folded into the score:
    a model that thinks out loud is not wrong, but a processor that renders the
    raw content will show the reasoning to the Owner.
    """
    text = content or ""
    checks = {
        "number": EXPECTED_NUMBER in text,
        "parity": EXPECTED_PARITY in text,
        "exact_token": EXPECTED_TOKEN in text,
    }
    return {
        "checks": checks,
        "passed": sum(1 for value in checks.values() if value),
        "total": len(checks),
    }


def classify_failure(exc: BaseException) -> str:
    """Name the failure by who owns it, not by exception type.

    The distinction that matters operationally is whether the model is broken or
    merely busy: an upstream shared-pool 429 says nothing about model quality, so
    folding it into "failed" would condemn a usable model.
    """
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    if "429" in text or "rate limit" in lowered or "rate_limit" in lowered:
        if "upstream_provider_shared_pool" in text or "temporarily rate-limited" in text:
            return "upstream_rate_limited"
        return "rate_limited"
    if "402" in text or "insufficient" in lowered or "credit" in lowered:
        return "no_credit"
    if "403" in text or "forbidden" in lowered:
        return "forbidden"
    if "404" in text or "not found" in lowered or "no endpoints" in lowered:
        return "no_endpoint"
    if "timeout" in lowered or "timed out" in lowered:
        return "timeout"
    if "400" in text:
        return "bad_request"
    return "error"


async def _probe_one(
    registry: Any,
    model_id: str,
    api_key: str,
    *,
    max_tokens: int,
    timeout: float,
    max_retries: int,
) -> dict[str, Any]:
    from kait_os_main.core.llm_direct.message import Message

    result: dict[str, Any] = {"model": model_id}
    started = time.perf_counter()

    try:
        provider = registry.create_provider(
            DEFAULT_PROVIDER,
            model_id,
            api_key,
            {
                # Non-empty extra_body suppresses the manifest free chain outright,
                # so this model answers alone. ``user`` is a benign attribution
                # field and does not alter routing.
                "extra_body": {"user": "kait-probe"},
                "max_tokens": max_tokens,
                "temperature": 0.2,
                # A probe wants the first honest answer, not four backoff waits:
                # an upstream 429 costs no daily quota but does cost minutes when
                # every model retries three times.
                "max_retries": max_retries,
            },
        )
    except Exception as exc:  # noqa: BLE001 - a construction failure is a result
        result.update(
            {
                "ok": False,
                "stage": "create_provider",
                "error": f"{type(exc).__name__}: {exc}"[:400],
                "elapsed_s": round(time.perf_counter() - started, 2),
            }
        )
        return result

    captured: dict[str, Any] = {}
    original_call = provider._call_with_retry

    async def _capturing_call(api_call: Any, label: str) -> Any:
        response = await original_call(api_call, label)
        captured["raw"] = response
        return response

    provider._call_with_retry = _capturing_call

    try:
        message = await asyncio.wait_for(
            provider.ainvoke([Message(role="user", content=PROBE_PROMPT)]),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - provider errors are the measurement
        result.update(
            {
                "ok": False,
                "stage": "ainvoke",
                "failure": classify_failure(exc),
                "error": f"{type(exc).__name__}: {exc}"[:400],
                "elapsed_s": round(time.perf_counter() - started, 2),
            }
        )
        return result
    finally:
        provider._call_with_retry = original_call

    elapsed = round(time.perf_counter() - started, 2)
    content = message.content if isinstance(message.content, str) else str(message.content)
    metadata = message.metadata or {}
    usage = metadata.get("usage") or {}
    raw = captured.get("raw")

    # A reasoning model can spend its whole budget thinking and emit an empty
    # visible answer. That is not a wrong answer, so the probe must show where
    # the tokens went: reasoning text and emptiness are reported separately so a
    # starved model is not scored as an incapable one.
    reasoning_chars = 0
    reasoning_sample = ""
    raw_message = None
    if raw is not None:
        choices = getattr(raw, "choices", None) or []
        if choices:
            raw_message = getattr(choices[0], "message", None)
    if raw_message is not None:
        for field in ("reasoning", "reasoning_content"):
            value = getattr(raw_message, field, None)
            if isinstance(value, str) and value:
                reasoning_chars = len(value)
                reasoning_sample = value[-200:]
                break

    visible_text = _visible_text(message.content)
    result.update(
        {
            "ok": True,
            "stage": "done",
            "elapsed_s": elapsed,
            # The model that actually served the request. With a single-model call
            # this should equal the requested id; a mismatch means OpenRouter
            # routed elsewhere and the measurement belongs to another model.
            "served_model": getattr(raw, "model", None),
            "finish_reason": metadata.get("finish_reason"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "content": content[:1200],
            "visible_chars": len(visible_text),
            "content_chars": len(content),
            "reasoning_chars": reasoning_chars,
            "reasoning_sample": reasoning_sample,
            "reasoning_leak": any(
                marker in visible_text
                for marker in ("<thought", "Here's my thinking", "Let me think")
            ),
            # Empty visible answer + budget exhausted = starved, not incapable.
            "starved": not visible_text.strip()
            and metadata.get("finish_reason") == "length",
        }
    )
    result.update(grade(visible_text))
    return result


def _print_table(results: list[dict[str, Any]]) -> None:
    header = (
        f"{'model':46} {'ok':3} {'score':5} {'sec':6} {'tok':>7} {'served':22} note"
    )
    print(header)
    print("-" * len(header))
    for row in results:
        model = row["model"][:45]
        ok = "Y" if row.get("ok") else "N"
        score = (
            f"{row.get('passed')}/{row.get('total')}" if row.get("ok") else "-"
        )
        secs = f"{row.get('elapsed_s')}" if row.get("elapsed_s") is not None else "-"
        tokens = row.get("completion_tokens")
        tokens_text = str(tokens) if tokens is not None else "-"
        served = (row.get("served_model") or "-")[:21]
        if row.get("ok"):
            note = ""
            if row.get("served_model") and row["served_model"] != row["model"]:
                note = "ROUTED-ELSEWHERE"
            elif row.get("starved"):
                note = "STARVED(no visible text)"
            elif row.get("reasoning_leak"):
                note = "reasoning-leak"
            elif row.get("passed") != row.get("total"):
                failed = [
                    name
                    for name, value in (row.get("checks") or {}).items()
                    if not value
                ]
                note = "miss:" + ",".join(failed)
        else:
            note = f"{row.get('failure') or row.get('stage')}"
        print(f"{model:46} {ok:3} {score:5} {secs:6} {tokens_text:>7} {served:22} {note}")


async def _run(args: argparse.Namespace) -> int:
    from kait_os_main.core.llm_direct.providers.registry import get_provider_registry
    from kait_os_main.tools.openrouter_free_quota import (
        fetch_key_status,
        resolve_api_key,
        summarize,
    )

    api_key = resolve_api_key(args.provider, args.env_key)
    if not api_key:
        print(
            f"no API key resolved for provider '{args.provider}'", file=sys.stderr
        )
        return 2

    model_ids = load_free_model_ids()
    if args.only:
        wanted = [item.strip() for item in args.only.split(",") if item.strip()]
        model_ids = [model for model in model_ids if any(w in model for w in wanted)]
    if not model_ids:
        print("no models selected", file=sys.stderr)
        return 2

    try:
        before = summarize(fetch_key_status(api_key))
    except Exception as exc:  # noqa: BLE001 - budget read is advisory
        before = {}
        print(f"quota precheck failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    remaining = before.get("free_remaining")
    if isinstance(remaining, int) and remaining < len(model_ids):
        print(
            f"refusing to start: {len(model_ids)} models but only {remaining} free"
            " requests remain today",
            file=sys.stderr,
        )
        return 1

    registry = get_provider_registry()
    results: list[dict[str, Any]] = []
    for index, model_id in enumerate(model_ids, start=1):
        print(f"[{index}/{len(model_ids)}] {model_id} ...", file=sys.stderr, flush=True)
        results.append(
            await _probe_one(
                registry,
                model_id,
                api_key,
                max_tokens=args.max_tokens,
                timeout=args.timeout,
                max_retries=args.max_retries,
            )
        )
        if index < len(model_ids):
            # Free tier is 20 RPM; spacing avoids spending a request on a 429.
            await asyncio.sleep(args.delay)

    print()
    _print_table(results)

    try:
        after = summarize(fetch_key_status(api_key))
    except Exception:  # noqa: BLE001
        after = {}
    if after:
        print(
            f"\nfree daily requests: {after.get('free_used')}/{after.get('free_limit')}"
            f" used ({after.get('free_remaining')} remaining)"
        )

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"results": results, "quota": after}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"wrote {args.json_out}")

    healthy = sum(1 for row in results if row.get("ok"))
    print(f"\n{healthy}/{len(results)} models answered")
    return 0 if healthy else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--env-key", default=DEFAULT_ENV_KEY)
    parser.add_argument(
        "--only", default="", help="comma-separated substrings to select models"
    )
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument(
        "--max-retries",
        type=int,
        default=1,
        help="transport retries per model; a probe wants the first honest answer",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=3.5,
        help="seconds between models; free tier allows 20 requests/minute",
    )
    parser.add_argument("--json-out", default="")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
