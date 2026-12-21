"""DPoP verifier internals (e-actes.app DESIGN.md §2): JWKS cache rhythm, bounded
replay set, and the external URL (htu) behind the reverse proxy."""

from __future__ import annotations

import time
from typing import Any

import pytest
from starlette.datastructures import Headers
from starlette.requests import Request

from app.api.dependencies import external_url
from app.core.dpop import (
    REPLAY_SECONDS,
    DpopAuthenticator,
    DpopConfig,
    DpopProofs,
    JwksKeys,
    _sha256_b64,
    _thumbprint,
)
from app.core.exceptions import AppError
from tests.fixtures.dpop import ISSUER, RESOURCE, Issuer, Key, login, proof

CONFIG = DpopConfig(
    issuer=ISSUER,
    jwks_url="http://jwks.test/.well-known/jwks.json",
    resource=RESOURCE,
    client_id="eactes-desktop",
    scope="ocr:convert",
    roles=frozenset({"CUSTOMER", "FREEBIE"}),
)
URL = "https://ocr.e-actes.app/v1/convert"


def make_authenticator(
    issuer: Issuer,
    *,
    clock: Any = None,
    fetch: Any = None,
    max_seen: int = 50_000,
) -> DpopAuthenticator:
    keys = JwksKeys(
        CONFIG.jwks_url,
        clock=clock or time.monotonic,
        fetch=fetch or issuer.jwks,
    )
    return DpopAuthenticator(CONFIG, keys, DpopProofs(max_seen=max_seen))


def call(auth: DpopAuthenticator, identity: Any, **overrides: Any) -> Any:
    headers = {
        "Authorization": f"DPoP {identity.token}",
        "DPoP": proof(identity.key, "POST", URL, token=identity.token, **overrides),
    }
    return auth.authenticate(headers["Authorization"], [headers["DPoP"]], "POST", URL)


def test_accepts_a_valid_token_and_proof() -> None:
    issuer = Issuer()
    auth = make_authenticator(issuer)
    identity = login(issuer)
    principal = call(auth, identity)
    assert principal.sub == identity.sub and principal.sid == identity.sid


def test_jwks_failure_keeps_the_last_good_set() -> None:
    """A network error never opens access: known keys keep working, unknown ones fail."""
    issuer = Issuer()
    state = {"fail": False}

    def fetch() -> dict[str, Any]:
        if state["fail"]:
            raise OSError("jwks unreachable")
        return issuer.jwks()

    clock = [1000.0]
    auth = make_authenticator(issuer, clock=lambda: clock[0], fetch=fetch)
    identity = login(issuer)
    assert call(auth, identity).sub == identity.sub

    state["fail"] = True
    clock[0] += 601.0  # cache expired: refetch attempted, fails
    assert call(auth, identity).sub == identity.sub  # last good set still serves
    rogue = login(Issuer(kid="unknown-kid"))
    with pytest.raises(AppError) as exc:
        call(auth, rogue)
    assert exc.value.code == "INVALID_TOKEN"


def test_jwks_cache_rhythm() -> None:
    """Cache ≤ 10 min; a refetch at most once per minute (design §2.3)."""
    issuer = Issuer()
    fetches = [0]

    def fetch() -> dict[str, Any]:
        fetches[0] += 1
        return issuer.jwks()

    clock = [1000.0]
    auth = make_authenticator(issuer, clock=lambda: clock[0], fetch=fetch)
    identity = login(issuer)
    call(auth, identity)
    assert fetches[0] == 1
    call(auth, identity)  # fresh cache: no fetch
    assert fetches[0] == 1
    clock[0] += 601.0
    call(auth, identity)  # expired: one refetch
    assert fetches[0] == 2
    clock[0] += 10.0
    call(auth, identity)  # less than a minute since the attempt: no new fetch
    assert fetches[0] == 2


def test_replay_set_is_bounded_and_fails_closed() -> None:
    issuer = Issuer()
    auth = make_authenticator(issuer, max_seen=2)
    call(auth, login(issuer))
    call(auth, login(issuer))
    with pytest.raises(AppError) as exc:
        call(auth, login(issuer))  # set full: refuse, never open
    assert exc.value.code == "INVALID_TOKEN"


def test_replay_window_expires() -> None:
    issuer = Issuer()
    clock = [1_000_000.0]
    proofs = DpopProofs(clock=lambda: clock[0])
    keys = JwksKeys(CONFIG.jwks_url, fetch=issuer.jwks)
    auth = DpopAuthenticator(CONFIG, keys, proofs)
    identity = login(issuer)

    def attempt() -> Any:
        # the proof's iat follows the same fake clock as the replay window
        headers = {
            "Authorization": f"DPoP {identity.token}",
            "DPoP": proof(
                identity.key, "POST", URL, token=identity.token, jti="fixed-jti", iat=int(clock[0])
            ),
        }
        return auth.authenticate(headers["Authorization"], [headers["DPoP"]], "POST", URL)

    assert attempt().sub == identity.sub
    with pytest.raises(AppError):
        attempt()  # same jti within the window
    clock[0] += REPLAY_SECONDS + 61.0  # past the window and the prune interval
    assert attempt().sub == identity.sub
    assert proofs.tracked() == 1


def test_proof_iat_window_is_60s() -> None:
    issuer = Issuer()
    auth = make_authenticator(issuer)
    identity = login(issuer)
    now = int(time.time())
    for iat in (now - 61, now + 61):
        with pytest.raises(AppError) as exc:
            call(auth, identity, iat=iat)
        assert exc.value.code == "INVALID_TOKEN"
    assert call(auth, identity, iat=now - 59).sub == identity.sub


def test_thumbprint_is_rfc7638() -> None:
    """Only crv/kty/x/y, in that order, no spaces — extra members never take part."""
    key = Key()
    plain = _thumbprint(key.jwk)
    with_extras = _thumbprint({**key.jwk, "kid": "k", "use": "sig", "alg": "ES256"})
    assert plain == with_extras == key.thumbprint()
    assert len(plain) == 43  # base64url of 32 bytes, no padding


def test_ath_is_sha256_of_the_token() -> None:
    import base64
    import hashlib

    token = "abc.def.ghi"
    expected = base64.urlsafe_b64encode(hashlib.sha256(token.encode()).digest()).rstrip(b"=")
    assert _sha256_b64(token) == expected.decode()


def _request(headers: dict[str, str], path: str = "/v1/convert") -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"format=md",
        "root_path": "",
        "headers": Headers(headers).raw,
        "client": ("10.0.0.1", 1234),
        "server": ("ocr-api", 8000),
    }
    return Request(scope)


def test_external_url_behind_caddy() -> None:
    """htu = the URL the client saw: forwarded scheme/host, path, no query."""
    request = _request(
        {
            "host": "ocr-api:8000",
            "x-forwarded-proto": "https",
            "x-forwarded-host": "ocr.e-actes.app",
        }
    )
    assert external_url(request) == "https://ocr.e-actes.app/v1/convert"


def test_external_url_without_forwarding() -> None:
    request = _request({"host": "ocr.e-actes.app"})
    assert external_url(request) == "http://ocr.e-actes.app/v1/convert"
