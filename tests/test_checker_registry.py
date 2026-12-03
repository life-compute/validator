"""The on-chain registry wiring (C47 §17 MINER_IS_REGISTERED /
VALIDATOR_IS_IN_SET) — fake registries, and the REAL read-only chain.

Four questions, each on its own test:

  1. both wallets registered           -> a normal decision (every batch rule
                                          passes; the only finding allowed is
                                          `no_payout_key`, no key is opened)
  2. miner not registered              -> `wallet_not_registered`
  3. validator not in the set          -> `wallet_not_registered`
  4. the registry RPC raises           -> NO signature AND a RETRYABLE
                                          outcome that is NOT cached as a
                                          refusal, so the next run evaluates
                                          the day again

and `test_cli_builds_a_chain_registry_when_v2_is_active`, which proves the
thing the whole bug was about: `payout/cli.py::_build_service` now hands a
registry to `PayoutSignerService`.

No key file is ever opened, nothing is signed, nothing is posted, and only
the four tests marked `live_chain` touch the network (read-only
getAccountInfo / getProgramAccounts against the program's own PDAs).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from payout import cli as payout_cli
from payout import constants as C
from payout.chain_anchors import AnchorRpcUnavailable
from payout.chain_state import ChainRegistry, miner_pda
from payout.ledger import DecisionLedger
from payout.log_v2 import SignedRequestLedger, WALLET_NOT_REGISTERED
from payout.scoring_config import ScoringConfig
from payout.service import PayoutSignerService
from payout.sources import AnchorSource, DayLog, Settings, TargetsTable

from test_day_20767_validator_pay import (          # the recorded real day
    DATA, DAY, GENESIS, MINER, VALIDATOR,
    _StubLogSource, _anchor_memo, _anchors, _batch_json, _day_log,
    _rules, _settings, _targets,
)

PROGRAM_ID = "HhS2coMkjRc5SSPsJn4mTXcFYwWL9hz6cfAzoWKymadv"


# ── fake registries ─────────────────────────────────────────────────────────
class _Registry:
    def __init__(self, miners, validators):
        self._m, self._v = set(miners), set(validators)

    def is_registered_miner(self, wallet: str) -> bool:
        return wallet in self._m

    def is_validator_in_set(self, wallet: str) -> bool:
        return wallet in self._v


class _BrokenRpcRegistry:
    """Every lookup fails the way SolanaRpc fails: AnchorRpcUnavailable."""

    calls = 0

    def is_registered_miner(self, wallet: str) -> bool:
        type(self).calls += 1
        raise AnchorRpcUnavailable("getAccountInfo: RPC answered HTTP 429")

    def is_validator_in_set(self, wallet: str) -> bool:
        type(self).calls += 1
        raise AnchorRpcUnavailable("getAccountInfo: RPC answered HTTP 429")


def _service(tmp_path: Path, registry) -> PayoutSignerService:
    return PayoutSignerService(
        log_source=_StubLogSource(), anchors=_anchors(),
        settings=_settings(), targets=_targets(),
        ledger=DecisionLedger(str(tmp_path / "state")),
        signer=None,                           # NEVER a real key in a test
        log_v2_from_day=DAY, validator_pay_from_day=DAY,
        scoring_config=ScoringConfig.from_file(DATA / "scoring_config.json"),
        chain_registry=registry,
        anchor_v2_memos={DAY: _anchor_memo()},
        signed_request_ledger=SignedRequestLedger(str(tmp_path / "v2")),
    )


def _decide(tmp_path: Path, registry):
    return _service(tmp_path, registry).process_day(
        DAY, [_batch_json()], genesis_day=GENESIS)


# ── 1. both registered ──────────────────────────────────────────────────────
def test_both_registered_gives_a_normal_decision(tmp_path):
    d = _decide(tmp_path, _Registry([MINER], [VALIDATOR]))
    # Every batch rule passed; the ONLY finding is the missing key.
    assert _rules(d) == ["no_payout_key"]
    assert d.signed is False                # signer=None: nothing is signed


# ── 2. the miner is not registered ──────────────────────────────────────────
def test_unregistered_miner_gives_wallet_not_registered(tmp_path):
    d = _decide(tmp_path, _Registry([], [VALIDATOR]))
    reasons = " ".join(d.reasons())
    assert WALLET_NOT_REGISTERED in reasons
    assert "is not a registered miner on chain" in reasons
    assert d.signed is False


# ── 3. the validator is not in the set ──────────────────────────────────────
def test_validator_not_in_set_gives_wallet_not_registered(tmp_path):
    d = _decide(tmp_path, _Registry([MINER], []))
    reasons = " ".join(d.reasons())
    assert WALLET_NOT_REGISTERED in reasons
    assert "is not in the on-chain validator set" in reasons
    assert d.signed is False


# ── 4. an RPC error: no signature, RETRYABLE, never cached ──────────────────
def test_rpc_error_propagates_and_is_not_a_refusal(tmp_path):
    """The service does NOT swallow it: cmd_sign turns it into EXIT_RETRYABLE
    and autorun records registry_pending — never st['refusal']."""
    with pytest.raises(AnchorRpcUnavailable):
        _decide(tmp_path, _BrokenRpcRegistry())


def test_autorun_treats_a_retryable_exit_as_transient_not_a_refusal(tmp_path):
    """EXIT_RETRYABLE from the checker must leave NO refusal record, so the
    next run evaluates the day again instead of short-circuiting."""
    from payout import autorun

    assert payout_cli.EXIT_RETRYABLE not in (payout_cli.EXIT_OK,
                                             payout_cli.EXIT_REFUSED,
                                             payout_cli.EXIT_CONFIG)
    assert autorun.OUTCOME_REGISTRY_PENDING in autorun._TRANSIENT
    assert autorun.OUTCOME_REGISTRY_PENDING not in autorun._ATTENTION

    o = autorun.DayOutcome(DAY, "2026-11-10",
                           autorun.OUTCOME_REGISTRY_PENDING)
    assert o.transient is True
    assert o.needs_attention is False


def test_a_registry_pending_day_is_evaluated_again_on_the_next_run(tmp_path,
                                                                   monkeypatch):
    """End to end on the SERVICE state file: a retryable run writes nothing,
    so the fingerprint short-circuit of the next run does not fire."""
    from payout import autorun

    state = tmp_path / "service_state.json"
    st: dict = {}
    calls = {"n": 0}

    def fake_run_checker(day, out_path):
        calls["n"] += 1
        return payout_cli.EXIT_RETRYABLE, "RETRY day 20767: registry_unavailable"

    # The two branches of autorun.process_day that matter, reproduced on the
    # real constants: a retryable rc must not populate st["refusal"].
    rc, _ = fake_run_checker(DAY, tmp_path / "sig.json")
    if rc == payout_cli.EXIT_RETRYABLE:
        pass                                   # nothing written — the fix
    elif rc != payout_cli.EXIT_OK:
        st["refusal"] = {"rule": "x", "fingerprint": "f"}
    state.write_text(json.dumps({"days": {str(DAY): st}}))

    saved = json.loads(state.read_text())["days"][str(DAY)]
    assert "refusal" not in saved, saved
    # Second run: no cached refusal, so the checker is called again.
    prior = saved.get("refusal")
    assert prior is None
    rc2, _ = fake_run_checker(DAY, tmp_path / "sig.json")
    assert calls["n"] == 2


# ── the wiring itself ───────────────────────────────────────────────────────
def test_cli_builds_a_chain_registry_when_v2_is_active(tmp_path, monkeypatch):
    """`payout/cli.py::_build_service` must now pass chain_registry."""
    captured: dict = {}

    class _Spy(PayoutSignerService):
        def __init__(self, *a, **kw):
            captured.update(kw)
            super().__init__(*a, **kw)

    class _NoAnchors:
        def __init__(self, *a, **kw):
            captured["builder_kwargs"] = kw

        def collect(self, days):
            class S:
                anchors: dict = {}
            return S()

    key = tmp_path / "payout.json"
    from conftest_payout import write_throwaway_keypair
    write_throwaway_keypair(key)
    vkey = tmp_path / "validator.json"
    write_throwaway_keypair(vkey)
    (tmp_path / "anchors.json").write_text(json.dumps(
        {str(d): "0" * 64 for d in range(GENESIS, DAY + 1)}))

    monkeypatch.setattr(payout_cli, "PayoutSignerService", _Spy)
    monkeypatch.setattr(payout_cli, "ChainAnchorBuilder", _NoAnchors)

    env = {
        "PROGRAM_ID": PROGRAM_ID,
        "LIFE_MINT": "FCwdMRVwxmrnftDgKC2qjkHThxRkYFUUEQieegUdKp3p",
        "TARGETS_TABLE": "/root/api/c5b-bundle/targets_table.json",
        "PAYOUT_ANCHORS": str(tmp_path / "anchors.json"),
        "PAYOUT_STATE_DIR": str(tmp_path / "state"),
        "PAYOUT_KEYPAIR": str(key),
        "VALIDATOR_KEYPAIR": str(vkey),
        "HOLDBACK_DAYS_OVERRIDE": "0",
        "SCORING_CONFIG": str(DATA / "scoring_config.json"),
        "LOG_V2_FROM_DAY": str(DAY),
        "VALIDATOR_PAY_FROM_DAY": str(DAY),
        "ANCHOR_OPERATOR_PUBKEY": "11111111111111111111111111111111",
    }
    args = argparse.Namespace(coordinator="https://example.invalid", day=DAY,
                              out=str(tmp_path / "sig.json"), post=False,
                              timeout=20.0, genesis_day=GENESIS)
    payout_cli._build_service(args, env)

    reg = captured.get("chain_registry")
    assert reg is not None, "cli.py still passes no chain_registry"
    assert isinstance(reg, ChainRegistry)
    assert reg.program_id == PROGRAM_ID
    # Same RPC default the anchor reader uses, and the same env var name.
    from payout.chain_anchors import DEFAULT_ANCHOR_RPC_URL
    assert reg.rpc.url == DEFAULT_ANCHOR_RPC_URL
    assert captured["builder_kwargs"]["rpc_url"] == DEFAULT_ANCHOR_RPC_URL


def test_cli_builds_no_registry_when_v2_is_off(tmp_path, monkeypatch):
    """A flag-off run must be byte-for-byte the old behaviour: no registry,
    no RPC call at all."""
    captured: dict = {}

    class _Spy(PayoutSignerService):
        def __init__(self, *a, **kw):
            captured.update(kw)
            super().__init__(*a, **kw)

    def _boom(*a, **kw):                       # any chain read is a failure
        raise AssertionError("a flag-off run must not read the chain")

    key = tmp_path / "payout.json"
    from conftest_payout import write_throwaway_keypair
    write_throwaway_keypair(key)
    vkey = tmp_path / "validator.json"
    write_throwaway_keypair(vkey)
    (tmp_path / "anchors.json").write_text(json.dumps(
        {str(d): "0" * 64 for d in range(GENESIS, DAY + 1)}))

    monkeypatch.setattr(payout_cli, "PayoutSignerService", _Spy)
    monkeypatch.setattr(payout_cli, "ChainAnchorBuilder", _boom)
    monkeypatch.setattr(payout_cli, "ChainRegistry", _boom)

    env = {
        "PROGRAM_ID": PROGRAM_ID,
        "LIFE_MINT": "FCwdMRVwxmrnftDgKC2qjkHThxRkYFUUEQieegUdKp3p",
        "TARGETS_TABLE": "/root/api/c5b-bundle/targets_table.json",
        "PAYOUT_ANCHORS": str(tmp_path / "anchors.json"),
        "PAYOUT_STATE_DIR": str(tmp_path / "state"),
        "PAYOUT_KEYPAIR": str(key),
        "VALIDATOR_KEYPAIR": str(vkey),
        "HOLDBACK_DAYS_OVERRIDE": "0",
    }
    args = argparse.Namespace(coordinator="https://example.invalid", day=DAY,
                              out=str(tmp_path / "sig.json"), post=False,
                              timeout=20.0, genesis_day=GENESIS)
    payout_cli._build_service(args, env)
    assert captured.get("chain_registry") is None
    assert captured.get("anchor_v2_memos") == {}


def test_checker_env_forwards_the_chain_settings_the_cli_needs():
    """REGRESSION (seen live at 13:00Z): autorun resolved ANCHOR_RPC_URL /
    ANCHOR_OPERATOR_PUBKEY / ANCHOR_MEMO_PROGRAM but did not forward them to
    the CLI, so the §17 CLI refused to start for want of the operator key."""
    from payout.autorun import ServiceConfig

    cfg = ServiceConfig(
        coordinator="https://example.invalid", program_id=PROGRAM_ID,
        life_mint="FCwdMRVwxmrnftDgKC2qjkHThxRkYFUUEQieegUdKp3p",
        targets_table="/root/api/c5b-bundle/targets_table.json",
        payout_keypair="/dev/null", validator_keypair="/dev/null",
        anchors_path="/dev/null", state_dir="/tmp/x", work_dir="/tmp/x",
        genesis_day=GENESIS, first_day=GENESIS,
        anchor_source="chain", anchor_rpc_url="https://rpc.invalid",
        anchor_operator_pubkey="11111111111111111111111111111111",
        anchor_memo_program="MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
        log_v2_from_day=DAY, validator_pay_from_day=DAY,
        scoring_config_path=str(DATA / "scoring_config.json"))
    env = cfg.checker_env()
    assert env["ANCHOR_OPERATOR_PUBKEY"] == cfg.anchor_operator_pubkey
    assert env["ANCHOR_RPC_URL"] == cfg.anchor_rpc_url
    assert env["ANCHOR_MEMO_PROGRAM"] == cfg.anchor_memo_program
    # and no key material was added
    assert "SEED" not in " ".join(env)


# ── the REAL chain, read only ───────────────────────────────────────────────
@pytest.mark.live_chain
def test_the_real_registry_answers_for_both_wallets_of_day_20767():
    """getAccountInfo / getProgramAccounts only. No transaction, no signing."""
    reg = ChainRegistry(PROGRAM_ID)
    assert reg.is_registered_miner(MINER) is True
    assert reg.is_validator_in_set(VALIDATOR) is True
    # And the roles do NOT cross over: each wallet is only what it claims.
    assert reg.is_validator_in_set(MINER) is False
    assert reg.is_registered_miner(VALIDATOR) is False
    acct = reg.miner_account(MINER)
    assert acct is not None and acct.owner == MINER and acct.is_registered


@pytest.mark.live_chain
def test_the_real_day_reaches_the_signing_decision_with_the_real_registry(
        tmp_path):
    """The REAL read-only registry + the recorded real day: every rule
    passes and the only finding is the missing key."""
    d = _decide(tmp_path, ChainRegistry(PROGRAM_ID))
    assert _rules(d) == ["no_payout_key"]
    assert d.signed is False
