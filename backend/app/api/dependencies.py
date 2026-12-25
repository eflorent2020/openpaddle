"""FastAPI dependencies: DPoP authentication (alex-app.fr DESIGN.md §2).

No DB session: the token and its proof are verified offline against the issuer's JWKS.
"""

from __future__ import annotations

from fastapi import Request

from app.core.dpop import AuthPrincipal, DpopAuthenticator


def require_auth(request: Request) -> AuthPrincipal:
    """The proof's `htu` must be this service's public URL (AUTH_RESOURCE) + the path:
    it never comes from Host / X-Forwarded-* headers, which a client could set."""
    authenticator: DpopAuthenticator = request.app.state.dpop_auth
    return authenticator.authenticate(
        request.headers.get("Authorization"),
        request.headers.getlist("DPoP"),
        request.method,
        authenticator.config.resource.rstrip("/") + request.url.path,
    )
