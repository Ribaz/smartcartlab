# dashboard_auth/basic_auth.py
# HTTP Basic login shared by the social and task dashboards.

from __future__ import annotations

import base64
import binascii
import logging
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

from config.settings import DASHBOARD_PASSWORD, DASHBOARD_USER

logger = logging.getLogger(__name__)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _has_valid_credentials(request: Request) -> bool:
    """Check the Authorization header against the configured login."""
    scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return False

    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return False

    expected = f"{DASHBOARD_USER}:{DASHBOARD_PASSWORD}".encode()
    return secrets.compare_digest(decoded, expected)


def _is_cross_site(request: Request) -> bool:
    """
    Tell whether a browser sent this request from another site.

    Browsers attach the saved login to forms posted by any page, so the login
    alone does not prove that the request comes from the dashboard.
    """
    origin = request.headers.get("origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()


def require_login(app: FastAPI) -> None:
    """Protect every route of a dashboard. Without a password, deny access."""
    if not DASHBOARD_PASSWORD:
        logger.error("DASHBOARD_PASSWORD is not set: the dashboard denies all access.")

    @app.middleware("http")
    async def check_login(request: Request, call_next):
        if not DASHBOARD_PASSWORD:
            return PlainTextResponse(
                "Dashboard bloccata: imposta DASHBOARD_PASSWORD nel file .env e riavviala.",
                status_code=503,
            )

        if not _has_valid_credentials(request):
            return PlainTextResponse(
                "Accesso negato.",
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="SmartCartLab", charset="UTF-8"'
                },
            )

        if request.method not in SAFE_METHODS and _is_cross_site(request):
            return PlainTextResponse(
                "Richiesta bloccata: arriva da un altro sito.",
                status_code=403,
            )

        return await call_next(request)
