-- Check each destination separately, using the same contract as the preflight.
{% set contract = fhir_reference_contract() %}
{% for server, models in contract.servers.items() %}
    {% set relations = {} %}
    {% for model, type, profiles, paths in models %}
        {% do relations.update({model: ref(model)}) %}
    {% endfor %}
    (
    {{ fhir_reference_integrity(server, models, relations) }}
    select '{{ server }}' as server, model, id, path, status
    from classified where status not in ('resolved', 'contained', 'external', 'logical_identifier')
    union all
    select '{{ server }}', model, id, path, 'missing_required_path' from missing_paths
    union all
    select '{{ server }}', model, id, null, status from invalid_resources where status is not null
    )
    {% if not loop.last %}union all{% endif %}
{% endfor %}
