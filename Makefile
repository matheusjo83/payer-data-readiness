PY ?= python
# The images: built if something changed. The CI builds them before, and gives --no-build --pull never.
COMPOSE_UP ?= --build
# The gateways read the keys that make fhir-clients writes for this user only.
export HOST_UID ?= $(shell id -u)
export HOST_GID ?= $(shell id -g)
# The terminology server of the validations; n/a checks no codes.
FHIR_TX ?= https://tx.fhir.org
# k6 for make fhir-perf (item 9.3), pinned by digest (the 2.4.0 image index).
K6_IMAGE ?= grafana/k6:2.4.0@sha256:d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276

.PHONY: wheels wheels-prove local-sandbox local-sandbox-images local-sandbox-test ci-test synthea-isolated fhir-validate-gold reset-test security-contract-test security-contract-mutations sql-lambda-test synthea-timezone-test up down reset seed pbm synthea synthea-if-missing ingest cdc changes slot-check slot-drill cdc-check cdc-reconcile views conformance dbt review coverage fhir-validate fhir-validate-carin fhir-validate-pdex fhir-validate-provider fhir-validate-p2p fhir-validate-prior-auth fhir-validate-all fhir-up fhir-clients fhir-auth-rotate fhir-reset fhir-publish fhir-publish-check fhir-api-check fhir-provider-api-check fhir-security-check fhir-prior-auth-check fhir-failure-check fhir-perf fhir-revocation-bench traceability pa-review dq-snapshot dq-history dq-report dq-report-test dq-check dq-archive-test dq-archive-verify evidence-test evidence-verify change-batch-test fhir-validate-test names-test public-names terminology-equivalence dashboard-up scale scale-api scale-check docs-env docs docs-static airflow-up airflow-down all

wheels:    ## The Python packages this project builds from their authors' source, in data/wheels: checked, or built in a container without network (needs Docker and 10 GB of memory; about 20 minutes the first time, most of them for DuckDB)
	$(PY) security/rebuilds/rebuild.py ensure

wheels-prove: ## Build each of them twice, in two places, and compare the bytes
	$(PY) security/rebuilds/rebuild.py prove

local-sandbox-images: ## Build the three images of the local context and compare the content of each with the expected one
	docker compose -f local_sandbox/compose.yml build
	$(PY) scripts/image_content.py --check source catalog pipeline

local-sandbox: local-sandbox-images ## Run the whole pipeline in the closed local context, in a new directory OUT (docs/local-sandbox.md; about 5 minutes, x86-64 only)
	$(PY) local_sandbox/run.py $(or $(OUT),data/local_sandbox)

local-sandbox-test: ## Offline check of the local context: what makes it refuse to start, and what it does in the place of threads
	$(PY) local_sandbox/test_run.py

up:        ## Build and start the legacy Postgres database (with wal2json for CDC) and the lakehouse catalog (DuckLake)
	docker compose up -d $(COMPOSE_UP) --wait legacy-db lakehouse-catalog

down:      ## Stop containers (including Airflow and the FHIR servers)
	docker compose --profile airflow --profile api --profile dashboard down

reset:     ## Stop containers, delete their volumes and what the pipeline writes again in data/ (the list in scripts/reset_data.sh); the rest of data/ stays
	bash scripts/reset_data.sh --check
	docker compose --profile airflow --profile api --profile dashboard down -v
	bash scripts/reset_data.sh

seed:      ## Generate synthetic legacy payer data (with deliberate quality issues)
	$(PY) legacy_db/seed/generate_legacy_data.py

pbm:       ## Generate the synthetic PBM feed (members, pharmacies, claims) from the legacy members
	$(PY) scripts/generate_pbm_feed.py

synthea:   ## Generate synthetic FHIR R4 data with Synthea into a new or empty directory (SYNTHEA_OUTPUT_DIR, default data/synthea); never replaces data
	bash scripts/generate_synthea.sh

synthea-if-missing: ## Generate data/synthea only if it is missing or empty; otherwise use it as it is
	@if [ -f data/synthea/settings.json ]; then echo "Using the existing data/synthea, generated with $$(tr -d '\n' < data/synthea/settings.json)"; \
	elif [ -n "$$(ls -A data/synthea 2>/dev/null)" ]; then echo "Using the existing data/synthea. It has no settings.json: its time zone and other settings are not recorded, and are not assumed"; \
	else SYNTHEA_OUTPUT_DIR= $(MAKE) synthea; fi

ingest:    ## Snapshot (first run) or sync legacy changes via CDC, and load FHIR NDJSON, the PBM feed and the code system releases into bronze
	$(PY) ingestion/cdc_legacy.py sync
	$(PY) ingestion/load_fhir.py
	$(PY) ingestion/load_pbm.py
	$(PY) ingestion/load_terminology.py

cdc:       ## Stream legacy changes into bronze continuously (Ctrl+C to stop)
	$(PY) ingestion/cdc_legacy.py sync --follow --interval 5

slot-check: ## Check replication slot lag (fails above 512 MB of retained WAL, or if the slot is at risk or lost)
	$(PY) ingestion/cdc_legacy.py slot-status

slot-drill: ## Prove the slot monitoring: push the slot past its WAL cap, check the alerts and the recovery
	$(PY) scripts/slot_drill.py

changes:   ## Simulate activity in the legacy database (300 events over 60 seconds)
	$(PY) legacy_db/seed/simulate_changes.py --events 300 --duration 60

cdc-check: ## Exercise the incremental CDC current state: simulated changes, sync, incremental dbt build, parity with a full rebuild, reconciliation with Postgres
	$(PY) legacy_db/seed/simulate_changes.py --events 200 --duration 20
	$(PY) ingestion/cdc_legacy.py sync
	cd dbt && dbt build --profiles-dir . -s path:models/staging/legacy/current assert_cdc_current_state_matches_full
	$(PY) scripts/cdc_reconcile.py

cdc-reconcile: ## Compare the lakehouse current state of each legacy table with Postgres, row by row (writes data/cdc_reconcile.json)
	$(PY) scripts/cdc_reconcile.py

views:     ## Compile the SQL on FHIR ViewDefinitions (fhir/view_definitions) into dbt macros
	$(PY) fhir/build_views.py

conformance: ## Run the official SQL on FHIR v2 test suite against the ViewDefinition compiler
	$(PY) fhir/conformance.py

dbt:       ## Build silver and gold layers and run data tests (the results are kept in data/dbt_run_results.json for the quality history)
	cd dbt && dbt build --profiles-dir .
	mkdir -p data && cp dbt/target/run_results.json data/dbt_run_results.json

review:    ## Work the identity review queue as a simulated reviewer (ground truth) until it is empty; writes dbt/seeds/identity_review_decisions.csv
	@for round in 1 2 3 4 5; do \
	  $(PY) scripts/review_identity_queue.py; rc=$$?; \
	  if [ $$rc -eq 0 ]; then exit 0; elif [ $$rc -ne 3 ]; then exit $$rc; fi; \
	  (cd dbt && dbt build --profiles-dir . -s identity_review_decisions+) > /dev/null || exit 1; \
	done; echo "The review queue is not empty after 5 rounds"; exit 1

coverage:  ## Documentation and test coverage of the dbt models (writes dbt/target/coverage.json)
	cd dbt && $(PY) ../scripts/dbt_catalog.py --profiles-dir .
	$(PY) scripts/dbt_coverage.py

airflow-up: wheels   ## Build and start Airflow (UI at http://localhost:8080)
	AIRFLOW_UID=$$(id -u) docker compose --profile airflow up -d $(COMPOSE_UP) airflow

airflow-down: ## Stop Airflow (the legacy database keeps running)
	docker compose --profile airflow stop airflow airflow-db

fhir-validate: ## Validate a sample of the legacy-derived FHIR resources against base FHIR R4 (Java)
	$(PY) fhir/validate.py

fhir-validate-carin: ## Validate a sample against the CARIN Blue Button IG 2.1.0 profiles, with references resolved and codes checked by tx.fhir.org (Java)
	$(PY) fhir/validate.py --ig carin-bb --top 60 --tx $(FHIR_TX)

fhir-validate-pdex: ## Validate the prior authorizations (one sample per decision) against the Da Vinci PDex IG 2.1.0, codes checked by tx.fhir.org (Java)
	$(PY) fhir/validate.py --ig pdex --top 60 --tx $(FHIR_TX)

fhir-validate-provider: ## Validate the Provider Access / Payer-to-Payer data: claims without financial data (CARIN Basis), attribution lists and opt-outs (PDex), codes checked by tx.fhir.org (Java)
	$(PY) fhir/validate.py --ig provider-access --sample 20 --top 60 --tx $(FHIR_TX)

fhir-validate-p2p: ## Validate the Payer-to-Payer $$bulk-member-match request and response saved by fhir-provider-api-check (PDex 2.1.0, Java)
	$(PY) fhir/validate.py --ig payer-to-payer --top 60 --tx $(FHIR_TX)

fhir-validate-prior-auth: ## Validate the prior authorization exchange saved by fhir-prior-auth-check (Da Vinci CRD, DTR, PAS 2.1.0, Java)
	$(PY) fhir/validate.py --ig prior-auth --top 60 --tx $(FHIR_TX)

fhir-validate-all: ## The five validations above in one HL7 validator run (loading the packages takes most of a run), one summary per mode; after fhir-provider-api-check and fhir-prior-auth-check (Java)
	$(PY) fhir/validate.py --ig carin-bb pdex provider-access payer-to-payer prior-auth --top 60 --tx $(FHIR_TX)

fhir-validate-gold: ## The three validations of samples of gold (CARIN, PDex, Provider Access) in one HL7 validator run; the messages of the exchanges apart, with fhir-validate-p2p and fhir-validate-prior-auth (Java)
	$(PY) fhir/validate.py --ig carin-bb pdex provider-access --top 60 --tx $(FHIR_TX)

fhir-up: wheels   ## Start the HAPI FHIR servers (on PostgreSQL, fhir-db: their data kept across restarts), the SMART authorization server (http://localhost:8093) and the gateways: Patient Access at http://localhost:8090/fhir, Provider Access and Payer-to-Payer at http://localhost:8092/fhir
	mkdir -p data/fhir_auth/endpoints data/fhir_auth/gateway
	docker compose --profile api up -d $(COMPOSE_UP) --force-recreate fhir-server fhir-server-provider fhir-auth fhir-gateway-patient fhir-gateway \
		fhir-gateway-expiry

fhir-auth-rotate: ## Rotate the authorization server's signing key: a new key signs, the old one stays published for a day, so no token is invalidated (item 10.1)
	docker compose --profile api exec -T fhir-auth python -I /opt/auth/server.py --rotate-key

fhir-clients: ## Register the SMART clients (the member app, one backend client per provider, two payers, the admin clients) and their keys in data/fhir_auth/ (after dbt)
	$(PY) fhir/auth/clients.py

fhir-reset: ## Empty both HAPI FHIR servers and the publish's state (removes fhir-db and its volume); then make fhir-up and make fhir-publish
	docker compose --profile api rm --stop --force fhir-server fhir-server-provider fhir-db
	docker volume rm -f $$(docker compose config --format json | $(PY) -c "import json,sys; print(json.load(sys.stdin)['name'])")_fhir_db_data

.PHONY: fhir-reference-test fhir-reference-profiles fhir-reference-audit fhir-reference-audit-test fhir-reference-regression-test fhir-reference-history-test
fhir-reference-test: ## Run offline reference integrity fixtures and publication gate checks
	$(PY) fhir/test_reference_integrity.py

fhir-reference-profiles: ## Check the reference inventory against the pinned HL7 package snapshots
	$(PY) fhir/check_reference_profiles.py

FHIR_AUDIT_DIR ?= data
fhir-reference-audit: ## Audit both HAPI servers after publication through the SMART gateways; FHIR_AUDIT_DIR sets the report directory (default data)
	$(PY) fhir/reference_audit.py --output-dir $(FHIR_AUDIT_DIR)

fhir-reference-audit-test: ## Test independent HAPI audit pagination and integrity offline
	$(PY) fhir/test_reference_audit.py

fhir-reference-regression-test: ## Test detection and restoration for the controlled HAPI defects offline
	$(PY) fhir/test_reference_regression.py

security-contract-test: ## Test the security contract offline: schema, policy, approval checks, every negative control, the collection of reports, version ordering, and the calls to the scanner and to the attestation verifier with stand-ins, on synthetic fixtures
	$(PY) security/contract/test_policy.py
	$(PY) security/contract/test_collect.py
	$(PY) security/contract/test_versions.py
	$(PY) security/contract/test_verify.py
	$(PY) security/contract/test_sources.py
	$(PY) security/contract/test_scan.py
	$(PY) security/contract/test_observe.py

security-contract-mutations: ## Plant defects in a copy of the security contract and check that its tests notice each one (1.5 minutes on 20 processors, more on fewer)
	$(PY) security/contract/mutation_check.py

synthea-isolated: ## The canonical Synthea data, generated in a container without network and checked by digest (JAVA_HOME; needs Docker)
	bash scripts/generate_synthea_isolated.sh

synthea-timezone-test: ## Offline check that the Synthea script generates in UTC, records it, never replaces existing data and refuses an incomplete run, and of the tools that compare and isolate runs, with a stand-in for the generator (needs Java; no data generated)
	$(PY) scripts/test_synthea_timezone.py
	$(PY) scripts/test_compare_synthea.py

ci-test: ## Offline check of the CI workflow: every check runs in some job, what a change may skip, the hand-over between jobs, the campaign's evidence, the pinned inputs and the one result
	$(PY) scripts/test_ci_jobs.py
	$(PY) scripts/test_campaign_gate.py
	$(PY) scripts/test_ci_supply.py
	$(PY) scripts/test_tx_proxy.py
	$(PY) local_sandbox/test_run.py

reset-test: ## Offline check of what make reset deletes and what it keeps, in a temporary project
	$(PY) scripts/test_reset_data.py

sql-lambda-test: ## Offline check that no SQL uses the lambda syntax DuckDB 2.0 removed, and that the SQL rewritten for it gives the expected values
	$(PY) scripts/test_sql_lambdas.py

fhir-reference-history-test: ## Test the reference audit metrics of the quality history offline
	$(PY) scripts/test_reference_history.py

fhir-publish: fhir-clients ## Load the gold FHIR resources (and the CARIN/PDex search parameters) into both FHIR servers, through the gateways with the admin clients
	$(PY) fhir/publish.py

fhir-publish-check: ## Check the incremental publish and the servers' persistence, after a change to gold (writes data/fhir_publish_check.json)
	$(PY) fhir/publish_check.py

fhir-api-check: ## Check the FHIR server against gold: counts, CARIN/PDex searches, Bulk $$export (writes data/fhir_api.json)
	$(PY) fhir/api_check.py

fhir-security-check: ## Check the SMART authorization of both APIs: discovery, tokens, a member's compartment, attribution and opt-outs, other payers (writes data/fhir_security.json)
	$(PY) fhir/security_check.py

fhir-prior-auth-check: ## Check prior authorization end to end (Da Vinci CRD, DTR, PAS): the provider's order to the payer's decision, the UM tables, gold and the member's app (writes data/fhir_prior_auth.json)
	$(PY) fhir/prior_auth_check.py

pa-review: ## Simulated reviewer: decide the prior authorization requests Da Vinci PAS pended (writes pa_req)
	$(PY) fhir/prior_auth_review.py

fhir-failure-check: ## Cause failures and check the Provider Access gateway's answer to each: an expired token, six exports at once, duplicates, the legacy database stopped and started, the FHIR server out of reach and back (item 9.4; docker; writes data/fhir_failure.json)
	$(PY) fhir/failure_check.py

fhir-perf: ## FHIR API benchmark with k6 (item 9.3; the image pinned by digest; VUS=5 DURATION=3m): both APIs, p50/p95/p99, throughput, errors, Bulk Export; a report, not a gate (after fhir-publish; writes data/perf/report.md and the evidence in data/perf/evidence/)
	$(PY) perf/prepare.py
	docker run --rm --network host --user $$(id -u):$$(id -g) -v "$(CURDIR)/perf/k6:/scripts:ro" -v "$(CURDIR)/data/perf:/out" \
		-e VUS=$(or $(VUS),5) -e DURATION=$(or $(DURATION),3m) $(K6_IMAGE) run --quiet /scripts/api.js
	$(PY) perf/report.py --image $(K6_IMAGE) --vus $(or $(VUS),5) --duration $(or $(DURATION),3m)

fhir-revocation-bench: ## The cost of refusing revoked tokens at the gateway, per mode (off, list, introspect): p50/p95/p99 and how soon a revoked token is refused (item 10.2; recreates the Provider Access gateway; writes data/perf/revocation.json)
	$(PY) perf/revocation_bench.py

traceability: ## The traceability matrix: each requirement implemented, its guide and version, component, checks and their result in this run (item 10.5; after the API checks and fhir-validate-all; writes data/traceability.md, fails if a cited check failed or is missing)
	$(PY) scripts/traceability.py --reports data --run-id "$(RUN_ID)" --out data/traceability.md

fhir-provider-api-check: ## Check the Provider Access and Payer-to-Payer APIs (gateway) against gold: attribution, $$davinci-data-export, opt-outs, $$bulk-member-match (writes data/fhir_provider_api.json)
	$(PY) fhir/provider_api_check.py

dq-snapshot: ## Record this run's quality metrics (the reports in data/ and the quality marts) in data/quality_snapshot.json; DQ_SCENARIO names the scenario (default base)
	cd dbt && dbt build --profiles-dir . -s load_reliability cdc_latency cdc_slot_lag > /dev/null
	$(PY) scripts/quality_history.py snapshot

dq-history: ## Collect the quality snapshots (the archive branch, CI runs of main not archived yet, local runs, this run) into the lakehouse and build gold.quality_runs and gold.quality_history; ARCHIVE_ONLY=1 takes the CI runs from the archive alone
	$(PY) scripts/quality_history.py collect $(if $(ARCHIVE_ONLY),--archive-only)
	cd dbt && env -u GITHUB_TOKEN dbt build --profiles-dir . -s quality_runs quality_history assert_quality_history_unique

dq-fetch: ## Bring from GitHub what dq-history and dq-check read, alone: the token and the network are only here, and no library but Python's own; run those two with QUALITY_GITHUB=fetched (writes data/quality_history/)
	$(PY) scripts/quality_history.py fetch

dq-report: ## Write the quality report, the history as one static HTML page without scripts or network (after dq-history; ARCHIVE=dir makes it from a clone of the quality-history branch alone; writes data/quality_report.html)
	$(PY) scripts/quality_report.py $(if $(ARCHIVE),--archive $(ARCHIVE))

dq-report-test: ## Test the quality report offline: made from snapshots, read back, compared, and each kind of defect noticed
	$(PY) scripts/test_quality_report.py

dashboard-up: ## Start the optional, experimental dashboard of the same history at http://localhost:8501 (after dq-history)
	docker compose --profile dashboard up -d $(COMPOSE_UP) --wait quality-dashboard

dq-check: ## Check the quality snapshot, the history, the report and the dashboard against their sources, and the last two with each other (after dq-report and dashboard-up) (writes data/quality_check.json)
	$(PY) scripts/quality_check.py

dq-archive-test: ## Self-test of the quality history archive (append-only branch, hashes, concurrent writers) on temporary repositories
	$(PY) scripts/quality_archive.py selftest

dq-archive-verify: ## Clone or update the quality-history branch into data/quality_history/archive and verify it
	$(PY) scripts/quality_archive.py verify --fetch

evidence-test: ## Self-test of the evidence packages (checksums, provenance, secrets in logs, comparison) on temporary packages
	$(PY) scripts/evidence.py selftest

terminology-equivalence: ## Compare the terminology check with an earlier version (BASE=v3.5.0) on the built lakehouse: EXCEPT ALL both ways on its rows and its aggregate (writes data/terminology_equivalence.json)
	$(PY) scripts/terminology_equivalence.py --base $(or $(BASE),v3.5.0)

fhir-validate-test: ## Self-test of how fhir/validate.py counts codes of code systems the terminology server does not have (no validator run)
	$(PY) fhir/validate.py selftest

names-test: ## Self-test of the public-names scenario's tables (item 8.5): what the generators and the nickname seed expect of them
	$(PY) scripts/public_names.py selftest

public-names: ## Derive the public-names tables again from data/public_names/ (SSA and Census zips downloaded by hand, see scripts/public_names.py) and compare with the committed ones
	$(PY) scripts/public_names.py verify

change-batch-test: ## Check that the change batch is repeatable: twice from the same data with --seed and --as-of, the same tables row for row, in throwaway databases (after up)
	$(PY) scripts/change_batch_test.py

evidence-verify: ## Verify the evidence packages under evidence/ (committed), data/scale/ and data/evidence/
	$(PY) scripts/evidence.py verify $(wildcard data/scale/*/evidence data/evidence/*/ evidence/*/*/)

SCALE ?= 1 10 30
scale:     ## Scale benchmark of the data pipeline at SCALE times the base volumes (default 1 10 30; SEED= another dataset, 42 by default, the calibration one; NAMES=public the public-names scenario of item 8.5; ISOLATED=1 every step without network, Docker or credentials, for a CI runner; deletes the legacy database and the lakehouse, after make synthea; writes data/scale/, an evidence package per factor)
	$(PY) scripts/scale_benchmark.py $(SCALE) $(if $(SEED),--seed $(SEED)) $(if $(NAMES),--names $(NAMES)) $(if $(ISOLATED),--isolated)

scale-api: ## The FHIR APIs at one scale factor (item 9.0, measured only): publish gold to both HAPI servers on STORE=h2 or postgres and measure startup, publish, reads, memory and disk (after scale with that SCALE; writes data/scale/<SCALE>x/api_<STORE>.json)
	$(PY) scripts/scale_api.py --factor $(SCALE) --store $(STORE)

scale-check: ## Check the scale benchmark's results, their place in the quality history and the dashboard's Scale tab (after scale, dq-history, dashboard-up; writes data/scale/check.json)
	$(PY) scripts/scale_check.py

docs-env: wheels   ## The environment of the two targets below, apart from the baseline (dbt_docs/README.md)
	test -x .venv-docs/bin/dbt || { $(PY) -m venv .venv-docs && .venv-docs/bin/pip install --no-deps --require-hashes --find-links data/wheels/index.html -r requirements.lock \
	  && .venv-docs/bin/pip uninstall -y dbt-core && .venv-docs/bin/pip install --no-deps --require-hashes -r dbt_docs/requirements.lock; }

docs: docs-env     ## Experimental: generate and serve dbt docs (lineage graph) on this machine only; not in the baseline (dbt_docs/README.md)
	cd dbt && ../.venv-docs/bin/dbt docs generate --profiles-dir . && ../.venv-docs/bin/dbt docs serve --host 127.0.0.1 --profiles-dir .

docs-static: docs-env ## Experimental: write the dbt docs as one static page (dbt/static_index.html), with the local path removed; not to be distributed (dbt_docs/README.md)
	cd dbt && ../.venv-docs/bin/dbt docs generate --static --profiles-dir .
	sed 's#$(CURDIR)/dbt#.#g' dbt/target/static_index.html > dbt/static_index.html

all: up seed pbm synthea-if-missing ingest dbt
