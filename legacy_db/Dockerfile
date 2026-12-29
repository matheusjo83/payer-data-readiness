# The project's PostgreSQL 16, in two images: `server`, for the lakehouse's catalog and the FHIR servers' data, and `legacy`,
# the same with the wal2json logical decoding plugin, used for change data capture (CDC) into the lakehouse bronze layer.
#
# Pinned (items 11.4 and 13.4): the base image by digest (postgres:16, PostgreSQL 16.16 on Debian 13.8) and every file by
# digest, from the archives that keep every version. Update them together.
#
# Two things are not as in the base image, until Debian corrects them: libxml2, which PostgreSQL links, is Debian's source with
# one more correction; and a module of Perl for loading others by name, which nothing here uses, is not there.
FROM python:3.12-trixie@sha256:6a5147c10864953ec4f0bfb231392018cf6eef451f6226a1355f8009864d4a31 AS libxml2
ADD --checksum=sha256:4fe913dec8b1ab89d13b489b419a8203176ea39e931eaa0d25b17eafb9c279e9 \
    https://snapshot.debian.org/archive/debian/20260609T203938Z/pool/main/libx/libxml2/libxml2_2.12.7%2Bdfsg%2Breally2.9.14.orig.tar.xz \
    /parts/source.tar.xz
ADD --checksum=sha256:3b6d265f482d6a8fbe3c056d2006fb3b563b4a838f7258b388ac5f0b29206921 \
    https://snapshot.debian.org/archive/debian/20260609T203938Z/pool/main/libx/libxml2/libxml2_2.12.7%2Bdfsg%2Breally2.9.14-2.1%2Bdeb13u3.debian.tar.xz \
    /parts/debian.tar.xz
ADD --checksum=sha256:d2d821830eb60edbcfcbe30e2827420e9e439e98c85c812352969cdda764d60b \
    https://launchpad.net/ubuntu/+archive/primary/+sourcefiles/libxml2/2.9.14+dfsg-1.3ubuntu3.10/libxml2_2.9.14+dfsg-1.3ubuntu3.10.debian.tar.xz \
    /parts/ubuntu.tar.xz
COPY build_libxml2.sh /parts/
# The commit of libxml2 (first in 2.11.0) that the correction brings back.
RUN mkdir /out && CORRECTION=463bbeeca1805b5c4828f50d0fefc4eebaf620df bash /parts/build_libxml2.sh /parts /out

FROM postgres:16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084 AS server
COPY --from=libxml2 /out/libxml2.so.2.9.14 /usr/lib/x86_64-linux-gnu/libxml2.so.2.9.14
RUN rm /usr/share/perl/5.40.1/Module/Load.pm && postgres --version

FROM server AS legacy
ADD --checksum=sha256:aa89bf227561ce2287542265dd14dcbbc3346eeb2cae2c66d7cc94218d582b21 \
    https://apt-archive.postgresql.org/pub/repos/apt/pool/main/w/wal2json/postgresql-16-wal2json_2.7-2.pgdg13%2B1_amd64.deb \
    /tmp/wal2json.deb
# dpkg installs that file and nothing else: what it needs is in the base image, and the build fails if it is not.
RUN dpkg -i /tmp/wal2json.deb && rm /tmp/wal2json.deb
