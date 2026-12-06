"""Contracts for IPS-debiased compliant dental implant lists and evaluation metrics."""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class CompliantImplantChoice:
    fixture_id: str
    cert_no: str
    debiased_utility: float
    ips_multiplier: float
    portal_slot: int
    portal_propensity: float
    rank: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "cert_no": self.cert_no,
            "debiased_utility": self.debiased_utility,
            "ips_multiplier": self.ips_multiplier,
            "portal_slot": self.portal_slot,
            "portal_propensity": self.portal_propensity,
            "rank": self.rank,
        }


@dataclasses.dataclass(frozen=True)
class DebiasedImplantPool:
    query_id: str
    clinic_id: str
    cert_epoch: int
    config_hash: str
    gate_status: str
    from_cache: bool
    compliant_choices: tuple[CompliantImplantChoice, ...]
    vetoed_fixtures: tuple[str, ...]
    veto_severities: dict[str, str]


@dataclasses.dataclass(frozen=True)
class ImplantEvalMetrics:
    ndcg_at_k: float
    mrr: float
    f1_at_k: float
    eval_code: str
    empty_compliant_count: int
    evaluated_queries: int
