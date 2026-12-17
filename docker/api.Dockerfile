FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
RUN pip install --no-cache-dir uv==0.8.*
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock backend/
RUN cd backend && uv sync --frozen --no-dev --no-install-project
COPY backend backend
COPY config config
COPY data/generated data/generated
RUN cd backend && uv sync --frozen --no-dev
EXPOSE 8102
CMD ["sh", "-c", "cd backend && uv run --no-sync python -m pmcopilot.cli migrate && uv run --no-sync python -m pmcopilot.cli seed && uv run --no-sync uvicorn pmcopilot.api:app --host 0.0.0.0 --port 8102"]
