#!/usr/bin/env bash
# Smoke test of a built image (CI, before any push; also runnable locally):
#   scripts/ci_smoke.sh ocr-api:cpu
# Needs python3 with pyjwt[crypto] on the host: scripts/smoke_auth.py is the fake issuer
# (e-actes.app DESIGN.md §1/§2) that mints the DPoP-bound token and the per-request proofs.
# 1. the OCR stack imports inside the image (system libraries present: libGL, libgomp, glib);
# 2. native-only server (OCR_ENGINE=none): migrations ran, /readyz is ready, a token from the
#    local fake issuer converts a DOCX with curl through both transports, then .doc/.odt
#    (LibreOffice) and .docm;
# 3. paddle engine without models: the pool fails fast with the download-models hint and never
#    downloads anything (CI has no models; workers must not fetch them).
set -euo pipefail

IMAGE=${1:?usage: ci_smoke.sh <image>}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
DOCX="$ROOT/tests/fixtures/real/rapport_libreoffice.docx"
PORT=${SMOKE_PORT:-18000}
NAME=ocr-smoke-$$
KEYS=""
JWKS_PID=""

cleanup() {
    if [ -n "$JWKS_PID" ]; then kill "$JWKS_PID" 2>/dev/null || true; fi
    if [ -n "$KEYS" ]; then rm -f "$KEYS"; fi
    for container in "$NAME" "$NAME-paddle"; do
        if docker inspect "$container" >/dev/null 2>&1; then
            if [ "${SMOKE_FAILED:-0}" = 1 ]; then
                echo "--- logs of $container"
                docker logs "$container" 2>&1 | tail -40 || true
            fi
            docker rm -f "$container" >/dev/null 2>&1 || true
        fi
    done
}
trap cleanup EXIT
fail() { SMOKE_FAILED=1; echo "SMOKE FAILED: $*" >&2; exit 1; }

wait_ready() {  # url, seconds
    for _ in $(seq "$2"); do
        if curl -sf "$1" >/dev/null 2>&1; then return 0; fi
        sleep 1
    done
    return 1
}

echo "== 1. OCR stack imports"
docker run --rm --entrypoint python "$IMAGE" -c \
    "import cv2, paddle, paddleocr; print('cv2', cv2.__version__, 'paddle', paddle.__version__)" \
    || fail "OCR stack does not import"

echo "== 2. native-only server (fake issuer, DPoP auth)"
# Local fake issuer: a JWKS on a free port, an access token bound to the client key, and a
# fresh proof per request (a jti serves once). The container fetches the JWKS through
# host.docker.internal (host-gateway); AUTH_ISSUER keeps its default.
KEYS=$(mktemp)
python3 "$ROOT/scripts/smoke_auth.py" keygen --out "$KEYS" || fail "keygen"
JWKS_PORT=$(python3 -c 'import socket; s = socket.socket(); s.bind(("", 0)); print(s.getsockname()[1]); s.close()')
python3 "$ROOT/scripts/smoke_auth.py" serve-jwks --keys "$KEYS" --port "$JWKS_PORT" &
JWKS_PID=$!
wait_ready "http://127.0.0.1:$JWKS_PORT/.well-known/jwks.json" 15 || fail "fake issuer JWKS"
docker run -d --name "$NAME" -p "127.0.0.1:$PORT:8000" \
    --add-host=host.docker.internal:host-gateway \
    -e APP_ENV=development -e OCR_ENGINE=none -e LOG_FORMAT=text \
    -e AUTH_JWKS_URL="http://host.docker.internal:$JWKS_PORT/.well-known/jwks.json" \
    "$IMAGE" >/dev/null
wait_ready "http://127.0.0.1:$PORT/readyz" 90 || fail "/readyz never became ready"
TOKEN=$(python3 "$ROOT/scripts/smoke_auth.py" token --keys "$KEYS") || fail "token mint"
CONVERT_URL="http://127.0.0.1:$PORT/v1/convert"
# htu = the service's public URL (AUTH_RESOURCE, default https://ocr.e-actes.app) + path,
# whatever host curl actually reaches (DESIGN.md §2.5).
HTU="https://ocr.e-actes.app/v1/convert"
dpop() {  # a fresh proof for every curl (a jti serves once)
    python3 "$ROOT/scripts/smoke_auth.py" proof --keys "$KEYS" \
        --htm POST --htu "$HTU" --token "$TOKEN"
}
multipart=$(curl -sf -X POST "$CONVERT_URL" \
    -H "Authorization: DPoP $TOKEN" -H "DPoP: $(dpop)" \
    -F "file=@$DOCX") || fail "multipart convert"
echo "$multipart" | python3 -c '
import json, sys
body = json.load(sys.stdin)
assert body["status"] == "completed", body
assert body["document"]["format"] == "docx", body["document"]
assert "Rapport" in body["markdown"], body["markdown"][:200]
print("multipart DOCX:", body["usage"])' || fail "multipart result"
b64=$(base64 -w0 "$DOCX")
headers=$(mktemp)
curl -sf -D "$headers" -o /dev/null -X POST "$CONVERT_URL" \
    -H "Authorization: DPoP $TOKEN" -H "DPoP: $(dpop)" \
    -H 'Accept: text/markdown' -H 'Content-Type: application/json' \
    -d "{\"file\": {\"content\": \"$b64\", \"filename\": \"r.docx\"}}" || fail "base64 convert"
if ! grep -qi '^x-request-id:' "$headers" || ! grep -qi '^x-credits:' "$headers"; then
    fail "usage headers"
fi
echo "base64 DOCX (text/markdown): headers ok"
# .doc/.odt need LibreOffice in the image; .docm has its macros stripped (never run)
for spec in "rapport_libreoffice.doc:doc:LEGACY_DOC_CONVERTED" \
    "rapport_libreoffice.odt:odt:ODT_CONVERTED" "rapport_macro.docm:docm:MACROS_REMOVED"; do
    IFS=: read -r file kind code <<< "$spec"
    out=$(curl -sf -X POST "$CONVERT_URL" \
        -H "Authorization: DPoP $TOKEN" -H "DPoP: $(dpop)" \
        -F "file=@$ROOT/tests/fixtures/real/$file") || fail ".$kind convert"
    echo "$out" | KIND="$kind" CODE="$code" python3 -c '
import json, os, sys
body = json.load(sys.stdin)
assert body["document"]["format"] == os.environ["KIND"], body["document"]
assert "Rapport" in body["markdown"], body["markdown"][:200]
assert body["warnings"][0]["code"] == os.environ["CODE"], body["warnings"]
print(".%s:" % os.environ["KIND"], body["usage"])' || fail ".$kind result"
done

echo "== 3. paddle engine without models fails fast"
docker run -d --name "$NAME-paddle" -p "127.0.0.1:$((PORT + 1)):8000" \
    -e APP_ENV=development -e LOG_FORMAT=text "$IMAGE" >/dev/null
state=""
for _ in $(seq 90); do
    state=$(curl -s "http://127.0.0.1:$((PORT + 1))/readyz" \
        | python3 -c 'import json, sys; print(json.load(sys.stdin)["checks"]["ocr_pool"])' 2>/dev/null || true)
    [ "$state" = unhealthy ] && break
    sleep 1
done
[ "$state" = unhealthy ] || fail "pool state '$state' (expected unhealthy without models)"
grep -q "run download-models" < <(docker logs "$NAME-paddle" 2>&1) || fail "missing download-models hint"
echo "paddle pool without models: unhealthy + hint (no download)"

echo "SMOKE OK: $IMAGE"
