FROM python:3.15-slim AS dependencies

ENV PIP_NO_CACHE_DIR=1 \
    POETRY_NO_INTERACTION=1 \
    VIRTUAL_ENV=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml ./
RUN python -m venv /opt/poetry \
    && /opt/poetry/bin/pip install poetry==2.2.1 \
    && python -m venv "$VIRTUAL_ENV" \
    && /opt/poetry/bin/poetry install --only main --no-root

FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY --from=dependencies /opt/venv /opt/venv
COPY app/ app/
COPY libs/ libs/
COPY services/ services/
COPY alembic/ alembic/
COPY alembic.ini db_models.py exceptions.py python_models.py ./

RUN useradd --no-create-home --shell /usr/sbin/nologin api
USER api

EXPOSE 7999
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7999"]
