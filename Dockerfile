FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    DENTAL_CERT_DB=/app/ledger/dental_certs.db \
    DENTAL_AUDIT_DIR=/app/ledger/audits \
    PORT=8000

WORKDIR /app

COPY pyproject.toml requirements.txt README.md ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY docs ./docs
COPY tests ./tests

RUN mkdir -p /app/ledger/audits

EXPOSE 8000

CMD ["python3", "-m", "dental_implant_recall.server", "--address", "0.0.0.0", "--port", "8000"]
