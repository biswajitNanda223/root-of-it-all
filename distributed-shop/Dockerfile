# syntax=docker/dockerfile:1.9
# One image recipe for every service:   docker build --build-arg SERVICE=orders --build-arg PORT=8001 .
ARG PYTHON_VERSION=3.13

# ------------------------------------------------------------------ builder
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app
ARG SERVICE
# dependency layer: only manifests, so source edits never reinstall third-party packages
COPY pyproject.toml uv.lock ./
COPY libs/shop_common/pyproject.toml libs/shop_common/pyproject.toml
COPY services/${SERVICE}/pyproject.toml services/${SERVICE}/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package "shop-${SERVICE}"
# the service itself (non-editable: the final image has no source tree to import from by accident)
COPY libs libs
COPY services/${SERVICE} services/${SERVICE}
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package "shop-${SERVICE}"

# ------------------------------------------------------------------ runtime
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime
ARG SERVICE
ARG PORT=8000
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir /data && chown app:app /data \
    && python -m pip uninstall -y pip >/dev/null 2>&1 || true
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    SHOP_SERVICE_NAME=${SERVICE} SHOP_LOG_JSON=true SERVICE=${SERVICE} PORT=${PORT}
WORKDIR /data
USER app
EXPOSE ${PORT}
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import os,sys,urllib.request as u; sys.exit(u.urlopen('http://127.0.0.1:%s/health/live' % os.environ['PORT'], timeout=2).status != 200)"
# `exec` makes uvicorn PID 1, so SIGTERM triggers a graceful shutdown (consumers stop, outbox flushes)
CMD ["sh", "-c", "exec uvicorn shop_${SERVICE}.main:app_factory --factory --host 0.0.0.0 --port ${PORT} --no-server-header --timeout-graceful-shutdown 15"]
