# Shared image definition for every Python micro-service.
#   docker build -f deploy/docker/python-service.Dockerfile --build-arg SERVICE=adjudication -t uaq-idp/adjudication .
FROM python:3.12-slim AS base

ARG SERVICE
ARG WITH_OCR=false
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# OCR / imaging system libraries only where needed (document-intelligence)
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && if [ "$WITH_OCR" = "true" ]; then apt-get install -y --no-install-recommends \
         tesseract-ocr tesseract-ocr-ara tesseract-ocr-eng libglib2.0-0 libgl1 fonts-dejavu-core; fi \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd -r idp && useradd -r -g idp -d /app idp
WORKDIR /app

COPY libs/idp-common /app/libs/idp-common
RUN pip install /app/libs/idp-common[s3]

COPY services/${SERVICE}/requirements.txt /app/requirements.txt
RUN if [ -s /app/requirements.txt ]; then pip install -r /app/requirements.txt; fi

COPY services/${SERVICE}/app /app/app
COPY services/${SERVICE}/migrations /app/migrations
# SDF seed + curated expressions (used by sdf-registry on first start) and register fixtures (integration-mock)
COPY sdf /app/sdf
COPY test-data/registers.json /app/test-data/registers.json

RUN mkdir -p /data/objects && chown -R idp:idp /data /app
USER idp
ENV SDF_SEED_DIR=/app/sdf/seed SDF_EXPRESSIONS_DIR=/app/sdf/expressions REGISTERS_FILE=/app/test-data/registers.json

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 CMD curl -fsS http://localhost:8000/health || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
