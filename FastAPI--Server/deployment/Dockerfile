# syntax=docker/dockerfile:1.7
# Multi-stage build for the VR Agents FastAPI backend (ECS Fargate target).

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

COPY requirements.txt ./
RUN pip install --upgrade pip \
 && pip install --prefix=/install --no-cache-dir -r requirements.txt


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    BACKEND_HOST=0.0.0.0 \
    BACKEND_PORT=8000 \
    BACKEND_RELOAD=false \
    DEPLOYMENT_LABEL=ecs

# Add a non-root user for the ECS task to run as.
RUN groupadd --system app \
 && useradd --system --gid app --home /app --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /install /usr/local
COPY app/ /app/app/
COPY run.py /app/run.py

USER app

EXPOSE 8000

# /health is the ECS service health-check target.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; \
import os; \
url=f'http://127.0.0.1:{os.environ.get(\"BACKEND_PORT\",\"8000\")}/health'; \
sys.exit(0 if urllib.request.urlopen(url, timeout=4).status==200 else 1)"

CMD ["python", "run.py"]
