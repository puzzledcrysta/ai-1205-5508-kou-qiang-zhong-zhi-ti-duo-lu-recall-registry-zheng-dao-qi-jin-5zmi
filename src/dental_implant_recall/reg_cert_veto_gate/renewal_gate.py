"""Renewal gate entry point for near-expiry renewal and ledger-missing rulings.

Thin service-style wrapper over the deterministic pure rules in
:mod:`dental_implant_recall.reg_cert_veto_gate.renewal_policy`.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from dental_implant_recall.core import DentalPolicySettings
from dental_implant_recall.reg_cert_veto_gate.contracts import (
    NmpaCertificateEntry,
    OrderGateContext,
    OrderGateResult,
)
from dental_implant_recall.reg_cert_veto_gate.renewal_policy import (
    adjudicate_certificate_at_purchase,
    adjudicate_order_gate,
)


class RenewalGateAdjudicator:
    """Bind a catalog policy to the order-time renewal/ledger adjudication rules."""

    def __init__(self, policy: DentalPolicySettings | Mapping[str, Any] | None = None) -> None:
        self._policy = policy

    def adjudicate_fixture(
        self,
        fixture_id: str,
        entry: NmpaCertificateEntry | None,
        context: OrderGateContext,
    ):
        return adjudicate_certificate_at_purchase(fixture_id, entry, context, self._policy)

    def adjudicate_order(
        self,
        candidate_fixture_ids: Sequence[str],
        entries_by_fixture: Mapping[str, NmpaCertificateEntry] | None,
        context: OrderGateContext,
    ) -> OrderGateResult:
        return adjudicate_order_gate(
            candidate_fixture_ids=candidate_fixture_ids,
            entries_by_fixture=entries_by_fixture,
            context=context,
            policy=self._policy,
        )


# 常见命名别名
NearExpiryRenewalGate = RenewalGateAdjudicator
RenewalGateService = RenewalGateAdjudicator

__all__ = ["RenewalGateAdjudicator", "NearExpiryRenewalGate", "RenewalGateService"]
