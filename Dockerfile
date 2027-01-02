FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY iboot iboot
COPY migrations migrations
COPY alembic.ini .
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
RUN mkdir /app/uploads && chown 65532:65532 /app/uploads
USER 65532:65532
EXPOSE 8000
CMD ["uvicorn","iboot.main:create_app","--factory","--host","0.0.0.0","--port","8000"]
