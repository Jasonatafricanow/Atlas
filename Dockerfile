FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 atlas && useradd --uid 10001 --gid atlas --create-home atlas
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY atlas ./atlas
COPY web ./web
RUN python -m pip install --no-cache-dir . && python -m pip check
RUN mkdir -p /var/lib/atlas && chown atlas:atlas /var/lib/atlas
USER atlas
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; tok=os.environ.get('ATLAS_AUTH_TOKEN','').strip(); hdrs={'Host':'127.0.0.1:8765', **({'Authorization': f'Bearer {tok}'} if tok else {})}; req=urllib.request.Request('http://127.0.0.1:8765/app.html', headers=hdrs); urllib.request.urlopen(req, timeout=3).close()"
# Required for non-loopback binds (fails closed without it): pass -e ATLAS_AUTH_TOKEN=<strong-token>.
# Pass --backend mrmem --mrmem-url http://mr-mem-aml:8765 --user-id <uid> at runtime.
ENTRYPOINT ["atlas", "serve", "--host", "0.0.0.0", "--port", "8765", "--allow-non-loopback"]
