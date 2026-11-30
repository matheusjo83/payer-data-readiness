-- Precision and recall of the Splink scores at a range of thresholds, against
-- the generator's ground truth (item 8.4), for the linkage and the dedupe apart.
-- The score alone decides here: at threshold t a cardholder is linked to its
-- best candidate when that candidate's probability reaches t, and a pair of
-- cardholders is merged when its probability does. The guards gold.member_xref
-- and gold.pbm_duplicate_pairs add (first names that disagree, a second
-- candidate, a member claimed twice, the payer's records) and the review are
-- left out, so the point at 0.95 is the score's, not the pipeline's
-- (identity_eval_metrics has the pipeline's). Splink keeps the pairs from 0.01,
-- so the curve starts there; recall counts every true link or pair, scored or
-- not.
with thresholds as (
    select threshold::decimal(5, 4) as threshold
    from (values (0.01), (0.05), (0.10), (0.20), (0.30), (0.40), (0.50), (0.60), (0.70), (0.80),
                 (0.85), (0.90), (0.95), (0.97), (0.99), (0.995), (0.999)) as v(threshold)
),

bands as (
    select threshold, coalesce(lead(threshold) over (order by threshold), 2) as next_threshold
    from thresholds
),

truth as (
    select cardholder_id, nullif(member_id, '') as true_member_id,
           coalesce(nullif(member_id, ''), nullif(duplicate_of, ''), cardholder_id) as person_key
    from {{ source('pbm', 'truth') }}
),

link_best as (
    select s.cardholder_id, s.match_probability, s.member_id = t.true_member_id as correct
    from {{ ref('identity_matches_splink') }} s
    join truth t using (cardholder_id)
    qualify row_number() over (partition by s.cardholder_id order by s.match_probability desc, s.member_id) = 1
),

dedupe_scored as (
    select s.match_probability, a.person_key = b.person_key as correct
    from {{ ref('identity_pbm_duplicates_splink') }} s
    join truth a on a.cardholder_id = s.cardholder_id
    join truth b on b.cardholder_id = s.other_cardholder_id
),

scored as (
    select 'linkage' as task, match_probability, coalesce(correct, false) as correct from link_best
    union all
    select 'dedupe', match_probability, correct from dedupe_scored
),

-- Each score in the band of the highest threshold it reaches, then summed from
-- the top down.
per_band as (
    select s.task, b.threshold,
           count(*)                         as scored,
           count(*) filter (where s.correct) as scored_correct
    from scored s
    join bands b on s.match_probability >= b.threshold and s.match_probability < b.next_threshold
    group by all
),

true_counts as (
    select 'linkage' as task, count(*) filter (where true_member_id is not null) as true_count from truth
    union all
    select 'dedupe', count(*) from truth a join truth b on a.person_key = b.person_key and a.cardholder_id < b.cardholder_id
),

grid as (
    select c.task, t.threshold, c.true_count
    from true_counts c
    cross join thresholds t
),

cumulative as (
    select
        g.task,
        g.threshold,
        g.true_count,
        coalesce(sum(p.scored) over w, 0)::bigint         as predicted,
        coalesce(sum(p.scored_correct) over w, 0)::bigint as correct
    from grid g
    left join per_band p using (task, threshold)
    window w as (partition by g.task order by g.threshold desc rows between unbounded preceding and current row)
)

select
    task,
    threshold,
    true_count,
    predicted,
    correct,
    round(correct / nullif(predicted, 0), 4)                  as precision,
    round(correct / nullif(true_count, 0), 4)                 as recall,
    round(2 * correct / nullif(predicted + true_count, 0), 4) as f1
from cumulative
order by task, threshold
