"""业务错误，由路由层映射为 HTTP 状态码。"""
from __future__ import annotations


class ApiError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, details: list | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or []


class NotFoundError(ApiError):
    status_code = 404
    code = "not_found"


class ConflictError(ApiError):
    status_code = 409
    code = "conflict"


class RuleMismatchError(ApiError):
    status_code = 422
    code = "rule_mismatch"
