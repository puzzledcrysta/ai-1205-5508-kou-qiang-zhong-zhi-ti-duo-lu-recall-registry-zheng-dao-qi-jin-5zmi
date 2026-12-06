"""Anatomical geometry RBF kernel and connection/bone-density scorer for implants."""

from __future__ import annotations

import math

from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.taper_spec_channel.contracts import TaperQuerySpec, TaperSpecHit

CONNECTION_FAMILY: dict[str, str] = {
    "CONICAL_HEX": "CONICAL",
    "CONICAL_CROSSFIT": "CONICAL",
    "INTERNAL_HEX": "HEX",
    "EXTERNAL_HEX": "HEX",
}


def compute_geometry_kernel(
    implant: ImplantSkuSpec,
    spec: TaperQuerySpec,
    sigma_d: float = 0.35,
    sigma_l: float = 1.5,
) -> tuple[float, float, float, bool, bool]:
    d_delta = abs(implant.diameter_mm - spec.target_diameter_mm)
    l_delta = abs(implant.length_mm - spec.target_length_mm)
    rbf_d = math.exp(-((d_delta / max(sigma_d, 1e-4)) ** 2))
    rbf_l = math.exp(-((l_delta / max(sigma_l, 1e-4)) ** 2))

    bone_ok = spec.bone_density.upper() in implant.bone_density_classes
    bone_score = 1.0 if bone_ok else 0.25

    pref_conn = spec.preferred_connection.upper()
    conn_exact = implant.connection_type == pref_conn
    if conn_exact:
        conn_score = 1.0
    elif CONNECTION_FAMILY.get(implant.connection_type) == CONNECTION_FAMILY.get(pref_conn):
        conn_score = 0.65
    else:
        conn_score = 0.20

    total = 0.45 * rbf_d + 0.25 * rbf_l + 0.15 * bone_score + 0.15 * conn_score
    if d_delta > spec.max_diameter_delta_mm or l_delta > spec.max_length_delta_mm:
        total *= 0.35
    return round(total, 8), round(d_delta, 4), round(l_delta, 4), bone_ok, conn_exact


def rank_taper_candidates(
    implants: list[ImplantSkuSpec],
    spec: TaperQuerySpec,
    top_k: int = 10,
    strict_tolerance: bool = False,
) -> list[TaperSpecHit]:
    if not implants:
        return []
    candidates: list[tuple[str, float, float, float, bool, bool]] = []
    for imp in implants:
        score, d_del, l_del, bone_ok, conn_ok = compute_geometry_kernel(imp, spec)
        if strict_tolerance and (d_del > spec.max_diameter_delta_mm or l_del > spec.max_length_delta_mm):
            continue
        candidates.append((imp.fixture_id, score, d_del, l_del, bone_ok, conn_ok))

    candidates.sort(key=lambda row: (-row[1], row[2], row[3], row[0]))
    return [
        TaperSpecHit(
            fixture_id=fid,
            geometry_score=sc,
            diameter_delta_mm=dd,
            length_delta_mm=ld,
            bone_compatible=bok,
            connection_matched=cok,
            rank=idx,
        )
        for idx, (fid, sc, dd, ld, bok, cok) in enumerate(candidates[:top_k], start=1)
    ]
