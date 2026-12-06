# Build from the repository root (the image needs web/ and the shared protocol module):
#   docker build -f relay/Dockerfile -t remote-potato-relay .
FROM python:3.12.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app

COPY relay/requirements.txt relay/requirements.txt
RUN pip install --no-cache-dir -r relay/requirements.txt

COPY server/remote_server/__init__.py server/remote_server/netutil.py server/remote_server/protocol.py \
     server/remote_server/
COPY relay/relay.py relay/
COPY web web

RUN useradd --system --uid 10001 relay
USER relay
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s \
  CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz',timeout=3)"
CMD ["python", "relay/relay.py"]
