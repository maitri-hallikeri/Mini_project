FROM python:3.13-slim

# Non-root user for safety
RUN useradd --create-home --shell /bin/bash appuser

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

# CONTAINER_NAME is set in docker-compose so each replica knows its own name.
ENV CONTAINER_NAME=app \
    SEARCH_WORK_MS=30

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
