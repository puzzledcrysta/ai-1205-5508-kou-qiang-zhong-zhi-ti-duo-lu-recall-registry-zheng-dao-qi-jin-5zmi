"""Empirical Bayes clinic-to-fixture affinity estimator with global popularity prior."""

from __future__ import annotations

import math
from collections import defaultdict

from dental_implant_recall.clinic_hist_channel.contracts import ClinicHistoryHit, ClinicOrderStat
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec


def build_clinic_matrix(
    orders: list[ClinicOrderStat],
) -> tuple[dict[str, dict[str, ClinicOrderStat]], dict[str, int], dict[str, float]]:
    by_clinic: dict[str, dict[str, ClinicOrderStat]] = defaultdict(dict)
    global_counts: dict[str, int] = defaultdict(int)
    global_success_weighted: dict[str, float] = defaultdict(float)

    for order in orders:
        by_clinic[order.clinic_id][order.fixture_id] = order
        global_counts[order.fixture_id] += order.order_count
        global_success_weighted[order.fixture_id] += order.order_count * order.success_rate

    global_rates: dict[str, float] = {}
    for fid, total in global_counts.items():
        if total > 0:
            global_rates[fid] = global_success_weighted[fid] / total
        else:
            global_rates[fid] = 0.85
    return dict(by_clinic), dict(global_counts), global_rates


def score_clinic_affinity(
    clinic_id: str,
    implants: list[ImplantSkuSpec],
    by_clinic: dict[str, dict[str, ClinicOrderStat]],
    global_counts: dict[str, int],
    global_rates: dict[str, float],
    prior_strength: float = 10.0,
    top_k: int = 10,
) -> list[ClinicHistoryHit]:
    if not implants:
        return []
    cid = clinic_id.strip().upper()
    clinic_map = by_clinic.get(cid, {})
    max_global = max(global_counts.values()) if global_counts else 1
    clinic_total_orders = sum(s.order_count for s in clinic_map.values())

    scored: list[tuple[str, float, float, int, bool]] = []
    for imp in implants:
        fid = imp.fixture_id
        stat = clinic_map.get(fid)
        prior_rate = global_rates.get(fid, imp.clinical_score)
        global_pop = math.log1p(global_counts.get(fid, 0)) / max(math.log1p(max_global), 1e-6)

        if stat is not None and stat.order_count > 0:
            n = stat.order_count
            eb_rate = (n * stat.success_rate + prior_strength * prior_rate) / (n + prior_strength)
            share = n / max(clinic_total_orders, 1)
            affinity = 0.55 * eb_rate + 0.30 * math.sqrt(share) + 0.15 * global_pop
            scored.append((fid, round(affinity, 8), round(eb_rate, 6), n, False))
        else:
            eb_rate = prior_rate
            affinity = 0.65 * eb_rate + 0.35 * global_pop
            scored.append((fid, round(affinity, 8), round(eb_rate, 6), 0, True))

    scored.sort(key=lambda item: (-item[1], -item[3], item[0]))
    return [
        ClinicHistoryHit(
            fixture_id=fid,
            affinity_score=sc,
            empirical_bayes_rate=eb,
            clinic_orders=cnt,
            used_global_prior=used_prior,
            rank=idx,
        )
        for idx, (fid, sc, eb, cnt, used_prior) in enumerate(scored[:top_k], start=1)
    ]
