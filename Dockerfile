# Build the web app
FROM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# API and worker share this image: the worker runs `python -m app.worker`
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 desk
WORKDIR /app
ENV PYTHONUNBUFFERED=1 MODEL_CACHE=/app/.models
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ app/
COPY fixtures/ fixtures/
COPY --from=web /web/dist web/dist
# Download the OCR and embedding models now, so the first upload does not wait for them
RUN python -c "from app.reader import engine; engine()" \
    && python -c "from app.retrieve import embed; embed(['warm up'])" \
    && chown -R desk /app/.models
USER desk
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
