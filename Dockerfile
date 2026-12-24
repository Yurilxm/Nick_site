# Mimos da Nick - Django 6.1 + Gunicorn
FROM python:3.14-slim

# System deps for PostgreSQL client, Pillow, etc.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    gettext \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY . .

# Collect static files (will run at container start via entrypoint)
EXPOSE 8000

# Use entrypoint for migrations + collectstatic
COPY docker-entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]

CMD ["gunicorn", "site_nick.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]