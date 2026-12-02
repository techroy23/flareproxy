# Pin the upstream project image already pulled and reviewed during implementation.
FROM ghcr.io/adastheprime/cloudflare-warp-proxy@sha256:c5f4675f742229fa90b3c4fbde32ebfb60d46148d8ae2abcdb0cbba0cb66f29e

ENV PYTHONUNBUFFERED=1
ENV GOST_CONFIG_PATH=/run/gost/config.json
ENV WARP_PROXY_ADDRESS=127.0.0.1
ENV WARP_PROXY_PORT=6969

RUN apt-get update && apt-get install -y --no-install-recommends dbus-daemon && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY app.py /app/app.py
COPY utils/ /app/utils/
RUN mkdir -p /run/gost /var/lib/cloudflare-warp /var/lib/flareproxy

EXPOSE 1180 8080
STOPSIGNAL SIGTERM
ENTRYPOINT ["python3", "/app/app.py"]
