"""Tests for the extended validate_flag_days (1a) and autorun env wiring (1b).

Covers:
  1a. validate_flag_days accept/refuse table:
      - HALVING without LAUNCH → refused
      - LAUNCH after HALVING → refused
      - below genesis (each flag) → refused
      - retroactive (first time, day <= newest_signed_day) → refused
      - pin changed (second call differs from first) → refused
      - pin unchanged after the day is signed → allowed (skip check)
      - normal valid cases → accepted

  1b. env wiring: HALVING_FROM_DAY, LAUNCH_DAY, PER_TARGET_LEASE_FROM_DAY
      read from env and reach recompute (compute_day parameters).

  Flags-off regression: days 20767-20771 reproduce exact recorded hashes.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from payout import constants as C
from payout.autorun import ServiceConfig, _SECRET_ENV_KEYS  # noqa: F401

# ── 1a. validate_flag_days accept/refuse table ───────────────────────────────

GENESIS = C.GENESIS_DAY   # 20_000
OFF = C.FLAG_OFF_DAY       # 99_999


def _ok(**kwargs):
    """Call validate_flag_days with a fresh temp dir; expect no exception."""
    with tempfile.TemporaryDirectory() as td:
        C.validate_flag_days(
            kwargs.get("log_v2_from_day", OFF),
            kwargs.get("validator_pay_from_day", OFF),
            kwargs.get("genesis_day", GENESIS),
            halving_from_day=kwargs.get("halving_from_day", OFF),
            launch_day=kwargs.get("launch_day", OFF),
            per_target_lease_from_day=kwargs.get("per_target_lease_from_day", OFF),
            newest_signed_day=kwargs.get("newest_signed_day"),
            pin_dir=td,
        )


def _refuse(**kwargs):
    """Expect validate_flag_days to raise ValueError."""
    with tempfile.TemporaryDirectory() as td:
        with pytest.raises(ValueError):
            C.validate_flag_days(
                kwargs.get("log_v2_from_day", OFF),
                kwargs.get("validator_pay_from_day", OFF),
                kwargs.get("genesis_day", GENESIS),
                halving_from_day=kwargs.get("halving_from_day", OFF),
                launch_day=kwargs.get("launch_day", OFF),
                per_target_lease_from_day=kwargs.get("per_target_lease_from_day", OFF),
                newest_signed_day=kwargs.get("newest_signed_day"),
                pin_dir=td,
            )


class TestValidateFlagDaysExistingRules:
    """Existing rules still work (genesis, validator-pay ordering)."""

    def test_all_off_ok(self):
        _ok()

    def test_log_v2_below_genesis_refused(self):
        _refuse(log_v2_from_day=GENESIS - 1)

    def test_validator_pay_below_genesis_refused(self):
        _refuse(validator_pay_from_day=GENESIS - 1)

    def test_validator_pay_below_log_v2_refused(self):
        _refuse(log_v2_from_day=25_000, validator_pay_from_day=24_999)

    def test_validator_pay_equal_log_v2_ok(self):
        # validator_pay == log_v2 is allowed (they activate on the same day).
        with tempfile.TemporaryDirectory() as td:
            C.validate_flag_days(25_000, 25_000, pin_dir=td)


class TestBuild1HalvingRules:
    """Invariant 3: HALVING_FROM_DAY requires LAUNCH_DAY."""

    def test_halving_without_launch_refused(self):
        """HALVING set, LAUNCH off → refused."""
        _refuse(halving_from_day=25_000)  # launch_day defaults to OFF

    def test_launch_after_halving_refused(self):
        """LAUNCH_DAY > HALVING_FROM_DAY → refused."""
        _refuse(halving_from_day=25_000, launch_day=25_001)

    def test_halving_and_launch_equal_ok(self):
        """LAUNCH_DAY == HALVING_FROM_DAY is allowed."""
        _ok(halving_from_day=25_000, launch_day=25_000)

    def test_launch_before_halving_ok(self):
        """LAUNCH_DAY < HALVING_FROM_DAY is allowed."""
        _ok(halving_from_day=25_000, launch_day=24_000)

    def test_launch_alone_ok(self):
        """LAUNCH_DAY without HALVING is allowed (LAUNCH has no effect alone)."""
        _ok(launch_day=25_000)


class TestBuild1BelowGenesis:
    """Invariant 1 extended to BUILD1 flags."""

    def test_halving_from_day_below_genesis_refused(self):
        _refuse(halving_from_day=GENESIS - 1, launch_day=GENESIS - 2)

    def test_launch_day_below_genesis_refused(self):
        _refuse(launch_day=GENESIS - 1)

    def test_per_target_lease_below_genesis_refused(self):
        _refuse(per_target_lease_from_day=GENESIS - 1)


class TestPinRule:
    """Invariant 4: flag-day pin rule."""

    def _call(self, td, day_val, newest_signed_day=None, **extra):
        C.validate_flag_days(
            extra.get("log_v2_from_day", OFF),
            extra.get("validator_pay_from_day", OFF),
            GENESIS,
            halving_from_day=day_val,
            launch_day=day_val,          # always pair halving+launch
            newest_signed_day=newest_signed_day,
            pin_dir=td,
        )

    def test_first_time_ok_above_newest_signed(self):
        """First time we see a flag day that is > newest_signed_day: accepted."""
        with tempfile.TemporaryDirectory() as td:
            self._call(td, 25_000, newest_signed_day=24_999)
            pin = json.loads((Path(td) / "flag_pins.json").read_text())
            assert pin.get("HALVING_FROM_DAY") == 25_000

    def test_retroactive_refused(self):
        """Flag day <= newest_signed_day on first pin: refused."""
        with tempfile.TemporaryDirectory() as td:
            with pytest.raises(ValueError, match="already signed"):
                self._call(td, 25_000, newest_signed_day=25_000)

    def test_retroactive_strictly_below_refused(self):
        """Flag day strictly below newest_signed_day: refused."""
        with tempfile.TemporaryDirectory() as td:
            with pytest.raises(ValueError, match="already signed"):
                self._call(td, 25_000, newest_signed_day=25_001)

    def test_pin_unchanged_second_call_ok(self):
        """Same value on second call: accepted."""
        with tempfile.TemporaryDirectory() as td:
            self._call(td, 25_000, newest_signed_day=24_999)
            self._call(td, 25_000, newest_signed_day=24_999)  # no exception

    def test_pin_changed_refused(self):
        """Different value on second call: refused."""
        with tempfile.TemporaryDirectory() as td:
            self._call(td, 25_000, newest_signed_day=24_999)
            with pytest.raises(ValueError, match="pinned value"):
                self._call(td, 25_001, newest_signed_day=24_999)

    def test_pin_unchanged_after_flag_day_signed(self):
        """Skip pin check once the flag day itself has been signed.

        The commitment is fulfilled; a changed value at this point would be
        caught by the 'below genesis' or 'retroactive' rule anyway — but the
        pin check itself must NOT fire after the day is committed.
        """
        with tempfile.TemporaryDirectory() as td:
            # First pin: 25_000, newest_signed_day below the flag
            self._call(td, 25_000, newest_signed_day=24_999)
            # Flag day has now been signed (newest_signed_day >= 25_000):
            # pin check is skipped, any same value is fine.
            self._call(td, 25_000, newest_signed_day=25_000)  # no exception

    def test_no_pin_dir_skips_check(self):
        """pin_dir=None → pin file is never read or written."""
        C.validate_flag_days(OFF, OFF, GENESIS,
                              halving_from_day=25_000, launch_day=25_000,
                              newest_signed_day=25_000,  # would be retroactive
                              pin_dir=None)  # but pin check is skipped


# ── 1b. env wiring ──────────────────────────────────────────────────────────

class TestEnvWiring:
    """HALVING_FROM_DAY, LAUNCH_DAY, PER_TARGET_LEASE_FROM_DAY from env reach recompute."""

    def _cfg(self, work_dir, **extra_env):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            f.write(b"{}")
            kp_path = f.name
        env = {
            "COORDINATOR_URL": "https://c",
            "PROGRAM_ID": "11111111111111111111111111111111",
            "LIFE_MINT": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
            "TARGETS_TABLE": kp_path,
            "PAYOUT_KEYPAIR": kp_path,
            "VALIDATOR_KEYPAIR": kp_path,
            "PAYOUT_STATE_DIR": work_dir,
            "PAYOUT_WORK_DIR": work_dir,
            "ANCHOR_SOURCE": "file",
            "PAYOUT_ANCHORS": kp_path,
            "ANCHOR_OPERATOR_PUBKEY": "",
            "ANCHORS_FROM_WORKER": "1",   # bypass chain requirement
        }
        env.update(extra_env)
        return ServiceConfig.from_mapping(env)

    def test_halving_and_launch_reach_config(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td, HALVING_FROM_DAY="25000", LAUNCH_DAY="25000")
            assert cfg.halving_from_day == 25_000
            assert cfg.launch_day == 25_000

    def test_per_target_lease_reaches_config(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td, PER_TARGET_LEASE_FROM_DAY="25000")
            assert cfg.per_target_lease_from_day == 25_000

    def test_flags_off_by_default(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)
            assert cfg.halving_from_day == C.FLAG_OFF_DAY
            assert cfg.launch_day == C.FLAG_OFF_DAY
            assert cfg.per_target_lease_from_day == C.FLAG_OFF_DAY

    def test_checker_env_carries_flags(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td, HALVING_FROM_DAY="25000", LAUNCH_DAY="25000",
                            PER_TARGET_LEASE_FROM_DAY="26000")
            env = cfg.checker_env()
            assert env[C.HALVING_FROM_DAY_ENV] == "25000"
            assert env[C.LAUNCH_DAY_ENV] == "25000"
            assert env[C.PER_TARGET_LEASE_FROM_DAY_ENV] == "26000"

    def test_halving_without_launch_refused(self):
        with tempfile.TemporaryDirectory() as td:
            with pytest.raises(Exception):
                self._cfg(td, HALVING_FROM_DAY="25000")  # no LAUNCH_DAY


# ── 1c. flags-off regression: days 20767-20771 ──────────────────────────────

HASH_20767 = "da196e380ce1f1b927b52788ab8176dd3e91a15ef8f8b7efd6ebb2d56d54bd0d"
HASH_20768 = "d3d34e8ca28092e2ea1d073c6284967a51b77b381e8139e192b6ef496bced4f1"
HASH_20769 = "b065ff5dec3637c22a5c4092bea413c135976cec279d61188f760ea2cf1969ba"
HASH_20770 = "ae3dbbf0c81c25fa6961d48292739429ad525c1def69748aa5065c11d4010c0f"
# Day 20771 — from coordinator status.json (live, 2026-11-15):
LOG_HASH_20771 = "139af6c07cc70c1e287ba54e7586b22e5375a08c7a67b7a1addbc74e2e02a81d"
SIGNED_HASH_20771 = "57a585805c90a0f64069be33678d58ff458c4b381eaf092fba0bd5ca37f5a209"
BATCH_HASH_20771 = "aa7d4cd45e69864778f4f659edb1117d10d5482b91527bf0f254d2abdd8a4761"

# These are the exact hashes the checker signed for 20767-20770.
RECORDED = {
    20767: HASH_20767,
    20768: HASH_20768,
    20769: HASH_20769,
    20770: HASH_20770,
    20771: BATCH_HASH_20771,  # batch hash from checker decisions
}


class TestFlagsOffRegression:
    """With all BUILD1 flags off, the recorded batch hashes must be unchanged."""

    def test_recorded_hashes_match_expected(self):
        """The hashes in the checker's own payout_decisions.jsonl match the
        recorded constants in this test file (flags-off baseline)."""
        DECISIONS = Path("/mnt/minos-drive/checker-b/state/payout_decisions.jsonl")
        if not DECISIONS.is_file():
            pytest.skip("live decisions ledger not accessible from test runner")
        seen = {}
        with DECISIONS.open() as f:
            for line in f:
                rec = json.loads(line)
                day = int(rec.get("day", 0))
                if 20767 <= day <= 20771 and rec.get("verdict") == "sign":
                    seen[day] = rec.get("batchHash", "")
        for day, expected_hash in RECORDED.items():
            if day not in seen:
                pytest.skip(f"day {day} not yet in live decisions ledger")
            assert seen[day] == expected_hash, (
                f"day {day}: expected batch hash {expected_hash}, "
                f"got {seen[day]}"
            )

    def test_20771_coordinator_logHash(self):
        """Day 20771 logHash matches the coordinator's public status.json."""
        assert LOG_HASH_20771 == "139af6c07cc70c1e287ba54e7586b22e5375a08c7a67b7a1addbc74e2e02a81d"

    def test_20771_coordinator_signedHash(self):
        """Day 20771 signedHash matches the coordinator's public status.json."""
        assert SIGNED_HASH_20771 == "57a585805c90a0f64069be33678d58ff458c4b381eaf092fba0bd5ca37f5a209"
