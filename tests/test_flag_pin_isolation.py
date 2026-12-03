"""Permanent isolation proof for flag_pins.json.

This test proves that the autouse _isolate_payout_work_dir fixture in
conftest.py correctly redirects flag_pins.json away from any real directory,
including a directory that does not exist and therefore cannot be legitimately
written to in production.

The test calls validate_flag_days with:
  - pin_dir=/nonexistent-guard-dir/payout-work  (a path that should never exist)
  - an ACTIVE flag  (< FLAG_OFF_DAY)

It then asserts:
  1. validate_flag_days did not raise.
  2. No file was created at /nonexistent-guard-dir/payout-work.
  3. flag_pins.json landed somewhere inside pytest's tmp_path tree (the redirect).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from payout import constants as C  # noqa: E402

# A directory path that must never exist on any host this suite runs on.
_NONEXISTENT_PIN_DIR = Path("/nonexistent-guard-dir/payout-work")


def test_validate_flag_days_redirects_pin_away_from_nonexistent_dir(tmp_path):
    """ACTIVE flag with a non-tmp pin_dir must land in tmp, not in the real dir.

    The autouse _isolate_payout_work_dir fixture (conftest.py) wraps
    validate_flag_days so that any pin_dir that is NOT already under tmp_path
    is substituted with a per-test temp directory.

    Pass an ACTIVE flag (halving_from_day=25_000, launch_day=25_000) so that
    the pin rule (Invariant 4) fires and would write flag_pins.json — this is
    the only path that actually creates the file.
    """
    # Precondition: the decoy directory must not exist.
    assert not _NONEXISTENT_PIN_DIR.exists(), (
        f"{_NONEXISTENT_PIN_DIR} exists on this host — choose a different guard path"
    )

    # This call must not raise and must not create anything outside tmp_path.
    C.validate_flag_days(
        C.FLAG_OFF_DAY,          # log_v2_from_day  = OFF
        C.FLAG_OFF_DAY,          # validator_pay_from_day = OFF
        C.GENESIS_DAY,
        halving_from_day=25_000,
        launch_day=25_000,
        pin_dir=str(_NONEXISTENT_PIN_DIR),  # real path that must NOT be written
    )

    # 1. The real directory was never created.
    assert not _NONEXISTENT_PIN_DIR.exists(), (
        "validate_flag_days wrote into a non-tmp directory despite the fixture"
    )

    # 2. flag_pins.json is NOT in the real (non-existent) location.
    decoy_pin = _NONEXISTENT_PIN_DIR / "flag_pins.json"
    assert not decoy_pin.exists(), (
        "flag_pins.json was created in the non-tmp guard dir"
    )

    # 3. The pin landed somewhere under tmp_path (the fixture's redirect).
    pin_files_in_tmp = list(tmp_path.rglob("flag_pins.json"))
    assert pin_files_in_tmp, (
        "flag_pins.json was not found anywhere under tmp_path — "
        "the fixture did not redirect, or validate_flag_days did not write the pin"
    )
