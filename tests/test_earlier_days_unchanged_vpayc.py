"""Days 20758..20766 — every earlier day still evaluates EXACTLY as before.

The real batch and the real canonical log of each of the nine days the live
checker already signed are replayed through `verify_day`, and the whole
`VerifyResult.as_dict()` — verdict, rule, totalRaw, recomputed batchHash,
every finding and warning — is compared byte for byte against the baseline
recorded from the PRE-FIX code in
`tests/data/days_20758_20766/baseline_prefix.json`.

That baseline was produced by running this same replay against the live
folder's code at commit 12dd135, before any file of this branch was touched
(see REPORT_VPAYC.md).  A legacy day is below VALIDATOR_PAY_FROM_DAY, so the
service passes NO validator-pay plan, `role` is never read, and the duplicate
rule keeps its single-set behaviour: the new code must reproduce the old
output exactly.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from payout.ledger import DecisionLedger
from payout.recompute import compute_day
from payout.sources import DayLog, LogEvent, LogRecord, Settings, TargetsTable
from payout.verifier import Batch, verify_day

DATA = Path(__file__).parent / "data"
D767 = DATA / "day20767"
DAYS = list(range(20758, 20767))
GENESIS = 20757
BASELINE = DATA / "days_20758_20766" / "baseline_prefix.json"


def _day_log(day: int) -> DayLog:
    raw = (D767 / f"canonical_{day}.ndjson").read_bytes()
    records, events = [], []
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        (events if "event" in obj else records).append(
            LogEvent.from_json(obj) if "event" in obj
            else LogRecord.from_json(obj))
    return DayLog(day=day, records=records, events=events, raw_bytes=raw,
                  manifest=json.loads((D767 / f"manifest_{day}.json").read_text()))


def evaluate(day: int) -> list[dict]:
    """The legacy evaluation of one day: no validator-pay plan, as before."""
    chunk = json.loads(
        (DATA / "days_20758_20766" / f"payout_{day}.json").read_text()
    )["chunks"][0]
    day_log = _day_log(day)
    history = [_day_log(d) for d in range(GENESIS, day + 1)]
    settings = Settings(program_id=chunk["programId"],
                        life_mint=chunk["lifeMint"], holdback_days=0)
    targets = TargetsTable.from_file("/root/api/c5b-bundle/targets_table.json")
    computation = compute_day(day_log, targets=targets, history=history,
                              already_paid_result_ids=set(),
                              recorded_day_hits={}, genesis_day=GENESIS,
                              holdback_days=0)
    results = verify_day(
        batches=[Batch.from_json(chunk)], computation=computation,
        day_log=day_log,
        anchored_log_hash=day_log.manifest["log_hash"], settings=settings,
        targets=targets, signed_batch_ids=set(), paid_result_ids=set())
    return [r.as_dict() for r in results]


@pytest.mark.parametrize("day", DAYS)
def test_an_earlier_day_evaluates_exactly_as_before(day):
    baseline = json.loads(BASELINE.read_text())
    assert evaluate(day) == baseline[str(day)]


def test_every_earlier_day_is_still_signable():
    for day in DAYS:
        for r in evaluate(day):
            assert r["verdict"] == "sign", (day, r["findings"])


if __name__ == "__main__":          # regenerate the baseline (pre-fix code)
    BASELINE.write_text(json.dumps({str(d): evaluate(d) for d in DAYS},
                                   indent=1, sort_keys=True))
    print(f"wrote {BASELINE}")
