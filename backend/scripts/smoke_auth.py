#!/usr/bin/env python3
"""Fake e-actes issuer for the CI smoke test (e-actes.app DESIGN.md §1/§2).

Standalone on purpose: only PyJWT[crypto] and the standard library, so a CI host runs it
with `pip install pyjwt[crypto]` — no app imports. ci_smoke.sh uses it to publish a JWKS,
mint a DPoP-bound access token and sign a fresh proof for every request (a jti serves once).

    smoke_auth.py keygen --out keys.json
    smoke_auth.py serve-jwks --keys keys.json --port 8123 &
    TOKEN=$(smoke_auth.py token --keys keys.json)
    smoke_auth.py proof --keys keys.json --htm POST \
        --htu https://ocr.e-actes.app/v1/convert --token "$TOKEN"
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

ISSUER = "https://api.e-actes.app"
RESOURCE = "https://ocr.e-actes.app"
CLIENT_ID = "eactes-desktop"
SCOPE = "ocr:convert"
TOKEN_LIFETIME = 3600  # the smoke run outlives the production 5 min; any future exp is accepted


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sha256_b64(value: str) -> str:
    """`ath`: base64url(sha256(the access token)) — RFC 9449 §4.2."""
    return _b64url(hashlib.sha256(value.encode("ascii")).digest())


def _thumbprint(jwk: dict[str, Any]) -> str:
    """RFC 7638: sha256 of the canonical members (crv, kty, x, y), base64url."""
    canonical = json.dumps(
        {"crv": jwk["crv"], "kty": "EC", "x": jwk["x"], "y": jwk["y"]},
        sort_keys=True,
        separators=(",", ":"),
    )
    return _b64url(hashlib.sha256(canonical.encode("utf-8")).digest())


def _new_private_jwk() -> dict[str, Any]:
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.private_numbers()
    public = numbers.public_numbers
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64url(public.x.to_bytes(32, "big")),
        "y": _b64url(public.y.to_bytes(32, "big")),
        "d": _b64url(numbers.private_value.to_bytes(32, "big")),
    }


def _public_jwk(jwk: dict[str, Any]) -> dict[str, Any]:
    return {member: jwk[member] for member in ("kty", "crv", "x", "y")}


def _load_keys(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        keys: dict[str, Any] = json.load(handle)
    return keys


def _private_key(jwk: dict[str, Any]) -> Any:
    return jwt.PyJWK(jwk).key


def cmd_keygen(args: argparse.Namespace) -> None:
    """Two P-256 keypairs: the issuer signs tokens, the client signs DPoP proofs."""
    keys = {"issuer": {**_new_private_jwk(), "kid": uuid.uuid4().hex}, "client": _new_private_jwk()}
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(keys, handle, indent=2)


def cmd_serve_jwks(args: argparse.Namespace) -> None:
    """Foreground JWKS server: the issuer PUBLIC key only, 404 on any other path."""
    issuer = _load_keys(args.keys)["issuer"]
    body = json.dumps(
        {"keys": [{**_public_jwk(issuer), "kid": issuer["kid"], "use": "sig", "alg": "ES256"}]}
    ).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/.well-known/jwks.json":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/jwk-set+json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # silence
            pass

    # All interfaces: the API container reaches the host through host.docker.internal
    # (host-gateway), not loopback.
    ThreadingHTTPServer(("0.0.0.0", args.port), Handler).serve_forever()


def cmd_token(args: argparse.Namespace) -> None:
    """An access token bound to the client key through cnf.jkt (DESIGN.md §2.4)."""
    keys = _load_keys(args.keys)
    now = int(time.time())
    payload = {
        "iss": args.issuer,
        "sub": args.sub or str(uuid.uuid4()),
        "aud": args.aud,
        "client_id": CLIENT_ID,
        "iat": now,
        "nbf": now,
        "exp": now + TOKEN_LIFETIME,
        "jti": uuid.uuid4().hex,
        "scope": SCOPE,
        "roles": ["CUSTOMER"],
        "sid": args.sid or str(uuid.uuid4()),
        "cnf": {"jkt": _thumbprint(_public_jwk(keys["client"]))},
    }
    print(
        jwt.encode(
            payload,
            _private_key(keys["issuer"]),
            algorithm="ES256",
            headers={"typ": "at+jwt", "kid": keys["issuer"]["kid"]},
        )
    )


def cmd_proof(args: argparse.Namespace) -> None:
    """One DPoP proof (DESIGN.md §2.5): fresh jti, htm/htu of the request, ath of the token."""
    client = _load_keys(args.keys)["client"]
    payload = {
        "jti": str(uuid.uuid4()),
        "htm": args.htm.upper(),
        "htu": args.htu,
        "iat": int(time.time()),
        "ath": _sha256_b64(args.token),
    }
    print(
        jwt.encode(
            payload,
            _private_key(client),
            algorithm="ES256",
            headers={"typ": "dpop+jwt", "jwk": _public_jwk(client)},
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    keygen = sub.add_parser("keygen", help="generate the issuer and client P-256 keypairs")
    keygen.add_argument("--out", required=True, help="JSON file to write (private JWKs)")
    keygen.set_defaults(func=cmd_keygen)

    serve = sub.add_parser("serve-jwks", help="serve the issuer public JWKS (foreground)")
    serve.add_argument("--keys", required=True)
    serve.add_argument("--port", type=int, required=True)
    serve.set_defaults(func=cmd_serve_jwks)

    token = sub.add_parser("token", help="print an access token signed by the issuer key")
    token.add_argument("--keys", required=True)
    token.add_argument("--issuer", default=ISSUER)
    token.add_argument("--aud", default=RESOURCE)
    token.add_argument("--sub", default=None, help="user UUID (default: random)")
    token.add_argument("--sid", default=None, help="device id (default: random)")
    token.set_defaults(func=cmd_token)

    proof = sub.add_parser("proof", help="print a DPoP proof signed by the client key")
    proof.add_argument("--keys", required=True)
    proof.add_argument("--htm", required=True, help="HTTP method of the request")
    proof.add_argument(
        "--htu",
        required=True,
        help="AUTH_RESOURCE + path (e.g. https://ocr.e-actes.app/v1/convert), no query",
    )
    proof.add_argument("--token", required=True, help="the access token (for ath)")
    proof.set_defaults(func=cmd_proof)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
