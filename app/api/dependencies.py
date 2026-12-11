"""FastAPI dependencies: authentication in a short session (closed before conversion)."""

from __future__ import annotations

from fastapi import Request

from app.core.config import Settings
from app.services import api_key_service
from app.services.api_key_service import AuthContext


def require_auth(request: Request) -> AuthContext:
    settings: Settings = request.app.state.settings
    factory = request.app.state.session_factory
    with factory() as session:
        return api_key_service.authenticate(session, request.headers.get("Authorization"), settings)
