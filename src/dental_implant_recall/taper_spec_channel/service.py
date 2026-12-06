"""Public service facade for implant taper & anatomical geometry recall channel."""

from __future__ import annotations

from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.taper_spec_channel.contracts import TaperQuerySpec, TaperSpecHit
from dental_implant_recall.taper_spec_channel.geometry_scorer import (
    compute_geometry_kernel,
    rank_taper_candidates,
)


class TaperSpecChannelService:
    """Scores and retrieves dental implants by geometric taper, bone density, and connection fit."""

    def __init__(self, implants: list[ImplantSkuSpec] | None = None) -> None:
        self._implants: list[ImplantSkuSpec] = list(implants) if implants else []

    def register_implants(self, implants: list[ImplantSkuSpec]) -> int:
        self._implants = list(implants)
        return len(self._implants)

    def recall(
        self,
        spec: TaperQuerySpec,
        top_k: int = 10,
        strict_tolerance: bool = False,
    ) -> list[TaperSpecHit]:
        return rank_taper_candidates(
            implants=self._implants,
            spec=spec,
            top_k=top_k,
            strict_tolerance=strict_tolerance,
        )

    def inspect_fit(self, fixture_id: str, spec: TaperQuerySpec) -> TaperSpecHit | None:
        fid_upper = fixture_id.strip().upper()
        for imp in self._implants:
            if imp.fixture_id == fid_upper:
                sc, dd, ld, bok, cok = compute_geometry_kernel(imp, spec)
                return TaperSpecHit(
                    fixture_id=fid_upper,
                    geometry_score=sc,
                    diameter_delta_mm=dd,
                    length_delta_mm=ld,
                    bone_compatible=bok,
                    connection_matched=cok,
                    rank=1,
                )
        return None
