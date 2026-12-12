# syntax=docker/dockerfile:1
# Multi-stage build (PROMPT §9). Targets: cpu (default), gpu (Phase 8 verifies the build).
# Models are NOT baked by default: they download into the models volume at first start
# (Phase 5 adds `python -m app.cli download-models`); WITH_PADDLE=false builds a slim
# foundation image without the OCR stack (the gpu target refuses it).

# Base pinned to the Debian release: the apt package names below (libglib2.0-0t64) exist only
# in trixie, and the floating `python:3.13-slim` tag will move to the next Debian release.
# One ARG for both stages so they cannot drift apart. Change deliberately, then re-verify the
# system libraries (paddle-notes §1).
ARG BASE_IMAGE=python:3.13-slim-trixie

FROM ${BASE_IMAGE} AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
ARG WITH_PADDLE=true
# Dependencies only — no application code in this stage, so editing app/ does not
# invalidate the (~1.9 GB) dependency layer. Only pyproject.toml changes rebuild it.
COPY pyproject.toml ./
RUN python - <<'EOF' > requirements.txt
import os, tomllib
project = tomllib.load(open("pyproject.toml", "rb"))["project"]
deps = list(project["dependencies"])
if os.environ.get("WITH_PADDLE") == "true":
    deps += project["optional-dependencies"]["paddle"]
print("\n".join(deps))
EOF
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m venv /opt/venv \
    && /opt/venv/bin/pip install -U pip \
    && /opt/venv/bin/pip install -r requirements.txt

FROM ${BASE_IMAGE} AS cpu
ARG WITH_PADDLE=true
# System libraries the paddle stack needs that slim images lack (each verified: the import
# fails without it, paddle-notes §1):
# - libgomp1: OpenMP runtime, `import paddle` -> "libgomp.so.1: cannot open shared object".
# - libgl1 + libglib2.0-0t64: paddlex hard-requires the NON-headless `opencv-contrib-python`
#   (its runtime check looks up that exact distribution name, so -headless is rejected); that
#   cv2 links libGL/glib/X11. Debian trixie names (glib has the t64 suffix); libgl1 pulls
#   libglx0/libgldispatch0/libx11-6/libxcb1.
# - libreoffice-writer-nogui: converts legacy Word .doc to DOCX (app/documents/legacy_doc.py),
#   headless only, no recommends (no Java). MPL-2.0, run unmodified as a separate process.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini libreoffice-writer-nogui \
    && if [ "$WITH_PADDLE" = "true" ]; then \
         apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0t64; \
       fi \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 appuser
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
# The app runs from source in /app (uvicorn/alembic put the working dir on sys.path);
# it is deliberately not pip-installed into the venv, so there is a single copy.
COPY migrations ./migrations
COPY alembic.ini entrypoint.sh ./
COPY app ./app
# /app/data and /app/models are owned by appuser so that named volumes mounted there
# inherit that ownership on first use (bind mounts keep the host's ownership instead).
RUN chmod 755 entrypoint.sh \
    && mkdir -p /app/data /app/models \
    && chown -R appuser:appuser /app
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000 \
    DATABASE_URL=sqlite:////app/data/app.db \
    OCR_MODEL_DIR=/app/models
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=4)" || exit 1
ENTRYPOINT ["tini", "--", "./entrypoint.sh"]

# GPU target (PROMPT D8/§9): the paddlepaddle-gpu wheel bundles CUDA 12.6 + cuDNN 9.5,
# so the slim base suffices; the host needs NVIDIA driver >= 550.54.14 + Container Toolkit.
# Requires WITH_PADDLE=true (fails the build otherwise). Build/runtime verified in Phase 8.
FROM cpu AS gpu
USER root
RUN --mount=type=cache,target=/root/.cache/pip \
    if ! pip show paddlepaddle >/dev/null 2>&1; then \
        echo "ERROR: the gpu target needs the paddle stack; build with WITH_PADDLE=true" >&2; \
        exit 1; \
    fi \
    && pip uninstall -y paddlepaddle \
    && pip install paddlepaddle-gpu==3.2.2 -i https://www.paddlepaddle.org.cn/packages/stable/cu126/
USER appuser
