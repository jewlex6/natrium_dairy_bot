FROM python:3.13.18-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.lock ./
RUN python -m pip install --only-binary=:all: --no-deps -r requirements.lock

COPY pyproject.toml ./
COPY natrium ./natrium
RUN python -m pip install --no-build-isolation --no-deps . \
    && python -m pip check

COPY alembic.ini ./
RUN useradd --create-home --uid 10001 natrium
USER natrium

EXPOSE 5175
CMD ["natrium", "--help"]
