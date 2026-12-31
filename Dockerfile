# The web API and its chat page. Start it with the database: docker compose --profile app up -d --build --wait

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS packages
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# The packages come first. They rarely change, so most builds reuse this step.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-default-groups --no-install-project

# The model for policy search, so the app also starts without internet. It copies only the
# files that load it, or every change to the code would download it again.
FROM packages AS model
ENV HF_HOME=/model PYTHONPATH=/load
COPY src/groceryassist/__init__.py src/groceryassist/config.py src/groceryassist/logs.py \
    src/groceryassist/policy_search.py /load/groceryassist/
RUN .venv/bin/python -c "from groceryassist.policy_search import embedding_model; embedding_model()"

# Only the finished page goes into the image, without Node or its packages.
FROM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS page
WORKDIR /web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY web .
RUN npm run build

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src HF_HOME=/model HF_HUB_OFFLINE=1
# Free servers have little memory. Without these, each thread may keep some for itself.
ENV MALLOC_ARENA_MAX=2 MALLOC_TRIM_THRESHOLD_=65536 OPENBLAS_NUM_THREADS=1
WORKDIR /app
COPY --from=model /model /model
COPY --from=packages /app/.venv .venv
# Only the setup step needs these: the database changes and the policies to index.
COPY pyproject.toml ./
COPY db/migrations db/migrations
COPY policies policies
# Our code comes last, so changing it rebuilds only this small step.
COPY --from=page /web/dist web/dist
COPY src src
# Everything above belongs to root, so the app cannot change its own code.
USER 10001:10001
EXPOSE 8000
# One process, because chats and limits are kept in memory.
CMD ["uvicorn", "--factory", "groceryassist.api:create_app", "--host", "0.0.0.0", "--port", "8000"]
