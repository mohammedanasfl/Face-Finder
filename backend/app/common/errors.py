"""One error format for the whole API (RFC 7807 "problem details").

Every error response looks like this, so the frontend handles them all the same way:

    HTTP/1.1 404 Not Found
    Content-Type: application/problem+json

    {"type": "about:blank", "title": "Not Found", "status": 404,
     "detail": "Event not found"}

In service code, raise `AppError(...)` or one of the shortcuts below.
"""

import logging
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)


class AppError(Exception):
    """An error that should reach the client as a clean HTTP response."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.headers = headers


def not_found(thing: str = "Resource") -> AppError:
    return AppError(404, f"{thing} not found")


def unauthorized(detail: str = "Not authenticated") -> AppError:
    # The WWW-Authenticate header tells clients which kind of credentials to send.
    return AppError(401, detail, headers={"WWW-Authenticate": "Bearer"})


def problem_response(
    status_code: int,
    detail: str | None,
    *,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": HTTPStatus(status_code).phrase,
        "status": status_code,
        "detail": detail,
        **(extra or {}),
    }
    return JSONResponse(
        body, status_code=status_code, headers=headers, media_type="application/problem+json"
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return problem_response(exc.status_code, exc.detail, headers=exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        # FastAPI's own errors (404 for unknown URLs, 405 wrong method, ...)
        headers = dict(exc.headers) if exc.headers else None
        return problem_response(exc.status_code, str(exc.detail), headers=headers)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # 422: the request body, query or headers didn't match the schema.
        return problem_response(
            422,
            "The request is not valid. See 'errors' for details.",
            extra={"errors": jsonable_encoder(exc.errors())},
        )
