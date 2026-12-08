-- Members' revocations of their consent to Payer-to-Payer exchange, received by
-- this payer (legacy mbr_p2p_rvk, item 9.2), as FHIR Consent resources: provision
-- deny, action disclose, to the other payer (the information recipient, by its
-- payer identifier), from the day it takes effect. The Provider Access gateway
-- reads them when it runs or serves a Payer-to-Payer export to that payer: the
-- member is left out of a running export, and a finished export's file that
-- holds the member's data answers 410. No PDex or HRex profile covers a
-- revocation received by the old payer, so these are base R4 Consents, found by
-- their category (payer-to-payer-revocation).
select
    'p2p-revocation-' || r.revocation_id as id,
    r.member_id,
    r.payer_system,
    r.payer_identifier,
    r.effective_date,
    json_merge_patch('{}', json_object(
        'resourceType', 'Consent',
        'id', 'p2p-revocation-' || r.revocation_id,
        'meta', json_object('lastUpdated', strftime(r.updated_at, '%Y-%m-%dT%H:%M:%SZ')),
        'text', {{ fhir_narrative("concat_ws(', ', 'Member ' || r.member_id
            || ' revoked the consent to Payer-to-Payer exchange with ' || r.payer_identifier,
            'from ' || strftime(r.effective_date, '%Y-%m-%d'), 'received by ' || r.channel)") }},
        'status', 'active',
        'scope', json_object('coding', json_array(json_object(
            'system', 'http://terminology.hl7.org/CodeSystem/consentscope', 'code', 'patient-privacy'))),
        'category', json_array(
            json_object('coding', json_array(json_object(
                'system', 'http://terminology.hl7.org/CodeSystem/v3-ActCode', 'code', 'IDSCL'))),
            json_object('coding', json_array(json_object(
                'system', 'https://payer-data-readiness.example/CodeSystem/consent-category',
                'code', 'payer-to-payer-revocation')))),
        'patient', json_object('reference', 'Patient/' || r.member_id),
        'dateTime', strftime(r.updated_at, '%Y-%m-%dT%H:%M:%SZ'),
        'performer', json_array(json_object('reference', 'Patient/' || r.member_id)),
        'organization', json_array(json_object('reference', 'Organization/payer')),
        'policyRule', json_object('coding', json_array(json_object(
            'system', 'http://terminology.hl7.org/CodeSystem/consentpolicycodes', 'code', 'hipaa-auth'))),
        'provision', json_object(
            'type', 'deny',
            'period', json_object('start', strftime(r.effective_date, '%Y-%m-%d')),
            'actor', json_array(json_object(
                'role', json_object('coding', json_array(json_object(
                    'system', 'http://terminology.hl7.org/CodeSystem/v3-ParticipationType', 'code', 'IRCP'))),
                'reference', json_object('identifier', json_object(
                    'system', r.payer_system, 'value', r.payer_identifier)))),
            'action', json_array(json_object('coding', json_array(json_object(
                'system', 'http://terminology.hl7.org/CodeSystem/consentaction', 'code', 'disclose')))))
    )) as resource
from {{ ref('stg_legacy__p2p_revocations') }} r
join {{ ref('dim_member') }} m using (member_id)
