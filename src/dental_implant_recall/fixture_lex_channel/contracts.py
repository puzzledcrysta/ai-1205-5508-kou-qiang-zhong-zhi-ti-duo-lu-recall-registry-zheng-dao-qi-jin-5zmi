"""Contracts for dental implant SKU specs, alias equivalence groups, and lexical hits."""

from __future__ import annotations

import dataclasses
from typing import Any


@dataclasses.dataclass(frozen=True)
class ImplantSkuSpec:
    fixture_id: str
    brand: str
    model_name: str
    surface: str
    connection_type: str
    diameter_mm: float
    length_mm: float
    bone_density_classes: tuple[str, ...]
    spec_aliases: tuple[str, ...]
    clinical_score: float
    portal_slot: int
    portal_propensity: float
    cert_no: str

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ImplantSkuSpec:
        return cls(
            fixture_id=str(raw["fixture_id"]).strip().upper(),
            brand=str(raw["brand"]).strip(),
            model_name=str(raw["model_name"]).strip(),
            surface=str(raw["surface"]).strip(),
            connection_type=str(raw["connection_type"]).strip().upper(),
            diameter_mm=float(raw["diameter_mm"]),
            length_mm=float(raw["length_mm"]),
            bone_density_classes=tuple(str(b).strip().upper() for b in raw.get("bone_density_classes", ()) if str(b).strip()),
            spec_aliases=tuple(str(a).strip().lower() for a in raw.get("spec_aliases", ()) if str(a).strip()),
            clinical_score=float(raw["clinical_score"]),
            portal_slot=int(raw["portal_slot"]),
            portal_propensity=float(raw["portal_propensity"]),
            cert_no=str(raw["cert_no"]).strip().upper(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "brand": self.brand,
            "model_name": self.model_name,
            "surface": self.surface,
            "connection_type": self.connection_type,
            "diameter_mm": self.diameter_mm,
            "length_mm": self.length_mm,
            "bone_density_classes": list(self.bone_density_classes),
            "spec_aliases": list(self.spec_aliases),
            "clinical_score": self.clinical_score,
            "portal_slot": self.portal_slot,
            "portal_propensity": self.portal_propensity,
            "cert_no": self.cert_no,
        }


@dataclasses.dataclass(frozen=True)
class FixtureAliasGroup:
    canonical_rep: str
    alias_members: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class LexicalRecallHit:
    fixture_id: str
    tfidf_bm25_score: float
    matched_canonical_tokens: tuple[str, ...]
    rank: int
    channel_tag: str = "fixture_lex"
