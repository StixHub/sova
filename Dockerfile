ARG SOVA_SOURCE_URL=https://github.com/StixHub/sova
FROM --platform=$BUILDPLATFORM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS assets
WORKDIR /site
COPY web/package*.json ./
RUN --mount=type=cache,target=/root/.npm,sharing=locked npm ci --no-audit --no-fund --ignore-scripts --fetch-timeout=30000 --fetch-retry-mintimeout=2000 --fetch-retry-maxtimeout=10000 --maxsockets=6
WORKDIR /portal
COPY connector/ui/package*.json ./
RUN --mount=type=cache,target=/root/.npm,sharing=locked npm ci --no-audit --no-fund --ignore-scripts --fetch-timeout=30000 --fetch-retry-mintimeout=2000 --fetch-retry-maxtimeout=10000 --maxsockets=6
ARG SOVA_SOURCE_URL
ENV VITE_SOVA_SOURCE_URL=$SOVA_SOURCE_URL
RUN node -e 'const u = new URL(process.env.VITE_SOVA_SOURCE_URL); if (u.protocol !== "https:" || u.username || u.password || u.search || u.hash) throw Error("Set SOVA_SOURCE_URL to a public HTTPS source URL")'
WORKDIR /site
COPY web/ ./
RUN npm run build -- --mode standalone
WORKDIR /portal
COPY connector/ui/ ./
RUN npm run build -- --mode standalone

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv uv sync --locked --no-dev --no-install-project --no-cache --no-python-downloads
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY assistant/ assistant/
COPY desktop/client.py desktop/
COPY connector/*.py connector/
COPY ops/standalone.version VERSION
COPY LICENSE THIRD_PARTY_NOTICES.txt ./
COPY --from=assets /site/dist web/dist
COPY --from=assets /portal/dist connector/ui/dist
ARG SOVA_VERSION=0.1.0
ARG SOVA_REVISION=source
ARG SOVA_SOURCE_URL
ENV SOVA_SOURCE_URL=$SOVA_SOURCE_URL
LABEL org.opencontainers.image.source="https://github.com/StixHub/sova" \
      org.opencontainers.image.description="Self-hosted Telegram archive, search and optional digests" \
      org.opencontainers.image.licenses="AGPL-3.0-only" org.opencontainers.image.title="Sova Self-hosted" \
      org.opencontainers.image.version=$SOVA_VERSION \
      org.opencontainers.image.revision=$SOVA_REVISION \
      am.sova.storage="1"
RUN test "$(cat VERSION)" = "$SOVA_VERSION" && chmod -R a+rX assistant desktop connector VERSION LICENSE THIRD_PARTY_NOTICES.txt web/dist
# Docker copies these ownership and mode bits into empty named volumes.
# The same unprivileged user can run on a Linux host or Docker Desktop.
RUN install -d -m 0700 -o 10001 -g 10001 /db /account /settings/public /settings/telegram /settings/bot /settings/writer /meter /copies /recovery /scratch /launch
COPY compose.yaml install.sh install.ps1 /opt/sova/
RUN chmod 644 /opt/sova/* && chmod 755 /opt/sova/install.sh
USER 10001:10001
ENTRYPOINT ["python", "-m", "assistant.standalone"]
CMD []
