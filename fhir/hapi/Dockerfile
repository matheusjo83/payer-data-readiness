# The FHIR servers: HAPI's own package, with corrected versions of some libraries and without the parts and classes that this project
# does not use (replace_libraries.py says which, and why), on an image of Java whose build has a
# signed statement. Its Java is not a release with long support: it has to move to the next one within that release's six months.
# Everything is by digest. What HAPI publishes has no signature: its package was built here from its source, with the same content
# (security/rebuilds/README.md).
FROM hapiproject/hapi:v8.12.0-2@sha256:0ff86aac4c7bd13a1ee226444a70263bb46ed1c28ef543c30a44f865b80ca04e AS published

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS parts
ADD --checksum=sha256:75093529ec91c3975d6eb06cfc0fc3dbf1b3e36cced3ea0800277329cc2843b2 \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-core/10.1.63/tomcat-embed-core-10.1.63.jar /parts/jars/
ADD --checksum=sha256:f0c0c32113e13909cbd8cafd79a7eb52e43e4744b53eee9af6ab2e761bdc6ddb \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-el/10.1.63/tomcat-embed-el-10.1.63.jar /parts/jars/
ADD --checksum=sha256:dad7b90a12c2aad225bb2107290e132d299d361d4a813c2075967db9a49af4e7 \
    https://repo1.maven.org/maven2/org/apache/tomcat/embed/tomcat-embed-websocket/10.1.63/tomcat-embed-websocket-10.1.63.jar /parts/jars/
ADD --checksum=sha256:2b6b26c0191ec1f6c65229cbaadc14714066f1602b619420d9d619e42ffb68b7 \
    https://repo1.maven.org/maven2/com/fasterxml/jackson/core/jackson-core/2.21.10/jackson-core-2.21.10.jar /parts/jars/
ADD --checksum=sha256:5cbec414f9ca96c0426fb34ec1620bb5e22e7a1e8c4270105625aaa1da0fa635 \
    https://repo1.maven.org/maven2/com/fasterxml/jackson/core/jackson-databind/2.21.10/jackson-databind-2.21.10.jar /parts/jars/
ADD --checksum=sha256:c1afc3d8d6407af45b1c94d251f3f2f5fa5e84326be3e51f920bdad90e9be9b0 \
    https://repo1.maven.org/maven2/tools/jackson/core/jackson-core/3.1.10/jackson-core-3.1.10.jar /parts/jars/
ADD --checksum=sha256:36b85bb4fbc5591650c5dca5870e91aeb842df18bac8dedfbeaf6993f1190a9a \
    https://repo1.maven.org/maven2/tools/jackson/core/jackson-databind/3.1.10/jackson-databind-3.1.10.jar /parts/jars/
ADD --checksum=sha256:b530942257fb935f8b2cfaa5f8eb5bd59c555fd8e8d01b8ce98912e077ea606c \
    https://repo1.maven.org/maven2/com/google/guava/guava/33.7.2-jre/guava-33.7.2-jre.jar /parts/jars/
ADD --checksum=sha256:0d79412164e2f48dcaab541e23a324dac44ea4574c8aa4ea1261c72fc69e73c0 \
    https://repo1.maven.org/maven2/org/apache/thrift/libthrift/0.25.0/libthrift-0.25.0.jar /parts/jars/
COPY --from=published /app/main.war /parts/main.war
COPY replace_libraries.py /parts/
RUN mkdir /new && python -I /parts/replace_libraries.py /parts/main.war /new/main.war /parts/jars/*.jar

FROM cgr.dev/chainguard/jre@sha256:731767b11ca6b56705499a173ad017e7d50421346b9ce8ab479a1d52eefc3049
USER 65532:65532
# The server writes its indexes under this directory.
WORKDIR /app
COPY --from=parts --chown=65532:65532 /new/ /app/
# No page of the OpenAPI description: what it loads in a browser is taken out.
ENV HAPI_FHIR_OPENAPIENABLED=false SPRINGDOC_SWAGGERUI_ENABLED=false SPRINGDOC_APIDOCS_ENABLED=false
ENTRYPOINT ["java", "--class-path", "/app/main.war", "-Dloader.path=main.war!/WEB-INF/classes/,main.war!/WEB-INF/,/app/extra-classes", \
            "org.springframework.boot.loader.PropertiesLauncher"]
LABEL org.opencontainers.image.title="HAPI FHIR JPA server, modified by payer-data-readiness" \
      org.opencontainers.image.description="HAPI's v8.12.0-2 with other versions of some libraries, without its test page, its OpenAPI page and its server of tools" \
      org.opencontainers.image.licenses="Apache-2.0"
