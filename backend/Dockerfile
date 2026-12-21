# One image for the API, the worker and migrations; only the start command differs.
#
#   docker build -t facefind-backend backend/
#
# Built on an ARM Mac it is an arm64 image, the same as the Oracle free-tier server.
# Two stages: the first has compilers to build packages, the second only what's needed
# to run, so the final image is smaller and has fewer things that could be attacked.

# ---- Stage 1: install the Python packages ----------------------------------
FROM python:3.12-slim-bookworm AS build

# uv installs packages from uv.lock: the exact versions we tested with.
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

# insightface has no ready-made wheels, so it is compiled: that needs a C++ compiler.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# Install dependencies first, in their own layer: Docker reuses it on every rebuild
# until pyproject.toml or uv.lock change, so code-only changes build in seconds.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --extra ml --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY scripts ./scripts

# ---- Stage 2: the image that runs -------------------------------------------
FROM python:3.12-slim-bookworm

# libgomp: the OpenMP library ONNX Runtime and OpenCV use for multi-threading.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 app \
    && mkdir /models && chown app /models

WORKDIR /app
COPY --from=build --chown=app /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    FACE_MODEL_ROOT=/models

# Never run as root: if someone broke in, they'd be a plain user in the container.
USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health/live', timeout=3)"

# --proxy-headers: trust X-Forwarded-* from the Cloudflare tunnel in front of us.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
