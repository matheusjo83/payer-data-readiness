# The pipeline's Python for the local context (docs/local-sandbox.md): the same base, interpreter and libpq as the gateways' image
# (fhir/gateway/Dockerfile), with the packages of requirements.lock. Nothing of a Linux distribution's: every file is of an artifact of the inventory.
FROM python:3.12-trixie@sha256:6a5147c10864953ec4f0bfb231392018cf6eef451f6226a1355f8009864d4a31 AS build
ADD --checksum=sha256:482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad \
    https://releases.astral.sh/github/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz \
    /parts/python.tar.gz
COPY python_base/install.sh requirements.lock /parts/
# This project's own builds (security/rebuilds/), put in data/wheels by `make wheels`; the lock has their digests.
COPY --from=wheels / /tmp/wheels/
RUN bash /parts/install.sh /parts/python.tar.gz /parts/requirements.lock /out /tmp/wheels/index.html
COPY local_sandbox/sitecustomize.py /out/usr/local/lib/python3.12/site-packages/
# The base has no time zones, and Python asks for UTC by name. This one is written here (RFC 9636); any other is an error, and not a wrong hour.
RUN python -c "import pathlib as p, struct; b = struct.pack('>6l', 0, 0, 0, 0, 1, 4) + bytes(6) + b'UTC\0'; f = p.Path('/out/usr/share/zoneinfo/UTC'); \
    f.parent.mkdir(parents=True); f.write_bytes((b'TZif2' + bytes(15) + b) * 2 + b'\nUTC0\n')"
COPY --from=postgres /usr/local/pgsql/lib/ /parts/libpq/
RUN cp -P /parts/libpq/libpq.so.5* /out/usr/local/lib/

# The manifest of amd64, which the contract's identity names, and not the index of two architectures.
FROM cgr.dev/chainguard/glibc-dynamic@sha256:e78b2cee01765cbc267437368014e6c98e42de5ead28ca717ca14f8bd59034d7
COPY --from=build /out/ /
ENV PATH=/usr/local/bin LD_LIBRARY_PATH=/usr/local/lib PYTHONDONTWRITEBYTECODE=1
RUN ["python3.12", "-I", "-c", "import dbt.cli.main, duckdb, psycopg, pyarrow, splink, zoneinfo; zoneinfo.ZoneInfo('UTC'); assert psycopg.pq.__impl__ == 'python', psycopg.pq.__impl__"]
USER 1000:1000
CMD ["python3.12"]
