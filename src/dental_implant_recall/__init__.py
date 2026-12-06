"""Top-level pipeline orchestrator for dental_implant_recall."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dental_implant_recall.clinic_hist_channel import ClinicHistChannelService
from dental_implant_recall.core import DentalPolicySettings, ImplantLedgerDB, load_dental_policy
from dental_implant_recall.dental_ips_debiaser import (
    DebiasedImplantPool,
    DentalIpsDebiaserService,
    ImplantEvalMetrics,
)
from dental_implant_recall.fixture_lex_channel import FixtureLexChannelService, ImplantSkuSpec
from dental_implant_recall.implant_fulfill_log import ImplantFulfillAudit, ImplantFulfillLogService
from dental_implant_recall.implant_rrf_merger import ImplantRrfMergerService, MergedImplantPool
from dental_implant_recall.reg_cert_veto_gate import CertEpochSnapshot, RegCertVetoGateService
from dental_implant_recall.taper_spec_channel import TaperQuerySpec, TaperSpecChannelService


class DentalImplantProcurementEngine:
    """Orchestrates 3-channel dental implant recall, NMPA cert veto gate, IPS debiasing, and audit."""

    def __init__(
        self,
        ledger_path: str | Path,
        audit_dir: str | Path | None = None,
        policy_file: str | Path | None = None,
    ) -> None:
        self.policy: DentalPolicySettings = load_dental_policy(policy_file)
        self.ledger = ImplantLedgerDB(ledger_path)
        self.lex_channel = FixtureLexChannelService()
        self.taper_channel = TaperSpecChannelService()
        self.hist_channel = ClinicHistChannelService()
        self.cert_gate = RegCertVetoGateService(ledger=self.ledger, policy=self.policy)
        self.rrf_merger = ImplantRrfMergerService(policy=self.policy)
        self.ips_debiaser = DentalIpsDebiaserService(policy=self.policy)
        self.fulfill_logger = ImplantFulfillLogService(ledger=self.ledger, audit_dir=audit_dir)
        self.implant_catalog: dict[str, ImplantSkuSpec] = {}
        self.active_cert_epoch: CertEpochSnapshot | None = None

    def load_implant_master(
        self,
        raw_implants: list[dict[str, Any]],
        alias_equivalences: list[list[str]] | None = None,
        clinic_orders: list[dict[str, Any]] | None = None,
    ) -> int:
        specs = [ImplantSkuSpec.from_dict(r) for r in raw_implants]
        self.implant_catalog = {s.fixture_id: s for s in specs}
        if alias_equivalences:
            self.lex_channel.load_alias_equivalences(alias_equivalences)
        self.lex_channel.register_implants(specs)
        self.taper_channel.register_implants(specs)
        self.hist_channel.register_implants(specs)
        if clinic_orders:
            self.hist_channel.load_orders(clinic_orders)
        return len(specs)

    def publish_nmpa_certs(
        self,
        edition_name: str,
        raw_certs: list[dict[str, Any]],
        eval_ts: int,
        expected_optimistic_ver: int | None = None,
    ) -> CertEpochSnapshot:
        snap = self.cert_gate.publish_cert_edition(
            edition_name=edition_name,
            raw_certs=raw_certs,
            eval_ts=eval_ts,
            expected_optimistic_ver=expected_optimistic_ver,
        )
        self.active_cert_epoch = snap
        return snap

    def recall_for_clinic(
        self,
        query_doc: dict[str, Any],
        logged_ts: int,
        top_k: int = 10,
        use_cache: bool = True,
    ) -> tuple[MergedImplantPool, DebiasedImplantPool, ImplantFulfillAudit]:
        qid = str(query_doc["query_id"])
        cid = str(query_doc["clinic_id"])
        search_text = str(query_doc["search_text"])
        spec = TaperQuerySpec(
            target_diameter_mm=float(query_doc["target_diameter_mm"]),
            target_length_mm=float(query_doc["target_length_mm"]),
            bone_density=str(query_doc["bone_density"]),
            preferred_connection=str(query_doc["preferred_connection"]),
        )
        lex_hits = self.lex_channel.recall(search_text, top_k=top_k)
        tap_hits = self.taper_channel.recall(spec, top_k=top_k)
        his_hits = self.hist_channel.recall(cid, top_k=top_k)

        merged = self.rrf_merger.merge(
            query_id=qid,
            lex_hits=lex_hits,
            taper_hits=tap_hits,
            hist_hits=his_hits,
            cert_epoch=self.active_cert_epoch,
            use_cache=use_cache,
        )
        debiased = self.ips_debiaser.debias_and_gate(
            clinic_id=cid,
            merged_pool=merged,
            catalog=self.implant_catalog,
            cert_epoch=self.active_cert_epoch,
            use_cache=use_cache,
        )
        audit = self.fulfill_logger.record_audit(
            merged_pool=merged,
            debiased_pool=debiased,
            catalog=self.implant_catalog,
            cert_epoch=self.active_cert_epoch,
            logged_ts=logged_ts,
        )
        return merged, debiased, audit

    def evaluate_clinic_queries(
        self,
        queries: list[dict[str, Any]],
        logged_ts: int,
        k: int = 5,
    ) -> tuple[list[DebiasedImplantPool], ImplantEvalMetrics]:
        pools: list[DebiasedImplantPool] = []
        rel_map: dict[str, tuple[str, ...]] = {}
        for q in queries:
            _, deb, _ = self.recall_for_clinic(q, logged_ts=logged_ts, use_cache=True)
            pools.append(deb)
            rel_map[str(q["query_id"])] = tuple(str(x).upper() for x in q.get("relevant_fixtures", ()))
        metrics = self.ips_debiaser.evaluate(pools, rel_map, k=k)
        return pools, metrics

    @staticmethod
    def load_sample_doc(filename: str) -> dict[str, Any]:
        sample_dir = Path(__file__).resolve().parents[2] / "sample_data"
        return json.loads((sample_dir / filename).read_text(encoding="utf-8"))


__all__ = ["DentalImplantProcurementEngine"]
