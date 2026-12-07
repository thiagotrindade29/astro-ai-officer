FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir "pytest>=8,<9" \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sandbox

WORKDIR /sandbox
COPY runner.py /sandbox/runner.py

USER 10001

CMD ["python", "/sandbox/runner.py"]
