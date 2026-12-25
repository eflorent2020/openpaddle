"""The real desktop OAuth flow against the Alex API (DESIGN.md §1), for the e2e suite.

Signs in with a dedicated account's email+password, approves a device "e2e-ci" through
/oauth/authorize (no loopback server: the redirectTo URL is parsed), exchanges the code with
PKCE + DPoP at /oauth/token, and keeps the tokens fresh. Every OCR request gets a fresh proof
through .headers(); close() revokes the device and logs out.
"""

from __future__ import annotations

import secrets
import socket
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from tests.fixtures.dpop import Key, b64url, proof, sha256_b64

RESOURCE = "https://ocr.alex-app.fr"
CLIENT_ID = "alex-desktop"
REFRESH_MARGIN_SECONDS = 30.0  # refresh when exp is within 30 s (DESIGN.md §1)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


def _problem(response: httpx.Response) -> str:
    """A failure's stable code (problem+json) or RFC 6749 error, for a clear message."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(body, dict):
        return str(body.get("code") or body.get("error") or body)[:300]
    return str(body)[:300]


class AlexDesktop:
    """One signed-in desktop device: login -> authorize -> code exchange -> refresh/revoke.

    Refreshes are serialized (a replay of a refresh token revokes the device); each rotated
    refresh token is stored at once, the old one is dead.
    """

    def __init__(self, api: str, ocr_url: str, email: str, password: str) -> None:
        self.api = api.rstrip("/")
        self.ocr_url = ocr_url.rstrip("/")
        self._email = email
        self._password = password
        self._key = Key()  # the DPoP P-256 key; jkt = RFC 7638 thumbprint
        self._client = httpx.Client(base_url=self.api, timeout=30.0)
        self._token_url = f"{self.api}/oauth/token"  # the proof's htu, exact
        self._access_token = ""
        self._refresh_token = ""
        self._expires_at = 0.0
        self._nonce: str | None = None  # the latest DPoP-Nonce of the token endpoint
        self._lock = threading.RLock()

    # ---- login and device approval

    def login(self) -> None:
        # The API checks CSRF on /auth/login too: get the token first, then a fresh one for the signed-in session.
        self._csrf_token()
        self._check(
            self._client.post(
                "/auth/login", json=self._credentials(), headers=self._csrf_headers()
            ),
            "login",
        )
        self._csrf_token()
        self._authorize()
        self._store(
            self._token_request(
                {
                    "grant_type": "authorization_code",
                    "code": self._code,
                    "redirect_uri": self._redirect_uri,
                    "code_verifier": self._verifier,
                    "client_id": CLIENT_ID,
                    "resource": RESOURCE,
                }
            )
        )

    def _credentials(self) -> dict[str, str]:
        return {"email": self._email, "password": self._password}

    def _csrf_token(self) -> None:
        """XSRF-TOKEN cookie present, like the site: after login the first GET /auth/csrf only clears the old
        token, the next one sets the new one."""
        for _ in range(2):
            self._check(self._client.get("/auth/csrf"), "csrf", expected=204)
            if self._client.cookies.get("XSRF-TOKEN"):
                return
        raise RuntimeError("Alex csrf: no XSRF-TOKEN cookie")

    def _csrf_headers(self) -> dict[str, str]:
        # The API may clear the cookie after a POST (e.g. /oauth/authorize/check): ask again, as the site does.
        if not self._client.cookies.get("XSRF-TOKEN"):
            self._csrf_token()
        return {"X-XSRF-TOKEN": self._client.cookies.get("XSRF-TOKEN", "")}

    def _check(self, response: httpx.Response, what: str, expected: int = 200) -> None:
        if response.status_code != expected:
            raise RuntimeError(f"Alex {what} failed: {response.status_code} {_problem(response)}")

    def _authorize(self) -> None:
        """PKCE + state + dpop_jkt, then approve; parse redirectTo instead of a loopback server."""
        self._verifier = b64url(secrets.token_bytes(32))  # 43 chars
        state = b64url(secrets.token_bytes(32))
        self._redirect_uri = f"http://127.0.0.1:{_free_port()}/callback"
        fields: dict[str, Any] = {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": self._redirect_uri,
            "code_challenge": sha256_b64(self._verifier),
            "code_challenge_method": "S256",
            "state": state,
            "dpop_jkt": self._key.thumbprint(),
            "resource": [RESOURCE],
        }
        self._check(
            self._client.post("/oauth/authorize/check", json=fields, headers=self._csrf_headers()),
            "authorize/check",
        )
        response = self._client.post(
            "/oauth/authorize",
            json={**fields, "approve": True, "deviceName": "e2e-ci"},
            headers=self._csrf_headers(),
        )
        self._check(response, "authorize")
        query = parse_qs(urlsplit(response.json()["redirectTo"]).query)
        if query.get("state") != [state]:
            raise RuntimeError("Alex authorize: state mismatch in redirectTo")
        self._code = query["code"][0]

    # ---- token endpoint (DPoP-Nonce on every response; use_dpop_nonce -> retry once)

    def _token_post(self, data: dict[str, str]) -> httpx.Response:
        response = self._client.post(
            "/oauth/token",
            data=data,
            headers={"DPoP": proof(self._key, "POST", self._token_url, nonce=self._nonce)},
        )
        nonce = response.headers.get("DPoP-Nonce")
        if nonce:
            self._nonce = nonce
        return response

    def _token_request(self, data: dict[str, str]) -> dict[str, Any]:
        response = self._token_post(data)
        if response.status_code == 400 and _problem(response) == "use_dpop_nonce":
            response = self._token_post(data)  # fresh proof carrying the new nonce
        if response.status_code != 200:
            raise RuntimeError(
                f"Alex token endpoint failed: {response.status_code} {_problem(response)}"
            )
        body: dict[str, Any] = response.json()
        return body

    def _store(self, body: dict[str, Any]) -> None:
        self._access_token = body["access_token"]
        self._refresh_token = body["refresh_token"]  # rotated: the old one is dead
        self._expires_at = time.time() + float(body.get("expires_in", 300))

    def refresh(self) -> None:
        with self._lock:
            self._store(
                self._token_request(
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": self._refresh_token,
                        "client_id": CLIENT_ID,
                        "resource": RESOURCE,
                    }
                )
            )

    # ---- calling the OCR service

    def headers(self, method: str, path: str) -> dict[str, str]:
        """One OCR request's headers: a fresh proof (single-use jti), htu without query."""
        with self._lock:
            if time.time() >= self._expires_at - REFRESH_MARGIN_SECONDS:
                self.refresh()
            token = self._access_token
        htu = f"{self.ocr_url}{path}".split("?", 1)[0].split("#", 1)[0]
        return {
            "Authorization": f"DPoP {token}",
            "DPoP": proof(self._key, method.upper(), htu, token=token),
        }

    def close(self) -> None:
        """Revoke the device (its refresh token), log out, close the client. Best effort."""
        try:
            if self._refresh_token:
                self._client.post(
                    "/oauth/revoke",
                    data={"token": self._refresh_token, "client_id": CLIENT_ID},
                )
            self._client.post("/auth/logout", headers=self._csrf_headers())
        except httpx.HTTPError as exc:  # teardown must not mask the suite's result
            print(f"warning: Alex teardown failed: {exc}")
        finally:
            self._client.close()
