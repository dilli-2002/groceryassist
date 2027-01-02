# The data loader for AWS Lambda. It has only what loading needs, so it stays small.
# Build it from the main folder: docker build -f infra/Dockerfile --provenance=false -t loader .

FROM public.ecr.aws/lambda/python:3.12@sha256:ac81fb445707cc12a7779355c6665683dbe1b52df528b67d87965cce11726fc1
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv export --locked --only-group loader --no-emit-project --quiet -o requirements.txt \
    && uv pip install --no-cache --require-hashes --target "$LAMBDA_TASK_ROOT" -r requirements.txt \
    && rm /usr/local/bin/uv
COPY src/groceryassist groceryassist
COPY data_pipeline data_pipeline
CMD ["data_pipeline.cloud.handler"]
