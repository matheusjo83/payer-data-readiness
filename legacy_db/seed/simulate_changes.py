"""Simulate day-to-day activity in the legacy payer database.

Each event runs in its own transaction, like an OLTP application would, so
change data capture sees a realistic stream of inserts, updates and deletes:

    decide_prior_auth   pending prior authorization gets approved or denied
    new_prior_auth      new prior authorization request (pending)
    adjudicate_claim    pending claim becomes paid or denied (header + lines)
    new_claim           new claim with 1-4 lines (member with active coverage)
    move_member         member changes address (zip code)
    purge_void_claim    voided claim is deleted (header + lines)
    change_opt_out      member opts out of the Provider Access API, or opts back in

Usage:
    python legacy_db/seed/simulate_changes.py --events 300 --duration 60
    python legacy_db/seed/simulate_changes.py --events 500 --duration 0 --seed 42 --as-of 2026-09-28

With --seed and --as-of the batch is repeatable: the same database gets the same
changes. Every choice comes from Python's seeded generator, over rows read in a
fixed order (none from Postgres's random()), and the clock is the reference date
at noon plus one second per event instead of the wall clock. Without --as-of the
events carry the wall clock, as a live source would (make cdc-demo).
"""

import argparse
import os
import random
import time
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

import psycopg

import name_scenarios
from claim_details import claim_details, diagnosis_on, prior_auth_details

# Override with LEGACY_PG_DSN (e.g. inside the Airflow container).
PG_DSN = os.environ.get(
    "LEGACY_PG_DSN", "host=localhost port=5433 dbname=payer_legacy user=legacy password=legacy"
)

EVENT_WEIGHTS = {
    "decide_prior_auth": 25,
    "new_prior_auth": 15,
    "adjudicate_claim": 20,
    "new_claim": 25,
    "move_member": 10,
    "purge_void_claim": 5,
    "change_opt_out": 5,
}
PROC_CODES = ["99213", "99214", "99203", "80053", "85025", "71046", "93000",
              "97110", "36415", "99285"]
DX_CODES = ["E11.9", "I10", "J06.9", "M54.5", "Z00.00", "E78.5", "F41.1",
            "K21.9", "J45.909", "N39.0"]


def ymd(d) -> str:
    return d.strftime("%Y%m%d")


def pick(rows: list):
    """Take one of rows at random (from the seeded generator), in O(1): the last row
    moves into its place, so the list's order stays a function of the seed alone."""
    i = random.randrange(len(rows))
    rows[i], rows[-1] = rows[-1], rows[i]
    return rows.pop()


class Simulator:
    def __init__(self, conn: psycopg.Connection, as_of: date | None = None, names=None):
        self.conn = conn
        self.names = names   # name_scenarios.PublicNames in the public-names scenario, else None
        # A fixed clock from the reference date (after the generator's rows, stamped
        # at midnight), one second per event; else the wall clock.
        self.start = datetime.combine(as_of, datetime.min.time()) + timedelta(hours=12) if as_of else None
        self.events = 0
        cur = conn.cursor()
        # Every list in a fixed order, so that a seeded choice picks the same row.
        self.member_ids = [r[0] for r in cur.execute("SELECT DISTINCT mbr_id FROM mbr_mstr ORDER BY mbr_id")]
        # New claims only for members with coverage today: {mbr_id: coverage start}.
        today = ymd(self.now())
        self.active_coverage = {
            mbr_id: datetime.strptime(eff_dt, "%Y%m%d").date()
            for mbr_id, eff_dt in cur.execute(
                "SELECT mbr_id, max(eff_dt) FROM elig_span WHERE eff_dt <= %s AND term_dt >= %s "
                "GROUP BY mbr_id ORDER BY mbr_id",
                [today, today],
            )
        }
        self.provider_ids = [r[0] for r in cur.execute("SELECT prv_id FROM prv ORDER BY prv_id")]
        # The rows events act on, read once and kept as the events change them (instead
        # of Postgres's ORDER BY random(), which no seed reaches).
        self.pending_pas = [r[0] for r in cur.execute(
            "SELECT pa_id FROM pa_req WHERE dcsn_cd = 'P' ORDER BY pa_id")]
        self.pending_claims = [r[0] for r in cur.execute(
            "SELECT clm_id FROM clm_hdr WHERE clm_stat_cd = 'PN' ORDER BY clm_id")]
        self.void_claims = [r[0] for r in cur.execute(
            "SELECT clm_id FROM clm_hdr WHERE clm_stat_cd = 'VD' ORDER BY clm_id")]
        self.open_opt_outs = [tuple(r) for r in cur.execute(
            "SELECT cnsnt_id, eff_dt FROM mbr_cnsnt WHERE cnsnt_typ = 'PAO' AND term_dt = '99991231' "
            "ORDER BY cnsnt_id")]
        # New IDs continue the generator's sequences (orphan lines use the 'C9' range).
        self.next_claim = cur.execute(
            "SELECT coalesce(max(substr(clm_id, 2)::bigint), 0) + 1 FROM clm_hdr WHERE clm_id < 'C9'"
        ).fetchone()[0]
        self.next_pa = cur.execute(
            "SELECT coalesce(max(substr(pa_id, 3)::bigint), 0) + 1 FROM pa_req"
        ).fetchone()[0]
        self.next_consent = cur.execute(
            "SELECT coalesce(max(substr(cnsnt_id, 3)::bigint), 0) + 1 FROM mbr_cnsnt"
        ).fetchone()[0]

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.events) if self.start else datetime.now()

    def decide_prior_auth(self, cur, now) -> bool:
        if not self.pending_pas:
            return False
        pa_id = pick(self.pending_pas)
        # Another writer (the PAS service, its reviewer) may have decided it meanwhile.
        cur.execute(
            "UPDATE pa_req SET dcsn_ts = %s, dcsn_cd = %s, upd_ts = %s WHERE pa_id = %s AND dcsn_cd = 'P'",
            [now, random.choices(["A", "D"], [85, 15])[0], now, pa_id],
        )
        return cur.rowcount == 1

    def new_prior_auth(self, cur, now) -> bool:
        pa_id = f"PA{self.next_pa:012d}"
        self.next_pa += 1
        # Requests come from members with coverage today, as new claims do, through
        # the legacy channel (requests through Da Vinci PAS come from the PAS service).
        mbr_id, prv_id = random.choice(list(self.active_coverage)), random.choice(self.provider_ids)
        svc_cd, urgent = random.choice(PROC_CODES), "Y" if random.random() < 0.2 else "N"
        amount = round(random.uniform(40, 1500), 2)
        d = prior_auth_details(random, svc_cd, random.choice(DX_CODES), now.date())
        cur.execute(
            "INSERT INTO pa_req (pa_id, mbr_id, prv_id, svc_cd, urgnt_flg, req_ts, dcsn_ts, dcsn_cd, req_amt, "
            "dx_cd, pos_cd, svc_dt, svc_qty, src_cd, upd_ts) "
            "VALUES (%s, %s, %s, %s, %s, %s, NULL, 'P', %s, %s, %s, %s, %s, 'L', %s)",
            [pa_id, mbr_id, prv_id, svc_cd, urgent, now, amount,
             d["dx_cd"], d["pos_cd"], d["svc_dt"], d["svc_qty"], now],
        )
        self.pending_pas.append(pa_id)
        return True

    def adjudicate_claim(self, cur, now) -> bool:
        if not self.pending_claims:
            return False
        clm_id = pick(self.pending_claims)
        paid = random.random() < 0.85
        if paid:
            # Paid 30% to 90% of each line's charge.
            lines = cur.execute("SELECT ln_nbr, chrg_amt FROM clm_ln WHERE clm_id = %s ORDER BY ln_nbr",
                                [clm_id]).fetchall()
            for ln_nbr, chrg in lines:
                share = Decimal(repr(0.3 + random.random() * 0.6))
                cur.execute("UPDATE clm_ln SET pd_amt = %s, upd_ts = %s WHERE clm_id = %s AND ln_nbr = %s",
                            [(chrg * share).quantize(Decimal("0.01"), ROUND_HALF_UP), now, clm_id, ln_nbr])
        cur.execute(
            "UPDATE clm_hdr SET clm_stat_cd = %s, adj_dt = %s, upd_ts = %s, "
            "tot_pd_amt = coalesce((SELECT sum(pd_amt) FROM clm_ln WHERE clm_ln.clm_id = clm_hdr.clm_id), 0) "
            "WHERE clm_id = %s AND clm_stat_cd = 'PN'",
            ["PD" if paid else "DN", ymd(now), now, clm_id],
        )
        return cur.rowcount == 1

    def new_claim(self, cur, now) -> bool:
        clm_id = f"C{self.next_claim:012d}"
        self.next_claim += 1
        mbr_id = random.choice(list(self.active_coverage))
        svc = max(self.active_coverage[mbr_id], now.date() - timedelta(days=random.randint(1, 30)))
        charges = [round(random.uniform(40, 1500), 2) for _ in range(random.randint(1, 4))]
        claim_type = random.choices(["P", "I", "R"], [70, 20, 10])[0]
        header, line_details = claim_details(random, claim_type, svc, svc, len(charges))
        cur.execute(
            "INSERT INTO clm_hdr (clm_id, mbr_id, prv_id, clm_typ_cd, svc_from_dt, svc_to_dt, rcvd_dt, "
            "adj_dt, clm_stat_cd, tot_chrg_amt, tot_pd_amt, ntwk_cd, bill_typ_cd, pos_cd, days_sply, "
            "daw_cd, rfl_nbr, rfl_auth, upd_ts) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, '', 'PN', %s, 0, %s, %s, %s, %s, %s, %s, %s, %s)",
            [clm_id, mbr_id, random.choice(self.provider_ids), claim_type, ymd(svc), ymd(svc), ymd(now),
             round(sum(charges), 2), header["ntwk_cd"], header["bill_typ_cd"], header["pos_cd"],
             header["days_sply"], header["daw_cd"], header["rfl_nbr"], header["rfl_auth"], now],
        )
        for ln, (chrg, details) in enumerate(zip(charges, line_details, strict=True), start=1):
            proc_cd = random.choice(PROC_CODES)
            cur.execute(
                "INSERT INTO clm_ln (clm_id, ln_nbr, proc_cd, dx_cd, units, chrg_amt, pd_amt, "
                "ndc_cd, rev_cd, upd_ts) VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, %s)",
                [clm_id, ln, None if claim_type == "R" else proc_cd, diagnosis_on(random.choice(DX_CODES), svc),
                 random.randint(1, 3), chrg, details["ndc_cd"], details["rev_cd"], now],
            )
        self.pending_claims.append(clm_id)
        return True

    def move_member(self, cur, now) -> bool:
        # Legacy duplicates share mbr_id; the application updates the latest row.
        if self.names is None:
            zip_code, mbr_id = f"{random.randint(73301, 79999)}", random.choice(self.member_ids)
        else:   # public-names scenario: a ZIP code of the member's state
            mbr_id = random.choice(self.member_ids)
            state = cur.execute("SELECT st_cd FROM mbr_mstr WHERE mbr_id = %s ORDER BY upd_ts DESC, mbr_sk DESC "
                                "LIMIT 1", [mbr_id]).fetchone()[0]
            zip_code = self.names.zip_code(random, state)
        cur.execute(
            "UPDATE mbr_mstr SET zip_cd = %s, upd_ts = %s WHERE mbr_sk = ("
            "  SELECT mbr_sk FROM mbr_mstr WHERE mbr_id = %s ORDER BY upd_ts DESC, mbr_sk DESC LIMIT 1)",
            [zip_code, now, mbr_id],
        )
        return True

    def purge_void_claim(self, cur, now) -> bool:
        if not self.void_claims:
            return False
        clm_id = pick(self.void_claims)
        cur.execute("DELETE FROM clm_ln WHERE clm_id = %s", [clm_id])
        cur.execute("DELETE FROM clm_hdr WHERE clm_id = %s", [clm_id])
        return True

    def change_opt_out(self, cur, now) -> bool:
        today = ymd(now)
        if random.random() < 0.5:
            # Opt back in: an opt-out that began before today ends today.
            older = [i for i, (_, eff_dt) in enumerate(self.open_opt_outs) if eff_dt < today]
            if older:
                i = older[random.randrange(len(older))]
                cnsnt_id = self.open_opt_outs.pop(i)[0]
                cur.execute("UPDATE mbr_cnsnt SET term_dt = %s, upd_ts = %s WHERE cnsnt_id = %s",
                            [today, now, cnsnt_id])
                return True
        mbr_id = random.choice(self.member_ids)
        if cur.execute("SELECT 1 FROM mbr_cnsnt WHERE mbr_id = %s AND cnsnt_typ = 'PAO' AND term_dt = '99991231'",
                       [mbr_id]).fetchone():
            return False
        cnsnt_id = f"CN{self.next_consent:012d}"
        self.next_consent += 1
        cur.execute(
            "INSERT INTO mbr_cnsnt (cnsnt_id, mbr_id, cnsnt_typ, eff_dt, term_dt, upd_ts) "
            "VALUES (%s, %s, 'PAO', %s, '99991231', %s)", [cnsnt_id, mbr_id, today, now])
        self.open_opt_outs.append((cnsnt_id, today))
        return True

    def run_event(self, name: str) -> bool:
        now = self.now()
        self.events += 1
        with self.conn.transaction(), self.conn.cursor() as cur:
            return getattr(self, name)(cur, now)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=300)
    ap.add_argument("--duration", type=float, default=60.0,
                    help="seconds to spread the events over (0 = as fast as possible)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--as-of", type=date.fromisoformat, default=None,
                    help="reference date (YYYY-MM-DD) for a fixed clock: noon plus one second per event "
                         "(the generator's --as-of makes the batch repeatable); default: the wall clock")
    ap.add_argument("--names", choices=name_scenarios.SCENARIOS, default="original",
                    help="name and ZIP code scenario of the data (item 8.5): public moves a member to a ZIP "
                         "code of its state")
    args = ap.parse_args()
    if args.seed is not None:
        random.seed(args.seed)

    names, weights = list(EVENT_WEIGHTS), list(EVENT_WEIGHTS.values())
    done = {n: 0 for n in names}
    pause = args.duration / args.events if args.events else 0
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        sim = Simulator(conn, args.as_of, name_scenarios.load(args.names))
        for _ in range(args.events):
            name = random.choices(names, weights)[0]
            if sim.run_event(name):
                done[name] += 1
            if pause:
                time.sleep(random.uniform(0, 2 * pause))

    print("Events committed: " + ", ".join(f"{n}={c}" for n, c in done.items()))


if __name__ == "__main__":
    main()
