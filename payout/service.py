"""PayoutSignerService — check a day's batches, then sign or refuse.

Operating rules (all fail-closed):
  * every batch is recomputed from the public log before anything is signed;
  * GET /log/{day}/canonical is fetched and its SHA-256 must equal BOTH the
    published log_hash and the anchored hash before the log is used;
  * the §6a taper baseline is a FULL replay of GET /log/{day}/canonical for
    every day from GENESIS_DAY (20000) through the batch day, in ascending
    order; a day the archive cannot serve is a refusal, never a zero;
  * any state this service saved is only a CACHE: it is compared against that
    replay and a mismatch refuses the batch;
  * a day's chunks are checked TOGETHER and signed all-or-nothing;
  * a batchId that was ever signed is never signed again;
  * a coordinator/archive/anchor failure produces NO signature at all;
  * every decision — sign or refuse — is appended to the ledger with the
    exact differences that produced it.

C5b4 (C5j, §2): this module reads NO clock.  `process_day` takes the batch day
as its only date reference and `import time` is gone, so the same inputs
decide identically whatever the system clock says.

C47 (§17): for a day at or above LOG_V2_FROM_DAY the service additionally
downloads `GET /log/{date}/signed`, assembles the logical v2 record from
canonical.ndjson + signed.ndjson, and runs every §17 rule in the reference
verifier's order (payout.log_v2.evaluate_day).  A v2 refusal is recorded as
`log_v2_refused` carrying the specific lower_snake_case code.  With the flag
at its default 99999 none of this runs and the day is decided exactly as
before — no existing day can change verdict.
"""
from __future__ import annotations

import json

from dataclasses import dataclass, field
from typing import Any, Sequence

from .batch_hash import batch_hash_bytes
from . import constants as C
from .errors import (
    ANCHOR_HASH_MISMATCH,
    AnchoredHashMismatch,
    COORDINATOR_UNREACHABLE,
    CoordinatorUnreachable,
    DAY_NOT_CLOSED,
    DayNotClosed,
    Finding,
    LOG_INCONSISTENT,
    LOG_V2_REFUSED,
    MALFORMED_BATCH,
    MISSING_ARCHIVE_DAY,
    NO_PAYOUT_KEY,
)
from .ledger import DecisionLedger
from . import log_v2 as V2
from .recompute import compute_day, replay_days_required
from .signer_key import PayoutSigner
from .scoring_config import ScoringConfig
from .sources import AnchorSource, DayLog, LogSource, Settings, TargetsTable
from .summary import summarize_day, summary_record
from . import validator_pay as VP
from .verifier import Batch, verify_day, VerifyResult


@dataclass
class DayDecision:
    day: int
    signed: bool
    results: list[VerifyResult] = field(default_factory=list)
    signatures: dict[int, str] = field(default_factory=dict)
    summary: str = ""
    error: str | None = None
    # Rule for a refusal that never reached per-batch verification (the
    # source/replay gates).  `results` is empty in that case, so the rule has
    # to be carried here or `primary_rule` would report None for a refusal.
    hard_rule: str | None = None

    @property
    def refused(self) -> bool:
        return not self.signed

    @property
    def primary_rule(self) -> str | None:
        if self.hard_rule is not None:
            return self.hard_rule
        for r in self.results:
            if r.primary_rule:
                return r.primary_rule
        return None

    def reasons(self) -> list[str]:
        if self.error:
            return [self.error]
        return [r for res in self.results for r in res.reasons()]


class PayoutSignerService:
    def __init__(self, log_source: LogSource, anchors: AnchorSource,
                 settings: Settings, targets: TargetsTable,
                 ledger: DecisionLedger, signer: PayoutSigner | None = None,
                 *,
                 log_v2_from_day: int = C.LOG_V2_FROM_DAY_DEFAULT,
                 validator_pay_from_day: int = C.VALIDATOR_PAY_FROM_DAY_DEFAULT,
                 halving_from_day: int = C.HALVING_FROM_DAY_DEFAULT,
                 launch_day: int = C.LAUNCH_DAY_DEFAULT,
                 per_target_lease_from_day: int = C.PER_TARGET_LEASE_FROM_DAY_DEFAULT,
                 scoring_config: ScoringConfig | None = None,
                 chain_registry=None,
                 anchor_v2_memos: dict[int, str] | None = None,
                 signed_request_ledger: V2.SignedRequestLedger | None = None):
        self.log = log_source
        self.anchors = anchors
        self.settings = settings
        self.targets = targets
        self.ledger = ledger
        self.signer = signer
        # C47 §17 / C46 §6.3 — both OFF by default (99999).
        self.log_v2_from_day = int(log_v2_from_day)
        self.validator_pay_from_day = int(validator_pay_from_day)
        # BUILD1 — all OFF by default (99999).
        self.halving_from_day = int(halving_from_day)
        self.launch_day = int(launch_day)
        self.per_target_lease_from_day = int(per_target_lease_from_day)
        self.scoring_config = scoring_config
        self.chain_registry = chain_registry
        self.anchor_v2_memos = dict(anchor_v2_memos or {})
        self.signed_request_ledger = signed_request_ledger
        # (day, {result_id: lease_id}) recorded by _check_log_v2 for the day
        # currently being decided.  Empty until a v2 day has been parsed.
        self._lease_ids: tuple[int, dict[int, str]] = (-1, {})

    # ── §17 activation ──────────────────────────────────────────────────────
    def log_v2_active(self, day: int) -> bool:
        """§17: v2 applies to a day at or above LOG_V2_FROM_DAY, never below."""
        return int(day) >= self.log_v2_from_day

    def validator_pay_active(self, day: int) -> bool:
        return int(day) >= self.validator_pay_from_day

    def _check_log_v2(self, day: int, day_log: DayLog) -> V2.V2Result:
        """Run every §17 rule for one v2 day.  Never called below the flag."""
        if self.scoring_config is None:
            return V2.V2Result(
                V2.SCORING_CONFIG_UNKNOWN, "SCORING_CONFIG_KNOWN",
                "log format v2 is active but no pinned scoring_config.json "
                "was loaded (§17.5)")
        if self.chain_registry is None:
            return V2.V2Result(
                V2.WALLET_NOT_REGISTERED, "MINER_IS_REGISTERED",
                "log format v2 is active but no on-chain registry was "
                "configured, so miner registration and validator membership "
                "cannot be read")
        memo = self.anchor_v2_memos.get(int(day))
        if not memo:
            return V2.V2Result(
                V2.ANCHOR_V2_MISMATCH, "ANCHOR_V2_MATCH",
                f"day {day} is at or above LOG_V2_FROM_DAY="
                f"{self.log_v2_from_day} but carries no LIFE-ANCHOR/2 memo")
        try:
            signed_raw = self.log.signed_log_bytes(day)
        except CoordinatorUnreachable as exc:
            return V2.V2Result(
                V2.ANCHOR_V2_MISMATCH, "SIGNED_LOG_PRESENT",
                f"GET /log/{{date}}/signed for day {day} could not be read "
                f"({exc}); a v2 day must publish signed.ndjson")
        try:
            signed_lines = V2.parse_signed_ndjson(signed_raw)
        except ValueError as exc:
            return V2.V2Result(V2.ANCHOR_V2_MISMATCH, "SIGNED_LOG_PRESENT",
                               str(exc))
        canonical_lines = [json.loads(l) for l in
                           day_log.raw_bytes.decode("utf-8").splitlines()
                           if l.strip()]
        # Per-target lease: remember each result's lease_id, taken from the
        # SIGNED miner request body (§17.3).  Recorded here because this is
        # where the signed log has just been parsed and its hash matched
        # against the LIFE-ANCHOR/2 memo; the batch is never consulted for it.
        # A signed log that carries no lease_id leaves the map empty, which
        # makes the lease rule inert rather than refusing the day.
        self._lease_ids = (int(day), self._lease_ids_from_signed(signed_lines))
        memo_parsed = V2.parse_anchor_memo_v2(memo) or {}
        result = V2.evaluate_day(
            canonical_lines=canonical_lines,
            signed_lines=signed_lines,
            scoring_config=self.scoring_config,
            registry=self.chain_registry,
            expected_canonical_hash=day_log.computed_log_hash,
            expected_signed_hash=str(memo_parsed.get("signed_hash") or ""),
            anchor_v2_memo=memo,
            modality_of_target=self._modality_of_target,
            ledger=self.signed_request_ledger,
        )
        if result.accepted and self.signed_request_ledger is not None:
            # Only an ACCEPTED day is recorded: a refused day must leave the
            # duplicate ledger untouched or a re-run would refuse itself.
            V2.commit_day_to_ledger(signed_lines, canonical_lines,
                                    self.signed_request_ledger)
        return result

    # ── §6.3-new — the validator-pay plan, recomputed from the logs ────────
    def _validator_pay_plan(self, day: int, day_log: DayLog,
                            computation, v2: V2.V2Result) -> VP.ValidatorPayPlan:
        """Recompute §6.3-new's validator entries for one day.

        Built ONLY from evidence the checker has already proven:

          * who verified what — the logical v2 records assembled from the
            canonical log and the signed log, whose hashes were matched
            against the LIFE-ANCHOR/2 memo before this is reached, and whose
            `coord_decision` / `hit_status` were RECOMPUTED (§17.3), never
            read from the batch;
          * the amount — `finalReward(r)` from this checker's own §6.1/§6.2
            recomputation, so a batch cannot propose its own number;
          * the miner wallet — the canonical log line of that result, which
            is what §6.3-new's self-pay exclusion is defined against.

        Nothing in the batch file is consulted.
        """
        confirmed = [
            VP.ConfirmedVerdict(result_id=r.result_id,
                                validator_wallet=r.validator_wallet,
                                archived_at=r.archived_at)
            for r in v2.records
            if r.coord_decision == "confirm" and r.hit_status == "confirmed_hit"
        ]
        miner_wallet_by_result = {rec.result_id: rec.wallet
                                  for rec in day_log.records}
        miner_reward_by_result = {res.result_id: res.amount_raw
                                  for e in computation.entries
                                  for res in e.results}
        return VP.build_validator_pay_plan(
            day=day, confirmed=confirmed,
            miner_reward_by_result=miner_reward_by_result,
            miner_wallet_by_result=miner_wallet_by_result,
            validators_per_result=VP.VALIDATORS_PER_RESULT)

    # ── per-target lease ────────────────────────────────────────────────────
    @staticmethod
    def _lease_ids_from_signed(signed_lines) -> dict[int, str]:
        """result_id -> lease_id, from the SIGNED miner request body (§17.3).

        The lease is evidence the miner itself signed, so it is read from the
        signed request body and never from the batch.  A line whose body does
        not decode, or carries no `lease_id`, is simply skipped: the rule is
        then inert for that result instead of inventing a lease.
        """
        out: dict[int, str] = {}
        for sl in signed_lines:
            try:
                body = sl.miner.body_json()
            except Exception:
                continue
            lease = body.get("lease_id") if isinstance(body, dict) else None
            if isinstance(lease, str) and lease:
                out[int(sl.result_id)] = lease
        return out

    def _modality_of_target(self, target: str) -> str | None:
        """§12: modality comes from the SHA-verified targets table only."""
        info = self.targets.get(target)
        return info.modality if info is not None else None

    # ── log fetch + integrity gate (§9, §15, task 1e) ───────────────────────
    def _load_verified_day_log(self, day: int) -> tuple[DayLog, str]:
        """Fetch the canonical log and prove it against BOTH published hashes.

        The log is only usable once SHA-256(canonical bytes) equals the
        published log_hash AND the anchored hash.  Either mismatch raises, so
        no verification work is ever done against an unproven log.
        """
        day_log = self.log.day_log(day)
        anchored = self.anchors.anchored_hash(day)
        computed = day_log.computed_log_hash
        published = day_log.manifest_log_hash or day_log.manifest_results_sha256
        if published is not None and published != computed:
            raise CoordinatorUnreachable(
                f"canonical log for day {day} does not match the published "
                f"log_hash: computed {computed}, published {published} (§15)")
        if anchored != computed:
            raise AnchoredHashMismatch(
                f"canonical log for day {day} does not match the ANCHORED "
                f"hash: computed {computed}, anchored {anchored} (§9)")
        return day_log, anchored

    # ── the one entry point ─────────────────────────────────────────────────
    def process_day(self, day: int, batches: Sequence[dict[str, Any]],
                    genesis_day: int = C.GENESIS_DAY) -> DayDecision:
        """Check and sign (or refuse) every chunk of one calendar day.

        `day` is the batch's injected day number and the ONLY date reference
        (§2 C5j) — there is no `now_ms` and no clock call.  The days to replay
        are derived from GENESIS_DAY, not supplied by the caller, so a caller
        cannot shrink the §6a replay range.
        """
        day = int(day)
        # Parse first: a malformed batch file is a refusal, not a crash.
        parsed: list[Batch] = []
        for raw in batches:
            try:
                parsed.append(Batch.from_json(raw))
            except ValueError as exc:
                return self._refuse_hard(day, MALFORMED_BATCH,
                                         f"malformed batch file: {exc}")

        # §6a — replay EVERY day from GENESIS_DAY through the batch day, in
        # ASCENDING order, through GET /log/{day}/canonical.  Each day's log is
        # proven against its published and anchored hash before it is used, and
        # a day the archive will not serve breaks the replay: refuse, never
        # assume zero hits.  Fail closed on any source failure — no signature,
        # no partial work.
        history: list[DayLog] = []
        day_log: DayLog | None = None
        anchored: str | None = None
        for d in replay_days_required(day, genesis_day):
            try:
                d_log, d_anchor = self._load_verified_day_log(d)
            except DayNotClosed as exc:
                # §13.6: an OPEN day is never usable — not as the batch day
                # and not as a replay day.  Refuse with the explicit reason
                # instead of letting it look like an unreachable archive.
                which = ("the batch day itself" if d == day
                         else f"replay day {d} (GENESIS_DAY={genesis_day}..{day})")
                return self._refuse_hard(
                    day, DAY_NOT_CLOSED,
                    f"day {d} is NOT CLOSED — {which} is still open "
                    f"({exc}); an open day's canonical log is not final and "
                    f"must never be used for a payout, so no signature is "
                    f"produced")
            except AnchoredHashMismatch as exc:
                # §9: the chain and the log the checker downloaded disagree.
                # Named explicitly, for the batch day and for a replay day.
                return self._refuse_hard(
                    day, ANCHOR_HASH_MISMATCH, f"{exc}; producing no signature")
            except CoordinatorUnreachable as exc:
                if d == day:
                    # The batch's own day: report the source/integrity failure.
                    code = (LOG_INCONSISTENT if "does not match" in str(exc)
                            else COORDINATOR_UNREACHABLE)
                    return self._refuse_hard(
                        day, code, f"{exc}; producing no signature")
                return self._refuse_hard(
                    day, MISSING_ARCHIVE_DAY,
                    f"the §6a taper replay requires the canonical log of every "
                    f"day from GENESIS_DAY={genesis_day} through {day}, but day "
                    f"{d} could not be read ({exc}); the confirmed-hit baseline "
                    f"cannot be derived, so no signature is produced")
            history.append(d_log)
            if d == day:
                day_log, anchored = d_log, d_anchor

        if day_log is None or anchored is None:
            return self._refuse_hard(
                day, MISSING_ARCHIVE_DAY,
                f"the canonical log for batch day {day} was never read; "
                f"producing no signature")

        computation = compute_day(
            day_log, targets=self.targets, history=history,
            already_paid_result_ids=self.ledger.paid_result_ids,
            recorded_day_hits=self.ledger.day_target_hits,
            genesis_day=genesis_day,
            # The EFFECTIVE holdback, resolved once by Settings at start-up.
            holdback_days=getattr(self.settings, "holdback_days",
                                  C.HOLDBACK_DAYS),
            # BUILD1: yearly halving and per-target lease (both OFF by default).
            halving_from_day=self.halving_from_day,
            launch_day=self.launch_day,
            per_target_lease_from_day=self.per_target_lease_from_day,
        )

        # ── §17 — the v2 signed-log check, only for a day at/above the flag ─
        # Run BEFORE the batch rules now: its assembled logical v2 records are
        # the evidence §6.3-new's validator set V(r) is derived from, and the
        # plan has to exist before verify_day is called.  A day below
        # LOG_V2_FROM_DAY does none of this and is decided exactly as before.
        v2: V2.V2Result | None = None
        if self.log_v2_active(day):
            v2 = self._check_log_v2(day, day_log)

        # ── §6.3-new — the validator-pay plan, for a day at/above the flag ──
        # `validate_flag_days` guarantees VALIDATOR_PAY_FROM_DAY is never
        # below LOG_V2_FROM_DAY, so an active validator-pay day always has a
        # v2 result here.  A v2 refusal means the verdict evidence is not
        # trustworthy, so no plan is built from it and the day is refused on
        # the v2 code alone.
        plan: VP.ValidatorPayPlan | None = None
        if self.validator_pay_active(day) and v2 is not None and v2.accepted:
            plan = self._validator_pay_plan(day, day_log, computation, v2)

        # Per-target lease rule: only for the day just parsed, and only when
        # the signed log actually carried lease ids.  Any other day passes an
        # empty map, which makes the rule inert.
        lease_map = (self._lease_ids[1]
                     if self._lease_ids[0] == int(day) else {})

        results = verify_day(
            batches=parsed, computation=computation, day_log=day_log,
            anchored_log_hash=anchored, settings=self.settings,
            targets=self.targets, signed_batch_ids=self.ledger.signed_batch_ids,
            paid_result_ids=self.ledger.paid_result_ids,
            validator_pay_plan=plan,
            per_target_lease_from_day=self.per_target_lease_from_day,
            lease_id_by_result=lease_map,
        )

        if v2 is not None and not v2.accepted:
            for r in results:
                r.findings.append(Finding(
                    LOG_V2_REFUSED,
                    f"log format v2 (§17) refused day {day} with "
                    f"{v2.code}: {v2.detail}"))
                r.signable = False
        if self.validator_pay_active(day) and plan is None and \
                (v2 is None or v2.accepted):
            # Defensive: validator pay is on but no plan could be built, so
            # §6.3-new was never actually verified.  Fail closed rather than
            # sign a day whose validator entries nothing checked.
            for r in results:
                r.findings.append(Finding(
                    LOG_V2_REFUSED,
                    f"day {day} is at or above VALIDATOR_PAY_FROM_DAY="
                    f"{self.validator_pay_from_day} but no §6.3-new validator "
                    f"pay plan could be recomputed, so the validator entries "
                    f"were never verified"))
                r.signable = False

        for r in results:
            r.signable = not r.findings

        previous = self.ledger.last_signed_day_summary(day)
        summary = summarize_day(day, results, computation.entries, previous)

        all_ok = bool(results) and all(r.signable for r in results)
        signatures: dict[int, str] = {}

        if all_ok and self.signer is None:
            all_ok = False
            for r in results:
                r.signable = False
                r.findings.append(Finding(
                    NO_PAYOUT_KEY,
                    "verification passed but no payout key is loaded; "
                    "producing no signature"))

        if all_ok:
            # Sign every chunk only after the WHOLE day has passed.
            assert self.signer is not None
            for r, b in zip(results, parsed):
                signatures[b.batch_id] = self.signer.sign_batch_hash(
                    batch_hash_bytes(
                        program_id=self.settings.program_id,
                        life_mint=self.settings.life_mint,
                        bid=b.batch_id, day=b.day, entries=b.entry_pairs()))

        rec = summary_record(day, computation.entries, results)
        for r, b in zip(results, parsed):
            self.ledger.record_decision({
                "verdict": "sign" if (all_ok and r.signable) else "refuse",
                "rule": r.primary_rule,
                "day": day,
                "batchId": str(b.batch_id),
                "seq": r.seq,
                "totalRaw": b.total_raw,
                "entryCount": len(b.entries),
                "walletCount": rec["walletCount"],
                "recipients": rec["recipients"],
                "batchHash": r.batch_hash_recomputed,
                "findings": [f.as_dict() for f in r.findings],
                "warnings": [w.as_dict() for w in r.warnings],
                "signature": signatures.get(b.batch_id),
                "payoutPubkey": self.signer.pubkey if self.signer else None,
            })
            if all_ok and r.signable:
                self.ledger.mark_signed(
                    b.batch_id,
                    [rid for e in r.expected_entries for rid in e.result_ids],
                    day=day,
                    day_target_hits=computation.day_target_hits)

        return DayDecision(day=day, signed=all_ok, results=list(results),
                           signatures=signatures, summary=summary)

    # ── helpers ─────────────────────────────────────────────────────────────
    def _refuse_hard(self, day: int, code: str, message: str) -> DayDecision:
        """A refusal that never reached verification.  No signature, logged."""
        self.ledger.record_decision({
            "verdict": "refuse",
            "rule": code,
            "day": day,
            "batchId": None,
            "totalRaw": 0,
            "entryCount": 0,
            "findings": [{"code": code, "message": message}],
            "signature": None,
        })
        return DayDecision(day=day, signed=False, results=[], signatures={},
                           summary=(f"PAYOUT REVIEW — day {day}\n"
                                    f"Decision: REFUSED — DO NOT SIGN\n\n{message}"),
                           error=message, hard_rule=code)
