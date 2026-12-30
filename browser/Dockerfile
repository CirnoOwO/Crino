FROM python:3.12-slim-bookworm
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw \
    HOME=/tmp
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 fonts-noto-cjk \
    && pip install --no-cache-dir playwright==1.66.1 \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
USER 1000:1000
COPY --chmod=444 worker.py dom.js exam.py visitor.py reader.js ./
ENTRYPOINT ["python3", "-B", "/app/worker.py"]
