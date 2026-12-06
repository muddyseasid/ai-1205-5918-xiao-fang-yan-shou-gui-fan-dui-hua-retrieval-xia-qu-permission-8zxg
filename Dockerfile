FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    FIRE_RAG_DB_PATH=/app/var/fire_code_rag.db

RUN mkdir -p /app/var

COPY src ./src
COPY docs ./docs
COPY configs ./configs
COPY sample_data ./sample_data
COPY tests ./tests

EXPOSE 8000

CMD ["python3", "-m", "fire_code_rag.server", "--host", "0.0.0.0", "--port", "8000"]
