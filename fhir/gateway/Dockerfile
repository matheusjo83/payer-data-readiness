# The FHIR gateways (fhir/gateway/gateway.py) and the SMART authorization server
# (fhir/auth/server.py): Python with the JWT library, and the Postgres driver the
# prior authorization service writes the payer's UM tables with; the code is mounted.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
# Every package by version and digest: pyjwt, cryptography, psycopg and what they need.
# psycopg uses libpq: the one of the database's own image, and what it needs that this image does not have. Both are Debian 13.
COPY --from=postgres:16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084 \
    /usr/lib/x86_64-linux-gnu/libpq.so.5 /usr/lib/x86_64-linux-gnu/libldap.so.2 /usr/lib/x86_64-linux-gnu/liblber.so.2 \
    /usr/lib/x86_64-linux-gnu/libsasl2.so.2 /usr/lib/x86_64-linux-gnu/libgssapi_krb5.so.2 /usr/lib/x86_64-linux-gnu/libkrb5.so.3 \
    /usr/lib/x86_64-linux-gnu/libk5crypto.so.3 /usr/lib/x86_64-linux-gnu/libkrb5support.so.0 /usr/lib/x86_64-linux-gnu/libcom_err.so.2 \
    /usr/lib/x86_64-linux-gnu/libkeyutils.so.1 /usr/local/lib/
RUN ldconfig
COPY requirements.lock /tmp/requirements.lock
# cffi is this project's own build (security/rebuilds/), put in data/wheels by `make wheels`; the lock has its digest.
COPY --from=wheels index.html cffi-*.whl /tmp/wheels/
RUN pip install --no-cache-dir --disable-pip-version-check --no-deps --require-hashes --find-links /tmp/wheels/index.html -r /tmp/requirements.lock \
    && python -c "import psycopg; assert psycopg.pq.__impl__ == 'python', psycopg.pq.__impl__"
