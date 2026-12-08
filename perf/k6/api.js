// FHIR API benchmark (item 9.3): k6, the pinned image of make fhir-perf.
//
// Five scenarios at the same time, for DURATION (3 minutes by default: the access
// tokens perf/prepare.py issued last 300 seconds), each with its own virtual users:
//
//   patient_access   a member's app (VUS users): its Patient, a page of three of its claims
//                    and the next page
//   provider_access  a provider (VUS users): its attribution list, a member's
//                    Patient and claims (a provider's search names the member)
//   payer_to_payer   the new payer (one user): its match groups, $member-match
//   prior_auth       a provider's EHR (one user): CRD order-select, DTR
//                    $questionnaire-package
//   bulk_export      a provider (one user): $davinci-data-export of its list,
//                    polled every second, and its files downloaded, one after the other
//
// Every request is tagged with its name; the thresholds below always pass (this is
// a report, not a gate) and exist so that k6 keeps the timings of each name apart.
// The summary goes to /out/summary.json; perf/report.py turns it into the report.
import http from 'k6/http';
import { sleep } from 'k6';
import { Trend } from 'k6/metrics';

const input = JSON.parse(open('/out/input.json'));
const DURATION = __ENV.DURATION || '3m';
const VUS = parseInt(__ENV.VUS || '5', 10);
const exportSeconds = new Trend('export_job_seconds', true);

const NAMES = ['patient_read', 'patient_claims_page', 'patient_claims_next_page', 'provider_group_read',
  'provider_patient_read', 'provider_claims_search', 'payer_group_search', 'payer_member_match',
  'crd_order_select', 'dtr_questionnaire_package', 'export_kickoff', 'export_status', 'export_file'];
const thresholds = { export_job_seconds: ['max>=0'] };
for (const n of NAMES) {
  thresholds[`http_req_duration{name:${n}}`] = ['max>=0'];
  thresholds[`http_req_failed{name:${n}}`] = ['rate>=0'];
  thresholds[`http_reqs{name:${n}}`] = ['count>=0'];
}

const constant = (vus, exec) => ({ executor: 'constant-vus', vus, duration: DURATION, exec });
export const options = {
  summaryTrendStats: ['min', 'med', 'avg', 'p(95)', 'p(99)', 'max', 'count'],
  scenarios: {
    patient_access: constant(VUS, 'patientAccess'),
    provider_access: constant(VUS, 'providerAccess'),
    payer_to_payer: constant(1, 'payerToPayer'),
    prior_auth: constant(1, 'priorAuth'),
    bulk_export: constant(1, 'bulkExport'),
  },
  thresholds,
};

const FHIR = 'application/fhir+json';
const params = (token, name, extra = {}) => ({
  headers: { Authorization: `Bearer ${token}`, Accept: FHIR, 'Content-Type': FHIR, ...extra },
  tags: { name },
});
const pick = (list) => list[Math.floor(Math.random() * list.length)];

export function patientAccess() {
  const p = pick(input.patients);
  const base = input.patient_base;
  http.get(`${base}/Patient/${p.id}`, params(p.token, 'patient_read'));
  const page = http.get(`${base}/ExplanationOfBenefit?_count=3`, params(p.token, 'patient_claims_page'));
  let next = null;
  try {
    next = (page.json('link') || []).find((l) => l.relation === 'next');
  } catch (e) { /* not JSON: counted as failed */ }
  if (next) http.get(next.url, params(p.token, 'patient_claims_next_page'));
}

export function providerAccess() {
  const pr = pick(input.providers);
  const base = input.provider_base;
  http.get(`${base}/Group/${pr.group}`, params(pr.token, 'provider_group_read'));
  if (pr.members.length) {
    const m = pick(pr.members);
    http.get(`${base}/${m}`, params(pr.token, 'provider_patient_read'));
    http.get(`${base}/ExplanationOfBenefit?patient=${m}&_count=10`, params(pr.token, 'provider_claims_search'));
  }
}

export function payerToPayer() {
  const p = input.payer;
  const base = input.provider_base;
  http.get(`${base}/Group?identifier=${encodeURIComponent(p.identifier)}`, params(p.token, 'payer_group_search'));
  http.post(`${base}/Patient/$member-match`, JSON.stringify(p.member_match), params(p.token, 'payer_member_match'));
}

export function priorAuth() {
  const a = input.prior_auth;
  http.post(`${input.root}/cds-services/prior-auth-order-select`, JSON.stringify(a.crd),
    params(a.token, 'crd_order_select', { Accept: 'application/json', 'Content-Type': 'application/json' }));
  http.post(`${input.provider_base}/Questionnaire/$questionnaire-package`, JSON.stringify(a.dtr),
    params(a.token, 'dtr_questionnaire_package'));
}

export function bulkExport() {
  const pr = input.providers[0];
  const base = input.provider_base;
  const body = { resourceType: 'Parameters', parameter: [{ name: '_type', valueString: 'Patient,Coverage' }] };
  const started = Date.now();
  const kick = http.post(`${base}/Group/${pr.group}/$davinci-data-export`, JSON.stringify(body),
    params(pr.token, 'export_kickoff', { Prefer: 'respond-async' }));
  const poll = kick.headers['Content-Location'];
  if (kick.status !== 202 || !poll) { sleep(5); return; }
  let status = http.get(poll, params(pr.token, 'export_status', { Accept: 'application/json' }));
  while (status.status === 202 && Date.now() - started < 120000) {
    sleep(1);
    status = http.get(poll, params(pr.token, 'export_status', { Accept: 'application/json' }));
  }
  if (status.status !== 200) return;
  for (const o of status.json('output') || []) {
    http.get(o.url, params(pr.token, 'export_file', { Accept: 'application/fhir+ndjson' }));
  }
  exportSeconds.add(Date.now() - started);
}

export function handleSummary(data) {
  return { '/out/summary.json': JSON.stringify(data, null, 1), stdout: 'k6 summary written to /out/summary.json\n' };
}
