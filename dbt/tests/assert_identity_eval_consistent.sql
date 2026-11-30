-- The pair figures of gold.identity_eval_metrics, computed from the decisions
-- and the truth on their own, must reproduce the ones the quality gates read
-- (item 8.4: the new method measures the current models as the old one did).
-- Returns the rows that differ.
with eval as (
    select * from {{ ref('identity_eval_metrics') }} where level = 'pair'
),

linkage as (
    select q.method, q.scope, 'linkage' as task,
           q.legacy_members, q.linked_correct, q.linked_wrong, q.in_review, q.precision, q.recall,
           e.true_count, e.correct, e.false_positives, e.in_review as eval_in_review,
           e.precision as eval_precision, e.recall as eval_recall
    from {{ ref('identity_match_quality') }} q
    full join (select * from eval where task = 'linkage') e using (method, scope)
),

dedupe as (
    select q.method, 'all' as scope, 'dedupe' as task,
           q.true_pairs, q.merged_correct, q.merged_wrong, q.in_review, q.precision, q.recall,
           e.true_count, e.correct, e.false_positives, e.in_review as eval_in_review,
           e.precision as eval_precision, e.recall as eval_recall
    from {{ ref('identity_dedupe_quality') }} q
    full join (select * from eval where task = 'dedupe' and scope = 'all') e using (method)
)

select * from linkage
where legacy_members is distinct from true_count
   or linked_correct is distinct from correct
   or linked_wrong is distinct from false_positives
   or in_review is distinct from eval_in_review
   or precision is distinct from eval_precision
   or recall is distinct from eval_recall
union all
select * from dedupe
where true_pairs is distinct from true_count
   or merged_correct is distinct from correct
   or merged_wrong is distinct from false_positives
   or in_review is distinct from eval_in_review
   or precision is distinct from eval_precision
   or recall is distinct from eval_recall
