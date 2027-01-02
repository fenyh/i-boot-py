FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim@sha256:7cf77f594be8042dab6daa9fe326f90962252268b4f120a7f5dccce4d947e6c1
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
