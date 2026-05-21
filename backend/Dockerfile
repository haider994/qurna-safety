FROM python:3.11-slim

WORKDIR /app

# System deps (for reportlab fonts + python-bidi/arabic-reshaper)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpango-1.0-0 \
    libfreetype6 \
    libjpeg62-turbo \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps first (cache layer)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy app code (everything except .dockerignore'd files)
COPY . .

# Persistent data directory for SQLite + JWT secret
ENV DATA_DIR=/data
RUN mkdir -p /data

EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
