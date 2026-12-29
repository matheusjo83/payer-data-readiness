# The FHIR gateways (fhir/gateway/gateway.py) and the SMART authorization server
# (fhir/auth/server.py): Python with the JWT library, and the Postgres driver the
# prior authorization service writes the payer's UM tables with; the code is mounted.
#
# On a base image with the C library and little else, which has a signed statement of its build. Python is python-build-standalone's, whose build has a
# signed statement of origin; the packages are by version and digest. psycopg uses
# libpq: this project's own, from the image of its PostgreSQL (`postgres` is a build context, docker-compose.yml).
FROM python:3.12-trixie@sha256:6a5147c10864953ec4f0bfb231392018cf6eef451f6226a1355f8009864d4a31 AS build
ADD --checksum=sha256:482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad \
    https://releases.astral.sh/github/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz \
    /parts/python.tar.gz
COPY python_base/install.sh fhir/gateway/requirements.lock /parts/
# This project's own builds (security/rebuilds/), put in data/wheels by `make wheels`; the lock has their digests.
COPY --from=wheels / /tmp/wheels/
RUN bash /parts/install.sh /parts/python.tar.gz /parts/requirements.lock /out /tmp/wheels/index.html
COPY fhir/gateway/sitecustomize.py /out/usr/local/lib/python3.12/site-packages/
COPY --from=postgres /usr/local/pgsql/lib/ /parts/libpq/
RUN cp -P /parts/libpq/libpq.so.5* /out/usr/local/lib/

FROM cgr.dev/chainguard/glibc-dynamic@sha256:8d154854285799e1f29d173513103a977f92d5445dd67477cda6d81c63f6042d
COPY --from=build /out/ /
ENV PATH=/usr/local/bin LD_LIBRARY_PATH=/usr/local/lib PYTHONDONTWRITEBYTECODE=1
RUN ["python3.12", "-I", "-c", "import cryptography.hazmat.bindings._rust, jwt, psycopg; assert psycopg.pq.__impl__ == 'python', psycopg.pq.__impl__"]
CMD ["python3.12"]
