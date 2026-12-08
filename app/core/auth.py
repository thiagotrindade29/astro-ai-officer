"""Optional API token (ASTRO_API_TOKEN). Unset: no check, as before (127.0.0.1 only)."""

import hmac
import logging
import os

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)

# Open without a token: the panel's own files (no data in them), the JSON root/health
# status and the API docs. Everything else (tasks, agents, executions, dashboard data,
# /health/ai, /health/sandbox) needs the token when one is configured.
_OPEN_EXACT = {"/", "/health", "/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
_OPEN_PREFIXES = ("/dashboard-ui",)


def configured_token():
    return os.getenv("ASTRO_API_TOKEN", "").strip()


def is_open_path(path):
    return path in _OPEN_EXACT or path.startswith(_OPEN_PREFIXES)


def token_matches(header, token):
    scheme, _, value = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not value:
        return False
    return hmac.compare_digest(value.strip().encode("utf-8"), token.encode("utf-8"))


class ApiTokenMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        token = configured_token()
        if not token or request.method == "OPTIONS" or is_open_path(request.url.path):
            return await call_next(request)
        if token_matches(request.headers.get("authorization"), token):
            return await call_next(request)
        client = request.client.host if request.client else "-"
        logger.warning("auth_rejected method=%s path=%s client=%s",
                       request.method, request.url.path, client)
        return JSONResponse(
            status_code=401,
            content={"detail": {"code": "auth_required",
                                "message": "API token required (Authorization: Bearer ...)."}},
            headers={"WWW-Authenticate": "Bearer"},
        )
