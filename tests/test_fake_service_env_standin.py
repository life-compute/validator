"""Stand-in copy of test_real_service_env_is_mode_600_and_complete.

Points at /mnt/minos-drive/scratch/guard/fake-payout-work/service.env
instead of /root/payout-work/service.env.  Values are clearly fake.

Proves:
  1. load_env_file + ServiceConfig.from_mapping work correctly on the fake env.
  2. No flag_pins.json appears in fake-payout-work (the autouse fixture redirects it).
"""
from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from payout import constants as C  # noqa: E402
from payout.autorun import ServiceConfig, load_env_file  # noqa: E402

FAKE_DIR = Path("/mnt/minos-drive/scratch/guard/fake-payout-work")
FAKE_ENV = FAKE_DIR / "service.env"


def test_fake_service_env_is_mode_600_and_complete():
    """The fake stand-in must be treated exactly like the real one would be."""
    if not FAKE_ENV.is_file():
        pytest.skip("fake service.env not present")

    mode = stat.S_IMODE(FAKE_ENV.stat().st_mode)
    assert mode == 0o600, f"{FAKE_ENV} is mode {mode:04o}"

    env = load_env_file(FAKE_ENV)
    for key in ("PROGRAM_ID", "LIFE_MINT", "TARGETS_TABLE", "PAYOUT_KEYPAIR",
                "VALIDATOR_KEYPAIR", "HOLDBACK_DAYS_OVERRIDE",
                "COORDINATOR_URL"):
        assert env.get(key), f"{key} missing from {FAKE_ENV}"

    # a path, never an inline key
    assert env["PAYOUT_KEYPAIR"].startswith("/")

    # ServiceConfig.from_mapping calls validate_flag_days(pin_dir=work_dir)
    # where work_dir = PAYOUT_WORK_DIR from the env = FAKE_DIR.
    # The autouse fixture must have redirected any pin write away from FAKE_DIR.
    cfg = ServiceConfig.from_mapping(env)
    assert "payoutKeypairPath" in cfg.redacted()
    assert C.is_devnet_program_id(cfg.program_id), \
        "the fake program id must be a devnet id for ANCHOR_SOURCE=worker"

    # KEY ASSERTION: flag_pins.json must NOT appear in fake-payout-work.
    pin_in_fake = FAKE_DIR / "flag_pins.json"
    assert not pin_in_fake.exists(), (
        f"flag_pins.json was written to {FAKE_DIR} despite the fixture — "
        "isolation is broken"
    )
