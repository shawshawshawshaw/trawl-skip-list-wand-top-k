# python:3.12.8-slim-bookworm, pinned by digest (multi-arch index)
FROM python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0

ENV PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements-dev.txt /tmp/requirements-dev.txt
RUN pip install --no-cache-dir --no-deps -r /tmp/requirements-dev.txt && rm /tmp/requirements-dev.txt

WORKDIR /app
COPY app/ /app/

# Fail the build early if the shipped project is not healthy.
RUN python -m pytest -q -p no:cacheprovider && ruff check --no-cache . && ruff format --no-cache --check . && mypy --cache-dir=/dev/null
