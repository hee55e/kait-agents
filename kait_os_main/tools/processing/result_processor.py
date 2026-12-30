import importlib
import json
import logging
from typing import Any

from kait_os_main.core.common.content import extract_text
from kait_os_main.schemas.utcp_validation import is_io_validation_debug, validate_tool_io
from kait_os_main.tools.processing.search_formatter import SearchFormatter
from kait_os_main.tools.processing.structured_envelope import StructuredEnvelopeFormatter
from kait_os_main.tools.processing.web_content_extractor import WebContentExtractor

logger = logging.getLogger(__name__)


class ResultProcessor:
    """
    Handles post-processing of tool execution results:
    1. Schema validation and cleanup (removing internal fields)
    2. Applying post-processors (e.g., extracting web content, formatting search results)
    3. Optional debug validation
    """

    def __init__(self):
        self.search_formatter = SearchFormatter()
        self.web_extractor = WebContentExtractor()

    async def process_result(self, result: Any, manual: dict[str, Any], args: dict[str, Any], tool_name: str) -> Any:
        """
        Main entry point for result processing.
        """
        # 1. IO Validation & Schema Refining
        output_schema = manual.get("outputs", {})
        if output_schema and isinstance(result, dict):
            # Check for extra fields and log warnings. If the JSON Schema
            # explicitly allows additionalProperties, the compact tool envelope
            # owns those action-specific fields and they are not schema drift.
            additional_properties = output_schema.get("additionalProperties")
            allows_extra_fields = additional_properties is True or isinstance(
                additional_properties, dict
            )
            schema_fields = set(output_schema.get("properties", {}).keys())
            if schema_fields and not allows_extra_fields:
                allowed_fields = schema_fields | {"error"}
                extra_fields = set(result.keys()) - allowed_fields
                if extra_fields:
                    msg = f"[UTCP] {tool_name}: Output contains extra fields not in schema: {extra_fields} (allowed: {allowed_fields})"
                    if is_io_validation_debug():
                        logger.warning(msg)
                    else:
                        logger.debug(msg)

        # 2. Apply Post Processor (if defined in manual)
        # Note: manual usually has 'post_processor' field at root or inside provider?
        # In tool_executor, it was passing `post_processor`. I need to check where it came from.
        # It seems it was `manual.get("post_processor")`.
        post_processor_config = manual.get("post_processor")
        if post_processor_config:
            # We need the 'url' arg typically for web extraction.
            # Assuming 'url' is in args.
            url = args.get("url", "")
            processed = await self._apply_post_processor(post_processor_config, result, args, url)
            if processed is not None:
                result = processed

        # 3. Debug Validation
        if is_io_validation_debug():
            io_result = validate_tool_io(tool_name=tool_name, manual=manual, args=args, result=result, phase="both")
            io_result.log_if_invalid(tool_name, "io")

        return result

    async def _apply_post_processor(
        self, post_processor: dict[str, Any] | str, content: Any, args: dict[str, Any], url: str
    ) -> Any | None:
        """Apply specific post-processor logic."""

        processor_type = ""
        if isinstance(post_processor, dict):
            processor_type = post_processor.get("type", "").lower()
        else:
            processor_type = str(post_processor).lower()

        # Keep structured payload fidelity for formatter-based post processors.
        # extract_text(dict/list) drops most keys, so JSON-serialize first when possible.
        if isinstance(content, (dict, list)):
            try:
                str_content = json.dumps(content, ensure_ascii=False)
            except Exception:
                str_content = extract_text(content)
        else:
            str_content = extract_text(content)

        if processor_type in ["webpage_content_extractor", "webpage_full_content_extractor"]:
            config = self._prepare_extractor_config(post_processor if isinstance(post_processor, dict) else {}, args)
            return await self.web_extractor.extract(str_content, config, url)

        elif processor_type == "search_formatter":
            search_type = "generic"
            if isinstance(post_processor, dict):
                search_type = post_processor.get("search_type", "generic")
            return self.search_formatter.format_results(str_content, search_type)

        elif processor_type == "image_extractor":
            formatter = self._get_dynamic_formatter(processor_type)
            if formatter and hasattr(formatter, "format_response"):
                if isinstance(post_processor, dict):
                    try:
                        return formatter.format_response(str_content, post_processor)
                    except TypeError:
                        return formatter.format_response(str_content)
                return formatter.format_response(str_content)
            logger.debug("No formatter found for image_extractor post-processor")

        elif processor_type:
            # Dynamic formatter loading
            formatter = self._get_dynamic_formatter(processor_type)
            if formatter:
                # Assuming formatter has format_response method
                if hasattr(formatter, "format_response"):
                    if isinstance(post_processor, dict):
                        try:
                            return formatter.format_response(str_content, post_processor)
                        except TypeError:
                            return formatter.format_response(str_content)
                    return formatter.format_response(str_content)
            else:
                logger.debug(f"No formatter found for processor type: {processor_type}")

        return None
    def _prepare_extractor_config(self, processor_config: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
        """Prepare configuration for web extractor, supporting parameter substitution."""
        config = {}
        defaults = {
            "max_length": 0,
            "include_metadata": True,
            "include_images": False,
            "include_links": False,
            "chunk_size": 0,
            "remove_ads": True,
        }

        for key in defaults.keys():
            value = processor_config.get(key)
            if value is not None:
                # {param_name} substitution
                if isinstance(value, str) and value.startswith("{") and value.endswith("}"):
                    param_name = value[1:-1]
                    config[key] = args.get(param_name, defaults[key])
                else:
                    config[key] = value
            else:
                config[key] = defaults[key]

        return config

    def _get_dynamic_formatter(self, processor_type: str) -> Any | None:
        """Dynamically load formatter class based on type string."""
        builtin_formatters: dict[str, type[Any]] = {
            "structured_envelope": StructuredEnvelopeFormatter,
        }
        builtin_formatter = builtin_formatters.get(processor_type)
        if builtin_formatter is not None:
            return builtin_formatter()

        try:
            # 1. Prefer active processing boundary before legacy/deprecated formatter fallback.
            formatter_module_name = processor_type.replace("_extractor", "_formatter")
            module_candidates = (
                f"kait_os_main.tools.processing.{formatter_module_name}",
            )

            for module_path in module_candidates:
                try:
                    module = importlib.import_module(module_path)
                except ImportError:
                    continue

                for attr_name in dir(module):
                    if attr_name.endswith("Formatter") and not attr_name.startswith("_"):
                        formatter_class = getattr(module, attr_name)
                        if callable(formatter_class):
                            return formatter_class()

        except Exception as e:
            logger.debug(f"Failed to load formatter for {processor_type}: {e}")

        return None
