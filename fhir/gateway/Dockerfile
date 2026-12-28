# The FHIR gateways (fhir/gateway/gateway.py) and the SMART authorization server
# (fhir/auth/server.py): Python with the JWT library, and the Postgres driver the
# prior authorization service writes the payer's UM tables with; the code is mounted.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
# Every package by version and digest: pyjwt, cryptography, psycopg and what they need.
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --disable-pip-version-check --no-deps --require-hashes -r /tmp/requirements.lock
