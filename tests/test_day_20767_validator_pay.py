"""Day 20767 (2026-11-10) — the first validator-pay day, end to end.

The real corrected batch and the real canonical + signed logs of day 20767,
fetched from the Worker's public routes and committed under
tests/data/day20767/, are driven through the WHOLE production path
(`PayoutSignerService.process_day`) with:

  * no signer key at all (`signer=None`), so nothing can be signed here;
  * a ledger pointed at a throwaway directory under tmp_path;
  * the anchors and the on-chain registry supplied as fixtures taken from the
    day's own published manifest, not from the chain.

`test_the_real_day_is_refused_before_the_fix` is the before/after control: it
reproduces the OLD behaviour by calling verify_day with no validator-pay plan
(the pre-fix production call) and asserts the batch is refused with
`recipient_not_in_log` / `duplicate_result_in_batch`.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from payout import validator_pay as VP
from payout.errors import Finding
from payout.ledger import DecisionLedger
from payout.log_v2 import SignedRequestLedger
from payout.recompute import compute_day
from payout.scoring_config import ScoringConfig
from payout.service import PayoutSignerService
from payout.sources import AnchorSource, DayLog, Settings, TargetsTable
from payout.verifier import Batch, verify_day

DATA = Path(__file__).parent / "data" / "day20767"
DAY = 20767
GENESIS = 20757
MINER = "G8wkwTUC4nyQcaxDtRPPBeevS5pXque5hdExrNrhNa5L"
VALIDATOR = "493jnXXvyQyjaSxeWeRGBcoXnokoUvMmfiJxr1V5i1Uo"
RESULT_IDS = [52, 53, 54, 55, 56, 57]


# ── the recorded day ────────────────────────────────────────────────────────
def _canonical_bytes(day: int) -> bytes:
    return (DATA / f"canonical_{day}.ndjson").read_bytes()


def _manifest(day: int) -> dict:
    return json.loads((DATA / f"manifest_{day}.json").read_text())


def _day_log(day: int) -> DayLog:
    """Parse the recorded canonical bytes exactly as LogSource.day_log does."""
    from payout.sources import LogEvent, LogRecord
    raw = _canonical_bytes(day)
    records, events = [], []
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        (events if "event" in obj else records).append(
            LogEvent.from_json(obj) if "event" in obj
            else LogRecord.from_json(obj))
    return DayLog(day=day, records=records, events=events,
                  raw_bytes=raw, manifest=_manifest(day))


def _history() -> list[DayLog]:
    return [_day_log(d) for d in range(GENESIS, DAY + 1)]


def _batch_json() -> dict:
    return json.loads((DATA / "payout_20767.json").read_text())["chunks"][0]


def _anchors() -> AnchorSource:
    return AnchorSource({d: _manifest(d)["log_hash"]
                         for d in range(GENESIS, DAY + 1)})


class _StubLogSource:
    """Serves ONLY the recorded bytes of this day; no network."""

    def day_log(self, day: int) -> DayLog:
        return _day_log(int(day))

    def signed_log_bytes(self, day: int) -> bytes:
        return (DATA / "signed_20767.ndjson").read_bytes()


class _AllRegistered:
    """The day's two wallets are the registered miner and the validator set."""

    def is_registered_miner(self, wallet: str) -> bool:
        return wallet in (MINER, VALIDATOR)

    def is_validator_in_set(self, wallet: str) -> bool:
        return wallet in (MINER, VALIDATOR)


def _settings() -> Settings:
    b = _batch_json()
    return Settings(program_id=b["programId"], life_mint=b["lifeMint"],
                    holdback_days=0)


def _targets() -> TargetsTable:
    return TargetsTable.from_file("/root/api/c5b-bundle/targets_table.json")


def _anchor_memo() -> str:
    m = _manifest(DAY)
    signed = (DATA / "signed_sha256.txt").read_text().strip()
    return (f"LIFE-ANCHOR/2 day={DAY} date=2026-11-10 log={m['log_hash']} "
            f"signed={signed} program={_batch_json()['programId']}")


def _service(tmp_path: Path, *, validator_pay_from_day: int = DAY,
             log_v2_from_day: int = DAY) -> PayoutSignerService:
    return PayoutSignerService(
        log_source=_StubLogSource(), anchors=_anchors(),
        settings=_settings(), targets=_targets(),
        ledger=DecisionLedger(str(tmp_path / "state")),
        signer=None,                       # NEVER a real key in a test
        log_v2_from_day=log_v2_from_day,
        validator_pay_from_day=validator_pay_from_day,
        scoring_config=ScoringConfig.from_file(DATA / "scoring_config.json"),
        chain_registry=_AllRegistered(),
        anchor_v2_memos={DAY: _anchor_memo()},
        signed_request_ledger=SignedRequestLedger(str(tmp_path / "v2")),
    )


def _rules(decision) -> list[str]:
    return sorted({f.code for r in decision.results for f in r.findings})


# ── the before/after control ────────────────────────────────────────────────
def test_the_real_day_is_refused_before_the_fix():
    """The OLD production call — verify_day with no plan — refuses it."""
    day_log = _day_log(DAY)
    computation = compute_day(day_log, targets=_targets(), history=_history(),
                              already_paid_result_ids=set(),
                              recorded_day_hits={}, genesis_day=GENESIS,
                              holdback_days=0)
    results = verify_day(
        batches=[Batch.from_json(_batch_json())], computation=computation,
        day_log=day_log, anchored_log_hash=_manifest(DAY)["log_hash"],
        settings=_settings(), targets=_targets(), signed_batch_ids=set(),
        paid_result_ids=set())           # <- no validator_pay_plan: pre-fix
    codes = sorted({f.code for r in results for f in r.findings})
    assert not results[0].signable
    assert "recipient_not_in_log" in codes
    assert "duplicate_result_in_batch" in codes


def test_the_real_day_passes_every_batch_rule_after_the_fix(tmp_path):
    """The same real files, through the real service, with the fix."""
    decision = _service(tmp_path).process_day(
        DAY, [_batch_json()], genesis_day=GENESIS)
    # `no_payout_key` is the ONLY finding left: verification itself passed and
    # the service then refused to pretend it had signed anything.
    assert _rules(decision) == ["no_payout_key"], decision.reasons()


def test_the_production_path_builds_and_uses_a_plan(tmp_path):
    """Gap (1): verify_validator_pay is reached in production, not only tests."""
    svc = _service(tmp_path)
    day_log = _day_log(DAY)
    computation = compute_day(day_log, targets=_targets(), history=_history(),
                              already_paid_result_ids=set(),
                              recorded_day_hits={}, genesis_day=GENESIS,
                              holdback_days=0)
    v2 = svc._check_log_v2(DAY, day_log)
    assert v2.accepted, v2.detail
    plan = svc._validator_pay_plan(DAY, day_log, computation, v2)
    assert sorted(plan.paid_validators) == RESULT_IDS
    for rid in RESULT_IDS:
        assert plan.paid_validators[rid] == [VALIDATOR]
    assert plan.total_raw == 5_000_000
    assert plan.miner_wallet_by_result[52] == MINER


# ── negative cases: each must be refused with the right rule ────────────────
def _mutate(fn):
    b = _batch_json()
    fn(b)
    return b


def _validator_entry(b):
    return next(e for e in b["entries"] if e["recipient"] == VALIDATOR)


def _miner_entry(b):
    return next(e for e in b["entries"] if e["recipient"] == MINER)


def _row(entry, rid):
    return next(r for r in entry["results"] if r["resultId"] == rid)


def _refused_with(tmp_path, batch, rule, *, day=DAY,
                  validator_pay_from_day=DAY):
    decision = _service(tmp_path,
                        validator_pay_from_day=validator_pay_from_day
                        ).process_day(day, [batch], genesis_day=GENESIS)
    codes = _rules(decision)
    assert not decision.signed
    assert rule in codes, f"expected {rule}, got {codes}: {decision.reasons()}"
    return codes


def test_a_validator_row_for_a_wallet_with_no_verdict(tmp_path):
    other = "4K5sRsNJYvzXjUy9k5MceVgZo8CBUjnMzv44Q2sdPFGY"

    def mut(b):
        _validator_entry(b)["recipient"] = other
    _refused_with(tmp_path, _mutate(mut), "validator_not_verified")


def test_a_third_validator_beyond_k(tmp_path):
    """Two extra validator entries for result 52 -> 3 claimed validators."""
    w1 = "4K5sRsNJYvzXjUy9k5MceVgZo8CBUjnMzv44Q2sdPFGY"
    w2 = "HCpE72R34HXL6isgJbPTvr6MtVZxGP9ohnqfdCinMgct"

    def mut(b):
        for w in (w1, w2):
            b["entries"].append({
                "recipient": w, "amountRaw": "900000", "validatorFees": [],
                "results": [{"resultId": 52, "target": "MYC",
                             "moleculeHash": _row(_validator_entry(b),
                                                  52)["moleculeHash"],
                             "amountRaw": "900000", "role": "validator",
                             "validatorFees": []}]})
    _refused_with(tmp_path, _mutate(mut), "validator_over_limit")


def test_a_validator_row_with_a_wrong_amount(tmp_path):
    def mut(b):
        e = _validator_entry(b)
        _row(e, 52)["amountRaw"] = "450000"
        e["amountRaw"] = "4550000"
    _refused_with(tmp_path, _mutate(mut), "validator_pay_mismatch")


def test_a_validator_row_of_an_unconfirmed_result(tmp_path):
    """result_id 99 has no canonical line at all."""
    def mut(b):
        e = _validator_entry(b)
        _row(e, 52)["resultId"] = 99
    _refused_with(tmp_path, _mutate(mut), "no_confirmed_result")


def test_a_row_with_no_role_field(tmp_path):
    def mut(b):
        _row(_validator_entry(b), 52).pop("role")
    _refused_with(tmp_path, _mutate(mut), "role_missing")


def test_a_miner_role_in_the_validator_entry(tmp_path):
    def mut(b):
        _row(_validator_entry(b), 52)["role"] = "miner"
    _refused_with(tmp_path, _mutate(mut), "role_mismatch")


def test_a_validator_role_in_the_miner_entry(tmp_path):
    def mut(b):
        _row(_miner_entry(b), 52)["role"] = "validator"
    _refused_with(tmp_path, _mutate(mut), "role_mismatch")


def test_a_duplicate_validator_row(tmp_path):
    def mut(b):
        e = _validator_entry(b)
        e["results"].append(dict(_row(e, 52)))
        e["amountRaw"] = "5900000"
    _refused_with(tmp_path, _mutate(mut), "duplicate_result_in_batch")


def test_a_miner_row_for_a_wallet_that_is_not_the_results_miner(tmp_path):
    other = "4K5sRsNJYvzXjUy9k5MceVgZo8CBUjnMzv44Q2sdPFGY"

    def mut(b):
        _miner_entry(b)["recipient"] = other
    _refused_with(tmp_path, _mutate(mut), "recipient_not_in_log")


def test_a_validator_row_for_another_result_id(tmp_path):
    """Pay the validator twice for 53 and never for 52."""
    def mut(b):
        _row(_validator_entry(b), 52)["resultId"] = 53
    codes = _refused_with(tmp_path, _mutate(mut), "duplicate_result_in_batch")
    assert "missing_payable_entry" in codes


def test_a_self_pay_validator_equal_to_the_miner(tmp_path):
    def mut(b):
        e = _validator_entry(b)
        e["recipient"] = MINER
        b["entries"] = [e]
        b["entryCount"] = 1
        b["totalRaw"] = "5000000"
    _refused_with(tmp_path, _mutate(mut), "validator_self_pay")


def test_a_total_that_is_not_the_sum_of_the_entries(tmp_path):
    def mut(b):
        b["totalRaw"] = "9999999"
    _refused_with(tmp_path, _mutate(mut), "total_not_sum_of_entries")


def test_a_validator_entry_on_a_pre_activation_day(tmp_path):
    """Flag at 20768: day 20767 is legacy, so the v2 entry is refused."""
    codes = _refused_with(tmp_path, _batch_json(), "recipient_not_in_log",
                          validator_pay_from_day=20768)
    assert "duplicate_result_in_batch" in codes
    assert "validator_not_verified" not in codes


def test_the_role_field_is_not_read_on_a_legacy_day(tmp_path):
    """A legacy day never emits role_missing / role_mismatch."""
    def mut(b):
        for e in b["entries"]:
            for r in e["results"]:
                r.pop("role", None)
    codes = _refused_with(tmp_path, _mutate(mut), "recipient_not_in_log",
                          validator_pay_from_day=20768)
    assert "role_missing" not in codes
    assert "role_mismatch" not in codes
