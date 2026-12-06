"""Contracts for merged multi-channel dental implant recall scores."""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class MergedImplantScore:
    fixture_id: str
    rrf_composite: float
    centered_z_sum: float
    merged_logit: float
    posterior_prob: float
    source_ranks: dict[str, int]
    rank: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "rrf_composite": self.rrf_composite,
            "centered_z_sum": self.centered_z_sum,
            "merged_logit": self.merged_logit,
            "posterior_prob": self.posterior_prob,
            "source_ranks": dict(self.source_ranks),
            "rank": self.rank,
        }


@dataclasses.dataclass(frozen=True)
class MergedImplantPool:
    query_id: str
    cert_epoch: int
    config_hash: str
    from_cache: bool
    items: tuple[MergedImplantScore, ...]
