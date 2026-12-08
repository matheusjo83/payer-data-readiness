# Legacy Postgres with the wal2json logical decoding plugin, used for
# change data capture (CDC) into the lakehouse bronze layer.
#
# Pinned (item 11.4): the base image by digest (postgres:16, PostgreSQL 16.16 on Debian 13.8) and
# wal2json by its package version, so two builds give the same image. When the PostgreSQL apt
# repository no longer serves this version, the build fails rather than install another one: update
# both pins together.
FROM postgres:16@sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16-wal2json=2.7-2.pgdg13+1 \
    && rm -rf /var/lib/apt/lists/*
