# Document-to-Markdown API

DOCX / PDF / images → GitHub-Flavored Markdown over a synchronous, API-key-authenticated REST API.

**Status: Phase 2 (foundation).** Full README arrives in Phase 8.

- Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Engine spike notes: [docs/paddle-notes.md](docs/paddle-notes.md)
- Specification: [PROMPT.md](PROMPT.md)

## Quick start (development)

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"          # add ".[dev,paddle]" for real OCR
make test lint
.venv/bin/uvicorn app.main:create_app --factory --workers 1
```

## Quick start (Docker)

```bash
cp .env.example .env
# set API_KEY_PEPPER in .env (>= 32 chars; the container defaults to APP_ENV=production):
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
docker compose up --build -d          # profile from COMPOSE_PROFILES in .env (cpu)
curl http://localhost:8000/healthz
```

Production (no published port, behind the host's reverse proxy): see [DEPLOY.md](DEPLOY.md).

GPU: set `COMPOSE_PROFILES=gpu` in `.env` (or `docker compose --profile gpu up --build -d api-gpu`).
Only one profile may be active — both services publish port 8000. SQLite data and models live
in the named volumes `data` and `models`.
