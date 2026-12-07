FROM ghcr.io/astral-sh/uv:0.11.16@sha256:440fd6477af86a2f1b38080c539f1672cd22acb1b1a47e321dba5158ab08864d AS uv

FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build

WORKDIR /app

COPY --from=uv /uv /uvx /bin/
ENV UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
COPY src src/
RUN uv sync --locked --no-dev --no-editable --compile-bytecode \
    && chmod -R go-w .venv

FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN groupadd --gid 10001 vumi2 \
    && useradd --uid 10001 --gid 10001 --create-home --no-log-init \
        --shell /usr/sbin/nologin vumi2

WORKDIR /app
COPY --from=build /app/.venv/ /app/.venv/
ENV PATH="/app/.venv/bin:$PATH"

USER 10001:10001

ENTRYPOINT [ "vumi2" ]
