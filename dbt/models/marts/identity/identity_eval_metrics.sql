-- Identity resolution measured against the generator's ground truth (source
-- pbm.truth), by task and level (item 8.4): record linkage (PBM cardholder to
-- legacy member) and deduplication (cardholders of one person in the PBM)
-- separately, each by the model alone (splink), after the review decisions
-- (splink_reviewed) and, for the linkage, by the deterministic baseline.
--
--   pair              linkage: (cardholder, member) links; dedupe: pairs of
--                     cardholders merged as one person. By scope, as in
--                     identity_match_quality: 'all', each injected variation and
--                     each kind of record other than a member's first cardholder
--                     (a dedupe pair takes the scopes of both its cardholders).
--   cluster_pairwise  the persons formed, compared as the pairs of records they
--                     put together (transitive merges count here, not at pair
--                     level): for dedupe the PBM persons (connected components
--                     of the merged pairs), for 'persons' the people after both
--                     tasks (a legacy member with the cardholders linked to it, a
--                     PBM person otherwise)
--   cluster           the same persons, exactly: a person with two or more
--                     records counts as correct only when it holds exactly the
--                     records of one true person
--
-- The pair figures reproduce identity_match_quality and identity_dedupe_quality
-- (test assert_identity_eval_consistent); like them, this model reads the truth
-- and no other model does.
with recursive truth as (
    select
        cardholder_id,
        nullif(member_id, '')                                                   as true_member_id,
        "case"                                                                  as kind,
        string_split(nullif(variations, ''), ';')                               as variations,
        coalesce(nullif(member_id, ''), nullif(duplicate_of, ''), cardholder_id) as person_key
    from {{ source('pbm', 'truth') }}
),

cardholder_scopes as (
    select cardholder_id, 'all' as scope from truth
    union all
    select cardholder_id, unnest(variations) from truth where variations is not null
    union all
    select cardholder_id, kind from truth where kind <> 'member'
),

-- Linkage: at most one link and one true member per cardholder.
link_predicted as (
    select 'deterministic' as method, cardholder_id, member_id, false as in_review
    from {{ ref('identity_matches_deterministic') }}
    where status = 'linked'
    union all
    select 'splink', cardholder_id, case when model_status = 'linked' then candidate_member_id end,
           model_status = 'review'
    from {{ ref('member_xref') }}
    union all
    select 'splink_reviewed', cardholder_id, member_id, status = 'review'
    from {{ ref('member_xref') }}
),

link_rows as (
    select
        m.method,
        t.cardholder_id,
        t.true_member_id is not null                                as is_true,
        p.member_id is not null                                     as predicted,
        p.member_id is not null and p.member_id = t.true_member_id  as correct,
        coalesce(p.in_review, false)                                as in_review
    from truth t
    cross join (values ('deterministic'), ('splink'), ('splink_reviewed')) as m(method)
    left join link_predicted p on p.method = m.method and p.cardholder_id = t.cardholder_id
),

link_pairs as (
    select 'linkage' as task, r.method, 'pair' as level, s.scope,
           count(*) filter (where r.is_true)   as true_count,
           count(*) filter (where r.predicted) as predicted,
           count(*) filter (where r.correct)   as correct,
           count(*) filter (where r.in_review) as in_review
    from link_rows r
    join cardholder_scopes s using (cardholder_id)
    group by all
),

-- Deduplication: pairs of cardholders, true, merged or in review.
dedupe_true as (
    select a.cardholder_id, b.cardholder_id as other_cardholder_id
    from truth a
    join truth b on a.person_key = b.person_key and a.cardholder_id < b.cardholder_id
),

dedupe_rows as (
    select method, cardholder_id, other_cardholder_id,
           bool_or(source = 'true')      as is_true,
           bool_or(source = 'predicted') as predicted,
           bool_or(source = 'review')    as in_review
    from (
        select m.method, cardholder_id, other_cardholder_id, 'true' as source
        from dedupe_true
        cross join (values ('splink'), ('splink_reviewed')) as m(method)
        union all
        select 'splink', cardholder_id, other_cardholder_id,
               case model_status when 'duplicate' then 'predicted' when 'review' then 'review' end
        from {{ ref('pbm_duplicate_pairs') }}
        where model_status in ('duplicate', 'review')
        union all
        select 'splink_reviewed', cardholder_id, other_cardholder_id,
               case status when 'duplicate' then 'predicted' when 'review' then 'review' end
        from {{ ref('pbm_duplicate_pairs') }}
        where status in ('duplicate', 'review')
    )
    group by all
),

dedupe_pair_scopes as (
    select distinct r.method, r.cardholder_id, r.other_cardholder_id, s.scope
    from dedupe_rows r
    join cardholder_scopes s on s.cardholder_id in (r.cardholder_id, r.other_cardholder_id)
),

dedupe_pairs as (
    select 'dedupe' as task, r.method, 'pair' as level, s.scope,
           count(*) filter (where r.is_true)                 as true_count,
           count(*) filter (where r.predicted)               as predicted,
           count(*) filter (where r.predicted and r.is_true) as correct,
           count(*) filter (where r.in_review)               as in_review
    from dedupe_rows r
    join dedupe_pair_scopes s using (method, cardholder_id, other_cardholder_id)
    group by all
),

-- PBM persons by the model alone: the connected components of the pairs the
-- model merged (gold.pbm_persons holds them after the review decisions).
model_edges as (
    select cardholder_id as a, other_cardholder_id as b
    from {{ ref('pbm_duplicate_pairs') }}
    where model_status = 'duplicate'
    union all
    select other_cardholder_id, cardholder_id
    from {{ ref('pbm_duplicate_pairs') }}
    where model_status = 'duplicate'
),

model_reach(cardholder_id, reached) as (
    select cardholder_id, cardholder_id from {{ ref('stg_pbm__members') }}
    union
    select r.cardholder_id, e.b
    from model_reach r
    join model_edges e on e.a = r.reached
),

pbm_persons_by_method as (
    select 'splink' as method, cardholder_id, min(reached) as pbm_person_id
    from model_reach
    group by cardholder_id
    union all
    select 'splink_reviewed', cardholder_id, pbm_person_id
    from {{ ref('pbm_persons') }}
),

-- Records and the person each belongs to, predicted and true.
cluster_input as (
    select 'dedupe' as task, p.method, p.cardholder_id as record_id,
           p.pbm_person_id as predicted_key, t.person_key as true_key
    from pbm_persons_by_method p
    join truth t using (cardholder_id)
    union all
    select 'persons', p.method, p.cardholder_id,
           coalesce(l.member_id, p.pbm_person_id), t.person_key
    from pbm_persons_by_method p
    join truth t using (cardholder_id)
    left join link_predicted l on l.method = p.method and l.cardholder_id = p.cardholder_id
    union all
    select 'persons', m.method, l.unique_id, l.unique_id, l.unique_id
    from {{ ref('identity_people') }} l
    cross join (values ('splink'), ('splink_reviewed')) as m(method)
    where l.source_dataset = 'legacy'
),

predicted_together as (
    select a.task, a.method, a.record_id as r1, b.record_id as r2
    from cluster_input a
    join cluster_input b
      on a.task = b.task and a.method = b.method and a.predicted_key = b.predicted_key
     and a.record_id < b.record_id
),

true_together as (
    select a.task, a.method, a.record_id as r1, b.record_id as r2
    from cluster_input a
    join cluster_input b
      on a.task = b.task and a.method = b.method and a.true_key = b.true_key
     and a.record_id < b.record_id
),

cluster_pairwise as (
    select task, method, 'cluster_pairwise' as level, 'all' as scope,
           count(*) filter (where is_true)                 as true_count,
           count(*) filter (where predicted)               as predicted,
           count(*) filter (where predicted and is_true)   as correct,
           null::bigint                                    as in_review
    from (
        select task, method, r1, r2, bool_or(src = 't') as is_true, bool_or(src = 'p') as predicted
        from (select *, 'p' as src from predicted_together union all select *, 't' from true_together)
        group by all
    )
    group by all
),

predicted_clusters as (
    select task, method, predicted_key,
           count(*) as records, count(distinct true_key) as true_keys, min(true_key) as one_true_key
    from cluster_input
    group by all
    having count(*) > 1
),

true_clusters as (
    select task, method, true_key, count(*) as records
    from cluster_input
    group by all
    having count(*) > 1
),

-- A predicted cluster equals a true one when all its records share that true
-- key and it has as many records as the true cluster.
cluster_exact as (
    select t.task, t.method, 'cluster' as level, 'all' as scope,
           count(*)                                                                        as true_count,
           (select count(*) from predicted_clusters p where p.task = t.task and p.method = t.method) as predicted,
           count(*) filter (where e.predicted_key is not null)                             as correct,
           null::bigint                                                                    as in_review
    from true_clusters t
    left join predicted_clusters e
      on e.task = t.task and e.method = t.method and e.true_keys = 1
     and e.one_true_key = t.true_key and e.records = t.records
    group by t.task, t.method
),

counts as (
    select * from link_pairs
    union all select * from dedupe_pairs
    union all select * from cluster_pairwise
    union all select * from cluster_exact
)

select
    task,
    method,
    level,
    scope,
    true_count,
    predicted,
    correct,
    predicted - correct                                             as false_positives,
    true_count - correct                                            as false_negatives,
    in_review,
    round(correct / nullif(predicted, 0), 4)                        as precision,
    round(correct / nullif(true_count, 0), 4)                       as recall,
    round(2 * correct / nullif(predicted + true_count, 0), 4)       as f1
from counts
order by task, method, level, scope = 'all' desc, scope
