# alex-ocr — Document-to-Markdown

Monorepo with two projects:

| Directory | What | Status |
|---|---|---|
| [`backend/`](backend/) | Document-to-Markdown API (FastAPI, PaddleOCR PP-StructureV3): DOCX, PDF and images to GitHub-Flavored Markdown | alpha, deployed at https://ocr.alex-app.fr |
| [`frontend/`](frontend/) | web client | not started |

Each project is self-contained: its own build, tests, Docker image and docs. Start with
[backend/README.md](backend/README.md). Deployment is in [backend/DEPLOY.md](backend/DEPLOY.md).

CI/CD is in [`.github/workflows/`](.github/workflows/). The backend workflows run only when
`backend/` or the workflows change, and they publish `ghcr.io/eflorent2020/alex-ocr`.

## License

[AGPL-3.0-only](LICENSE) — GNU Affero General Public License v3, without the "or later" clause.
The OCR API is free software: anyone running a modified version as a network service must offer its
source to the users interacting with it (section 13). Third-party dependencies keep their own
licenses; the dependency policy (no AGPL/GPL runtime dependencies, see
[backend/README.md](backend/README.md#licenses)) is unchanged.
