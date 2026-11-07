# factory-office. The office itself is standard library Python; the image also carries Node and a
# pinned Quartz to build the repository wikis (ADR 0003), and mermaid for their diagrams.

# ---------------------------------------------------------------- Quartz and mermaid
FROM node:22-bookworm-slim AS quartz
ARG QUARTZ_VERSION=v4.5.2
ARG MERMAID_VERSION=11.4.0
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt
RUN git clone --quiet --depth 1 --branch "${QUARTZ_VERSION}" https://github.com/jackyzha0/quartz.git quartz \
 && rm -rf quartz/.git quartz/content quartz/docs
WORKDIR /opt/quartz
RUN npm ci --no-audit --no-fund --loglevel=error
COPY quartz/quartz.config.ts quartz/quartz.layout.ts quartz/patch.sh ./
RUN sh patch.sh && rm patch.sh
# Mermaid's ESM build only: the wiki origin serves it at /_assets/mermaid/.
RUN mkdir -p /opt/wiki-assets/mermaid/chunks /tmp/mermaid \
 && cd /tmp/mermaid && npm pack --silent "mermaid@${MERMAID_VERSION}" && tar xzf mermaid-*.tgz \
 && cp package/dist/mermaid.esm.min.mjs /opt/wiki-assets/mermaid/ \
 && cp -R package/dist/chunks/mermaid.esm.min /opt/wiki-assets/mermaid/chunks/ \
 && rm -rf /tmp/mermaid
# Prove the configuration builds, offline-clean, before the image ships.
RUN mkdir -p /tmp/smoke && printf '# Smoke\n\n```mermaid\ngraph LR\n  a --> b\n```\n' > /tmp/smoke/index.md \
 && QUARTZ_TITLE=smoke node quartz/bootstrap-cli.mjs build --directory /tmp/smoke --output /tmp/smoke-out >/dev/null \
 && test -f /tmp/smoke-out/index.html \
 && ! grep -rq "cdnjs.cloudflare.com" /tmp/smoke-out \
 && rm -rf /tmp/smoke /tmp/smoke-out quartz/.quartz-cache

# ---------------------------------------------------------------- the office
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FACTORY_OFFICE_DB=/data/office.db \
    FACTORY_OFFICE_WIKI_DIR=/data/wiki \
    FACTORY_OFFICE_QUARTZ=/opt/quartz \
    FACTORY_OFFICE_WIKI_ASSETS=/opt/wiki-assets

# Node needs libstdc++; its binary comes from the same Debian release as this image.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libstdc++6 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=quartz /usr/local/bin/node /usr/local/bin/node
COPY --from=quartz /opt/quartz /opt/quartz
COPY --from=quartz /opt/wiki-assets /opt/wiki-assets

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir --disable-pip-version-check . \
 && rm -rf /app/src \
 && useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin office \
 && mkdir -p /data /opt/quartz/quartz/.quartz-cache \
 && chown office /data /opt/quartz/quartz/.quartz-cache

USER office
VOLUME ["/data"]
EXPOSE 8765 8766

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=2)"]

# Inside the container it listens on every interface; compose.yaml publishes it on 127.0.0.1 only.
CMD ["factory-office", "serve", "--host", "0.0.0.0", "--port", "8765"]
