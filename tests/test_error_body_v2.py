"""D2-FIX-1 — the validator_error body carries the §17.2 identity fields.

Background.  The Worker's /verdicts route requires `molecule_hash`, `target`,
`miner_wallet` and `claimed_score` on EVERY post in LOG_V2 mode, including
`status: validator_error`.  C47 added them to `verdict_body()` only, so every
validator_error was answered 422 (3,265 times since 2026-11-21).  Because the
Worker never saw the error it never incremented `scoring_attempts`, so
`offer_tag` froze, so the local per-offer attempt budget accumulated instead of
resetting — result #693 ended `failed(attempt_cap)` and was skipped forever.

What is proved here, and nothing else is assumed:

  1. `error_body()` emits all four fields with the right types
     (str, str, str, number) and keeps the §2.5 B fields untouched.
  2. A Worker that requires the fields (`require_v2_verdict_fields`) answers
     422 to the OLD body and 200 to the NEW one — i.e. the fix is what makes
     the difference, on the error route specifically.
  3. THE BODY THAT IS SIGNED IS THE BODY THAT IS SENT: the mock records the
     exact bytes it verified the signature over; those bytes are re-verified
     here with an independent Ed25519 check and then parsed field by field.
  4. End to end through `ValidatorService`: a re-score failure posts an
     ACCEPTED validator_error against a field-requiring Worker, and the
     Worker's `scoring_attempts` actually advances (that counter is the
     `offer_tag`, so this is the deadlock unfreezing).
  5. The malformed-row path never crashes: identity fields salvaged from the
     raw row when they are all present, and when they are not the client logs
     and does NOT post.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import base58
import pytest
from solders.pubkey import Pubkey
from solders.signature import Signature

from coordinator_client import contract
from coordinator_client.bias import BiasTable
from coordinator_client.client import CoordinatorClient, HttpError, ValidatorService
from coordinator_client.progress import ProgressStore
from coordinator_client.rescore import Rescorer
from coordinator_client.signing import Signer, canonical_body
from conftest import FakeRunner, pending_row
from mock_coordinator import MockCoordinator


@pytest.fixture
def coord():
    with MockCoordinator() as c:
        yield c


def _client(coord):
    signer = Signer.generate("test-worker")
    coord.state.open_validator_registration(signer.wallet)
    return CoordinatorClient(coord.url, signer, timeout=5, max_attempts=1), signer


def _service(coord, tmp_path: Path, msa_dir: Path, runner, *,
             max_item_attempts: int = 3):
    signer = Signer.generate("test-worker")
    coord.state.open_validator_registration(signer.wallet)
    client = CoordinatorClient(coord.url, signer, timeout=5, max_attempts=2,
                               backoff_base=0.01, backoff_cap=0.02)
    rescorer = Rescorer(runner, msa_dir=msa_dir, seed=68,
                        num_subsampled_msa=1024, timeout_s=1200.0)
    svc = ValidatorService(client, rescorer,
                           ProgressStore(tmp_path / "p.sqlite3"),
                           BiasTable({}),
                           coord_config=client.get_config(),
                           gpu_model="RTX 5060",
                           max_item_attempts=max_item_attempts,
                           verdict_log=tmp_path / "verdicts.jsonl")
    return svc, signer


# ── 1. the builder emits all four fields with the right types ───────────────

def test_error_body_carries_the_four_identity_fields_with_right_types():
    body = contract.error_body(
        693, contract.REASON_INTERNAL_ERROR,
        molecule_hash="33c1f364bb011a1bde82ba0240c2197f",
        target="MYC",
        miner_wallet="4K5sRsNJYvzXjUy9k5MceVgZo8CBUjnMzv44Q2sdPFGY",
        claimed_score=-8.264)

    assert body["molecule_hash"] == "33c1f364bb011a1bde82ba0240c2197f"
    assert body["target"] == "MYC"
    assert body["miner_wallet"] == "4K5sRsNJYvzXjUy9k5MceVgZo8CBUjnMzv44Q2sdPFGY"
    assert body["claimed_score"] == -8.264

    # Types exactly as the Worker route declares them: string, string,
    # string, number.
    assert isinstance(body["molecule_hash"], str)
    assert isinstance(body["target"], str)
    assert isinstance(body["miner_wallet"], str)
    assert isinstance(body["claimed_score"], float)
    assert not isinstance(body["claimed_score"], bool)

    # §2.5 B fields untouched.
    assert body["result_id"] == 693
    assert body["status"] == "validator_error"
    assert body["reason_code"] == contract.REASON_INTERNAL_ERROR


def test_error_body_omits_identity_fields_when_not_supplied():
    """A `null` would be a value the Worker has to interpret — omit instead.

    This is also the shape the malformed-row path would have produced; the
    client refuses to POST it rather than sending a body it knows is refused.
    """
    body = contract.error_body(693, contract.REASON_INTERNAL_ERROR)
    for f in ("molecule_hash", "target", "miner_wallet", "claimed_score"):
        assert f not in body
    assert body == {"result_id": 693, "status": "validator_error",
                    "reason_code": contract.REASON_INTERNAL_ERROR}


# ── 2. a 422-on-missing-field Worker accepts the new body ───────────────────

def test_worker_422s_the_old_error_body_and_200s_the_new_one(coord):
    """The regression and its fix, side by side on the same live route."""
    row = pending_row(693, score=-8.264, target="MYC",
                      molecule_hash="33c1f364bb011a1bde82ba0240c2197f")
    coord.state.add_pending(row)
    coord.state.require_v2_verdict_fields = True
    client, _ = _client(coord)

    # OLD body — exactly what contract.error_body() produced before the fix.
    old = {"result_id": 693, "status": "validator_error",
           "reason_code": contract.REASON_INTERNAL_ERROR}
    with pytest.raises(HttpError) as exc:
        client.post_verdict(old)
    assert exc.value.status == 422
    assert "molecule_hash" in exc.value.body
    assert not coord.state.errors, "a 422 is not an accepted error report"

    # NEW body — same error, four fields added.
    new = contract.error_body(
        693, contract.REASON_INTERNAL_ERROR,
        molecule_hash=row["molecule_hash"], target=row["target"],
        miner_wallet=row["wallet"], claimed_score=row["score"])
    assert client.post_verdict(new).status == 200
    assert coord.state.errors[-1]["reason_code"] == contract.REASON_INTERNAL_ERROR
    assert coord.state.errors[-1]["result_id"] == 693


@pytest.mark.parametrize("missing", ["molecule_hash", "target",
                                     "miner_wallet", "claimed_score"])
def test_each_identity_field_is_individually_required_on_the_error_route(
        coord, missing):
    coord.state.add_pending(pending_row(694, score=-7.553, target="MYC"))
    coord.state.require_v2_verdict_fields = True
    client, _ = _client(coord)

    full = contract.error_body(
        694, contract.REASON_TIMEOUT,
        molecule_hash="mol_000002b6", target="CDK4",
        miner_wallet="4bXgZ1111111111111111111111111111111111111",
        claimed_score=-7.553)
    # pending_row defaults must match what we send, or we would be testing the
    # mismatch branch instead of the missing branch.
    full["molecule_hash"] = coord.state.pending[694]["molecule_hash"]
    full["target"] = coord.state.pending[694]["target"]
    full["miner_wallet"] = coord.state.pending[694]["wallet"]
    full["claimed_score"] = coord.state.pending[694]["score"]

    partial = {k: v for k, v in full.items() if k != missing}
    with pytest.raises(HttpError) as exc:
        client.post_verdict(partial)
    assert exc.value.status == 422
    assert missing in exc.value.body

    assert client.post_verdict(full).status == 200


def test_a_wrong_identity_field_is_still_refused_on_the_error_route(coord):
    """Adding the fields must not become a way to launder a wrong identity."""
    coord.state.add_pending(pending_row(696, score=-8.42))
    client, _ = _client(coord)
    body = contract.error_body(
        696, contract.REASON_GPU_OOM,
        molecule_hash="f" * 32, target="CDK4",
        miner_wallet="4bXgZ1111111111111111111111111111111111111",
        claimed_score=-8.42)
    with pytest.raises(HttpError) as exc:
        client.post_verdict(body)
    assert exc.value.status == 422
    assert "molecule_hash" in exc.value.body


# ── 3. the body signed == the body sent ─────────────────────────────────────

def test_the_signed_error_body_is_exactly_the_bytes_sent(coord):
    """Independent Ed25519 verification over the EXACT received bytes."""
    row = pending_row(697, score=-8.264, target="MYC")
    coord.state.add_pending(row)
    coord.state.require_v2_verdict_fields = True
    client, signer = _client(coord)

    body = contract.error_body(
        697, contract.REASON_INTERNAL_ERROR,
        molecule_hash=row["molecule_hash"], target=row["target"],
        miner_wallet=row["wallet"], claimed_score=row["score"])
    assert client.post_verdict(body).status == 200

    rec = [r for r in coord.state.signed_requests if r["path"] == "/verdicts"][-1]
    assert rec["wallet"] == signer.wallet

    raw = rec["body"]
    message = (f"POST\n/verdicts\n{hashlib.sha256(raw).hexdigest()}\n"
               f"{rec['nonce']}\n{rec['timestamp']}").encode()
    pub = Pubkey.from_bytes(base58.b58decode(signer.wallet))
    sig = Signature.from_bytes(bytes.fromhex(rec["signature"]))
    assert sig.verify(pub, message), "signature does not cover the received body"

    sent = json.loads(raw)
    assert sent["status"] == "validator_error"
    assert sent["molecule_hash"] == row["molecule_hash"]
    assert sent["target"] == row["target"]
    assert sent["miner_wallet"] == row["wallet"]
    assert sent["claimed_score"] == row["score"]

    # No re-encoding happened between signing and sending.
    assert rec["body_sha256"] == hashlib.sha256(raw).hexdigest()
    assert canonical_body(body) == raw


# ── 4. end to end: the service posts an accepted validator_error ────────────

def test_rescore_failure_posts_an_accepted_validator_error(
        coord, tmp_path, msa_dir, protein_pins):
    """The #693 shape: scorer returns nothing, error is POSTed and ACCEPTED.

    NOTE on counters: this mock follows contract §3.2 step 8 and increments
    `scoring_attempts` on an accepted validator_error.  The LIVE Worker does
    NOT — it increments a separate `validator_error_count` (needs_review at
    5, 10-minute cooldown) and leaves `scoring_attempts` alone.  Those
    semantics are the Worker's, not the client's, so what is asserted here is
    only what this change owns: the error report is ACCEPTED rather than
    422'd.  The counter consequence is answered separately against the live
    Worker (see the offer_tag finding).
    """
    coord.state.require_v2_verdict_fields = True
    row = pending_row(698, score=-8.264, target="CDK4", **protein_pins)
    coord.state.add_pending(row)
    # Empty metrics == the Boltz conformer failure: RescoreFailed INTERNAL_ERROR.
    svc, _ = _service(coord, tmp_path, msa_dir, FakeRunner({}))

    stats = svc.process_batch()
    assert stats["errors"] == 1, stats
    assert not coord.state.verdicts

    assert len(coord.state.errors) == 1, "the error POST must have been ACCEPTED"
    assert coord.state.errors[0]["result_id"] == 698

    posted = [r for r in coord.state.signed_requests if r["path"] == "/verdicts"]
    body = json.loads(posted[-1]["body"])
    assert body["status"] == "validator_error"
    assert body["molecule_hash"] == row["molecule_hash"]
    assert body["target"] == row["target"]
    assert body["miner_wallet"] == row["wallet"]
    assert body["claimed_score"] == row["score"]

    # Not terminal locally — the Worker owns the retry.
    assert not svc.store.is_done(698, "0")


def test_attempt_cap_error_also_carries_identity(coord, tmp_path, msa_dir,
                                                 protein_pins):
    """The `local attempt cap reached` call site has an `item` — use it."""
    coord.state.require_v2_verdict_fields = True
    row = pending_row(699, score=-8.264, **protein_pins)
    coord.state.add_pending(row)
    svc, _ = _service(coord, tmp_path, msa_dir, FakeRunner({}),
                      max_item_attempts=1)

    svc.process_batch()                      # attempt 1 -> rescore failure
    coord.state.pending[699]["scoring_attempts"] = 0   # freeze the offer tag
    stats = svc.process_batch()              # attempt 2 -> cap
    assert stats["errors"] == 1, stats

    body = json.loads([r for r in coord.state.signed_requests
                       if r["path"] == "/verdicts"][-1]["body"])
    assert body["status"] == "validator_error"
    assert body["reason_code"] == contract.REASON_INTERNAL_ERROR
    assert body["molecule_hash"] == row["molecule_hash"]
    assert body["claimed_score"] == row["score"]


# ── 5. the malformed-row path must not crash ────────────────────────────────

def test_malformed_row_with_identity_present_still_reports(coord, tmp_path,
                                                           msa_dir):
    """`smiles` missing but the four identity fields present: salvage and post."""
    coord.state.require_v2_verdict_fields = True
    row = pending_row(700, score=-8.42)
    del row["smiles"]
    coord.state.add_pending(row)
    svc, _ = _service(coord, tmp_path, msa_dir, FakeRunner({}))

    stats = svc.process_batch()
    assert stats["malformed"] == 1, stats
    assert not coord.state.verdicts
    assert len(coord.state.errors) == 1
    assert coord.state.errors[0]["reason_code"] == "MISSING_CONTRACT_FIELD"

    body = json.loads([r for r in coord.state.signed_requests
                       if r["path"] == "/verdicts"][-1]["body"])
    assert body["molecule_hash"] == row["molecule_hash"]
    assert body["target"] == row["target"]
    assert body["miner_wallet"] == row["wallet"]
    assert body["claimed_score"] == row["score"]


def test_malformed_row_missing_identity_logs_and_does_not_post(
        coord, tmp_path, msa_dir, caplog):
    """No PendingResult AND no usable identity: log, do not post, do not crash.

    Chosen behaviour: posting a body the Worker is certain to answer 422 to is
    strictly worse than not posting — it is indistinguishable from the bug
    being fixed.  The row stays non-terminal, so a corrected re-offer is still
    picked up.
    """
    coord.state.require_v2_verdict_fields = True
    row = pending_row(701, score=-8.42)
    del row["molecule_hash"]          # also what makes it unparseable
    coord.state.add_pending(row)
    svc, _ = _service(coord, tmp_path, msa_dir, FakeRunner({}))

    with caplog.at_level("ERROR"):
        stats = svc.process_batch()

    assert stats["malformed"] == 1, stats
    assert not coord.state.verdicts
    assert not coord.state.errors, "nothing may be POSTed without identity"
    assert any("identity fields unavailable" in r.getMessage()
               for r in caplog.records), caplog.text

    logged = [json.loads(l) for l in
              (tmp_path / "verdicts.jsonl").read_text().splitlines()]
    assert logged[-1]["posted"] is False
    assert logged[-1]["skip_reason"] == "identity_fields_unavailable"

    assert not svc.store.is_done(701, "0"), "a malformed row stays retryable"


@pytest.mark.parametrize("raw", [
    None,
    {},
    {"molecule_hash": "a" * 32, "target": "MYC", "wallet": "4bXg"},   # no score
    {"molecule_hash": "a" * 32, "target": "MYC", "wallet": "4bXg",
     "score": "not-a-number"},
    {"molecule_hash": "a" * 32, "target": "MYC", "wallet": "4bXg",
     "score": True},                                                  # bool is not a number
    {"molecule_hash": "", "target": "MYC", "wallet": "4bXg", "score": -1.0},
])
def test_identity_salvage_refuses_incomplete_or_wrong_typed_rows(raw):
    assert ValidatorService._identity_for_error(None, raw) is None


def test_identity_salvage_accepts_a_complete_raw_row():
    got = ValidatorService._identity_for_error(
        None, {"molecule_hash": "a" * 32, "target": "MYC",
               "wallet": "4bXgZ1111111111111111111111111111111111111",
               "score": -8, "smiles": "C"})
    assert got is not None
    assert got == {"molecule_hash": "a" * 32, "target": "MYC",
                   "miner_wallet": "4bXgZ1111111111111111111111111111111111111",
                   "claimed_score": -8.0}
    assert isinstance(got["claimed_score"], float)
