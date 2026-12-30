from __future__ import annotations

import json
from collections.abc import Callable

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from kait_os_main.utils.logger import summarize_tool_args


def get_friendly_validation_message(err_type: str, msg: str, field: str, value=None) -> str:
    """FastAPI 검증 에러를 사용자 친화 메시지로 변환."""
    _ = value
    type_messages = {
        "missing": f"'{field}' 필드가 필요합니다.",
        "string_type": f"'{field}'는 문자열이어야 합니다.",
        "int_type": f"'{field}'는 정수여야 합니다.",
        "float_type": f"'{field}'는 숫자여야 합니다.",
        "bool_type": f"'{field}'는 true 또는 false여야 합니다.",
        "dict_type": f"'{field}'는 객체(object)여야 합니다.",
        "list_type": f"'{field}'는 배열(array)이어야 합니다.",
        "literal_error": f"'{field}'의 값이 허용된 범위에 없습니다.",
        "value_error": f"'{field}'의 값이 유효하지 않습니다: {msg}",
        "json_invalid": f"'{field}'의 JSON 형식이 올바르지 않습니다.",
        "uuid_parsing": f"'{field}'는 유효한 UUID 형식이어야 합니다.",
        "url_parsing": f"'{field}'는 유효한 URL이어야 합니다.",
    }

    for key in type_messages:
        if key in err_type:
            return type_messages[key]

    return f"'{field}': {msg}"


def build_validation_exception_handler(logger) -> Callable[[Request, RequestValidationError], JSONResponse]:
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        logger.error("🔴 VALIDATION ERROR on %s", request.url.path)
        logger.error("🔴 Method: %s", request.method)
        logger.debug("🔴 Headers: %s", summarize_tool_args(dict(request.headers)))

        try:
            body = await request.body()
            if body:
                try:
                    body_json = json.loads(body)
                    logger.error(
                        "🔴 Request body: format=json bytes=%s shape=%s",
                        len(body),
                        summarize_tool_args(body_json),
                    )
                except json.JSONDecodeError:
                    logger.error("🔴 Request body: format=non_json bytes=%s", len(body))
                except Exception as ex:
                    logger.error("🔴 Unexpected error reading body: error_type=%s", type(ex).__name__)
        except Exception as ex:
            logger.error("🔴 Could not read request body: error_type=%s", type(ex).__name__)

        friendly_errors = []
        for error in exc.errors():
            loc = error.get("loc", ())
            field_path = " → ".join(str(x) for x in loc) if loc else "전체"
            msg = error.get("msg", "")
            err_type = error.get("type", "")

            logger.error("  - Field: %s type=%s", field_path, err_type)

            friendly_msg = get_friendly_validation_message(err_type, msg, field_path, error.get("input"))

            error_dict = dict(error)
            if "ctx" in error_dict and "error" in error_dict["ctx"]:
                error_dict["ctx"]["error"] = str(error_dict["ctx"]["error"])

            friendly_errors.append({"field": field_path, "message": friendly_msg, "type": err_type, "raw": error_dict})

        return JSONResponse(
            status_code=422,
            content={
                "success": False,
                "error_type": "validation_error",
                "message": f"요청 검증 실패: {len(friendly_errors)}개의 문제가 발견되었습니다.",
                "details": friendly_errors,
                "detail": [e["raw"] for e in friendly_errors],
            },
        )

    return validation_exception_handler
