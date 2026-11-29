FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/

RUN mkdir -p /data
ENV STATE_FILE=/data/state.json

EXPOSE 8000

CMD ["python", "-m", "flask", "--app", "app.app", "run", "--host", "0.0.0.0", "--port", "8000"]
