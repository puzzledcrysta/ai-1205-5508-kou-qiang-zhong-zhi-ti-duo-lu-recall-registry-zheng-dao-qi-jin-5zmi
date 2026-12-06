"""Centered two-pass variance z-score, RRF channel merger, and max-shifted softmax."""

from __future__ import annotations

import math

from dental_implant_recall.clinic_hist_channel.contracts import ClinicHistoryHit
from dental_implant_recall.core import DentalPolicySettings
from dental_implant_recall.fixture_lex_channel.contracts import LexicalRecallHit
from dental_implant_recall.implant_rrf_merger.contracts import MergedImplantScore
from dental_implant_recall.taper_spec_channel.contracts import TaperSpecHit


def centered_zscore(samples: list[float], eps: float = 1e-8) -> list[float]:
    """Two-pass centered mean/variance standardization avoiding cancellation & 0/0."""
    if not samples:
        return []
    n = len(samples)
    mu = sum(samples) / n
    centered = [x - mu for x in samples]
    var = sum(d * d for d in centered) / n
    denom = math.sqrt(max(var, 0.0) + max(eps, 1e-12))
    return [d / denom for d in centered]


def shifted_softmax(scores: list[float], temperature: float = 1.0) -> list[float]:
    """Max-shifted softmax preventing overflow/underflow on extreme ±500 logits."""
    if not scores:
        return []
    temp = max(temperature, 1e-6)
    scaled = [s / temp for s in scores]
    top = max(scaled)
    exps = [math.exp(max(s - top, -745.0)) for s in scaled]
    total = sum(exps)
    if total <= 0.0 or not math.isfinite(total):
        return [1.0 / len(scores)] * len(scores)
    return [e / total for e in exps]


def merge_implant_channels(
    lex_hits: list[LexicalRecallHit],
    taper_hits: list[TaperSpecHit],
    hist_hits: list[ClinicHistoryHit],
    policy: DentalPolicySettings,
) -> list[MergedImplantScore]:
    """Fuse 3 heterogeneous implant recall channels via RRF + centered z-score."""
    all_ids = sorted(
        {h.fixture_id for h in lex_hits}
        | {h.fixture_id for h in taper_hits}
        | {h.fixture_id for h in hist_hits}
    )
    if not all_ids:
        return []

    lex_map = {h.fixture_id: h for h in lex_hits}
    tap_map = {h.fixture_id: h for h in taper_hits}
    his_map = {h.fixture_id: h for h in hist_hits}

    lex_z = centered_zscore(
        [lex_map[fid].tfidf_bm25_score if fid in lex_map else 0.0 for fid in all_ids],
        eps=policy.variance_eps,
    )
    tap_z = centered_zscore(
        [tap_map[fid].geometry_score if fid in tap_map else 0.0 for fid in all_ids],
        eps=policy.variance_eps,
    )
    his_z = centered_zscore(
        [his_map[fid].affinity_score if fid in his_map else 0.0 for fid in all_ids],
        eps=policy.variance_eps,
    )

    w_lex = float(policy.channel_blend.get("fixture_lex", 0.35))
    w_tap = float(policy.channel_blend.get("taper_spec", 0.35))
    w_his = float(policy.channel_blend.get("clinic_hist", 0.30))
    k_smooth = max(1, policy.rrf_smooth_k)

    merged_rows: list[tuple[str, float, float, float, dict[str, int]]] = []
    for idx, fid in enumerate(all_ids):
        src_ranks: dict[str, int] = {}
        rrf_val = 0.0
        if fid in lex_map:
            r = lex_map[fid].rank
            src_ranks["fixture_lex"] = r
            rrf_val += w_lex / (k_smooth + r)
        if fid in tap_map:
            r = tap_map[fid].rank
            src_ranks["taper_spec"] = r
            rrf_val += w_tap / (k_smooth + r)
        if fid in his_map:
            r = his_map[fid].rank
            src_ranks["clinic_hist"] = r
            rrf_val += w_his / (k_smooth + r)

        z_sum = w_lex * lex_z[idx] + w_tap * tap_z[idx] + w_his * his_z[idx]
        logit = 120.0 * rrf_val + 0.20 * math.tanh(z_sum)
        merged_rows.append((fid, round(rrf_val, 8), round(z_sum, 8), round(logit, 8), src_ranks))

    merged_rows.sort(key=lambda row: (-row[3], -row[1], row[0]))
    probs = shifted_softmax([r[3] for r in merged_rows], temperature=policy.softmax_temperature)
    return [
        MergedImplantScore(
            fixture_id=fid,
            rrf_composite=rrf_v,
            centered_z_sum=zs,
            merged_logit=lg,
            posterior_prob=round(pr, 8),
            source_ranks=sr,
            rank=pos,
        )
        for pos, ((fid, rrf_v, zs, lg, sr), pr) in enumerate(zip(merged_rows, probs), start=1)
    ]
