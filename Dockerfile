FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    XDG_CONFIG_HOME=/config \
    XDG_STATE_HOME=/data \
    VISUM_LANG=en \
    ASSISTANT_CONF=/config/assistant/assistant.ini \
    ASSISTANT_DB=/data/assistant/assistant.db \
    ASSISTANT_ECRITURES_LOG=/data/m365/ecritures.log \
    ASSISTANT_PIECES=/data/assistant/pieces

WORKDIR /src

COPY pyproject.toml README.md LICENSE NOTICE ./
COPY visum/ ./visum/
COPY assistant/ ./assistant/

RUN pip install --no-cache-dir . \
    && rm -rf /src \
    && groupadd --gid 1000 visum \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/sh visum \
    && mkdir -p /config/assistant /config/m365 /data/assistant /data/m365 /home/visum/.local \
    && ln -s /config /home/visum/.config \
    && ln -s /data /home/visum/.local/state \
    && chown -R visum:visum /config /data /home/visum \
    && chmod 700 /config /config/assistant /config/m365 /data /data/assistant /data/m365

USER visum
WORKDIR /home/visum

VOLUME ["/config", "/data"]

ENTRYPOINT ["visum"]
CMD ["--help"]
