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

# Resolve application and OCR dependencies together so shared packages are installed once.
# The pip cache mount reuses downloads between rebuilds.
COPY requirements.txt requirements-ocr.txt requirements-constraints.txt ./
RUN --mount=type=cache,target=/root/.cache/pip python -m pip install --upgrade pip==26.3.1 \
    && python -m pip install -c requirements-constraints.txt -r requirements.txt -r requirements-ocr.txt

# Second OCR engine, OCRia-nano-1 (LiteParse), for pages PaddleOCR cannot read. Optional: neither step may fail the
# build, and without it OCR uses PaddleOCR alone.
# LICENCE WARNING: the OCRia-nano-1 weights are under the OCRia-nano-1 Model License (modified Open RAIL-M): free only
# under $2M revenue AND $2M funding, and not for a product competing with LlamaParse or LlamaCloud. The owner approved
# it for this project; read it before building this image for anyone else.
COPY requirements-ocria.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install -c requirements-constraints.txt -r requirements-ocria.txt \
    || echo "WARNING: LiteParse was not installed; OCR uses PaddleOCR only"
RUN timeout 900 lit models pull ocria-nano \
    || echo "WARNING: the OCRia-nano-1 weights were not pulled (see docs/PIPELINE.md); OCR uses PaddleOCR only"

COPY app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
