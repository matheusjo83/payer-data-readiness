{# Versioned contract shared by dbt and the publisher. Paths use DuckDB JSONPath. #}
{% macro fhir_reference_contract() %}
{% set carin = 'http://hl7.org/fhir/us/carin-bb/StructureDefinition/' %}
{% set pdex = 'http://hl7.org/fhir/us/davinci-pdex/StructureDefinition/' %}
{% set claims = ['Professional-NonClinician', 'Pharmacy', 'Inpatient-Institutional', 'Outpatient-Institutional'] %}
{% set eob = [
    ('$.patient.reference', 'Patient', true),
    ('$.insurance[*].coverage.reference', 'Coverage', true),
    ('$.insurer.reference', 'Organization', true),
    ('$.provider.reference', 'Organization', true)
] %}
{% set consent = [
    ('$.patient.reference', 'Patient', true),
    ('$.performer[*].reference', 'Patient', false),
    ('$.organization[*].reference', 'Organization', false)
] %}
{% set shared = [
    ('fhir_organization', 'Organization', [carin ~ 'C4BB-Organization|2.1.0'], []),
    ('fhir_patient', 'Patient', [carin ~ 'C4BB-Patient|2.1.0'], []),
    ('fhir_coverage', 'Coverage', [carin ~ 'C4BB-Coverage|2.1.0'], [
        ('$.beneficiary.reference', 'Patient', true),
        ('$.payor[*].reference', 'Organization', true)
    ])
] %}
{% set standard_profiles = [] %}
{% set basis_profiles = [] %}
{% for claim in claims %}
    {% do standard_profiles.append(carin ~ 'C4BB-ExplanationOfBenefit-' ~ claim ~ '|2.1.0') %}
    {% do basis_profiles.append(carin ~ 'C4BB-ExplanationOfBenefit-' ~ claim ~ '-Basis|2.1.0') %}
{% endfor %}
{% set pa = ('fhir_prior_authorization', 'ExplanationOfBenefit', [pdex ~ 'pdex-priorauthorization'], eob) %}
{{ return({
    'version': 1,
    'packages': {
        'r4': 'hl7.fhir.r4.core#4.0.1',
        'carin': 'hl7.fhir.us.carin-bb#2.1.0',
        'pdex': 'hl7.fhir.us.davinci-pdex#2.1.0',
        'atr': 'hl7.fhir.us.davinci-atr#2.1.0'
    },
    'servers': {
        'patient-access': shared + [
            ('fhir_explanation_of_benefit', 'ExplanationOfBenefit', standard_profiles, eob),
            pa
        ],
        'provider-access': shared + [
            ('fhir_explanation_of_benefit_basis', 'ExplanationOfBenefit', basis_profiles, eob),
            pa,
            ('fhir_provider_consent', 'Consent', [pdex ~ 'pdex-provider-consent'], consent + [
                ('$.provision.actor[*].reference.reference', 'Organization', true)
            ]),
            ('fhir_p2p_consent_revocation', 'Consent', [], consent + [
                ('$.provision.actor[*].reference.identifier', 'identifier', true)
            ]),
            ('fhir_provider_group', 'Group', [pdex ~ 'pdex-provider-group'], [
                ('$.managingEntity.reference', 'Organization', true),
                ('$.characteristic[*].valueReference.reference', 'Organization', true),
                ('$.member[*].entity.reference', 'Patient', true),
                ('$.member[*].extension[*].valueReference.reference@ext-coverageReference', 'Coverage', true),
                ('$.member[*].extension[*].valueReference.reference@ext-attributedProvider', 'Organization', true)
            ])
        ]
    }
}) }}
{% endmacro %}

{# Project Reference paths without expanding unrelated JSON nodes. Keep precise indices. #}
{% macro project_fhir_references(path, target) -%}
    {% set json_path = path.split('@')[0] %}
    {% if '@' in path %}
        {% set extension_url = 'http://hl7.org/fhir/us/davinci-atr/StructureDefinition/' ~ path.split('@')[1] %}
        flatten(list_transform(json_extract(resource, '$.member[*]'), lambda member, member_pos:
            list_filter(list_transform(json_extract(member, '$.extension[*]'), lambda ext, ext_pos: {
                'fullkey': '$.member[' || (member_pos - 1) || '].extension[' || (ext_pos - 1) || '].valueReference.reference',
                'value': case when (ext->>'$.url') = '{{ extension_url }}' then json_extract(ext, '$.valueReference.reference') end,
                'path': '{{ path }}', 'logical': false
            }), lambda node: node.value is not null)))
    {% elif '[*]' in json_path %}
        {% set parent, suffix = json_path.split('[*]') %}
        list_transform(json_extract(resource, '{{ parent }}[*]'), lambda element, pos: {
            'fullkey': '{{ parent }}[' || (pos - 1) || ']{{ suffix }}',
            'value': json_extract(element, '$' || '{{ suffix }}'),
            'path': '{{ path }}', 'logical': {{ target == 'identifier' }}
        })
    {% else %}
        [{
            'fullkey': '{{ json_path }}', 'value': json_extract(resource, '{{ json_path }}'),
            'path': '{{ path }}', 'logical': {{ target == 'identifier' }}
        }]
    {% endif %}
{%- endmacro %}

{% macro fhir_reference_integrity(server, models, relations, search_parameters=none, external_origins=[]) %}
with resources as not materialized (
    {% for model, type, profiles, paths in models %}
    select '{{ model }}' as model, id, resource::json as resource from {{ relations[model] }}
    union all
    {% endfor %}
    {% if search_parameters %}
    select 'search_parameters', id, resource::json from {{ search_parameters }}
    {% else %}
    select 'search_parameters', null::varchar, null::json where false
    {% endif %}
),
expected_types(model, resource_type) as (
    values {% for model, type, profiles, paths in models %}('{{ model }}', '{{ type }}'), {% endfor %}
    ('search_parameters', 'SearchParameter')
),
rules(model, path, target_type, required) as (
    values
    {% for model, type, profiles, paths in models %}
        {% for path, target, required in paths %}
        ('{{ model }}', '{{ path }}', '{{ target }}', {{ required }}),
        {% endfor %}
    {% endfor %}
    (null, null, null, false)
),
inventory as (
    select model, id, resource->>'$.id' as json_id, resource->>'$.resourceType' as resource_type,
        resource->>'$.meta.profile[*]' as profiles
    from resources
),
targets as (
    select resource_type, id, count(*) as instances
    from inventory
    where id = json_id and id is not null
    group by resource_type, id
),
projected as not materialized (
    select model, id, resource, list_filter(
        case model
            {% for model, type, profiles, paths in models if paths %}
            when '{{ model }}' then list_concat(
                {% for path, target, required in paths %}
                {{ project_fhir_references(path, target) }}{% if not loop.last %}, {% endif %}
                {% endfor %}
            )
            {% endfor %}
            else []
        end,
        lambda node: node.value is not null and (node.logical or json_type(node.value) <> 'OBJECT')
    ) as nodes
    from resources
),
reference_counts as not materialized (
    select *, json_extract(resource, '$..reference') as fields,
        len(list_filter(nodes, lambda node: not node.logical)) as mapped_literals,
        len(list_filter(nodes, lambda node: node.logical)) as mapped_logical,
        len(list_filter(fields, lambda field: json_type(field) <> 'OBJECT')) as actual_literals,
        len(list_filter(fields, lambda field: json_type(field) = 'OBJECT'
            and json_extract(field, '$.identifier') is not null
            and json_extract(field, '$.reference') is null)) as actual_logical
    from projected
),
suspects as materialized (
    -- Expand the full JSON tree only when the indexed projection and recursive
    -- field counts disagree. Malformed or new paths retain exact diagnostics.
    select model, id, resource from reference_counts
    where (mapped_literals, mapped_logical) <> (actual_literals, actual_logical)
),
projected_nodes as (
    select model, id, resource, unnest(nodes) as node
    from reference_counts
    where (mapped_literals, mapped_logical) = (actual_literals, actual_logical)
),
reference_nodes as (
    select model, id, resource, node.fullkey as fullkey, node.path as path, node.value as value
    from projected_nodes
    union all
    select r.model, r.id, r.resource, node.fullkey,
        regexp_replace(node.fullkey, '\[[0-9]+\]', '[*]', 'g') ||
            case when starts_with(node.fullkey, '$.member[') and ends_with(node.fullkey, '.valueReference.reference')
                then coalesce('@' || replace(json_extract_string(r.resource,
                    regexp_replace(node.fullkey, '\.valueReference\.reference$', '.url')),
                    'http://hl7.org/fhir/us/davinci-atr/StructureDefinition/', ''), '')
                else ''
            end,
        node.value
    from suspects r, lateral json_tree(r.resource) node
    where (node.key = 'reference' and node.type <> 'OBJECT')
       or (node.key = 'identifier' and ends_with(node.fullkey, '.reference.identifier')
           and json_extract(r.resource, node.path || '.reference') is null)
),
observed as (
    select model, id, fullkey, path, json_type(value) as json_type,
        case when json_type = 'VARCHAR' then json_extract_string(value, '$') end as reference,
        value->>'$.system' as identifier_system, value->>'$.value' as identifier_value,
        case when starts_with(reference, '#') then list_transform(
            json_extract(resource, '$.contained[*]'), lambda item: {
                'id': item->>'$.id', 'type': item->>'$.resourceType'
            })
        end as contained
    from reference_nodes
),
classified as (
    select o.model, o.id, o.fullkey, o.path,
        case
            when rule.path is null then 'unmapped_path'
            when rule.target_type = 'identifier' and o.json_type = 'OBJECT'
                 and nullif(o.identifier_system, '') is not null and nullif(o.identifier_value, '') is not null
                then 'logical_identifier'
            when starts_with(o.reference, '#') then
                case when len(list_filter(o.contained, lambda c: c.id = substr(o.reference, 2)
                        and c.type = rule.target_type)) = 1 then 'contained'
                    else 'invalid_contained_target' end
            {% if external_origins %}
            when regexp_full_match(o.reference, 'https?://[^/]+/' || rule.target_type || '/[A-Za-z0-9.-]{1,64}')
                 and regexp_extract(o.reference, '^(https?://[^/]+)', 1) in (
                    {% for origin in external_origins %}'{{ origin | replace("'", "''") }}'{% if not loop.last %}, {% endif %}{% endfor %}
                 ) then 'external'
            {% endif %}
            when not coalesce(regexp_full_match(o.reference, '[A-Za-z]+/[A-Za-z0-9.-]{1,64}'), false)
                then 'invalid_reference'
            when split_part(o.reference, '/', 1) <> rule.target_type then 'incompatible_type'
            when t.instances is null then 'missing_target'
            when t.instances <> 1 then 'ambiguous_target'
            else 'resolved'
        end as status
    from observed o
    left join rules rule using (model, path)
    left join targets t on t.resource_type = split_part(o.reference, '/', 1)
        and t.id = split_part(o.reference, '/', 2)
),
missing_paths as (
    {% for model, type, profiles, paths in models if paths %}
    select model, id, check_path.path
    from (
        select model, id, unnest([
        {% for path, target, required in paths %}
        {% set json_path = path.split('@')[0] %}
        {'path': '{{ path }}', 'missing':
        {% if '@' in path %}
            {% set url = 'http://hl7.org/fhir/us/davinci-atr/StructureDefinition/' ~ path.split('@')[1] %}
            coalesce(len(json_extract(resource, '$.member[*]')), 0) = 0 or
            list_bool_or(list_transform(json_extract(resource, '$.member[*]'), lambda member:
                len(list_filter(json_extract(member, '$.extension[*]'), lambda ext:
                    (ext->>'$.url') = '{{ url }}' and json_exists(ext, '$.valueReference.reference'))) <> 1))
        {% elif '[*]' in json_path %}
            {% set array_path = json_path.split('[*]')[0] ~ '[*]' %}
            len(json_extract(resource, '{{ json_path }}')) <
                greatest({{ 1 if required else 0 }}, len(json_extract(resource, '{{ array_path }}')))
        {% else %}
            not json_exists(resource, '{{ json_path }}')
        {% endif %}
        }{% if not loop.last %}, {% endif %}
        {% endfor %}
        ]) as check_path
        from resources where model = '{{ model }}'
    ) where coalesce(check_path.missing, true)
    {% if not loop.last %} union all {% endif %}
    {% endfor %}
),
invalid_resources as (
    select i.model, i.id, i.resource_type,
        case
            when e.resource_type is distinct from i.resource_type then 'unexpected_resource_type'
            when i.id is null or i.json_id is distinct from i.id then 'invalid_resource_id'
            when t.instances <> 1 then 'duplicate_resource'
            {% for model, type, profiles, paths in models %}
            when i.model = '{{ model }}' and
                {% if profiles %}
                (coalesce(len(i.profiles), 0) = 0 or
                 not list_has_all([{% for p in profiles %}'{{ p }}'{% if not loop.last %}, {% endif %}{% endfor %}], i.profiles))
                {% else %}
                coalesce(len(i.profiles), 0) <> 0
                {% endif %}
                then 'unexpected_profile'
            {% endfor %}
        end as status
    from inventory i join expected_types e using (model)
    left join targets t on t.resource_type = i.resource_type and t.id = i.id
)
{% endmacro %}
