FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS ui
WORKDIR /web
COPY web/package*.json ./
RUN --mount=type=cache,target=/root/.npm,sharing=locked npm ci --no-audit --no-fund --ignore-scripts --fetch-timeout=30000 --fetch-retry-mintimeout=2000 --fetch-retry-maxtimeout=10000 --maxsockets=6
COPY web/ ./
ARG SOVA_SOURCE_URL=https://github.com/StixHub/sova
RUN VITE_SOVA_SOURCE_URL="$SOVA_SOURCE_URL" npm run build

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv uv sync --locked --no-dev --no-install-project --no-cache --no-python-downloads
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN install -d -o 10001 -g 10001 -m 0700 /demo
COPY assistant/ assistant/
COPY ops/start.py LICENSE THIRD_PARTY_NOTICES.txt ./
LABEL org.opencontainers.image.licenses="AGPL-3.0-only" \
      org.opencontainers.image.source="https://github.com/StixHub/sova"
COPY --from=ui /web/dist web/dist
# Checkouts created under umask 077 still run as the host's unprivileged UID.
# This layer contains just the allowlisted code and compiled public assets.
RUN chmod -R a+rX assistant start.py LICENSE THIRD_PARTY_NOTICES.txt web/dist
USER 10001:10001
ENTRYPOINT ["python", "start.py"]
CMD ["demo"]
