FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Where the live-attacks tracker keeps its state (a named volume in production). The app runs as nobody.
RUN mkdir -p /data && chown 65534:65534 /data
