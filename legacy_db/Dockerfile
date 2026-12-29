# Legacy Postgres with the wal2json logical decoding plugin, used for
# change data capture (CDC) into the lakehouse bronze layer.
#
# Pinned (items 11.4 and 13.4): the base image by digest (postgres:16, PostgreSQL 16.16 on Debian 13.8) and
# the wal2json package by digest, from the archive that keeps every version. dpkg installs that file and
# nothing else: what it needs is in the base image, and the build fails if it is not. Update both together.
FROM postgres:16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084

ADD --checksum=sha256:aa89bf227561ce2287542265dd14dcbbc3346eeb2cae2c66d7cc94218d582b21 \
    https://apt-archive.postgresql.org/pub/repos/apt/pool/main/w/wal2json/postgresql-16-wal2json_2.7-2.pgdg13%2B1_amd64.deb \
    /tmp/wal2json.deb
RUN dpkg -i /tmp/wal2json.deb && rm /tmp/wal2json.deb
