from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from app.core.logging import logger


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, object]
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


# ADDED: Services supply only public messages and details.
class AppError(Exception):
    def __init__(
        self,
        code: str,
        http_status: int,
        message: str,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.message = message
        self.details = details or {}


HTTP_CODES = {
    401: "UNAUTHENTICATED",
    413: "PAYLOAD_TOO_LARGE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    500: "INTERNAL",
}


def error_response(request_id: str, exc: Exception) -> JSONResponse:
    headers = {"X-Request-ID": request_id}
    details: dict[str, object] = {}
    if isinstance(exc, AppError):
        status, code, message, details = exc.http_status, exc.code, exc.message, exc.details
    elif isinstance(exc, RequestValidationError):
        # FIXED: Required OpenAPI headers retain their domain-specific HTTP errors.
        missing = {
            err["loc"][-1]
            for err in exc.errors()
            if err["type"] == "missing" and err["loc"][:1] == ("header",)
        }
        if "Idempotency-Key" in missing:
            status, code, message = (
                400,
                "IDEMPOTENCY_KEY_REQUIRED",
                "Supply a valid Idempotency-Key",
            )
        elif "X-Signature" in missing:
            status, code, message = 401, "INVALID_SIGNATURE", "Invalid signature"
        else:
            status, code, message = 422, "VALIDATION_ERROR", "Invalid request"
            for issue in exc.errors():
                if issue["type"] == "profile_fields":
                    # Expose only fixed hints and field names from our profile validators.
                    message = issue["msg"]
                    details["fields"] = issue["ctx"]["fields"]
                    logger.info("profile_invalid", fields=details["fields"])
                    break
    elif isinstance(exc, HTTPException):
        status = exc.status_code
        # FastAPI reports invalid JSON byte encoding as a parsing error.
        if status == 400 and isinstance(exc.__cause__, UnicodeDecodeError):
            status = 422
        reason = HTTPStatus(status) if status in HTTPStatus else None
        code = HTTP_CODES.get(status, reason.name if reason else "HTTP_ERROR")
        message = reason.phrase if reason else "Request failed"
        headers.update(exc.headers or {})
    else:
        status, code, message = 500, "INTERNAL", "Internal server error"

    if status >= 500:
        logger.error(
            "request_failed", request_id=request_id, status=status, error=type(exc).__name__
        )
    error = ErrorDetail(code=code, message=message, details=details, request_id=request_id)
    response = JSONResponse(
        ErrorResponse(error=error).model_dump(mode="json"), status_code=status, headers=headers
    )
    # FIXED: Response headers compare names case-insensitively.
    if status == 429 and "retry_after" in details:
        response.headers["Retry-After"] = str(details["retry_after"])
        response.headers["X-RateLimit-Remaining"] = "0"
    if status in (429, 503):
        response.headers.setdefault("Retry-After", "1")
    return response


async def handle_error(request: Request, exc: Exception) -> JSONResponse:
    return error_response(request.state.request_id, exc)


def register_error_handlers(app: FastAPI) -> None:
    for error in (AppError, RequestValidationError, HTTPException, Exception):
        app.add_exception_handler(error, handle_error)
