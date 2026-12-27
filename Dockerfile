# One image for the API, the worker, the ERP and the gateway of the demo. The base images are
# pinned by the digest of their multi-arch index.
FROM ghcr.io/astral-sh/uv:0.11@sha256:77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7 AS uv

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --no-cache
# The agent's CLI, about 340 MB. No process of the image starts the agent; release() needs only
# the package's version.
RUN rm -r .venv/lib/python3.13/site-packages/claude_agent_sdk/_bundled
# The OCR models are fetched now, so that nothing is downloaded at run time.
RUN .venv/bin/python -c "from rapidocr import RapidOCR; RapidOCR()"

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
# OpenCV needs GLib.
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home bap && install -d -o bap /data
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY services services
COPY reports reports
COPY fixtures/demo fixtures/demo
# The steps of docs/UPGRADE.md run in the image of the new build.
COPY ops/upgrade ops/upgrade
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# The worker names the version of each library that reads, decides or posts, and does not start
# without one of them.
RUN python -c "from bap.risk.release import release; release()"
USER bap
CMD ["python", "-m", "services.api"]
