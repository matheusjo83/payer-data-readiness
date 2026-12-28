# The data quality history dashboard (Streamlit), reading the lakehouse read-only.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

WORKDIR /app
COPY dashboard/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.lock
# The DuckLake and Postgres extensions, by digest (scripts/ci_inputs.json has the same), so the container downloads nothing.
ADD --checksum=sha256:38da09c6a8949ff41fdd711d677d5d877f24d93fca5d33e15590f046a86d1214 \
    https://extensions.duckdb.org/v1.5.6/linux_amd64/ducklake.duckdb_extension.gz /tmp/extensions/
ADD --checksum=sha256:f3720b2c67f770b1060f39d01c7b0127ef9135bc045e7f1dbb82de472664e544 \
    https://extensions.duckdb.org/v1.5.6/linux_amd64/postgres_scanner.duckdb_extension.gz /tmp/extensions/
COPY ingestion/lakehouse.py dashboard/data.py dashboard/app.py /app/

RUN useradd --uid 1000 --create-home dashboard \
    && mkdir -p /home/dashboard/.duckdb/extensions/v1.5.6/linux_amd64 \
    && gunzip /tmp/extensions/*.gz && mv /tmp/extensions/* /home/dashboard/.duckdb/extensions/v1.5.6/linux_amd64/ \
    && chown -R dashboard /home/dashboard/.duckdb
USER dashboard

EXPOSE 8501
HEALTHCHECK --interval=5s --timeout=3s --retries=20 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=2)"
CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true", \
     "--browser.gatherUsageStats=false", "--client.toolbarMode=viewer"]
