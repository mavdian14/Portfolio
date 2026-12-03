# Multi-stage: the build stage needs a compiler for asyncpg, the runtime does not.
FROM python:3.12-slim AS build

WORKDIR /app
RUN pip install --no-cache-dir --upgrade pip

# Dependency metadata first, so a source-only change does not reinstall the world.
COPY pyproject.toml ./
COPY app/__init__.py ./app/
RUN pip install --no-cache-dir --prefix=/install .

COPY app ./app

FROM python:3.12-slim AS runtime

# Non-root, because a container that does not need to be root should not be.
RUN useradd --create-home --uid 10001 appuser
WORKDIR /app

COPY --from=build /install /usr/local
COPY --from=build /app/app ./app
COPY alembic.ini ./
COPY corpus ./corpus
COPY scripts ./scripts

USER appuser
EXPOSE 8000

# Migrations are NOT run here. They are a release step: running them from the start command
# means every replica races to apply the same revision, and a failed migration takes down the
# whole service rather than one deploy job. See README.md.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
