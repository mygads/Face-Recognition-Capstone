FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /opt/presensi

COPY libs/recognition-core/pyproject.toml ./libs/recognition-core/pyproject.toml
COPY libs/recognition-core/src ./libs/recognition-core/src
COPY apps/api/pyproject.toml ./apps/api/pyproject.toml
COPY apps/api/src ./apps/api/src
COPY apps/api/migrations ./apps/api/migrations
COPY apps/api/alembic.ini ./apps/api/alembic.ini
COPY infra/docker/api-runtime-constraints.txt /tmp/runtime-constraints.txt

RUN python -m pip install --no-cache-dir --constraint /tmp/runtime-constraints.txt \
      "/opt/presensi/libs/recognition-core[opencv]" \
      "/opt/presensi/apps/api" \
    && groupadd --system --gid 10001 presensi \
    && useradd --system --uid 10001 --gid presensi \
      --no-create-home --home-dir /nonexistent presensi

# Committed migration sources are not secrets. Normalize them inside the
# image even when the source release was extracted under a restrictive umask.
RUN chmod a+r /opt/presensi/apps/api/alembic.ini /opt/presensi/apps/api/pyproject.toml \
    && chmod -R a+rX /opt/presensi/apps/api/migrations

WORKDIR /opt/presensi/apps/api
USER 10001:10001
# The source archive may have been extracted under umask 077. Check
# migration metadata using the actual runtime UID, without a database.
RUN python -m alembic heads
EXPOSE 8000

CMD ["uvicorn", "presensi_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
