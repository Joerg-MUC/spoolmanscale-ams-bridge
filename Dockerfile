# SpoolmanScale AMS source bridge, standard library only
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Unprivileged user, its home is the data folder
RUN useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin bridge \
 && mkdir /data && chown bridge:bridge /data

WORKDIR /app
COPY ams_bridge ./ams_bridge
COPY config.example.json ./config.example.json

# config.json, the access code files and the assignments files live here
VOLUME /data
EXPOSE 8001
USER bridge

# TCP check on the default port; change it when "listen.port" differs
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 8001), 3).close()"]

CMD ["python", "-m", "ams_bridge", "--config", "/data/config.json"]
