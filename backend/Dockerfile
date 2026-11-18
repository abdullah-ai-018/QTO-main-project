# syntax=docker/dockerfile:1
FROM python:3.12-slim

# Optional PyPI mirror for slow connections (default: pypi.org). Set PIP_INDEX_URL in .env.
ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL}

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True \
    PIP_DEFAULT_TIMEOUT=120 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# OpenCV (pulled in by PaddleOCR) needs these system libraries.
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# OCR stack first, in its own layer: ~100 packages that rarely change.
# The pip cache mount keeps downloads between rebuilds (not stored in the image).
COPY requirements-ocr.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements-ocr.txt

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements.txt

COPY app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
