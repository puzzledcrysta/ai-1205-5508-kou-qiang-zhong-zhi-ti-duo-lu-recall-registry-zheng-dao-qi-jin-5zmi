"""Contracts for implant geometry/bone-density compatibility specs and channel hits."""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class TaperQuerySpec:
    target_diameter_mm: float
    target_length_mm: float
    bone_density: str
    preferred_connection: str
    max_diameter_delta_mm: float = 0.6
    max_length_delta_mm: float = 2.0


@dataclasses.dataclass(frozen=True)
class TaperSpecHit:
    fixture_id: str
    geometry_score: float
    diameter_delta_mm: float
    length_delta_mm: float
    bone_compatible: bool
    connection_matched: bool
    rank: int
    channel_tag: str = "taper_spec"

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "geometry_score": self.geometry_score,
            "diameter_delta_mm": self.diameter_delta_mm,
            "length_delta_mm": self.length_delta_mm,
            "bone_compatible": self.bone_compatible,
            "connection_matched": self.connection_matched,
            "rank": self.rank,
            "channel_tag": self.channel_tag,
        }
