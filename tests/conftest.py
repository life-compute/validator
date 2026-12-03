"""Shared fixtures.

NOTE: every test here uses a THROWAWAY in-memory key (Signer.generate()).
No real keypair file is read, created, rotated or written by the suite, and
no GPU job is ever launched — the scorer is always mocked.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from coordinator_client import hashpin  # noqa: E402
from coordinator_client.rescore import (  # noqa: E402
    SGRNA_SCAFFOLD_RNA, SPCAS9_REC1_200AA,
)

DATA = Path(__file__).parent / "data"


@pytest.fixture(scope="session")
def golden() -> dict[str, Any]:
    return json.loads((DATA / "golden_vectors.json").read_text())


@pytest.fixture
def throwaway_signer():
    from coordinator_client.signing import Signer
    return Signer.generate("test-worker")


@pytest.fixture
def msa_dir(tmp_path: Path) -> Path:
    """A fake MSA library with one a3m big enough to pass the 1024-byte floor."""
    d = tmp_path / "msa_files"
    d.mkdir()
    seq = "MKVLAAGIVGLNLGGK" * 20          # 320 aa
    lines = [">query", seq]
    for i in range(80):
        lines += [f">hom{i}", seq]
    (d / "P11802.a3m").write_text("\n".join(lines) + "\n")
    return d


@pytest.fixture
def protein_pins(msa_dir: Path) -> dict[str, str]:
    path = msa_dir / "P11802.a3m"
    seq = hashpin.sequence_from_msa(path)
    assert seq
    return {"pinned_receptor_sha256": hashpin.sha256_text(seq),
            "pinned_msa_sha256": hashpin.sha256_file(path)}


@pytest.fixture
def crispr_pins() -> dict[str, str]:
    # The CRISPR receptor pin covers BOTH fixed chains the scorer builds:
    # the Cas9 REC1 fragment (chain A) and the sgRNA scaffold (chain B).
    return {"pinned_receptor_sha256": hashpin.sha256_text(
                hashpin.crispr_receptor_material(SPCAS9_REC1_200AA,
                                                 SGRNA_SCAFFOLD_RNA)),
            "pinned_msa_sha256": hashpin.SHA256_EMPTY}


# The scorer profiles the LIVE Worker publishes (profile_version 1.1.0),
# frozen verbatim from GET /config.  The old literal here was the Boltz-1.0.1
# shape (`flags` a list, `--use-msa-server` hyphenated) which Boltz 2.2.1
# rejects outright — tests built on it could never have caught the argv bug.
WORKER_PROFILES = json.loads(
    (DATA / "worker_scorer_profiles_1_1_0.json").read_text())["scorer_profiles"]

SCORER_PROFILE = WORKER_PROFILES["protein"]


def profile_for(modality: str) -> dict[str, Any]:
    """The published profile for *modality* (pegRNA scores on the CRISPR path)."""
    key = "crispr" if modality == "pegrna" else modality
    return json.loads(json.dumps(WORKER_PROFILES.get(key, SCORER_PROFILE)))


def pending_row(result_id: int, **over: Any) -> dict[str, Any]:
    """A contract-shaped (extended) pending row."""
    modality = str(over.get("modality", "protein"))
    row: dict[str, Any] = {
        "id": result_id,
        "lease_id": "a3f2e8b1c9d04e5f",
        "wallet": "4bXgZ1111111111111111111111111111111111111",
        "molecule_hash": f"mol_{result_id:08x}",
        "target": "CDK4",
        "score": -8.42,
        "submitted_at": 1721000600000,
        "scoring_status": "pending",
        "scoring_attempts": 0,
        "modality": "protein",
        "smiles": "CC(=O)Oc1ccccc1C(=O)O",
        "scorer_profile": profile_for(modality),
        "uniprot_id": "P11802",
        "pinned_receptor_sha256": "0" * 64,
        "pinned_msa_sha256": "0" * 64,
    }
    row.update(over)
    return row


class FakeRunner:
    """Mock Boltz2.  Records every invocation; returns canned metrics.

    This is the ONLY scorer used by the suite — no GPU work ever happens.
    """

    def __init__(self, metrics: dict[str, Any] | list[dict[str, Any]] | None = None,
                 raises: Exception | None = None, delay_s: float = 0.0):
        self.metrics = metrics if metrics is not None else {"affinity_pred_value": 0.0}
        self.raises = raises
        self.delay_s = delay_s
        self.calls: list[dict[str, Any]] = []

    def run(self, *, yaml_inputs, flags, seed, timeout_s):
        self.calls.append({"yaml": yaml_inputs, "flags": list(flags),
                           "seed": seed, "timeout_s": timeout_s})
        if self.delay_s:
            import time
            time.sleep(self.delay_s)
        if self.raises:
            raise self.raises
        if isinstance(self.metrics, list):
            return self.metrics[min(len(self.calls) - 1, len(self.metrics) - 1)]
        return self.metrics


# ── pin-file isolation (flag_pins.json must never land in a real work dir) ──

@pytest.fixture(autouse=True)
def _isolate_payout_work_dir(tmp_path, monkeypatch):
    """Redirect flag_pins.json writes to a per-test temp directory.

    Two complementary redirections ensure isolation regardless of how a test
    supplies the work directory:

    1. _DEFAULT_WORK_DIR redirect (original):
       ServiceConfig.from_mapping() defaults to payout.autorun._DEFAULT_WORK_DIR
       when PAYOUT_WORK_DIR is absent from the env mapping.  Without this patch
       any test that constructs a ServiceConfig with an ACTIVE flag and no explicit
       PAYOUT_WORK_DIR will write flag_pins.json into /root/payout-work.

    2. validate_flag_days pin_dir redirect (new):
       Some tests supply PAYOUT_WORK_DIR explicitly (or read it from a real
       service.env), which makes from_mapping() pass that real directory as
       pin_dir to validate_flag_days.  The _DEFAULT_WORK_DIR patch cannot
       intercept that path.  We therefore wrap validate_flag_days itself:
       whenever pin_dir is provided and is NOT already under tmp_path, we
       substitute a per-test temp subdirectory.  This covers every call site —
       direct calls and from_mapping() calls alike — without changing any
       production logic.
    """
    import payout.autorun as _autorun
    import payout.constants as _C

    # --- redirect 1: default work dir ---
    _work = tmp_path / "_payout_work_autofixture"
    _work.mkdir()
    monkeypatch.setattr(_autorun, "_DEFAULT_WORK_DIR", str(_work))

    # --- redirect 2: wrap validate_flag_days ---
    _real_validate = _C.validate_flag_days
    _pin_redirect = tmp_path / "_pin_redirect"
    _pin_redirect.mkdir()

    def _safe_validate(*args, pin_dir=None, **kwargs):
        """Call the real validate_flag_days, but redirect pin_dir to a directory
        under tmp_path whenever pin_dir points at a real (non-temp) location.

        A "temp" location is any path that starts with /tmp/ or /var/tmp/ or is
        already under pytest's tmp_path.  Such paths are left through unchanged
        so that tests that use tempfile.TemporaryDirectory() can still read the
        pin they wrote.

        Any other path — in particular /root/payout-work, /mnt/*/payout-work, or
        any directory read from a real service.env — is redirected to _pin_redirect
        (under tmp_path) so flag_pins.json can never land in a real work dir.
        """
        if pin_dir is not None:
            pin_dir_path = str(pin_dir)
            tmp_str = str(tmp_path)
            is_already_temp = (
                pin_dir_path.startswith("/tmp/")
                or pin_dir_path.startswith("/var/tmp/")
                or pin_dir_path.startswith(tmp_str)
            )
            if not is_already_temp:
                pin_dir = str(_pin_redirect)
        return _real_validate(*args, pin_dir=pin_dir, **kwargs)

    monkeypatch.setattr(_C, "validate_flag_days", _safe_validate)
    # Also patch the reference imported inside payout.autorun (from . import constants as C)
    # from_mapping uses C.validate_flag_days which resolves through the module attribute;
    # patching the module attribute above covers that import path.
