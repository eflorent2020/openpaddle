#!/usr/bin/env bash
# alex-ocr-autodeploy: deploy the images CI has just published, without waiting for a human.
#
# Installed by deploy/install.sh, run by the systemd timer alex-ocr-autodeploy.timer every 3 minutes:
#   systemctl start alex-ocr-autodeploy.service        # deploy now
#   journalctl -u alex-ocr-autodeploy.service -f       # follow a run
#   DRY_RUN=1 /usr/local/sbin/alex-ocr-autodeploy      # pull and report, change nothing running
#   echo 'ENABLED=0' >> /opt/alex/alex_ocr/autodeploy.env   # kill switch, no unit change needed
#
# It moves IMAGES ONLY. The compose files, .env, the edge Caddy site, and anything that is not an image
# still go through deploy/install.sh. A stack follows the tag its .env points at: :main moves when a release
# is merged to main (CONTRIBUTING.md), so this deploys releases — not experiments. Pin X.Y.Z in .env to freeze.
set -Euo pipefail

STACK=alex-ocr
DIR=${AUTODEPLOY_DIR:-/opt/alex/alex_ocr}
SERVICES=${AUTODEPLOY_SERVICES:-api}      # only what CI publishes; never the database
HEALTH=${AUTODEPLOY_HEALTH:-}
WAIT=${AUTODEPLOY_WAIT:-300}                  # seconds a recreated service has to become healthy
STATE=${AUTODEPLOY_STATE:-/var/lib/alex-ocr-autodeploy/state.json}
DRY_RUN=${DRY_RUN:-0}

log() { echo "[$(date -u +%FT%TZ)] $*"; }
fail() { log "FAILED: $*"; exit 1; }

# Optional per-host overrides, written next to .env by whoever installs the host.
# shellcheck source=/dev/null
[ -r "$DIR/autodeploy.env" ] && . "$DIR/autodeploy.env"
[ "${ENABLED:-1}" = 1 ] || exit 0
cd "$DIR" 2>/dev/null || fail "$DIR not found (install it with deploy/install.sh first)"
command -v docker >/dev/null || fail "docker not in PATH"

# One run at a time: a slow pull must not overlap the next tick.
exec 9> "/run/lock/$STACK-autodeploy.lock"
flock -n 9 || { log "another run holds the lock, nothing to do"; exit 0; }

log "pulling $SERVICES in $DIR"
docker compose pull $SERVICES >/dev/null || fail "docker compose pull $SERVICES"

# What the stack declares right now, as compose resolves it: the image of every service. Compose is the one
# that decides, so the check reads its answer instead of guessing from a tag.
declared_images() {
    docker compose config --format json 2>/dev/null | python3 -c '
import json, sys
for name, svc in sorted(json.load(sys.stdin).get("services", {}).items()):
    print(name + "|" + (svc.get("image") or ""))
'
}
declare -A declared
while IFS='|' read -r service image; do
    [ -n "$service" ] && declared[$service]=$image
done < <(declared_images)
[ ${#declared[@]} -gt 0 ] || fail "docker compose config returned no service: is $DIR a compose project?"

# A service is stale when its container does not run the image the stack now declares: a tag whose digest moved,
# a tag that was switched, or no container at all (this is also the path that brings a stopped stack back up).
stale=()
previous=()
for service in $SERVICES; do
    image=${declared[$service]:-}
    [ -n "$image" ] || { log "skipped $service: no image declared for it"; continue; }
    container=$(docker compose ps -q "$service" 2>/dev/null || true)
    if [ -z "$container" ]; then
        stale+=("$service")
        continue
    fi
    running=$(docker inspect -f '{{.Image}}' "$container")
    wanted=$(docker image inspect -f '{{.Id}}' "$image" 2>/dev/null || echo "$running")
    if [ "$(docker inspect -f '{{.Config.Image}}' "$container")" != "$image" ] || [ "$running" != "$wanted" ]; then
        stale+=("$service")
        previous+=("$running")
    fi
done

if [ ${#stale[@]} -eq 0 ]; then
    log "up to date ($SERVICES)"
    exit 0
fi
if [ "$DRY_RUN" = 1 ]; then
    log "DRY_RUN: would recreate ${stale[*]}"
    exit 0
fi

log "recreating ${stale[*]}"
docker compose up -d --no-build "${stale[@]}" || fail "docker compose up -d ${stale[*]}"

for service in "${stale[@]}"; do
    deadline=$(( $(date +%s) + WAIT ))
    status=""
    while [ "$(date +%s)" -lt "$deadline" ]; do
        container=$(docker compose ps -q "$service" 2>/dev/null || true)
        if [ -n "$container" ]; then
            status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container")
            case "$status" in healthy | running) break ;; esac
        fi
        sleep 3
    done
    case "$status" in
        healthy | running) log "$service: $status" ;;
        *)
            docker compose logs --tail 40 "$service" || true
            fail "$service did not become healthy (state: ${status:-none}). Previous image: ${previous[*]:-none} —
                 to go back, pin it in $DIR/.env (image lines) and run deploy/install.sh, or
                 docker compose up -d --no-build after docker tag <image id> <tag>."
            ;;
    esac
done

if [ -n "$HEALTH" ]; then
    eval "$HEALTH" >/dev/null 2>&1 || fail "readiness check failed: $HEALTH"
    log "readiness ok"
fi

# What is running now, so a human (or a workflow) can read the deployed digests without docker.
mkdir -p "$(dirname "$STATE")"
{
    echo '{'
    echo "  \"stack\": \"$STACK\","
    echo "  \"deployed_at\": \"$(date -u +%FT%TZ)\","
    echo '  "services": {'
    first=1
    for service in "${stale[@]}"; do
        container=$(docker compose ps -q "$service")
        tag=$(docker inspect -f '{{.Config.Image}}' "$container")
        id=$(docker inspect -f '{{.Image}}' "$container")
        digest=$(docker image inspect -f '{{index .RepoDigests 0}}' "$tag" 2>/dev/null || echo "$id")
        [ "$first" = 1 ] || echo ','
        first=0
        printf '    "%s": { "image": "%s", "digest": "%s" }' "$service" "$tag" "${digest##*@}"
    done
    echo
    echo '  }'
    echo '}'
} > "$STATE"
log "state: $STATE"

# The replaced images are dropped (nothing references them any more); failures are fine, another tag may use them.
for id in "${previous[@]}"; do docker image rm "$id" >/dev/null 2>&1 || true; done
log "deployed ${stale[*]}"
