# ── Stage 1: builder ──────────────────────────────────────────────────────
FROM python:3.12-slim AS builder

WORKDIR /build

# System deps for cryptg (optional native crypto acceleration)
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc libffi-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt


# ── Stage 2: runtime ──────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

LABEL maintainer="sachinoraon55@gmail.com"
LABEL description="Telegram private-channel message fetcher (Telethon)"

# Non-root user for security
RUN useradd -m -u 1000 appuser

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /install /usr/local

# Copy application source
COPY channel_fetcher.py .

# ── Volumes ───────────────────────────────────────────────────────────────
# /app/sessions → persist the Telethon .session file across restarts
# /app/output   → JSON output file
RUN mkdir -p sessions output && chown -R appuser:appuser /app
VOLUME ["/app/sessions", "/app/output"]

USER appuser

# ── Environment defaults (override via docker run -e or --env-file) ───────
ENV SESSION_NAME=/app/sessions/channel_fetcher
ENV OUTPUT_FILE=/app/output/messages.json

# Telethon's interactive OTP prompt works via stdin when running with -it
# For unattended runs, pre-generate the session file locally first (see README).
ENTRYPOINT ["python", "-u", "channel_fetcher.py"]
