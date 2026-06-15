FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        gcc \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .
COPY README.md .

COPY callbot ./callbot

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir ".[api]"

RUN useradd -m -u 10001 appuser

USER appuser

EXPOSE 8000

CMD ["python", "-m", "callbot.apps.api"]