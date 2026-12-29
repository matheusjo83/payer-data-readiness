# The FHIR servers: HAPI's own image, with corrected versions of the web server it embeds and of two system libraries, which
# the image does not have yet, and without some classes that nothing in it uses (replace_libraries.py says which, and why).
# Everything is by digest. To be dropped when HAPI publishes an image with the corrections.
FROM hapiproject/hapi:v8.12.0-2@sha256:0ff86aac4c7bd13a1ee226444a70263bb46ed1c28ef543c30a44f865b80ca04e AS published

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS parts
ADD --checksum=sha256:75093529ec91c3975d6eb06cfc0fc3dbf1b3e36cced3ea0800277329cc2843b2 \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-core/10.1.63/tomcat-embed-core-10.1.63.jar /parts/
ADD --checksum=sha256:f0c0c32113e13909cbd8cafd79a7eb52e43e4744b53eee9af6ab2e761bdc6ddb \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-el/10.1.63/tomcat-embed-el-10.1.63.jar /parts/
ADD --checksum=sha256:dad7b90a12c2aad225bb2107290e132d299d361d4a813c2075967db9a49af4e7 \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-websocket/10.1.63/tomcat-embed-websocket-10.1.63.jar /parts/
ADD --checksum=sha256:db46824c60fee46aff3cc0be3e5f736bc606cae669b1fb17516a41e8073251a9 \
    https://snapshot.debian.org/archive/debian-security/20261023T210712Z/pool/updates/main/b/brotli/libbrotli1_1.1.0-2+deb13u1_amd64.deb /parts/libbrotli1.deb
ADD --checksum=sha256:0f8034d1c2547760430c81e8d87e5d6acd533a3493c80cf76dbecd0343b6773c \
    https://snapshot.debian.org/archive/debian-security/20261001T183713Z/pool/updates/main/libp/libpng1.6/libpng16-16t64_1.6.48-1+deb13u6_amd64.deb /parts/libpng16-16t64.deb
COPY --from=published /app/main.war /parts/main.war
COPY replace_libraries.py /parts/
# With the package's own record, in the place where this kind of image keeps them.
RUN mkdir -p /new/app /new/var/lib/dpkg/status.d \
    && python /parts/replace_libraries.py /parts/main.war /new/app/main.war /parts/tomcat-embed-*.jar \
    && for name in libbrotli1 libpng16-16t64; do \
         dpkg-deb -x /parts/$name.deb /new && dpkg-deb -e /parts/$name.deb /parts/$name \
         && cp /parts/$name/control /new/var/lib/dpkg/status.d/$name && cp /parts/$name/md5sums /new/var/lib/dpkg/status.d/$name.md5sums \
         || exit 1; done \
    # Not used here: an empty file in its place.
    && touch /new/app/opentelemetry-javaagent.jar

FROM published
COPY --from=parts /new/ /
# The labels are HAPI's: say that this is not their image.
LABEL org.opencontainers.image.title="HAPI FHIR JPA server, modified by payer-data-readiness" \
      org.opencontainers.image.description="HAPI's v8.12.0-2 with other versions of Tomcat, brotli and libpng, and without unused Spring classes"
