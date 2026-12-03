"""Per-target lease: at most one PAID result per (miner, target, lease).

The owner's rule: the best score per target in each 4-hour lease is paid, so
six leases a day means at most six paid results per target per miner per day.

`lease_id` is read from the SIGNED log's miner request body (§17.3), never
from the batch.  These tests drive `verify_day` directly with a hand-built
day so the rule is exercised without any network or key.
"""
from __future__ import annotations

import json

from payout.errors import LEASE_DOUBLE_PAY
from payout.recompute import compute_day
from payout.sources import DayLog, LogEvent, LogRecord, Settings, TargetsTable
from payout.verifier import Batch, verify_day

TARGETS = "/root/api/c5b-bundle/targets_table.json"
PROGRAM_ID = "HhS2coMkjRc5SSPsJn4mTXcFYwWL9hz6cfAzoWKymadv"
LIFE_MINT = "FCwdMRVwxmrnftDgKC2qjkHThxRkYFUUEQieegUdKp3p"
MINER = "G8wkwTUC4nyQcaxDtRPPBeevS5pXque5hdExrNrhNa5L"
DAY = 20788


def _day_log(result_ids_targets):
    records, lines = [], []
    events = [LogEvent(event="wallet_first_seen", wallet=MINER, time_ms=1)]
    lines.append({"event": "wallet_first_seen", "wallet": MINER, "time_ms": 1})
    for i, (rid, target) in enumerate(result_ids_targets):
        obj = {"result_id": rid, "wallet": MINER, "target": target,
               "molecule_hash": f"{rid:032x}", "archived_at": 1_796_000_000_000 + i,
               "coord_score": -9.5}
        lines.append(obj)
        records.append(LogRecord.from_json(obj))
    raw = ("\n".join(json.dumps(o, separators=(",", ":")) for o in lines) + "\n").encode()
    return DayLog(day=DAY, records=records, events=events, raw_bytes=raw,
                  manifest={})


def _run(result_ids_targets, lease_map):
    day_log = _day_log(result_ids_targets)
    targets = TargetsTable.from_file(TARGETS)
    computation = compute_day(day_log, targets=targets, history=[day_log],
                              genesis_day=DAY, holdback_days=0)
    paid = {r.result_id: r.amount_raw
            for e in computation.entries for r in e.results}
    entries = [{
        "recipient": MINER,
        "amountRaw": str(sum(paid.values())),
        "results": [{"resultId": rid, "target": t,
                     "moleculeHash": f"{rid:032x}",
                     "amountRaw": str(paid[rid]), "validatorFees": []}
                    for rid, t in result_ids_targets if rid in paid],
    }]
    batch = Batch(raw={}, batch_id=DAY * 1000, day=DAY,
                  total_raw=sum(paid.values()), entries=entries,
                  program_id=PROGRAM_ID, life_mint=LIFE_MINT,
                  batch_hash="", log_hash=None)
    settings = Settings(program_id=PROGRAM_ID, life_mint=LIFE_MINT,
                        holdback_days=0)
    results = verify_day(
        batches=[batch], computation=computation, day_log=day_log,
        anchored_log_hash=day_log.computed_log_hash, settings=settings,
        targets=targets, signed_batch_ids=set(), paid_result_ids=set(),
        validator_pay_plan=None, lease_id_by_result=lease_map)
    return [f.code for r in results for f in r.findings]


LEASE_A = "0109d6b0ab8e0e1f5ee621d6ad45cc82"
LEASE_B = "64a675a929a7e17bca268478a2a8ce13"


def test_two_results_same_target_same_lease_is_refused():
    """Two paid results for one target inside ONE lease -> lease_double_pay."""
    codes = _run([(1, "ESR1"), (2, "ESR1")],
                 {1: LEASE_A, 2: LEASE_A})
    assert LEASE_DOUBLE_PAY in codes


def test_same_target_different_leases_is_allowed():
    """One result per lease is the normal case: six a day per target."""
    codes = _run([(1, "ESR1"), (2, "ESR1")],
                 {1: LEASE_A, 2: LEASE_B})
    assert LEASE_DOUBLE_PAY not in codes


def test_different_targets_same_lease_is_allowed():
    """The lease is per TARGET: two targets in one lease are both payable."""
    codes = _run([(1, "ESR1"), (2, "KRAS")],
                 {1: LEASE_A, 2: LEASE_A})
    assert LEASE_DOUBLE_PAY not in codes


def test_rule_is_inert_without_a_lease_map():
    """A day whose signed log carries no lease_id is decided exactly as before."""
    codes = _run([(1, "ESR1"), (2, "ESR1")], {})
    assert LEASE_DOUBLE_PAY not in codes


def test_six_leases_one_target_is_allowed():
    """Six leases a day -> six paid results for one target is CORRECT."""
    rows = [(i + 1, "ESR1") for i in range(6)]
    leases = {i + 1: f"lease{i}" for i in range(6)}
    codes = _run(rows, leases)
    assert LEASE_DOUBLE_PAY not in codes
