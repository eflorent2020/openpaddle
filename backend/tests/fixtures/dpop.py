"""Real ES256 access tokens and DPoP proofs for tests (alex-app.fr DESIGN.md §1/§2).

The Java reference client is alex-app.fr `backend/src/test/java/fr/alex_app/api/oauth/
DesktopApp.java`; this is its Python twin. Tokens are signed by a test issuer key whose
public JWK is served by `JwksServer`; proofs are signed by a per-identity "desktop" key
and bound to the token through `cnf.jkt` / `ath`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

ISSUER = "https://api.alex-app.test"
RESOURCE = "https://ocr.alex-app.fr"
SCOPE = "ocr:convert"
CLIENT_ID = "alex-desktop"


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def sha256_b64(value: str) -> str:
    return b64url(hashlib.sha256(value.encode("ascii")).digest())


class Key:
    """A P-256 key pair: the issuer signs tokens with it, the desktop app signs proofs."""

    def __init__(self, kid: str | None = None) -> None:
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.kid = kid or uuid.uuid4().hex
        numbers = self.private.public_key().public_numbers()
        self.jwk: dict[str, Any] = {
            "kty": "EC",
            "crv": "P-256",
            "x": b64url(numbers.x.to_bytes(32, "big")),
            "y": b64url(numbers.y.to_bytes(32, "big")),
        }

    def public_jwk(self, **extra: Any) -> dict[str, Any]:
        return {**self.jwk, **extra}

    def thumbprint(self) -> str:
        """RFC 7638: sha256 of the canonical members (crv, kty, x, y), base64url."""
        canonical = json.dumps(self.jwk, sort_keys=True, separators=(",", ":"))
        return b64url(hashlib.sha256(canonical.encode("utf-8")).digest())


class Issuer:
    """The test identity provider: one signing key, published through a JWKS."""

    def __init__(self, kid: str = "test-issuer-key") -> None:
        self.key = Key(kid=kid)

    def jwks(self) -> dict[str, Any]:
        return {"keys": [self.key.public_jwk(kid=self.key.kid, use="sig", alg="ES256")]}

    def access_token(
        self,
        client_key: Key,
        *,
        sub: str | None = None,
        sid: str | None = None,
        scope: str = SCOPE,
        roles: tuple[str, ...] | list[str] = ("CUSTOMER",),
        audience: str = RESOURCE,
        issuer: str = ISSUER,
        client_id: str = CLIENT_ID,
        expires_in: int = 300,
        claims: dict[str, Any] | None = None,
    ) -> str:
        now = int(time.time())
        payload: dict[str, Any] = {
            "iss": issuer,
            "sub": sub or str(uuid.uuid4()),
            "aud": audience,
            "client_id": client_id,
            "iat": now,
            "nbf": now,
            "exp": now + expires_in,
            "jti": uuid.uuid4().hex,
            "scope": scope,
            "roles": list(roles),
            "sid": sid or str(uuid.uuid4()),
            "cnf": {"jkt": client_key.thumbprint()},
        }
        if claims:
            payload.update(claims)
        return mint_token(self.key, payload)


def mint_token(
    key: Key, payload: dict[str, Any], *, typ: str = "at+jwt", kid: str | None = None
) -> str:
    """Low-level mint for negative tests (crafted headers/claims)."""
    return jwt.encode(
        payload, key.private, algorithm="ES256", headers={"typ": typ, "kid": kid or key.kid}
    )


def proof(
    key: Key,
    htm: str,
    htu: str,
    *,
    token: str | None = None,
    iat: int | None = None,
    jti: str | None = None,
    nonce: str | None = None,
    typ: str = "dpop+jwt",
    jwk: dict[str, Any] | None = None,
    claims: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "jti": jti or str(uuid.uuid4()),
        "htm": htm,
        "htu": htu,
        "iat": int(time.time()) if iat is None else iat,
    }
    if token is not None:
        payload["ath"] = sha256_b64(token)
    if nonce is not None:
        payload["nonce"] = nonce
    if claims:
        payload.update(claims)
    return jwt.encode(
        payload,
        key.private,
        algorithm="ES256",
        headers={"typ": typ, "jwk": jwk or key.public_jwk()},
    )


@dataclass
class Identity:
    issuer: Issuer
    key: Key
    token: str
    sub: str
    sid: str


def login(
    issuer: Issuer,
    *,
    sub: str | None = None,
    sid: str | None = None,
    scope: str = SCOPE,
    roles: tuple[str, ...] | list[str] = ("CUSTOMER",),
) -> Identity:
    key = Key()
    sub = sub or str(uuid.uuid4())
    sid = sid or str(uuid.uuid4())
    token = issuer.access_token(key, sub=sub, sid=sid, scope=scope, roles=roles)
    return Identity(issuer=issuer, key=key, token=token, sub=sub, sid=sid)


def auth_headers(identity: Identity, method: str, url: str) -> dict[str, str]:
    """One request's headers: a fresh proof every time (a jti serves once)."""
    return {
        "Authorization": f"DPoP {identity.token}",
        "DPoP": proof(identity.key, method.upper(), url, token=identity.token),
    }


class DpopTestClient(TestClient):
    """TestClient that mints a fresh DPoP proof per request (the jti is single-use).

    Set `.identity` to authenticate every request that carries no explicit Authorization
    header; requests with an explicit Authorization pass through untouched (negative
    tests present their own headers, including their own proof when needed).
    """

    identity: Identity | None = None

    def __init__(self, app: Any, base_url: str = RESOURCE, **kwargs: Any) -> None:
        # Requests go to the service's public URL: the proof's htu is AUTH_RESOURCE + path.
        super().__init__(app, base_url=base_url, **kwargs)

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        headers: dict[str, str] = dict(kwargs.get("headers") or {})
        if self.identity is not None and not any(k.lower() == "authorization" for k in headers):
            absolute = str(self.base_url.join(url)).split("?", 1)[0].split("#", 1)[0]
            headers.update(auth_headers(self.identity, method, absolute))
            kwargs["headers"] = headers
        return super().request(method, url, **kwargs)


class JwksServer:
    """A real local HTTP server for the issuer's JWKS: the app fetches it exactly as in
    production (PyJWKClient), and a test can rotate the published keys at any time."""

    def __init__(self, issuer: Issuer) -> None:
        self.issuer = issuer
        self._jwks = issuer.jwks()
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path != "/.well-known/jwks.json":
                    self.send_error(404)
                    return
                with server._lock:
                    body = json.dumps(server._jwks).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/jwk-set+json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # silence
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def jwks_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/.well-known/jwks.json"

    def set_jwks(self, jwks: dict[str, Any]) -> None:
        with self._lock:
            self._jwks = jwks

    def __enter__(self) -> JwksServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
