# openpaddle — Document-to-Markdown

Monorepo with two projects:

| Directory | What | Status |
|---|---|---|
| [`backend/`](backend/) | Document-to-Markdown API (FastAPI, PaddleOCR PP-StructureV3): DOCX, PDF and images to GitHub-Flavored Markdown | alpha, deployed at https://ocr.e-actes.app |
| [`frontend/`](frontend/) | web client | not started |

Each project is self-contained: its own build, tests, Docker image and docs. Start with
[backend/README.md](backend/README.md). Deployment is in [backend/DEPLOY.md](backend/DEPLOY.md).

CI/CD is in [`.github/workflows/`](.github/workflows/). The backend workflows run only when
`backend/` or the workflows change, and they publish `ghcr.io/eflorent2020/openpaddle`.
