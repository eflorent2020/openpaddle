# Deployment

How the API runs in production on a shared Docker host, behind that host's existing Caddy reverse
proxy. Draft: images are built on the host for now; CI-built registry images come next (see the end).

## How it fits on the host

```
Internet ──443──► Caddy (shared, already on the host; owns ports 80/443 + Let's Encrypt)
                    │  imports  <caddy dir>/sites/*.caddy
                    │  sites/ocr.caddy:  ocr.alex-app.fr → ocr-api:8000
                    ▼
              shared Docker network (EDGE_NETWORK)
                    │
                    ▼
   /opt/alex/alex_ocr  (Compose project "ocr")
     api  ── alias ocr-api, port 8000 inside the network only, NO published port
       ├─ volume ocr_data    SQLite (usage history)
       └─ volume ocr_models  PaddleOCR models
```

- **The proxy is not ours.** The host's Caddy belongs to another deployment, which imports one site
  file per extra service from its `sites/` directory and never writes there. We only add our own
  file, then validate and reload. We change nothing else of that deployment.
- **No published port.** On a Docker host, published ports are DNATed *before* the host firewall's
  input chain, so `8000:8000` would expose plain HTTP to the internet whatever the firewall says.
  `docker-compose.prod.yml` removes the port; the only way in is Caddy, over HTTPS.
- **Resource caps** (`OCR_MEM_LIMIT`, `OCR_CPUS`): other services share the machine. One OCR worker
  peaks at ~4–5 GB (`docs/paddle-notes.md` §8).

Host facts this relies on (checked 2026-12-11): Debian 13 trixie (same base as our image), Docker
29 + Compose 5.8, Caddy 2.11.9 in a container named `pianoml-edge-caddy-1`, shared network
`pianoml-edge`, site directory `/opt/pianoml/edge/caddy/sites/` (mounted at `/etc/caddy/sites/`).

| What | Where |
|---|---|
| Compose files + `.env` | `/opt/alex/alex_ocr/` |
| Our Caddy site file | `/opt/pianoml/edge/caddy/sites/ocr.caddy` (from `deploy/caddy/ocr.caddy`) |
| Data (SQLite) | Docker volume `ocr_data` |
| Models | Docker volume `ocr_models` |

## Prerequisites

1. **DNS:** `ocr.alex-app.fr` A → the host (done). Caddy asks Let's Encrypt for the certificate as
   soon as it loads the site file, so the record must resolve first; repeated failed validations
   hit Let's Encrypt rate limits. No AAAA record unless it points to the host too.
2. **The proxy imports `sites/*.caddy`.** Check:
   `grep -n 'import sites' /opt/pianoml/edge/caddy/Caddyfile` → one line. If missing, the proxy's
   own deployment has to add it first (its maintainers own that file).
3. **The shared network exists:** `docker network inspect pianoml-edge >/dev/null && echo ok`.

## Install or update with `deploy/install.sh` (recommended)

One idempotent script, run as root on the host. It fetches the compose files and the Caddy site
from GitHub (`backend/` in the monorepo), so the host needs no source checkout:

```bash
# from the repository root
ssh root@poney.pianoml.org 'bash -s' < backend/deploy/install.sh                       # follow :main
ssh root@poney.pianoml.org 'OCR_IMAGE_TAG=1.0.0 bash -s' < backend/deploy/install.sh   # pin a release
```

The script does the following, in order:
1. Checks the prerequisites below: the proxy hook, the network, the Caddy container, and that
   DNS points at this host.
2. Writes `/opt/alex/alex_ocr` and creates `.env` once (`chmod 600`; no secret to generate — auth is
   verified against the Alex API's public JWKS). On later runs it
   only updates `OCR_IMAGE`.
3. Runs `docker compose pull && up -d --no-build`.
4. Downloads the OCR models if they are missing.
5. Installs the Caddy site with **validate before reload**. If validation fails, it reverts the
   site file and reloads nothing.
6. Checks `https://<domain>/healthz` and `/readyz`.

Settings (env vars): `OCR_DOMAIN` (default `ocr.alex-app.fr`), `OCR_IMAGE_TAG`, `OCR_REF`
(git ref for the compose files), `OCR_LANGUAGES_DEFAULT`.

## First installation (manual, until CI images)

```bash
# 1. Code (later: only the compose files, deploy/ and .env; the image comes from the registry)
git clone <repo> /opt/alex/alex_ocr && cd /opt/alex/alex_ocr

# 2. Configuration
cp .env.example .env && chmod 600 .env
#    then set at least (see .env.example for everything else):
#      COMPOSE_PROJECT_NAME=ocr
#      COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml
#      COMPOSE_PROFILES=cpu
#      EDGE_NETWORK=pianoml-edge
#    APP_ENV is forced to production by docker-compose.prod.yml. Auth needs no local secret:
#    tokens are issued by the Alex API (AUTH_ISSUER, default https://api.alex-app.fr) and
#    verified offline against its public JWKS.

# 3. Build and start (the entrypoint checks the configuration and migrates the database)
docker compose build
docker compose up -d
docker compose ps                     # api: running, then (healthy) after the healthcheck
docker compose logs api | tail -20    # "entrypoint: ..." lines, then uvicorn startup

# 4. Publish through the proxy: install, validate, reload
install -m 0644 deploy/caddy/ocr.caddy /opt/pianoml/edge/caddy/sites/ocr.caddy
docker exec pianoml-edge-caddy-1 caddy validate --config /etc/caddy/Caddyfile \
  && docker exec pianoml-edge-caddy-1 caddy reload --config /etc/caddy/Caddyfile

# 5. Check
curl -sS https://ocr.alex-app.fr/healthz      # {"status":"ok"} + X-Request-ID header
curl -sS https://ocr.alex-app.fr/readyz
```

**Always `caddy validate` before `caddy reload`.** The proxy serves other sites; a broken
`ocr.caddy` makes the reload fail for all of them (the running configuration stays in place, but no
one can reload until the file is fixed or removed). `deploy/caddy/ocr.caddy` is validated against
the host's Caddy version before each change.

## Updating

```bash
cd /opt/alex/alex_ocr && git pull
docker compose build && docker compose up -d     # recreates api only if the image/config changed
# only if deploy/caddy/ocr.caddy changed:
install -m 0644 deploy/caddy/ocr.caddy /opt/pianoml/edge/caddy/sites/ocr.caddy
docker exec pianoml-edge-caddy-1 caddy validate --config /etc/caddy/Caddyfile \
  && docker exec pianoml-edge-caddy-1 caddy reload --config /etc/caddy/Caddyfile
```

Migrations run automatically at container start (`alembic upgrade head` in the entrypoint).
The host prunes unused images older than a week, so old builds disappear on their own; the running
image is never removed.

### Automatic deploy (systemd timer)

`backend/deploy/autodeploy.sh` is installed as `/usr/local/sbin/alex-ocr-autodeploy` by step 7 of
`backend/deploy/install.sh`, with `alex-ocr-autodeploy.timer` waking it every 3 minutes. A run pulls `OCR_IMAGE`,
recreates `api` only when its container does not run the image the tag now points to, and waits for the container
to become healthy — which is the image's own `HEALTHCHECK` on `/readyz`, with its 90 s start period for the model
load. There is no readiness command here because the image carries no curl.

**Only images move.** Compose files, `.env`, the Caddy site and the model volume still go through
`backend/deploy/install.sh`. `:main` moves on every merge to `main`, so the timer deploys each merged pull request;
`OCR_IMAGE_TAG=X.Y.Z` pins the host instead.

```bash
systemctl start alex-ocr-autodeploy.service                          # deploy now, without waiting for the tick
journalctl -u alex-ocr-autodeploy.service -f                         # follow a run
DRY_RUN=1 /usr/local/sbin/alex-ocr-autodeploy                        # pull and report, change nothing
echo 'ENABLED=0' >> /opt/alex/alex_ocr/autodeploy.env                     # kill switch, no unit change
systemctl disable --now alex-ocr-autodeploy.timer                    # stop checking entirely
```

## Operations

- **Logs:** `docker compose logs -f api` (JSON lines; the host rotates container logs).
- **Restart:** `docker compose restart api`. Uvicorn shuts down gracefully (30 s).
- **Backups:** the host's backup job does not cover us. Until `python -m app.cli backup-db`
  exists (Phase 6), take an online-safe SQLite copy:

  ```bash
  docker compose exec -T api python -c \
    "import sqlite3; s=sqlite3.connect('/app/data/app.db'); d=sqlite3.connect('/app/data/backup.db'); s.backup(d); d.close()"
  docker compose cp api:/app/data/backup.db ./ocr-$(date +%F).db && docker compose exec -T api rm /app/data/backup.db
  ```
- **Identity and roles:** accounts, devices and revocation are managed in the Alex API
  (www.alex-app.fr), not here. A user needs the `CUSTOMER` or `FREEBIE` role to convert.
  On a local Alex stack, give a test user access with
  `UPDATE alex.app_user SET roles='{USER,CUSTOMER}' WHERE email='…'` (see DESIGN.md §3).
- **Models (Phase 5):** downloaded once into `ocr_models` with
  `docker compose exec api python -m app.cli download-models`; workers never download on their own
  (ARCHITECTURE §6.2). Re-run it after changing `OCR_LANGUAGES`, `OCR_PRELOAD_LANGUAGES`, an
  `OCR_ENABLE_*` flag or the paddle versions: until then `/readyz` reports `unhealthy` (models
  stale) and recovers by itself once the models are in place.

## Removing it

```bash
rm /opt/pianoml/edge/caddy/sites/ocr.caddy
docker exec pianoml-edge-caddy-1 caddy validate --config /etc/caddy/Caddyfile \
  && docker exec pianoml-edge-caddy-1 caddy reload --config /etc/caddy/Caddyfile
cd /opt/alex/alex_ocr && docker compose down            # add -v to delete the data and models volumes too
```

## Security notes

- Only Caddy is exposed; the API container has no published port (see above).
- The shared network is flat: containers on it can reach each other's internal ports. Nothing on our
  side listens anywhere but 8000, and the database is a file inside our volume.
- `.env` no longer holds a secret (auth is verified against the Alex API's public JWKS);
  it stays `chmod 600` and never committed as a matter of hygiene.
- The DPoP proof's `htu` must equal `AUTH_RESOURCE` + the request path: no `Host` or
  `X-Forwarded-*` header is trusted for it. `AUTH_RESOURCE` must be the public URL clients call.
- Caddy forwards the client address in `X-Forwarded-For`; the API does not use it (rate limits are
  per account, from the token's `sub`).

## Checking a deployment end to end

**From CI** (`.github/workflows/e2e.yaml`). It runs daily, and you should start it right after
each deploy:

```bash
gh workflow run e2e.yaml --repo eflorent2020/openpaddle && gh run watch --repo eflorent2020/openpaddle
```

It uses the repository secrets `OCR_E2E_EMAIL`/`OCR_E2E_PASSWORD` (the dedicated
`e2e@alex-app.fr` account on the Alex API, role `CUSTOMER` or `FREEBIE`) and the repository
variable `OCR_E2E_URL`; `OCR_E2E_API` (optional, default `https://api.alex-app.fr`) selects the
Alex API. The suite signs in, approves a device named `e2e-ci` through the OAuth consent
API, and revokes it at the end. To point it at another deployment, pass `-f url=https://…`.
To rotate the credentials: change the account's password on www.alex-app.fr (this also revokes
its devices), then `gh secret set OCR_E2E_PASSWORD`.

**Locally:**

```bash
OCR_E2E_URL=https://ocr.alex-app.fr OCR_E2E_EMAIL=e2e@alex-app.fr OCR_E2E_PASSWORD=<password> \
  .venv/bin/pytest -m e2e -s tests/e2e
```

Use the dedicated `e2e@alex-app.fr` account (role `CUSTOMER` or `FREEBIE` on the Alex API),
so its credits stay apart from real users.

First run on poney (2026-12-11, CPU image `69c034d`, `OCR_CPUS=6`): 13/13 tests passed.

| Input | Time |
|---|---|
| native DOCX/PDF | < 0.5 s |
| OCR, warm pipeline | ~7–9 s per page (2-page TIFF 15 s; degraded photo 9 s) |
| first OCR request, or first after a language switch (pipeline build, then a planned worker recycle) | ~16–19 s |

Memory stayed at 2.4 GB of the 8 GB limit after the run.

## Using the CI-built images

`.github/workflows/build.yaml` (repository root) pushes the CPU image to GHCR after CI and an image smoke test pass:
`ghcr.io/eflorent2020/openpaddle:main` (every push to `main`), `:sha-<12>` (every build), and
`:X.Y.Z` / `:X.Y` / `:latest` for `vX.Y.Z` tags. To run from the registry instead of building on
the host:

```bash
# .env on the host
OCR_IMAGE=ghcr.io/eflorent2020/openpaddle:1.2.3     # pin a release (or :main to follow main)

# private repository -> private package: log in once with a token that has read:packages
echo "$GHCR_TOKEN" | docker login ghcr.io -u <github-user> --password-stdin

docker compose pull && docker compose up -d          # update = pull + up
```

- The host then needs only the compose files, `deploy/caddy/ocr.caddy` and `.env`, not the source tree.
- Roll back by setting `OCR_IMAGE` to the previous tag (or `:sha-<12>`) and running `up -d`. Migrations
  only move forward, so roll back across a migration only with a database backup.
- `cleanup-ghcr.yaml` keeps the last 20 tagged versions; pin releases you may need longer by
  re-tagging them, or raise `min-versions-to-keep`.
- The GPU image is built only on demand (Actions → "Build and publish images" → `gpu: true`):
  `:gpu-<branch|tag>`, `:gpu-sha-<12>`; set it with `OCR_IMAGE_GPU`.
