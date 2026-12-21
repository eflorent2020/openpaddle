"""FastAPI dependencies: DPoP authentication (e-actes.app DESIGN.md §2).

No DB session: the token and its proof are verified offline against the issuer's JWKS.
"""

from __future__ import annotations

from fastapi import Request

from app.core.dpop import AuthPrincipal, DpopAuthenticator


def external_url(request: Request) -> str:
    """The URL the client saw — the proof's `htu`: scheme + host + path, no query or
    fragment. Behind Caddy, `X-Forwarded-Proto`/`X-Forwarded-Host` carry the external
    scheme and host; in production only the proxy can reach the container (DEPLOY.md),
    so these headers are trusted."""
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
    host = (
        (
            request.headers.get("x-forwarded-host")
            or request.headers.get("host")
            or request.url.netloc
        )
        .split(",")[0]
        .strip()
    )
    return f"{scheme}://{host}{request.url.path}"


def require_auth(request: Request) -> AuthPrincipal:
    authenticator: DpopAuthenticator = request.app.state.dpop_auth
    return authenticator.authenticate(
        request.headers.get("Authorization"),
        request.headers.getlist("DPoP"),
        request.method,
        external_url(request),
    )
