# Veristack gateway + console image.
#
# The workspace is installed with uv from the committed lockfile, so the image
# contains exactly the dependencies the repo tested against. DuckDB extensions
# (httpfs/postgres/iceberg) are pre-loaded when the build has network access;
# a build without network still succeeds and the runtime error message says why.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY packages ./packages
COPY src ./src

# Cache the uv download cache so a retried build resumes instead of re-fetching
# every wheel when the registry is slow.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --all-packages --no-dev

COPY veristack.policy.yaml ./veristack.policy.yaml
COPY deploy/docker/veristack.docker.policy.yaml ./veristack.docker.policy.yaml

# Pre-download the extensions so a container can start without egress.
RUN python -c "import duckdb; duckdb.connect().execute('LOAD httpfs')" || true
RUN python -c "import duckdb; duckdb.connect().execute('LOAD postgres')" || true
RUN python -c "import duckdb; duckdb.connect().execute('LOAD iceberg')" || true

RUN useradd --create-home --uid 10001 veristack \
    && mkdir -p /data \
    && chown -R veristack:veristack /data /app
USER veristack

EXPOSE 8787 8788
CMD ["veristack", "gateway", "serve", "--project", "/data", "--policy", "/app/veristack.docker.policy.yaml", "--state-dir", "/data/gateway", "--host", "0.0.0.0", "--port", "8787"]
