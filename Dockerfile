# Reproducible container for VoiceGuard AI.
#   docker build -t voiceguard-ai .
#   docker run --rm voiceguard-ai                          # end-to-end run on sample data
#   docker run --rm voiceguard-ai python -m pytest -q      # test suite
#   docker run --rm -p 8000:8000 -e VOICEGUARD_API_KEY=... voiceguard-ai python -m src.main serve --host 0.0.0.0
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config ./config
COPY src ./src
COPY scripts ./scripts
COPY benchmarks ./benchmarks
COPY tests ./tests
COPY data ./data
COPY pytest.ini ./

RUN useradd --create-home --uid 10001 voiceguard && mkdir -p /app/results && chown -R voiceguard /app
USER voiceguard

EXPOSE 8000
CMD ["python", "-m", "src.main", "run"]
