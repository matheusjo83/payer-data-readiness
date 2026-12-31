# Airflow orchestrates the pipeline; the loaders and dbt run in their own
# virtualenv so their dependencies never conflict with Airflow's.
FROM apache/airflow:3.3.2-python3.12@sha256:9df9c8be4096b9cc626bd7cb1f2b8c712eef66c59c615f8c7e6200871ca10bd1

USER root
RUN mkdir /opt/pipeline-venv && chown airflow:0 /opt/pipeline-venv
USER airflow

# The CI's own list, by version and digest and without dbt's native parser: nothing is resolved here. libpq is this image's.
# Many are this project's own builds (security/rebuilds/), put in data/wheels by `make wheels`. Those of cffi and DuckDB need
# glibc 2.38 and this image has 2.36, so these two are the published files, also by digest. The published DuckDB downloads
# DuckLake and its PostgreSQL extension when it first needs them.
# This image is not part of the baseline (security/baseline.json).
COPY requirements.lock /tmp/pipeline.lock
COPY --from=wheels index.html *.whl /tmp/wheels/
RUN sed -e 's/^cffi==.*/cffi==2.1.1 --hash=sha256:c1453022f490d2459a11819d83ad1d586e9ff65a12ac3e705ffebd46d3685dcf/' \
      -e 's/^duckdb==.*/duckdb==2.0.1 --hash=sha256:39ffeb136abed770a496e5592a464f18a07b1543e7ddb1ff6453215e179f1647/' /tmp/pipeline.lock > /tmp/requirements.lock \
    && python -m venv /opt/pipeline-venv \
    && /opt/pipeline-venv/bin/pip install --no-cache-dir --no-deps --require-hashes --find-links /tmp/wheels/index.html -r /tmp/requirements.lock \
    && /opt/pipeline-venv/bin/python -c "import psycopg, dbt.cli.main, cryptography.hazmat.primitives.asymmetric.ec"
