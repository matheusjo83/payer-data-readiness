# The project's PostgreSQL 16, in two images: `server`, for the lakehouse's catalog and the FHIR servers' data, and `legacy`,
# the same with the wal2json logical decoding plugin, used for change data capture (CDC) into the lakehouse bronze layer.
#
# PostgreSQL, wal2json and the small shell that initdb calls are built here from their authors' source (build_postgres.sh says with
# what), on a base image with the C library and nothing else: no package manager, no Perl, no OpenSSL. The base image has a signed
# statement of its build. Everything is by digest; the source archives are those that PostgreSQL's and Debian's signed
# repositories list.
FROM python:3.12-trixie@sha256:6a5147c10864953ec4f0bfb231392018cf6eef451f6226a1355f8009864d4a31 AS build
ADD --checksum=sha256:9d5cd8633043b75740d5d59749c6b7365e6aeb53c47098b1a5e80bb18f87881a \
    https://ftp.postgresql.org/pub/source/v16.16/postgresql-16.16.tar.bz2 /parts/postgresql.tar.bz2
ADD --checksum=sha256:d76cab919a440c343cb82f594c38f36d2801dd213f7659412ab18216646e8817 \
    https://apt-archive.postgresql.org/pub/repos/apt/pool/main/w/wal2json/wal2json_2.7.orig.tar.gz /parts/wal2json.tar.gz
ADD --checksum=sha256:6a474ac46e8b0b32916c4c60df694c82058d3297d8b385b74508030ca4a8f28a \
    https://snapshot.debian.org/archive/debian/20261215T000000Z/pool/main/d/dash/dash_0.5.12.orig.tar.gz /parts/dash.tar.gz
ADD --checksum=sha256:4348b8371d4022cc7a953d7e31cd53cacd9f947831a176c99ef3e93aa5bb6050 \
    https://snapshot.debian.org/archive/debian-security/20261220T000000Z/pool/updates/main/g/glibc/locales_2.41-12+deb13u6_all.deb \
    /parts/locales.deb
COPY build_postgres.sh entrypoint.sh /parts/
RUN mkdir /out && bash /parts/build_postgres.sh /parts /out \
    && mkdir -p /out/run/run/postgresql /out/run/lib/postgresql/data /out/run/etc \
    && install -m 755 /parts/entrypoint.sh /out/usr/local/pgsql/bin/docker-entrypoint.sh && chmod 700 /out/run/lib/postgresql/data

FROM cgr.dev/chainguard/glibc-dynamic@sha256:8d154854285799e1f29d173513103a977f92d5445dd67477cda6d81c63f6042d AS base

# The user's number is that of the official image, whose data directories stay usable.
FROM build AS files
COPY --from=base /etc/passwd /etc/group /out/run/etc/
RUN echo 'postgres:x:999:999:PostgreSQL:/var/lib/postgresql:/usr/bin/sh' >> /out/run/etc/passwd && echo 'postgres:x:999:' >> /out/run/etc/group

FROM base AS server
COPY --from=files /out/usr /usr
COPY --from=files /out/run/etc/passwd /out/run/etc/group /etc/
COPY --from=files --chown=999:999 /out/run/run /run
COPY --from=files --chown=999:999 /out/run/lib /var/lib
ENV PATH=/usr/local/pgsql/bin:/usr/bin LD_LIBRARY_PATH=/usr/local/pgsql/lib LANG=en_US.utf8 PGDATA=/var/lib/postgresql/data
USER 999:999
WORKDIR /var/lib/postgresql
VOLUME /var/lib/postgresql/data
STOPSIGNAL SIGINT
EXPOSE 5432
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["postgres"]

FROM server AS legacy
COPY --from=files /out/legacy/usr /usr
