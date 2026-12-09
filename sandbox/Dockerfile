FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Dependencies of the projects in projects/ (S7-03): network only here, at build time.
COPY requirements-projects.txt /sandbox/requirements-projects.txt
RUN pip install --no-cache-dir "pytest>=8,<9" -r /sandbox/requirements-projects.txt \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sandbox

WORKDIR /sandbox
COPY runner.py /sandbox/runner.py

USER 10001

CMD ["python", "/sandbox/runner.py"]
