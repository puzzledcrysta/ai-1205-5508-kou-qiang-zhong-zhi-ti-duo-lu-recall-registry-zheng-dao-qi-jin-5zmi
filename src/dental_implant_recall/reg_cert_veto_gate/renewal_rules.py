"""Compatibility facade for near-expiry renewal rule functions.

The authoritative implementation lives in :mod:`renewal_policy`; this module
re-exports the deterministic adjudication API under the rule-module naming used
across the codebase (``nmpa_veto_rules`` style).
"""

from __future__ import annotations

from dental_implant_recall.reg_cert_veto_gate.contracts import (
    CERT_LEDGER_MISSING,
    CERT_NEAR_EXPIRY_RENEWAL_PENDING,
    CERT_RENEWAL_REJECTED,
    GATE_CRITERIA_ID,
    RENEWAL_STATUS_APPROVED,
    RENEWAL_STATUS_NONE,
    RENEWAL_STATUS_PENDING,
    RENEWAL_STATUS_REJECTED,
    OrderGateContext,
    OrderGateResult,
    normalize_renewal_status,
)
from dental_implant_recall.reg_cert_veto_gate.renewal_policy import (
    CRITERIA_SUMMARY,
    GATE_RULE_STATEMENTS,
    adjudicate_certificate_at_purchase,
    adjudicate_order_gate,
    adjudicate_near_expiry_renewal,
    evaluate_order_renewal_gate,
    gate_policy_params,
)

# 直观别名，便于按业务命名直接调用
adjudicate_renewal_order = adjudicate_order_gate
evaluate_near_expiry_renewal = adjudicate_certificate_at_purchase
decide_near_expiry = adjudicate_certificate_at_purchase

__all__ = [
    "adjudicate_order_gate",
    "adjudicate_certificate_at_purchase",
    "adjudicate_near_expiry_renewal",
    "evaluate_order_renewal_gate",
    "adjudicate_renewal_order",
    "evaluate_near_expiry_renewal",
    "decide_near_expiry",
    "gate_policy_params",
    "normalize_renewal_status",
    "OrderGateContext",
    "OrderGateResult",
    "GATE_CRITERIA_ID",
    "CRITERIA_SUMMARY",
    "GATE_RULE_STATEMENTS",
    "CERT_LEDGER_MISSING",
    "CERT_NEAR_EXPIRY_RENEWAL_PENDING",
    "CERT_RENEWAL_REJECTED",
    "RENEWAL_STATUS_NONE",
    "RENEWAL_STATUS_PENDING",
    "RENEWAL_STATUS_APPROVED",
    "RENEWAL_STATUS_REJECTED",
]
