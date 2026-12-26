"""FastAPI 错误响应辅助：统一错误结构 `{"error": {"message","type","code"}}`。"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse


def error_response(status_code: int, message: str, *,
                   error_type: str = "api_error",
                   code: str = "error") -> JSONResponse:
    """构造统一结构化的 HTTP 错误响应。"""
    return JSONResponse(
        status_code=status_code,
        content={"error": {"message": message, "type": error_type, "code": code}},
    )


def not_found(message: str) -> JSONResponse:
    """404 资源不存在。"""
    return error_response(404, message, error_type="not_found", code="not_found")


def conflict(message: str) -> JSONResponse:
    """409 状态冲突。"""
    return error_response(409, message, error_type="conflict", code="conflict")


def bad_request(message: str) -> JSONResponse:
    """400 参数非法。"""
    return error_response(400, message, error_type="bad_request", code="bad_request")


async def handle_exception(_: Request, exc: Exception) -> JSONResponse:
    """全局异常兜底处理器（避免裸 500 无结构）。"""
    return error_response(500, str(exc), error_type="internal_error",
                          code="internal_error")


__all__ = ["bad_request", "conflict", "error_response", "handle_exception", "not_found"]
