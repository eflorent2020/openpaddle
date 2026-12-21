#!/usr/bin/env bash
# Install or update the OCR API on the shared Docker host, behind its existing Caddy (DEPLOY.md).
# Run as root ON THE HOST, e.g. from a workstation:
#   ssh root@poney.pianoml.org 'bash -s' < backend/deploy/install.sh
#   ssh root@poney.pianoml.org 'OCR_IMAGE_TAG=1.0.0 bash -s' < backend/deploy/install.sh   # pin a release
#
# Idempotent. Steps (each one checks before it changes anything):
#   1. prerequisites: the proxy imports sites/*.caddy, its network and container exist, DNS points here
#   2. /opt/ocr: compose files + Caddy site fetched from GitHub (OCR_REF, under backend/); .env created once
#      (pepper generated, chmod 600) — on updates only OCR_IMAGE is rewritten
#   3. docker compose pull + up (never builds on the host)
#   4. OCR models downloaded into the ocr_models volume when the manifest is missing/stale
#   5. Caddy site installed, `caddy validate` BEFORE `caddy reload` (the proxy serves other sites;
#      on a validation failure our file is removed again and nothing is reloaded)
#   6. public checks over HTTPS
#   7. autodeploy: /usr/local/sbin/ocr-autodeploy + its timer, enabled once the checks above have passed
set -euo pipefail

REPO=${OCR_REPO:-eflorent2020/openpaddle}
REF=${OCR_REF:-main}                              # git ref for compose files + Caddy site
IMAGE_TAG=${OCR_IMAGE_TAG:-main}                  # :main follows main; pin X.Y.Z for releases
DOMAIN=${OCR_DOMAIN:-ocr.e-actes.app}
DIR=${OCR_DIR:-/opt/ocr}
CADDY_DIR=${CADDY_DIR:-/opt/pianoml/edge/caddy}
CADDY_CONTAINER=${CADDY_CONTAINER:-pianoml-edge-caddy-1}
EDGE_NETWORK=${EDGE_NETWORK:-pianoml-edge}
OCR_LANGUAGES_DEFAULT=${OCR_LANGUAGES_DEFAULT:-fr,en,de,es,it,pt,nl}  # Latin model set + en

IMAGE="ghcr.io/${REPO,,}:${IMAGE_TAG}"
SUBDIR=${OCR_SUBDIR:-backend}                    # the backend project inside the monorepo
RAW="https://raw.githubusercontent.com/${REPO}/${REF}/${SUBDIR}"

log() { printf '\n== %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run as root"

log "1. prerequisites"
grep -q '^[[:space:]]*import sites/\*\.caddy' "$CADDY_DIR/Caddyfile" \
    || die "$CADDY_DIR/Caddyfile does not import sites/*.caddy (the proxy's deployment must add it)"
[ -d "$CADDY_DIR/sites" ] || die "$CADDY_DIR/sites missing"
docker network inspect "$EDGE_NETWORK" >/dev/null 2>&1 || die "docker network $EDGE_NETWORK missing"
[ "$(docker inspect -f '{{.State.Running}}' "$CADDY_CONTAINER" 2>/dev/null)" = true ] \
    || die "Caddy container $CADDY_CONTAINER is not running"
resolved=$(getent ahostsv4 "$DOMAIN" | awk 'NR==1 {print $1}')
[ -n "$resolved" ] || die "$DOMAIN does not resolve (create the A record first: Let's Encrypt rate limits)"
grep -qx "$resolved" < <(hostname -I | tr ' ' '\n') \
    || die "$DOMAIN resolves to $resolved, which is not an address of this host"
echo "ok: proxy hook, network $EDGE_NETWORK, $CADDY_CONTAINER, $DOMAIN -> $resolved"

log "2. files in $DIR (ref $REF)"
install -d -m 0755 "$DIR" "$DIR/deploy/caddy"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for file in docker-compose.yml docker-compose.prod.yml deploy/caddy/ocr.caddy \
        deploy/autodeploy.sh deploy/systemd/ocr-autodeploy.service deploy/systemd/ocr-autodeploy.timer; do
    curl -fsSL "$RAW/$file" -o "$tmp/$(basename "$file")" || die "cannot fetch $RAW/$file"
done
install -m 0644 "$tmp/docker-compose.yml" "$tmp/docker-compose.prod.yml" "$DIR/"
install -m 0644 "$tmp/ocr.caddy" "$DIR/deploy/caddy/ocr.caddy"
install -d -m 0755 "$DIR/deploy/systemd"
install -m 0755 "$tmp/autodeploy.sh" "$DIR/deploy/autodeploy.sh"
install -m 0644 "$tmp/ocr-autodeploy.service" "$tmp/ocr-autodeploy.timer" "$DIR/deploy/systemd/"

if [ ! -f "$DIR/.env" ]; then
    pepper=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')
    umask 077
    cat > "$DIR/.env" <<EOF
# Created by deploy/install.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ). Reference: .env.example in the repo.
COMPOSE_PROJECT_NAME=ocr
COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml
COMPOSE_PROFILES=cpu
EDGE_NETWORK=$EDGE_NETWORK
OCR_IMAGE=$IMAGE
# KEEP SAFE (and with the database backups): changing it invalidates every API key.
API_KEY_PEPPER=$pepper
LOG_FORMAT=json
OCR_LANGUAGES=$OCR_LANGUAGES_DEFAULT
# Host: 12 cores / 31 GB shared with other services. One OCR worker peaks at ~4-5 GB.
OCR_MEM_LIMIT=8g
OCR_CPUS=6
OCR_CPU_THREADS=6
EOF
    umask 022
    echo "created $DIR/.env (pepper generated; registration is off in production)"
else
    sed -i "s|^OCR_IMAGE=.*|OCR_IMAGE=$IMAGE|" "$DIR/.env"
    grep -q '^OCR_IMAGE=' "$DIR/.env" || echo "OCR_IMAGE=$IMAGE" >> "$DIR/.env"
    echo "kept existing $DIR/.env (OCR_IMAGE=$IMAGE)"
fi
chmod 600 "$DIR/.env"

cd "$DIR"
log "3. pull + up ($IMAGE)"
docker compose pull --quiet api </dev/null
docker compose up -d --no-build --remove-orphans </dev/null

# </dev/null on every exec: when this script is piped in (`ssh ... 'bash -s' < install.sh`),
# stdin IS the script, and an exec would swallow the rest of it.
api_py() { docker compose exec -T api python -c "$1" </dev/null; }
readyz='import json, urllib.request, urllib.error
try:
    body = urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=4).read()
except urllib.error.HTTPError as exc:
    body = exc.read()
print(json.loads(body)["checks"]["ocr_pool"] if body else "")'
echo -n "waiting for the API"
for _ in $(seq 90); do
    if state=$(api_py "$readyz" 2>/dev/null) && [ -n "$state" ]; then break; fi
    echo -n .; sleep 2
done
echo
[ -n "${state:-}" ] || { docker compose logs --tail 40 api </dev/null; die "API did not start"; }
echo "API up, ocr_pool=$state"

log "4. OCR models"
if [ "$state" = ok ] || [ "$state" = degraded ]; then
    echo "pool ready: models present"
else
    docker compose exec -T api python -m app.cli download-models </dev/null \
        2>&1 | grep -vE 'Creating model|already exist|Downloading|Fetching|%\|' || true
    echo -n "waiting for the OCR pool"
    for _ in $(seq 120); do
        state=$(api_py "$readyz" 2>/dev/null || true)
        [ "$state" = ok ] && break
        echo -n .; sleep 2
    done
    echo
    [ "$state" = ok ] || { docker compose logs --tail 40 api </dev/null; die "OCR pool not ready ($state)"; }
fi
echo "ocr_pool=ok"

log "5. Caddy site for $DOMAIN"
site="$CADDY_DIR/sites/ocr.caddy"
sed "s|^ocr\.[a-z0-9.-]* {|$DOMAIN {|" "$DIR/deploy/caddy/ocr.caddy" > "$tmp/site.caddy"
grep -q "^$DOMAIN {" "$tmp/site.caddy" || die "could not set the site address in ocr.caddy"
previous=""
[ -f "$site" ] && previous=$(cat "$site")
if [ "$previous" = "$(cat "$tmp/site.caddy")" ]; then
    echo "site file unchanged: no reload"
else
    install -m 0644 "$tmp/site.caddy" "$site"
    if docker exec "$CADDY_CONTAINER" caddy validate --config /etc/caddy/Caddyfile </dev/null >/dev/null 2>&1; then
        docker exec "$CADDY_CONTAINER" caddy reload --config /etc/caddy/Caddyfile </dev/null
        echo "validated + reloaded"
    else
        if [ -n "$previous" ]; then printf '%s\n' "$previous" > "$site"; else rm -f "$site"; fi
        docker exec "$CADDY_CONTAINER" caddy validate --config /etc/caddy/Caddyfile </dev/null || true
        die "caddy validate failed: our site file was reverted, nothing reloaded"
    fi
fi

log "6. public checks"
for _ in $(seq 30); do
    curl -fsS "https://$DOMAIN/healthz" >/dev/null 2>&1 && break
    sleep 2  # first load: Let's Encrypt issuance
done
curl -fsS "https://$DOMAIN/healthz" && echo
curl -fsS "https://$DOMAIN/readyz" && echo

log "7. autodeploy (systemd)"
install -m 0755 "$DIR/deploy/autodeploy.sh" /usr/local/sbin/ocr-autodeploy
if ! cmp -s "$DIR/deploy/systemd/ocr-autodeploy.service" /etc/systemd/system/ocr-autodeploy.service \
        || ! cmp -s "$DIR/deploy/systemd/ocr-autodeploy.timer" /etc/systemd/system/ocr-autodeploy.timer; then
    install -m 0644 "$DIR/deploy/systemd/ocr-autodeploy.service" "$DIR/deploy/systemd/ocr-autodeploy.timer" \
        /etc/systemd/system/
    systemctl daemon-reload
    echo "units installed"
fi
systemctl enable --now ocr-autodeploy.timer
if grep -qE '^OCR_IMAGE=.*:[0-9]' .env; then
    echo "note: .env pins a version, so the timer will find nothing new. Set OCR_IMAGE to :main to follow CI."
else
    echo "following: $(grep -m1 '^OCR_IMAGE=' .env)"
fi
cat <<EOF

Deployed $IMAGE at https://$DOMAIN
Next, from a workstation with the GitHub CLI: run the e2e suite against this deployment
  gh workflow run e2e.yaml --repo $REPO && gh run watch --repo $REPO
New users (registration is off in production; the key is printed once):
  cd $DIR && docker compose exec api python -m app.cli create-user --email <you@example.com>
EOF
