# Airflow orchestrates the pipeline; the loaders and dbt run in their own
# virtualenv so their dependencies never conflict with Airflow's.
FROM apache/airflow:3.3.2-python3.12@sha256:9df9c8be4096b9cc626bd7cb1f2b8c712eef66c59c615f8c7e6200871ca10bd1

USER root
RUN mkdir /opt/pipeline-venv && chown airflow:0 /opt/pipeline-venv
USER airflow

# The CI's own list, by version and digest and without dbt's native parser: nothing is resolved here. libpq is this image's.
COPY requirements.lock /tmp/requirements.lock
RUN python -m venv /opt/pipeline-venv \
    && /opt/pipeline-venv/bin/pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.lock \
    && /opt/pipeline-venv/bin/python -c "import psycopg, dbt.cli.main"
