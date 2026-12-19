FROM rust:1.96-slim-bookworm AS rust
FROM python:3.13-slim-bookworm AS build
COPY --from=rust /usr/local/cargo /usr/local/cargo
COPY --from=rust /usr/local/rustup /usr/local/rustup
ENV PATH=/usr/local/cargo/bin:$PATH RUSTUP_HOME=/usr/local/rustup CARGO_BUILD_JOBS=2
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libclang-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY registry/requirements.txt registry/requirements.txt
COPY pyproject.toml ./
COPY meanwhile/ meanwhile/
COPY native/v2/ native/v2/
RUN cargo install --locked --path native/v2/crates/compiler --bin mwc --root /tools
RUN python -m pip wheel --no-cache-dir --wheel-dir /wheels -r registry/requirements.txt

FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=build /tools/bin/mwc /usr/local/bin/mwc
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=type=bind,from=build,source=/wheels,target=/wheels \
    python -m pip install --no-cache-dir --no-index /wheels/*.whl \
    && python -I -c 'import meanwhile.contracts.packaging, meanwhile.sdk, meanwhile_v2'
COPY registry/__init__.py registry/
COPY registry/backend/ registry/backend/
COPY registry/frontend/ registry/frontend/
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "registry.backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log", "--limit-concurrency", "48"]
