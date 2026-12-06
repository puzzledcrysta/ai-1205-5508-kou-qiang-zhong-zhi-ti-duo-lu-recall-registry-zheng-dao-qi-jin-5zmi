"""Gamma-power IPS exposure debiasing, NMPA veto gating, and safe IR/F1 metrics."""

from __future__ import annotations

import math

from dental_implant_recall.core import DentalPolicySettings
from dental_implant_recall.dental_ips_debiaser.contracts import (
    CompliantImplantChoice,
    ImplantEvalMetrics,
)
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.implant_rrf_merger.contracts import MergedImplantScore
from dental_implant_recall.reg_cert_veto_gate.contracts import CertEpochSnapshot, OrderGateResult


def filter_and_debias_implants(
    merged_items: list[MergedImplantScore],
    catalog: dict[str, ImplantSkuSpec],
    cert_epoch: CertEpochSnapshot | None,
    policy: DentalPolicySettings,
    order_gate: OrderGateResult | None = None,
) -> tuple[list[CompliantImplantChoice], list[str], dict[str, str]]:
    """Apply NMPA cert veto gate (edition epoch + order-time renewal ruling) and IPS debiasing."""
    vetoed_set = set(cert_epoch.vetoed_fixtures if cert_epoch else frozenset())
    decisions = dict(cert_epoch.decisions) if cert_epoch else {}

    if order_gate is not None:
        # 订单时刻裁定（采购时刻 + 续证事实 + 台账缺登）与版次门禁取并集，
        # 订单裁决的严重度码优先用于审计留痕。
        vetoed_set |= set(order_gate.vetoed_fixtures)
        decisions.update(order_gate.decisions)

    compliant_raw: list[tuple[MergedImplantScore, ImplantSkuSpec, float]] = []
    vetoed_ids: list[str] = []
    severity_map: dict[str, str] = {}

    for item in merged_items:
        if item.fixture_id in vetoed_set:
            vetoed_ids.append(item.fixture_id)
            dec = decisions.get(item.fixture_id)
            severity_map[item.fixture_id] = dec.severity_code if dec else "NMPA_VETO"
            continue
        spec = catalog.get(item.fixture_id)
        if spec is None:
            # 召回候选缺少商品主数据，同样不得进入可采结果，并保证划分守恒可审计。
            vetoed_ids.append(item.fixture_id)
            severity_map[item.fixture_id] = "CATALOG_MASTER_MISSING"
            continue
        p_clip = max(spec.portal_propensity, policy.ips_propensity_floor)
        raw_mult = (1.0 / p_clip) ** policy.ips_gamma
        compliant_raw.append((item, spec, raw_mult))

    if not compliant_raw:
        return [], sorted(vetoed_ids), severity_map

    mean_mult = sum(w for _, _, w in compliant_raw) / len(compliant_raw)
    reranked: list[tuple[str, str, float, float, int, float]] = []
    for item, spec, raw_mult in compliant_raw:
        norm_mult = raw_mult / max(mean_mult, 1e-9)
        utility = item.rrf_composite * 120.0 * (1.0 + 0.40 * norm_mult * spec.clinical_score)
        reranked.append(
            (
                item.fixture_id,
                spec.cert_no,
                round(utility, 8),
                round(norm_mult, 6),
                spec.portal_slot,
                spec.portal_propensity,
            )
        )

    reranked.sort(key=lambda row: (-row[2], row[0]))
    choices = [
        CompliantImplantChoice(
            fixture_id=fid,
            cert_no=cno,
            debiased_utility=util,
            ips_multiplier=mult,
            portal_slot=slot,
            portal_propensity=prop,
            rank=idx,
        )
        for idx, (fid, cno, util, mult, slot, prop) in enumerate(reranked, start=1)
    ]
    return choices, sorted(vetoed_ids), severity_map


def safe_implant_eval_metrics(
    pools: list[tuple[list[CompliantImplantChoice], tuple[str, ...]]],
    k: int = 5,
) -> ImplantEvalMetrics:
    """Compute NDCG@K, MRR, and F1@K safely when compliant pool or labels are empty."""
    if not pools:
        return ImplantEvalMetrics(0.0, 0.0, 0.0, "NO_QUERIES", 0, 0)

    sum_ndcg = 0.0
    sum_mrr = 0.0
    sum_f1 = 0.0
    evaluated = 0
    empty_cnt = 0

    for choices, relevant in pools:
        rel_set = set(relevant)
        if not choices or not rel_set:
            empty_cnt += 1
            continue
        evaluated += 1
        top_k = choices[:k]
        hits = 0
        dcg = 0.0
        rr = 0.0
        for idx, ch in enumerate(top_k, start=1):
            if ch.fixture_id in rel_set:
                hits += 1
                dcg += 1.0 / math.log2(idx + 1.0)
                if rr == 0.0:
                    rr = 1.0 / idx
        ideal_len = min(len(rel_set), k)
        idcg = sum(1.0 / math.log2(i + 1.0) for i in range(1, ideal_len + 1))
        prec = hits / max(len(top_k), 1)
        rec = hits / len(rel_set)
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0.0 else 0.0
        sum_ndcg += (dcg / idcg) if idcg > 0.0 else 0.0
        sum_mrr += rr
        sum_f1 += f1

    if evaluated == 0:
        return ImplantEvalMetrics(0.0, 0.0, 0.0, "NO_COMPLIANT_FIXTURES", empty_cnt, 0)

    code = "PARTIAL_EMPTY_COMPLIANT" if empty_cnt > 0 else "OK"
    return ImplantEvalMetrics(
        ndcg_at_k=round(sum_ndcg / evaluated, 6),
        mrr=round(sum_mrr / evaluated, 6),
        f1_at_k=round(sum_f1 / evaluated, 6),
        eval_code=code,
        empty_compliant_count=empty_cnt,
        evaluated_queries=evaluated,
    )
