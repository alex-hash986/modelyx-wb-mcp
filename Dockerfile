FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src/ ./src/
RUN uv sync --locked --no-dev --no-editable --no-cache
ENV PATH="/app/.venv/bin:$PATH"
CMD ["python", "-m", "modelyx_wb.app"]
