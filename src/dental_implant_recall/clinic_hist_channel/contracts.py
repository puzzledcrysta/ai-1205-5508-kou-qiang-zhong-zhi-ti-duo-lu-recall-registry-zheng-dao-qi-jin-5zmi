"""Contracts for clinic historical implant orders and affinity recall hits."""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class ClinicOrderStat:
    clinic_id: str
    fixture_id: str
    order_count: int
    success_rate: float

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> ClinicOrderStat:
        return cls(
            clinic_id=str(raw["clinic_id"]).strip().upper(),
            fixture_id=str(raw["fixture_id"]).strip().upper(),
            order_count=max(0, int(raw["order_count"])),
            success_rate=min(1.0, max(0.0, float(raw["success_rate"]))),
        )


@dataclasses.dataclass(frozen=True)
class ClinicHistoryHit:
    fixture_id: str
    affinity_score: float
    empirical_bayes_rate: float
    clinic_orders: int
    used_global_prior: bool
    rank: int
    channel_tag: str = "clinic_hist"

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "affinity_score": self.affinity_score,
            "empirical_bayes_rate": self.empirical_bayes_rate,
            "clinic_orders": self.clinic_orders,
            "used_global_prior": self.used_global_prior,
            "rank": self.rank,
            "channel_tag": self.channel_tag,
        }
