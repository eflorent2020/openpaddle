"""DPoP authentication through the API (e-actes.app DESIGN.md §2).

Every refusal is 401 INVALID_TOKEN with `WWW-Authenticate: DPoP error="invalid_token",
algs="ES256"` and the same message — the client never learns which check failed. A valid
token without the service scope or an allowed role is 403 INSUFFICIENT_SCOPE.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import jwt as pyjwt
from fastapi.testclient import TestClient

from tests.fixtures.dpop import (
    ISSUER,
    RESOURCE,
    Key,
    auth_headers,
    login,
    mint_token,
    proof,
)

ME = f"{RESOURCE}/v1/me"
WWW_INVALID = 'DPoP error="invalid_token", algs="ES256"'


def assert_invalid_token(response: Any) -> None:
    assert response.status_code == 401, response.text
    body = response.json()
    assert body["error"]["code"] == "INVALID_TOKEN"
    assert body["error"]["message"] == "Invalid access token."  # no detail on the check
    assert response.headers["WWW-Authenticate"] == WWW_INVALID
    assert response.headers["Cache-Control"] == "no-store"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


def test_me_returns_the_token_identity(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.get("/v1/me", headers=auth_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    identity = client.identity  # type: ignore[attr-defined]
    assert body["sub"] == identity.sub
    assert body["sid"] == identity.sid
    assert body["quota"] == {
        "monthly_credit_limit": 0,
        "credits_used_this_month": 0,
        "credits_remaining": None,
    }


def test_missing_authorization(client: TestClient) -> None:
    assert_invalid_token(client.get("/v1/me"))


def test_bearer_scheme_refused(client: TestClient, issuer: Any) -> None:
    """A DPoP-bound token must never be accepted as a bearer token (§2.1)."""
    identity = login(issuer)
    response = client.get(
        "/v1/me",
        headers={
            "Authorization": f"Bearer {identity.token}",
            "DPoP": proof(identity.key, "GET", ME, token=identity.token),
        },
    )
    assert_invalid_token(response)


def test_garbage_and_other_schemes(client: TestClient) -> None:
    for value in ("DPoP garbage", "Basic abc", "DPoP", "DPoP " + "x" * 9000):
        assert_invalid_token(client.get("/v1/me", headers={"Authorization": value}))


def test_valid_token_without_proof(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    assert_invalid_token(client.get("/v1/me", headers={"Authorization": f"DPoP {identity.token}"}))


def test_two_proofs_refused(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    headers = auth_headers(identity, "GET", ME)
    response = client.get(
        "/v1/me",
        headers=[
            ("Authorization", headers["Authorization"]),
            ("DPoP", headers["DPoP"]),
            ("DPoP", proof(identity.key, "GET", ME, token=identity.token)),
        ],
    )
    assert_invalid_token(response)


def test_proof_is_single_use(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    headers = auth_headers(identity, "GET", ME)
    assert client.get("/v1/me", headers=headers).status_code == 200
    assert_invalid_token(client.get("/v1/me", headers=headers))  # same jti replayed


def test_proof_htm_htu_ath_bound(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    token = identity.token
    wrong = [
        proof(identity.key, "POST", ME, token=token),  # htm
        proof(identity.key, "GET", f"{RESOURCE}/v1/usage", token=token),  # htu path
        proof(identity.key, "GET", "http://testserver/v1/me", token=token),  # htu host
        proof(identity.key, "GET", ME + "?x=1", token=token),  # htu carries no query
        proof(identity.key, "GET", ME, token=mint_token(issuer.key, {"sub": "other"})),  # ath
        proof(identity.key, "GET", ME),  # ath missing
        proof(identity.key, "GET", ME, token=token, iat=int(time.time()) - 120),  # iat old
        proof(identity.key, "GET", ME, token=token, iat=int(time.time()) + 120),  # iat future
    ]
    for bad in wrong:
        response = client.get("/v1/me", headers={"Authorization": f"DPoP {token}", "DPoP": bad})
        assert_invalid_token(response)


def test_proof_key_must_match_cnf_jkt(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    other = Key()
    response = client.get(
        "/v1/me",
        headers={
            "Authorization": f"DPoP {identity.token}",
            "DPoP": proof(other, "GET", ME, token=identity.token),
        },
    )
    assert_invalid_token(response)


def test_proof_header_and_jwk_rules(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    token = identity.token
    private_jwk = {**identity.key.jwk, "d": "not-a-real-private-part"}
    wrong = [
        proof(identity.key, "GET", ME, token=token, typ="jwt"),
        proof(identity.key, "GET", ME, token=token, jwk=private_jwk),
        proof(identity.key, "GET", ME, token=token, jwk={"kty": "RSA", "n": "x", "e": "AQAB"}),
        proof(identity.key, "GET", ME, token=token, claims={"jti": ""}),
    ]
    for bad in wrong:
        assert_invalid_token(
            client.get("/v1/me", headers={"Authorization": f"DPoP {token}", "DPoP": bad})
        )


def _token_headers(issuer: Any, identity: Any, token: str) -> dict[str, str]:
    return {
        "Authorization": f"DPoP {token}",
        "DPoP": proof(identity.key, "GET", ME, token=token),
    }


def test_token_header_rules(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "sub": identity.sub,
        "sid": identity.sid,
        "aud": RESOURCE,
        "client_id": "eactes-desktop",
        "exp": now + 300,
        "scope": "ocr:convert",
        "roles": ["CUSTOMER"],
        "cnf": {"jkt": identity.key.thumbprint()},
    }
    # typ must be at+jwt; alg must be ES256 (HS256 and none are never followed)
    for typ in ("jwt", "JWT", "dpop+jwt"):
        token = mint_token(issuer.key, payload, typ=typ)
        assert_invalid_token(client.get("/v1/me", headers=_token_headers(issuer, identity, token)))
    hs256 = pyjwt.encode(
        payload, "s" * 32, algorithm="HS256", headers={"typ": "at+jwt", "kid": issuer.key.kid}
    )
    assert_invalid_token(client.get("/v1/me", headers=_token_headers(issuer, identity, hs256)))
    # kid missing / unknown
    no_kid = pyjwt.encode(payload, issuer.key.private, algorithm="ES256", headers={"typ": "at+jwt"})
    assert_invalid_token(client.get("/v1/me", headers=_token_headers(issuer, identity, no_kid)))
    unknown_kid = mint_token(issuer.key, payload, kid="not-in-the-jwks")
    assert_invalid_token(
        client.get("/v1/me", headers=_token_headers(issuer, identity, unknown_kid))
    )


def test_token_claim_rules(client: TestClient, issuer: Any) -> None:
    identity = login(issuer)
    cases = [
        {"iss": "https://evil.test"},
        {"aud": "https://mcp.e-actes.app"},
        {"client_id": "another-client"},
        {"exp": int(time.time()) - 120},  # beyond the 60 s skew
        {"nbf": int(time.time()) + 120},
        {"sub": ""},
        {"sid": None},
        {"cnf": {}},
        {"cnf": {"jkt": ""}},
    ]
    for override in cases:
        token = issuer.access_token(
            identity.key, sub=identity.sub, sid=identity.sid, claims=override
        )
        assert_invalid_token(client.get("/v1/me", headers=_token_headers(issuer, identity, token)))
    # a token signed by another key (kid published, signature wrong)
    rogue = Key(kid=issuer.key.kid)
    token = mint_token(rogue, {"sub": identity.sub}, typ="at+jwt")
    assert_invalid_token(client.get("/v1/me", headers=_token_headers(issuer, identity, token)))


def test_scope_and_roles_are_403(client: TestClient, issuer: Any) -> None:
    for scope, roles in (("mcp:tools", ["CUSTOMER"]), ("ocr:convert", ["USER"]), ("", [])):
        identity = login(issuer, scope=scope, roles=roles)
        response = client.get("/v1/me", headers=auth_headers(identity, "GET", ME))
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
        assert response.headers["WWW-Authenticate"] == (
            'DPoP error="insufficient_scope", scope="ocr:convert", algs="ES256"'
        )


def test_freebie_role_allowed(client: TestClient, issuer: Any) -> None:
    identity = login(issuer, roles=["USER", "FREEBIE"])
    assert client.get("/v1/me", headers=auth_headers(identity, "GET", ME)).status_code == 200


def test_jwks_rotation(client: TestClient, issuer: Any, jwks_server: Any, app: Any) -> None:
    """Keys change on every API restart: an unknown kid refetches the JWKS (§2.3),
    at most once per minute — driven here with a fake monotonic clock."""
    from app.core.dpop import DpopAuthenticator, DpopConfig, DpopProofs, JwksKeys
    from tests.fixtures.dpop import Issuer

    fake_clock = [1000.0]
    config = DpopConfig.from_settings(app.state.settings)
    app.state.dpop_auth = DpopAuthenticator(
        config,
        JwksKeys(config.jwks_url, clock=lambda: fake_clock[0]),
        DpopProofs(),
    )

    old_identity = login(issuer)
    assert client.get("/v1/me", headers=auth_headers(old_identity, "GET", ME)).status_code == 200

    rotated = Issuer(kid=f"rotated-{uuid.uuid4().hex[:8]}")
    jwks_server.set_jwks(rotated.jwks())
    try:
        # less than a minute since the last fetch: the unknown kid is refused, no refetch
        assert_invalid_token(client.get("/v1/me", headers=auth_headers(login(rotated), "GET", ME)))
        fake_clock[0] += 61.0
        new_identity = login(rotated)
        assert (
            client.get("/v1/me", headers=auth_headers(new_identity, "GET", ME)).status_code == 200
        )
        # the old kid is gone from the JWKS; the refetch just happened: refused again
        assert_invalid_token(client.get("/v1/me", headers=auth_headers(old_identity, "GET", ME)))
    finally:
        jwks_server.set_jwks(issuer.jwks())


def test_convert_requires_auth(client: TestClient) -> None:
    response = client.post(
        "/v1/convert", files={"file": ("x.docx", b"x", "application/octet-stream")}
    )
    assert_invalid_token(response)
