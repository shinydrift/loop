FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src src
# The pages of the web application.
COPY --from=web /src/loop_server/static src/loop_server/static
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-bookworm
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
# Volumes take their owner from these folders. See loom.py.
RUN mkdir /run/loom-key /run/loom-public && chown 1000:1000 /run/loom-key /run/loom-public
USER 1000
EXPOSE 8000
CMD ["loop-server", "api", "--host", "0.0.0.0"]
