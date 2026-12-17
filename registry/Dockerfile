FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libseccomp2 \
    && rm -rf /var/lib/apt/lists/*
COPY registry/requirements.txt registry/requirements.txt
COPY pyproject.toml ./
COPY meanwhile/ meanwhile/
RUN pip install --no-cache-dir -r registry/requirements.txt
COPY engine/resource_catalog.py engine/user_scope.py engine/
COPY registry/__init__.py registry/
COPY registry/backend/ registry/backend/
COPY registry/frontend/ registry/frontend/
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "registry.backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log", "--limit-concurrency", "48"]
