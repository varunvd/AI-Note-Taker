FROM python:3.11-slim

# Chromium + driver for joining meetings, Xvfb as a virtual display,
# PulseAudio as a virtual sound card, ffmpeg to record it.
RUN apt-get update && apt-get install -y --no-install-recommends \
        chromium chromium-driver xvfb pulseaudio pulseaudio-utils ffmpeg curl fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 app
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=app:app . .
RUN chmod +x docker/entrypoint.sh && mkdir -p /app/data /app/logs && chown -R app:app /app/data /app/logs

USER app
ENV PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=5001 \
    DISPLAY=:99 \
    DATABASE_URL=sqlite:////app/data/meeting_notetaker.db \
    RECORDINGS_DIR=/app/data/recordings \
    CHROME_BINARY=/usr/bin/chromium \
    CHROMEDRIVER_PATH=/usr/bin/chromedriver \
    RECORDING_AUDIO_INPUT=pulse:meetbot.monitor

EXPOSE 5001
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fs http://localhost:5001/api/health || exit 1

ENTRYPOINT ["docker/entrypoint.sh"]
CMD ["python", "app.py"]
