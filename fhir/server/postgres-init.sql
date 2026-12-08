-- The HAPI servers' databases (fhir-db, item 11.2): hapi_patient is created by the
-- image (POSTGRES_DB); the provider server's, and the publish's state.
CREATE DATABASE hapi_provider OWNER hapi;
CREATE DATABASE fhir_publish OWNER hapi;
