# Backend Dockerfile - Optimized for Render
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Install only essential packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    postgresql-client \
    libpq-dev \
    curl \
    ffmpeg \
    fonts-dejavu-core \
    redis-server \
    && rm -rf /var/lib/apt/lists/*

RUN addgroup --system app && adduser --system --ingroup app app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy project
COPY . .

# Create directories
RUN mkdir -p staticfiles mediafiles && chown -R app:app /app

# Try to collect static files (ignore errors if settings not ready)
RUN python manage.py collectstatic --noinput || true

USER app

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# Run gunicorn — single CMD; tune workers/threads via env.
# Use sync workers + threading for IO-bound LLM workloads. timeout=120 gives
# enough headroom for non-streaming LLM calls; streaming uses StreamingHttpResponse
# and does not need a higher timeout because the connection stays active.
#
# When REDIS_URL points at 127.0.0.1, a small Redis and one Celery worker run in
# this container, for hosts that limit the number of services. Redis holds only
# cache, rate limits and queued jobs, all lost on restart.
CMD ["sh", "-c", "case \"$REDIS_URL\" in redis://127.0.0.1*) redis-server --daemonize yes --bind 127.0.0.1 --save '' --appendonly no --maxmemory 64mb --maxmemory-policy allkeys-lru ;; esac; python manage.py migrate --noinput || exit 1; python manage.py ensure_admin || true; python manage.py populate_tools || true; case \"$REDIS_URL\" in redis://127.0.0.1*) celery -A core worker -l warning --pool solo & ;; esac; gunicorn core.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers ${GUNICORN_WORKERS:-3} --threads ${GUNICORN_THREADS:-4} --timeout ${GUNICORN_TIMEOUT:-120} --access-logfile - --error-logfile -"]
