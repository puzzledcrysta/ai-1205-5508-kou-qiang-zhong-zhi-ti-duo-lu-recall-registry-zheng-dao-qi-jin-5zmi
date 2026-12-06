"""Public service facade for NMPA registration certificate compliance gate."""

from __future__ import annotations

from typing import Any

from dental_implant_recall.core import DentalPolicySettings, ImplantLedgerDB, load_dental_policy
from dental_implant_recall.reg_cert_veto_gate.contracts import (
    CertEpochSnapshot,
    CertVetoDecision,
    NmpaCertificateEntry,
)
from dental_implant_recall.reg_cert_veto_gate.nmpa_veto_rules import (
    NMPA_RULE_SET,
    CertRuleFn,
    judge_certificate_precedence,
    publish_cert_epoch_wal,
)


class RegCertVetoGateService:
    """Evaluates NMPA certificate validity and publishes optimistic-locked veto epochs."""

    def __init__(
        self,
        ledger: ImplantLedgerDB,
        policy: DentalPolicySettings | None = None,
    ) -> None:
        self._ledger = ledger
        self._policy = policy or load_dental_policy()

    def judge_certificates(
        self,
        raw_certs: list[dict[str, Any]],
        eval_ts: int,
        rules: tuple[CertRuleFn, ...] = NMPA_RULE_SET,
    ) -> dict[str, CertVetoDecision]:
        entries: dict[str, NmpaCertificateEntry] = {}
        for raw in raw_certs:
            entry = NmpaCertificateEntry.from_raw(raw)
            entries[entry.fixture_id] = entry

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
    ) -> CertEpochSnapshot:
        decisions = self.judge_certificates(raw_certs, eval_ts=eval_ts, rules=rules)
        return publish_cert_epoch_wal(
            ledger=self._ledger,
            edition_name=edition_name,
            policy=self._policy,
            decisions=decisions,
            eval_ts=eval_ts,
            expected_optimistic_ver=expected_optimistic_ver,
        )

    def current_head(self) -> dict[str, Any] | None:
        return self._ledger.read_head_state("nmpa_main")

    def list_editions(self) -> list[dict[str, Any]]:
        return self._ledger.fetch_cert_versions()
