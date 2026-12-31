# The data quality history dashboard (Streamlit), reading the lakehouse read-only.
#
# On a base image with the C library and little else, which has a signed statement of its build. Python is python-build-standalone's, whose build has a
# signed statement of origin; the packages are by version and digest.
FROM python:3.12-trixie@sha256:6a5147c10864953ec4f0bfb231392018cf6eef451f6226a1355f8009864d4a31 AS build
ADD --checksum=sha256:482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad \
    https://releases.astral.sh/github/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz \
    /parts/python.tar.gz
COPY python_base/install.sh dashboard/requirements.lock /parts/
# This project's own builds (security/rebuilds/), put in data/wheels by `make wheels`; the lock has their digests. DuckDB is one of
# them, with DuckLake and the PostgreSQL extension inside, so the container downloads nothing.
COPY --from=wheels / /tmp/wheels/
RUN bash /parts/install.sh /parts/python.tar.gz /parts/requirements.lock /out /tmp/wheels/index.html \
    && mkdir -p /out/home/dashboard && chown 1000:1000 /out/home/dashboard

FROM cgr.dev/chainguard/glibc-dynamic@sha256:8d154854285799e1f29d173513103a977f92d5445dd67477cda6d81c63f6042d
COPY --from=build /out/ /
WORKDIR /app
COPY ingestion/lakehouse.py dashboard/data.py dashboard/app.py /app/
ENV PATH=/usr/local/bin HOME=/home/dashboard PYTHONDONTWRITEBYTECODE=1
USER 1000:1000

EXPOSE 8501
HEALTHCHECK --interval=5s --timeout=3s --retries=20 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=2)"]
CMD ["python", "-m", "streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true", \
     "--browser.gatherUsageStats=false", "--server.fileWatcherType=none", "--client.toolbarMode=viewer"]
