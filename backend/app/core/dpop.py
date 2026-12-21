"""DPoP-bound ES256 access tokens issued by e-actes.app (DESIGN.md §2).

The API (`api.e-actes.app`) is the identity provider of the e-actes services; this
service only verifies, offline, what it presents. For every request, in this order:

1. `Authorization: DPoP <jwt>` — never `Bearer`: a DPoP-bound token must not be
   accepted as a bearer token;
2. JOSE header: `alg` exactly ES256, `typ` exactly `at+jwt`, a `kid` — checked before
   any key lookup, so `none`, HS256 and embedded keys (`jwk`/`jku`/`x5u`) are ignored,
   never followed;
3. signature by the JWKS entry carrying that `kid` (cached ≤ 10 min; an unknown `kid`
   refetches at most once per minute — keys rotate daily and on every API restart);
4. claims: `iss`, `aud` containing this service's resource, `exp`/`nbf` (60 s clock
   skew max), `client_id`;
5. the DPoP proof (exactly one `DPoP` header): public P-256 key, valid signature,
   `htm`/`htu` of this request, `iat` within ±60 s, `ath` = sha256(the access token),
   `jti` never seen in the last 5 min, RFC 7638 thumbprint = the token's `cnf.jkt`;
6. authorization: the service scope and an allowed role — otherwise 403;
7. identity for logs and quotas: `sub` (user UUID) and `sid` (device).

Any failure of 1–5 answers 401 `WWW-Authenticate: DPoP error="invalid_token",
algs="ES256"` without telling the client which check failed (the reason stays in the
debug log). Neither the token nor the proof is ever logged.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, EllipticCurvePublicKey
from jwt import PyJWK, PyJWKClient, PyJWKSet

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)

SKEW_SECONDS = 60.0  # exp / nbf / proof iat clock skew (design §2.4/§2.5)
REPLAY_SECONDS = 300.0  # a proof jti is remembered 5 min (design §2.5)
_MAX_TOKEN_LENGTH = 8192
_MAX_PROOF_LENGTH = 4096
_MAX_JTI_LENGTH = 256
_MAX_SEEN = 50_000  # bounded replay set: full -> refuse (closed, never open)
_PRUNE_EVERY = 60.0  # prune expired jti at most once per minute, never per request

_WWW_INVALID = 'DPoP error="invalid_token", algs="ES256"'


@dataclass(frozen=True)
class AuthPrincipal:
    """Identity for logs and quotas (design §2.7) — never the token or the proof."""

    sub: str  # user UUID
    sid: str  # device (grant) id


@dataclass(frozen=True)
class DpopConfig:
    issuer: str
    jwks_url: str
    resource: str
    client_id: str
    scope: str
    roles: frozenset[str]

    @classmethod
    def from_settings(cls, settings: Settings) -> DpopConfig:
        return cls(
            issuer=settings.auth_issuer,
            jwks_url=settings.auth_jwks_url,
            resource=settings.auth_resource,
            client_id=settings.auth_client_id,
            scope=settings.auth_scope,
            roles=frozenset(settings.auth_roles),
        )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sha256_b64(value: str) -> str:
    """`ath`: base64url(sha256(the access token)) — RFC 9449 §4.2."""
    return _b64url(hashlib.sha256(value.encode("ascii")).digest())


def _thumbprint(jwk: dict[str, Any]) -> str:
    """RFC 7638 thumbprint: sha256 of the canonical JWK (crv, kty, x, y — that order,
    no spaces), base64url. Extra JWK members (kid, use, alg…) do not take part."""
    canonical = json.dumps(
        {"crv": jwk["crv"], "kty": "EC", "x": jwk["x"], "y": jwk["y"]}, separators=(",", ":")
    )
    return _b64url(hashlib.sha256(canonical.encode("utf-8")).digest())


def _invalid_token(reason: str) -> AppError:
    # The reason is for the server log only: the client never learns which check failed.
    logger.debug("dpop_denied", extra={"reason": reason})
    return AppError(
        "INVALID_TOKEN",
        headers={"WWW-Authenticate": _WWW_INVALID, "Cache-Control": "no-store"},
    )


class JwksKeys:
    """The issuer's public P-256 keys, by `kid`, from `/.well-known/jwks.json`.

    Cache ≤ 10 min; a refetch (expired cache or unknown kid) is attempted at most once
    per minute, by one thread, outside the lock (requests never queue behind the network).
    While fetches fail, the last good set serves at most `STALE_SECONDS` more: a key the
    issuer has since rotated out is not trusted indefinitely, and a network error never
    opens access.
    """

    CACHE_SECONDS = 600.0
    RELOAD_SECONDS = 60.0
    STALE_SECONDS = 3600.0

    def __init__(
        self,
        url: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        fetch: Callable[[], dict[str, Any]] | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._url = url
        self._clock = clock
        self._fetch: Callable[[], dict[str, Any]] = (
            fetch or PyJWKClient(url, cache_jwk_set=False, timeout=timeout).fetch_data
        )
        self._lock = threading.Lock()
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at = float("-inf")
        self._last_attempt = float("-inf")

    def key_for(self, kid: str) -> PyJWK | None:
        with self._lock:
            now = self._clock()
            age = now - self._fetched_at
            known = self._keys.get(kid) if age < self.STALE_SECONDS else None
            if known is not None and age < self.CACHE_SECONDS:
                return known
            if now - self._last_attempt < self.RELOAD_SECONDS:
                return known  # a fetch started less than a minute ago: no new attempt
            self._last_attempt = now
        try:
            parsed = self._parse(self._fetch())
        except Exception:
            logger.warning("jwks_fetch_failed", extra={"url": self._url})
            return known  # the last good set, within STALE_SECONDS
        with self._lock:
            self._keys = parsed
            self._fetched_at = now
        return parsed.get(kid)

    @staticmethod
    def _parse(raw: dict[str, Any]) -> dict[str, PyJWK]:
        """Only public P-256 keys with a kid: RSA, other curves and a private part
        published by mistake are never used to verify a signature."""
        keys: dict[str, PyJWK] = {}
        for jwk in PyJWKSet.from_dict(raw).keys:
            if (
                jwk.key_type == "EC"
                and isinstance(jwk.key, EllipticCurvePublicKey)
                and isinstance(jwk.key.curve, SECP256R1)
                and jwk.key_id
            ):
                keys[jwk.key_id] = jwk
        return keys


class DpopProofs:
    """The request's DPoP proof (design §2.5, RFC 9449): it proves the caller holds the
    private key the token is bound to. A `jti` serves once; the seen set is bounded and
    pruned at most once per minute."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        max_seen: int = _MAX_SEEN,
    ) -> None:
        self._clock = clock
        self._max_seen = max_seen
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}  # jti -> when it can be forgotten
        self._pruned_at = float("-inf")

    def verify(
        self,
        header_values: list[str],
        method: str,
        url: str,
        token_hash: str,
        bound_jkt: str,
    ) -> None:
        proof = self._only_proof(header_values)
        header = self._header(proof)
        key = self._public_p256(header.get("jwk"))
        claims = self._claims(proof, key)
        jti = self._text(claims, "jti")
        if not jti or len(jti) > _MAX_JTI_LENGTH:
            raise _invalid_token("proof: jti missing or too long")
        if self._text(claims, "htm") != method or self._text(claims, "htu") != url:
            raise _invalid_token("proof: htm/htu differ from this request")
        iat = claims.get("iat")
        now = self._clock()
        if not isinstance(iat, (int, float)) or abs(now - iat) > SKEW_SECONDS:
            raise _invalid_token("proof: iat outside the ±60 s window")
        if self._text(claims, "ath") != token_hash:
            raise _invalid_token("proof: ath differs from the presented token")
        if _thumbprint(header["jwk"]) != bound_jkt:
            raise _invalid_token("proof: signed by another key than cnf.jkt")
        self._remember(jti, now)

    def tracked(self) -> int:
        with self._lock:
            return len(self._seen)

    @staticmethod
    def _only_proof(header_values: list[str]) -> str:
        if not header_values:
            raise _invalid_token("DPoP header missing")
        if len(header_values) > 1:
            raise _invalid_token("more than one DPoP header")
        proof = header_values[0].strip()
        if not proof or len(proof) > _MAX_PROOF_LENGTH:
            raise _invalid_token("proof empty or too long")
        return proof

    @staticmethod
    def _header(proof: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(proof)
        except jwt.PyJWTError as exc:
            raise _invalid_token("proof unreadable") from exc
        if header.get("typ") != "dpop+jwt" or header.get("alg") != "ES256":
            raise _invalid_token("proof: typ must be dpop+jwt and alg ES256")
        return header

    @staticmethod
    def _public_p256(jwk: Any) -> Any:
        if (
            not isinstance(jwk, dict)
            or jwk.get("kty") != "EC"
            or jwk.get("crv") != "P-256"
            or "d" in jwk
            or not isinstance(jwk.get("x"), str)
            or not isinstance(jwk.get("y"), str)
        ):
            raise _invalid_token("proof: jwk must be a public P-256 key")
        try:
            return PyJWK(jwk).key
        except Exception as exc:
            raise _invalid_token("proof: jwk is not a usable P-256 key") from exc

    @staticmethod
    def _claims(proof: str, key: Any) -> dict[str, Any]:
        try:
            return jwt.decode(
                proof,
                key,
                algorithms=["ES256"],
                # verify_iat off: PyJWT rejects any future iat (no leeway); the ±60 s
                # window of design §2.5 is checked in `verify`.
                options={
                    "verify_aud": False,
                    "verify_iat": False,
                    "require": ["jti", "htm", "htu", "iat", "ath"],
                },
            )
        except jwt.PyJWTError as exc:
            raise _invalid_token("proof: signature or claims invalid") from exc

    @staticmethod
    def _text(claims: dict[str, Any], name: str) -> str | None:
        value = claims.get(name)
        return value if isinstance(value, str) and value else None

    def _remember(self, jti: str, now: float) -> None:
        with self._lock:
            if now - self._pruned_at >= _PRUNE_EVERY:
                self._seen = {j: until for j, until in self._seen.items() if until > now}
                self._pruned_at = now
            if len(self._seen) >= self._max_seen:
                raise _invalid_token("proof: replay set full")
            if jti in self._seen:
                raise _invalid_token("proof: jti already used")
            self._seen[jti] = now + REPLAY_SECONDS


class DpopAuthenticator:
    """Design §2 checks 1–7, in order. `authenticate` returns the accepted principal or
    raises `AppError` (401 invalid_token / 403 insufficient_scope)."""

    def __init__(
        self,
        config: DpopConfig,
        keys: JwksKeys,
        proofs: DpopProofs,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._keys = keys
        self._proofs = proofs
        self._clock = clock

    @classmethod
    def from_settings(cls, settings: Settings) -> DpopAuthenticator:
        config = DpopConfig.from_settings(settings)
        return cls(config, JwksKeys(config.jwks_url), DpopProofs())

    def authenticate(
        self,
        authorization: str | None,
        proof_headers: list[str],
        method: str,
        url: str,
    ) -> AuthPrincipal:
        token = self._access_token(authorization)
        kid = self._token_header(token)
        key = self._keys.key_for(kid)
        if key is None:
            raise _invalid_token("kid unknown to the JWKS")
        claims = self._token_claims(token, key)
        self._proofs.verify(proof_headers, method, url, _sha256_b64(token), self._bound_jkt(claims))
        self._check_scope_and_roles(claims)
        return AuthPrincipal(sub=claims["sub"], sid=claims["sid"])

    @staticmethod
    def _access_token(authorization: str | None) -> str:
        """§2.1 — the DPoP scheme only: a key-bound token is never presented as Bearer."""
        if not authorization or not authorization.strip():
            raise _invalid_token("Authorization header missing")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "dpop":
            raise _invalid_token("scheme is not DPoP")
        token = token.strip()
        if not token or len(token) > _MAX_TOKEN_LENGTH:
            raise _invalid_token("token empty or too long")
        return token

    @staticmethod
    def _token_header(token: str) -> str:
        """§2.2 — the JOSE header, before any key lookup."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise _invalid_token("token unreadable") from exc
        if header.get("alg") != "ES256":
            raise _invalid_token("alg is not ES256")
        if header.get("typ") != "at+jwt":
            raise _invalid_token("typ is not at+jwt")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip() or len(kid) > 256:
            raise _invalid_token("kid missing")
        return kid

    def _token_claims(self, token: str, key: PyJWK) -> dict[str, Any]:
        """§2.3/§2.4 — signature, issuer, audience, validity window, client, identity."""
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["ES256"],
                audience=self.config.resource,
                issuer=self.config.issuer,
                leeway=SKEW_SECONDS,
                options={"require": ["exp", "iss", "aud", "sub", "sid", "client_id", "cnf"]},
            )
        except jwt.PyJWTError as exc:
            raise _invalid_token("token signature or claims invalid") from exc
        if claims.get("client_id") != self.config.client_id:
            raise _invalid_token("client_id differs")
        for name in ("sub", "sid"):
            if not isinstance(claims.get(name), str) or not claims[name].strip():
                raise _invalid_token("sub and sid required (logs, quotas)")
        return claims

    @staticmethod
    def _bound_jkt(claims: dict[str, Any]) -> str:
        cnf = claims.get("cnf")
        jkt = cnf.get("jkt") if isinstance(cnf, dict) else None
        if not isinstance(jkt, str) or not jkt.strip():
            raise _invalid_token("cnf.jkt missing from the token")
        return jkt

    def _check_scope_and_roles(self, claims: dict[str, Any]) -> None:
        """§2.6 — the token is valid: a missing scope or role is a 403, not a 401."""
        scope = claims.get("scope")
        granted = scope.split(" ") if isinstance(scope, str) else []
        roles = claims.get("roles")
        if self.config.scope not in granted:
            reason = "scope missing"
        elif not (isinstance(roles, list) and any(r in self.config.roles for r in roles)):
            reason = "no allowed role"
        else:
            return
        logger.debug("dpop_denied", extra={"reason": reason})
        raise AppError(
            "INSUFFICIENT_SCOPE",
            headers={
                "WWW-Authenticate": (
                    f'DPoP error="insufficient_scope", scope="{self.config.scope}", algs="ES256"'
                ),
                "Cache-Control": "no-store",
            },
        )
