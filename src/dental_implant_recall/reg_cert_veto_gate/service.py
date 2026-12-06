"""Public service facade for NMPA registration certificate compliance gate."""

from __future__ import annotations

from typing import Any, Sequence

from dental_implant_recall.core import (
    CertVersionConflict,
    DentalPolicySettings,
    ImplantLedgerDB,
    load_dental_policy,
)
from dental_implant_recall.reg_cert_veto_gate.contracts import (
    CertEpochSnapshot,
    CertVetoDecision,
    NmpaCertificateEntry,
    OrderGateContext,
    OrderGateResult,
)
from dental_implant_recall.reg_cert_veto_gate.nmpa_veto_rules import (
    NMPA_RULE_SET,
    CertRuleFn,
    judge_certificate_precedence,
    publish_cert_epoch_wal,
    restore_active_epoch_snapshot,
)
from dental_implant_recall.reg_cert_veto_gate.renewal_policy import adjudicate_order_gate


def parse_certificate_entries(raw_certs: list[dict[str, Any]]) -> dict[str, NmpaCertificateEntry]:
    """Parse raw certificate payloads into fixture-keyed typed entries (last write wins)."""
    entries: dict[str, NmpaCertificateEntry] = {}
    for raw in raw_certs:
        entry = NmpaCertificateEntry.from_raw(raw)
        entries[entry.fixture_id] = entry
    return entries


class RegCertVetoGateService:
    """Evaluates NMPA certificate validity and publishes optimistic-locked veto epochs."""

    def __init__(
        self,
        ledger: ImplantLedgerDB,
        policy: DentalPolicySettings | None = None,
    ) -> None:
        self._ledger = ledger
        self._policy = policy or load_dental_policy()

    @property
    def policy(self) -> DentalPolicySettings:
        return self._policy

    def judge_certificates(
        self,
        raw_certs: list[dict[str, Any]],
        eval_ts: int,
        rules: tuple[CertRuleFn, ...] = NMPA_RULE_SET,
    ) -> dict[str, CertVetoDecision]:
        entries = parse_certificate_entries(raw_certs)
        decisions: dict[str, CertVetoDecision] = {}
        for fid in sorted(entries):
            decisions[fid] = judge_certificate_precedence(
                entries[fid],
                eval_ts=eval_ts,
                severity_order=self._policy.veto_severity_order,
                rules=rules,
            )
        return decisions

    def publish_cert_edition(
        self,
        edition_name: str,
        raw_certs: list[dict[str, Any]],
        eval_ts: int,
        expected_optimistic_ver: int | None = None,
        rules: tuple[CertRuleFn, ...] = NMPA_RULE_SET,
        idempotency_key: str | None = None,
        logged_ts: int | None = None,
    ) -> CertEpochSnapshot:
        entries = parse_certificate_entries(raw_certs)
        decisions: dict[str, CertVetoDecision] = {}
        for fid in sorted(entries):
            decisions[fid] = judge_certificate_precedence(
                entries[fid],
                eval_ts=eval_ts,
                severity_order=self._policy.veto_severity_order,
                rules=rules,
            )
        return publish_cert_epoch_wal(
            ledger=self._ledger,
            edition_name=edition_name,
            policy=self._policy,
            decisions=decisions,
            eval_ts=eval_ts,
            expected_optimistic_ver=expected_optimistic_ver,
            entries=entries,
            idempotency_key=idempotency_key,
            logged_ts=logged_ts,
        )

    def publish_cert_edition_with_retry(
        self,
        edition_name: str,
        raw_certs: list[dict[str, Any]],
        eval_ts: int,
        expected_optimistic_ver: int | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
    ) -> CertEpochSnapshot:
        """Publish with optimistic-lock retry.

        A stale lock under concurrent edition switches is resolved by re-reading the
        head version and retrying the same logical edition; identical retries are
        idempotent via edition-name/content replay or the explicit idempotency key.
        """
        expected = expected_optimistic_ver
        last_conflict: CertVersionConflict | None = None
        for _attempt in range(max(1, max_attempts)):
            try:
                return self.publish_cert_edition(
                    edition_name=edition_name,
                    raw_certs=raw_certs,
                    eval_ts=eval_ts,
                    expected_optimistic_ver=expected,
                    idempotency_key=idempotency_key,
                )
            except CertVersionConflict as exc:
                last_conflict = exc
                if exc.err_tag != "STALE_CERT_EPOCH_LOCK":
                    raise
                head = self.current_head()
                expected = int(head["optimistic_ver"]) if head is not None else 0
        assert last_conflict is not None
        raise last_conflict

    def restore_active_epoch(self, channel_key: str = "nmpa_main") -> CertEpochSnapshot | None:
        """Rebuild the active banned edition (decisions + renewal facts) from WAL."""
        return restore_active_epoch_snapshot(self._ledger, channel_key=channel_key)

    def adjudicate_order_gate(
        self,
        candidate_fixture_ids: Sequence[str],
        entries_by_fixture: dict[str, NmpaCertificateEntry] | None,
        context: OrderGateContext,
    ) -> OrderGateResult:
        """Order-time ruling combining purchase moment and renewal facts."""
        return adjudicate_order_gate(
            candidate_fixture_ids=candidate_fixture_ids,
            entries_by_fixture=entries_by_fixture,
            context=context,
            policy=self._policy,
        )

    def adjudicate_order_request(
        self,
        query_doc: dict[str, Any],
        candidate_fixture_ids: Sequence[str],
        *,
        logged_ts: int,
        entries_by_fixture: dict[str, NmpaCertificateEntry] | None = None,
        ledger_eval_ts: int | None = None,
    ) -> OrderGateResult:
        """Build the order context from a recall/order request and run the ruling."""
        context = OrderGateContext.from_request(
            query_doc, logged_ts=logged_ts, ledger_eval_ts=ledger_eval_ts
        )
        return self.adjudicate_order_gate(candidate_fixture_ids, entries_by_fixture, context)

    def current_head(self) -> dict[str, Any] | None:
        return self._ledger.read_head_state("nmpa_main")

    def list_editions(self) -> list[dict[str, Any]]:
        return self._ledger.fetch_cert_versions()
