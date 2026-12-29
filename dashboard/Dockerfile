# The data quality history dashboard (Streamlit), reading the lakehouse read-only.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

WORKDIR /app
COPY dashboard/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.lock
# The DuckLake and Postgres extensions, by digest (scripts/ci_inputs.json has the same), so the container downloads nothing.
ADD --checksum=sha256:3c8d4b154527efd2ccf07e2f0294003cfcfd7087543ba667faafd9ae41c3f704 \
    https://extensions.duckdb.org/v2.0.1/linux_amd64/ducklake.duckdb_extension.gz /tmp/extensions/
ADD --checksum=sha256:e8ebe5b4ea5c0cda59a58bf2cf7109d0cb1ead256b29df6e4832a79ae5456dbc \
    https://extensions.duckdb.org/v2.0.1/linux_amd64/postgres_scanner.duckdb_extension.gz /tmp/extensions/
COPY ingestion/lakehouse.py dashboard/data.py dashboard/app.py /app/

RUN useradd --uid 1000 --create-home dashboard \
    && mkdir -p /home/dashboard/.duckdb/extensions/v2.0.1/linux_amd64 \
    && gunzip /tmp/extensions/*.gz && mv /tmp/extensions/* /home/dashboard/.duckdb/extensions/v2.0.1/linux_amd64/ \
    && chown -R dashboard /home/dashboard/.duckdb
USER dashboard

EXPOSE 8501
HEALTHCHECK --interval=5s --timeout=3s --retries=20 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=2)"
CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true", \
     "--browser.gatherUsageStats=false", "--server.fileWatcherType=none", "--client.toolbarMode=viewer"]
