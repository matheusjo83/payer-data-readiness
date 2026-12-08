-- Members revoking, through this payer, their consent to Payer-to-Payer exchange
-- with another payer (item 9.2): from the day it takes effect, this payer sends
-- that payer none of the member's data, whatever the match group says.
select
    rvk_id                                                       as revocation_id,
    mbr_id                                                       as member_id,
    pyr_sys                                                      as payer_system,
    pyr_id                                                       as payer_identifier,
    try_strptime(nullif(rvk_dt, ''), '%Y%m%d')::date             as effective_date,
    case rcvd_ch when 'P' then 'phone' when 'W' then 'web' when 'M' then 'mail' end as channel,
    upd_ts                                                       as updated_at
from {{ ref('cdc_current__mbr_p2p_rvk') }} where _op <> 'D'  -- tombstones of deleted keys
