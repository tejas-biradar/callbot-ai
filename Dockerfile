FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y 
build-essential 
gcc 
&& rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .
COPY README.md .

COPY callbot ./callbot
COPY docs ./docs

RUN pip install --upgrade pip

RUN pip install .[api]


FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN groupadd -r appgroup && 
useradd -r -g appgroup -u 10001 appuser

WORKDIR /app

COPY --from=builder /usr/local/lib/python3.12 /usr/local/lib/python3.12
COPY --from=builder /usr/local/bin /usr/local/bin

COPY callbot ./callbot
COPY docs ./docs
COPY pyproject.toml .
COPY README.md .

RUN chown -R appuser:appgroup /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 
CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')" || exit 1

CMD ["uvicorn", "callbot.apps.api:app", "--host", "0.0.0.0", "--port", "8000"]
