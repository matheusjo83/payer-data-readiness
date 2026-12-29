# The FHIR servers: HAPI's own image, with corrected versions of the web server it embeds and of a system library, which
# the image does not have yet. Everything is by digest. To be dropped when HAPI publishes an image with them.
FROM hapiproject/hapi:v8.12.0-2@sha256:0ff86aac4c7bd13a1ee226444a70263bb46ed1c28ef543c30a44f865b80ca04e AS published

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS parts
ADD --checksum=sha256:75093529ec91c3975d6eb06cfc0fc3dbf1b3e36cced3ea0800277329cc2843b2 \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-core/10.1.63/tomcat-embed-core-10.1.63.jar /parts/
ADD --checksum=sha256:f0c0c32113e13909cbd8cafd79a7eb52e43e4744b53eee9af6ab2e761bdc6ddb \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-el/10.1.63/tomcat-embed-el-10.1.63.jar /parts/
ADD --checksum=sha256:dad7b90a12c2aad225bb2107290e132d299d361d4a813c2075967db9a49af4e7 \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-websocket/10.1.63/tomcat-embed-websocket-10.1.63.jar /parts/
ADD --checksum=sha256:db46824c60fee46aff3cc0be3e5f736bc606cae669b1fb17516a41e8073251a9 \
    https://snapshot.debian.org/archive/debian-security/20261023T210712Z/pool/updates/main/b/brotli/libbrotli1_1.1.0-2+deb13u1_amd64.deb /parts/brotli.deb
COPY --from=published /app/main.war /parts/main.war
COPY replace_libraries.py /parts/
# With the package's own record, in the place where this kind of image keeps them.
RUN mkdir -p /new/app /new/var/lib/dpkg/status.d /parts/control \
    && python /parts/replace_libraries.py /parts/main.war /new/app/main.war /parts/tomcat-embed-*.jar \
    && dpkg-deb -x /parts/brotli.deb /new && dpkg-deb -e /parts/brotli.deb /parts/control \
    && cp /parts/control/control /new/var/lib/dpkg/status.d/libbrotli1 \
    && cp /parts/control/md5sums /new/var/lib/dpkg/status.d/libbrotli1.md5sums \
    # Not used here: an empty file in its place.
    && touch /new/app/opentelemetry-javaagent.jar

FROM published
COPY --from=parts /new/ /
