# Single image for every role (api / scheduler / worker / beat); the compose
# `command` selects which one runs. Keeps build simple — one artifact, many roles.
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

COPY pyproject.toml README.md alembic.ini ./
COPY packages ./packages
COPY apps ./apps
COPY config ./config

# `worker` extra pulls Celery; `gmail` pulls the Google client. Drop either if a
# given role doesn't need it.
RUN pip install -e ".[worker,gmail]"

# Default role; overridden per service in docker-compose.
CMD ["python", "-m", "apps.scheduler.main"]
