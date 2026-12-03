"""BUILD1 halving — golden vectors (Python side).

GOLDEN VECTORS shared with test/build1.test.ts (TypeScript).
Same inputs, same raw outputs.  Integer arithmetic only; no floats.

HALVING EXPONENT: k = floor((day - launch_day) / 365), 0 when day < launch_day.
  LAUNCH_DAY = 25_000.
  day=24999 → k=0 | day=25000 → k=0 | day=25364 → k=0
  day=25365 → k=1 | day=25729 → k=1 | day=25730 → k=2

HALVING REWARD: floor(base / 2^k), minimum 1.
  base=900_000 (HARD tier):
    k=0 → 900_000 | k=1 → 450_000 | k=2 → 225_000
  base=252_000 (CRISPR tier):
    k=0 → 252_000 | k=1 → 126_000 | k=2 → 63_000
  edge: base=1, k=1000 → 1 (minimum guard)

EFFECTIVE REWARD (halving active, day >= halving_from_day):
  hit-count taper NOT applied; pay = floor(base / 2^k).

EFFECTIVE REWARD (taper path, day < halving_from_day):
  pay = final_reward(base, hit_count_before) = base * l2_num / 4.
  hit_count_before=0 → l2_num=4 → pay=base.

FLAGS:
  HALVING_FROM_DAY = LAUNCH_DAY = 25_000 to enable halving for all test days.
  PER_TARGET_LEASE_FROM_DAY = 99_999 (off) for halving tests.
  Taper tests: HALVING_FROM_DAY = FLAG_OFF_DAY (99_999).

All vectors match the TypeScript assertions in test/build1.test.ts sections 1 and 3.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Ensure payout package is importable from the checker-src root.
_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import pytest
from payout import constants as C

LAUNCH_DAY = 25_000

# ── 1. halvingExponent golden vectors ───────────────────────────────────────

class TestHalvingExponent:
    """Mirror of TypeScript describe('BUILD1 — halving math (golden vectors)')."""

    def test_before_launch_day_k0(self):
        """day < LAUNCH_DAY → k=0 (clock not yet started)."""
        assert C.halving_exponent(LAUNCH_DAY - 1, LAUNCH_DAY) == 0

    def test_on_launch_day_k0(self):
        """day == LAUNCH_DAY → k=0 (year 0 starts at LAUNCH_DAY)."""
        assert C.halving_exponent(LAUNCH_DAY, LAUNCH_DAY) == 0

    def test_last_day_year0_k0(self):
        """day = LAUNCH_DAY+364 → k = floor(364/365) = 0."""
        assert C.halving_exponent(LAUNCH_DAY + 364, LAUNCH_DAY) == 0

    def test_first_day_year1_k1(self):
        """day = LAUNCH_DAY+365 → k = floor(365/365) = 1."""
        assert C.halving_exponent(LAUNCH_DAY + 365, LAUNCH_DAY) == 1

    def test_last_day_year1_k1(self):
        """day = LAUNCH_DAY+729 → k = floor(729/365) = 1."""
        assert C.halving_exponent(LAUNCH_DAY + 729, LAUNCH_DAY) == 1

    def test_first_day_year2_k2(self):
        """day = LAUNCH_DAY+730 → k = floor(730/365) = 2."""
        assert C.halving_exponent(LAUNCH_DAY + 730, LAUNCH_DAY) == 2


# ── 2. halvingReward golden vectors ─────────────────────────────────────────

REWARD_HARD   = 900_000   # mirrors src/payout/constants.ts REWARD_HARD
REWARD_CRISPR = 252_000   # mirrors src/payout/constants.ts REWARD_CRISPR


class TestHalvingReward:
    """Mirror of TypeScript halvingReward* tests in golden-vector describe block."""

    # HARD tier
    def test_hard_k0(self):
        assert C.halving_reward(REWARD_HARD, 0) == 900_000

    def test_hard_k1(self):
        assert C.halving_reward(REWARD_HARD, 1) == 450_000

    def test_hard_k2(self):
        assert C.halving_reward(REWARD_HARD, 2) == 225_000

    # CRISPR tier
    def test_crispr_k0(self):
        assert C.halving_reward(REWARD_CRISPR, 0) == 252_000

    def test_crispr_k1(self):
        assert C.halving_reward(REWARD_CRISPR, 1) == 126_000

    def test_crispr_k2(self):
        assert C.halving_reward(REWARD_CRISPR, 2) == 63_000

    def test_minimum_guard(self):
        """floor(1 / 2^1000) would be 0 without the guard; must return 1."""
        assert C.halving_reward(1, 1000) == 1


# ── 3. effective_reward — halving path (day >= halving_from_day) ─────────────

class TestEffectiveRewardHalvingPath:
    """
    effective_reward with halving_from_day = LAUNCH_DAY.
    hit_count_before is irrelevant on the halving path (taper not applied).
    Mirror of TypeScript describe('BUILD1 — halving in buildDayBatches').
    """
    HALVING_FROM_DAY = LAUNCH_DAY   # flag active

    def _reward(self, day: int, base: int = REWARD_HARD) -> int:
        return C.effective_reward(base, 0, day,
                                   self.HALVING_FROM_DAY, LAUNCH_DAY)

    def test_year0_day_plus_100(self):
        """batchDay = LAUNCH_DAY+100 → k=0 → reward = base."""
        # k = floor(100/365) = 0
        assert self._reward(LAUNCH_DAY + 100) == 900_000

    def test_year1_day_plus_365(self):
        """batchDay = LAUNCH_DAY+365 → k=1 → reward = 450_000."""
        assert self._reward(LAUNCH_DAY + 365) == 450_000

    def test_year2_day_plus_730(self):
        """batchDay = LAUNCH_DAY+730 → k=2 → reward = 225_000."""
        assert self._reward(LAUNCH_DAY + 730) == 225_000

    def test_before_launch_day_k0(self):
        """batchDay = LAUNCH_DAY-1 → k=0 → reward = base (no halving yet)."""
        assert self._reward(LAUNCH_DAY - 1) == 900_000

    def test_crispr_year1(self):
        """CRISPR tier, year 1 → 126_000."""
        assert self._reward(LAUNCH_DAY + 365, REWARD_CRISPR) == 126_000


# ── 4. effective_reward — taper path (day < halving_from_day, flag off) ──────

class TestEffectiveRewardTaperPath:
    """
    effective_reward with HALVING_FROM_DAY = FLAG_OFF_DAY (99_999).
    Taper logic applies: final_reward(base, hit_count_before).
    Mirror of 'flags off (default params): reward uses taper calcReward'.
    """
    FLAG_OFF = C.FLAG_OFF_DAY  # 99_999

    def _reward(self, base: int, hcb: int, day: int = 20_770) -> int:
        return C.effective_reward(base, hcb, day, self.FLAG_OFF, self.FLAG_OFF)

    def test_hit_count_zero_easy(self):
        """CDK4 easy (300_000), hcb=0 → l2_num=4 → 300_000."""
        # calcReward(300_000n, 0n) → finalReward = 300_000 (TS test vector)
        assert self._reward(300_000, 0) == 300_000

    def test_hit_count_zero_hard(self):
        """HARD tier (900_000), hcb=0 → l2_num=4 → 900_000."""
        assert self._reward(REWARD_HARD, 0) == 900_000

    def test_hit_count_tier1_hard(self):
        """Taper REMOVED: hcb=100 still pays the full tier base."""
        assert self._reward(REWARD_HARD, 100) == 900_000

    def test_hit_count_tier2_hard(self):
        """Taper REMOVED: hcb=1000 still pays the full tier base."""
        assert self._reward(REWARD_HARD, 1_000) == 900_000


# ── 5. Boundary: halving active vs taper ─────────────────────────────────────

class TestHalvingVsTaperBoundary:
    """Guard that HALVING_FROM_DAY flag strictly controls which path runs."""

    def test_flag_off_uses_flat_tier(self):
        """Halving OFF → flat tier pricing, whatever the day or hit count."""
        result = C.effective_reward(REWARD_HARD, 100, LAUNCH_DAY + 365,
                                     C.FLAG_OFF_DAY, LAUNCH_DAY)
        assert result == 900_000

    def test_flag_on_ignores_taper(self):
        """With halving_from_day = LAUNCH_DAY, hcb is ignored; year-1 k=1."""
        result = C.effective_reward(REWARD_HARD, 100, LAUNCH_DAY + 365,
                                     LAUNCH_DAY, LAUNCH_DAY)
        # halving path: k=1 → floor(900_000 / 2) = 450_000 regardless of hcb=100
        assert result == 450_000

    def test_flag_on_at_exact_flag_day(self):
        """day == HALVING_FROM_DAY → halving active."""
        result = C.effective_reward(REWARD_HARD, 999, LAUNCH_DAY,
                                     LAUNCH_DAY, LAUNCH_DAY)
        assert result == 900_000   # k=0 on LAUNCH_DAY

    def test_flag_off_at_one_before_flag_day(self):
        """day == HALVING_FROM_DAY - 1 → flat tier path (no taper)."""
        result = C.effective_reward(REWARD_HARD, 999, LAUNCH_DAY - 1,
                                     LAUNCH_DAY, LAUNCH_DAY)
        assert result == 900_000
