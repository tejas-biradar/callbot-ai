FROM python:3.12-slim

# Which commit this image was built from - shown by GET /health and in every export, since there is no git in here.
#   docker build --build-arg BUILD_ID=$(git rev-parse --short HEAD) -t callbot .
ARG BUILD_ID=unknown

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV BUILD_ID=${BUILD_ID}
# Inside a container the API must listen on every interface: 127.0.0.1 is unreachable from outside it.
ENV API_HOST=0.0.0.0
ENV API_PORT=8000

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        gcc \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .
COPY README.md .

COPY callbot ./callbot
# The runtime reads its trees and the synthetic account data from here (the debrief tree, the Flow NBQ graph).
COPY fixtures ./fixtures

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir ".[api]"

RUN useradd -m -u 10001 appuser

USER appuser

EXPOSE 8000

# Configuration comes from the environment (or an .env mounted at /app/.env) - never baked into the image.
CMD ["python", "-m", "callbot.apps.api"]
