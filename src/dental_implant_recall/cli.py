"""Command-line interface for dental_implant_recall."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from dental_implant_recall import DentalImplantProcurementEngine
from dental_implant_recall.core import DentalRecallError
from dental_implant_recall.reg_cert_veto_gate import GATE_CRITERIA_ID, RegCertVetoGateService
from dental_implant_recall.core import ImplantLedgerDB


def _open_engine(
    ledger_path: str | None,
    audit_dir: str | None,
) -> tuple[DentalImplantProcurementEngine, tempfile.TemporaryDirectory[str] | None]:
    if ledger_path is not None:
        return DentalImplantProcurementEngine(ledger_path=ledger_path, audit_dir=audit_dir), None
    tmp = tempfile.TemporaryDirectory(prefix="dental_cli_")
    root = Path(tmp.name)
    return DentalImplantProcurementEngine(ledger_path=root / "dental.db", audit_dir=root / "audits"), tmp


def run_demo_suite(ledger_path: str | None = None, audit_dir: str | None = None) -> dict[str, Any]:
    engine, tmp = _open_engine(ledger_path, audit_dir)
    try:
        skus_doc = engine.load_sample_doc("implant_skus.json")
        queries_doc = engine.load_sample_doc("clinic_queries.json")
        certs_doc = engine.load_sample_doc("nmpa_certificates.json")

        engine.load_implant_master(
            raw_implants=skus_doc["implants"],
            alias_equivalences=skus_doc["alias_equivalences"],
            clinic_orders=skus_doc["clinic_orders"],
        )
        init_certs = certs_doc["initial_cert_ledger"]
        ep1 = engine.publish_nmpa_certs(
            edition_name="nmpa-2026-ed1",
            raw_certs=init_certs["certificates"],
            eval_ts=int(init_certs["eval_ts"]),
        )
        pools1, eval1 = engine.evaluate_clinic_queries(queries_doc["queries"], logged_ts=int(init_certs["eval_ts"]) + 50)
        pools1_cached, _ = engine.evaluate_clinic_queries(queries_doc["queries"], logged_ts=int(init_certs["eval_ts"]) + 60)

        upd = certs_doc["updated_cert_revocation"]
        merged_certs = {c["fixture_id"]: c for c in init_certs["certificates"]}
        for c in upd["certificates"]:
            merged_certs[c["fixture_id"]] = c
        ep2 = engine.publish_nmpa_certs(
            edition_name="nmpa-2026-ed2-revoke",
            raw_certs=list(merged_certs.values()),
            eval_ts=int(upd["eval_ts"]),
            expected_optimistic_ver=ep1.optimistic_ver,
        )
        pools2, eval2 = engine.evaluate_clinic_queries(queries_doc["queries"], logged_ts=int(upd["eval_ts"]) + 50)

        return {
            "task": "demo",
            "edition1": {
                "cert_epoch": ep1.cert_epoch,
                "config_hash": ep1.config_hash,
                "vetoed_fixtures": sorted(ep1.vetoed_fixtures),
            },
            "ep1_cache_hit": all(p.from_cache for p in pools1_cached),
            "ep1_metrics": {
                "ndcg_at_k": eval1.ndcg_at_k,
                "mrr": eval1.mrr,
                "f1_at_k": eval1.f1_at_k,
                "eval_code": eval1.eval_code,
            },
            "edition2": {
                "cert_epoch": ep2.cert_epoch,
                "config_hash": ep2.config_hash,
                "vetoed_fixtures": sorted(ep2.vetoed_fixtures),
            },
            "ep2_cache_invalidated": all(not p.from_cache for p in pools2),
            "ep2_q1_compliant": [c.fixture_id for c in pools2[0].compliant_choices],
            "ep2_q2_status": pools2[1].gate_status,
            "ep2_metrics": {
                "ndcg_at_k": eval2.ndcg_at_k,
                "empty_compliant_count": eval2.empty_compliant_count,
                "eval_code": eval2.eval_code,
            },
            "audit_count": len(engine.fulfill_logger.list_audits()),
        }
    finally:
        if tmp is not None:
            tmp.cleanup()


def run_degraded_suite(ledger_path: str | None = None, audit_dir: str | None = None) -> dict[str, Any]:
    engine, tmp = _open_engine(ledger_path, audit_dir)
    try:
        skus_doc = engine.load_sample_doc("implant_skus.json")
        queries_doc = engine.load_sample_doc("clinic_queries.json")
        certs_doc = engine.load_sample_doc("nmpa_certificates.json")

        engine.load_implant_master(
            raw_implants=skus_doc["implants"],
            alias_equivalences=skus_doc["alias_equivalences"],
            clinic_orders=skus_doc["clinic_orders"],
        )
        expired_all = [
            {
                "cert_no": imp["cert_no"],
                "fixture_id": imp["fixture_id"],
                "valid_until_ts": 1700000000,
                "recalled_batch": True,
                "scope_approved": False,
                "storage_hold": True,
            }
            for imp in skus_doc["implants"]
        ]
        ep1 = engine.publish_nmpa_certs("nmpa-degraded-all-expired", expired_all, eval_ts=1768005000)

        stale_rejected = False
        stale_tag = ""
        try:
            engine.publish_nmpa_certs(
                "nmpa-stale-probe",
                certs_doc["initial_cert_ledger"]["certificates"],
                eval_ts=1768005500,
                expected_optimistic_ver=0,
            )
        except DentalRecallError as exc:
            stale_rejected = True
            stale_tag = exc.err_tag

        pools, eval_res = engine.evaluate_clinic_queries(queries_doc["queries"], logged_ts=1768005100)
        flat_z = engine.rrf_merger.zscore_centered([100000.0, 100000.0, 100000.0])

        return {
            "task": "degraded",
            "cert_epoch": ep1.cert_epoch,
            "stale_lock_rejected": stale_rejected,
            "stale_err_tag": stale_tag,
            "gate_statuses": [p.gate_status for p in pools],
            "eval_code": eval_res.eval_code,
            "constant_zscore": flat_z,
        }
    finally:
        if tmp is not None:
            tmp.cleanup()


def _load_renewal_catalog(
    engine: DentalImplantProcurementEngine,
    skus_doc: dict[str, Any],
    scenario_doc: dict[str, Any],
) -> int:
    raw_implants = list(skus_doc["implants"]) + list(scenario_doc.get("extra_implants", ()))
    return engine.load_implant_master(
        raw_implants=raw_implants,
        alias_equivalences=skus_doc["alias_equivalences"],
        clinic_orders=skus_doc["clinic_orders"],
    )


def run_renewal_suite(ledger_path: str | None = None, audit_dir: str | None = None) -> dict[str, Any]:
    """端到端演示：临期续证裁定、台账缺登硬拦、审计单口径、重启恢复与并发重试幂等。"""
    from concurrent.futures import ThreadPoolExecutor

    engine, tmp = _open_engine(ledger_path, audit_dir)
    try:
        skus_doc = engine.load_sample_doc("implant_skus.json")
        scenario = engine.load_sample_doc("renewal_scenarios.json")
        _load_renewal_catalog(engine, skus_doc, scenario)

        edition = str(scenario["edition_name"])
        certs = scenario["certificates"]
        publish_eval_ts = int(scenario["publish_eval_ts"])
        ep1 = engine.publish_nmpa_certs(edition, certs, eval_ts=publish_eval_ts)

        order_reports: list[dict[str, Any]] = []
        criteria_documented = True
        criteria_terms_ok = True
        for order in scenario["orders"]:
            q = dict(order["query"])
            _, deb, aud = engine.recall_for_clinic(
                q, logged_ts=int(order["logged_ts"]), use_cache=False
            )
            compliant = [c.fixture_id for c in deb.compliant_choices]
            vetoed = dict(deb.veto_severities)
            gc = aud.gate_criteria or {}
            summary = str(gc.get("criteria_summary", ""))
            if gc.get("criteria_id") != GATE_CRITERIA_ID:
                criteria_documented = False
            if "台账缺登" not in summary or "采购时刻" not in summary or "临期" not in summary:
                criteria_terms_ok = False

            retained_ok = all(fid in compliant for fid in order.get("expect_retained", ()))
            blocked_ok = all(fid in deb.vetoed_fixtures for fid in order.get("expect_blocked", ()))
            severity_ok = all(
                vetoed.get(fid) == code for fid, code in order.get("expect_severity", {}).items()
            )
            order_reports.append(
                {
                    "key": order["key"],
                    "query_id": q["query_id"],
                    "gate_status": deb.gate_status,
                    "compliant": compliant,
                    "vetoed_severities": vetoed,
                    "audit_ref": aud.audit_ref,
                    "order_gate_consistent": aud.order_gate_consistent,
                    "expectations_met": retained_ok and blocked_ok and severity_ok,
                    "criteria_id": gc.get("criteria_id"),
                }
            )

        all_orders_ok = all(row["expectations_met"] for row in order_reports)
        all_consistent = all(row["order_gate_consistent"] is not False for row in order_reports)

        # 同版次同内容重试 → 幂等重放，不新增版次、不推进版本号。
        replay = engine.publish_nmpa_certs(
            edition,
            certs,
            eval_ts=publish_eval_ts,
            expected_optimistic_ver=ep1.optimistic_ver,
        )
        replay_ok = bool(replay.idempotent_replay) and replay.config_hash == ep1.config_hash
        editions = engine.cert_gate.list_editions()
        same_name_editions = [e for e in editions if e["edition_name"] == edition]
        replay_count_ok = len(same_name_editions) == 1
        head_after_replay = engine.cert_gate.current_head()
        replay_head_ok = int(head_after_replay["optimistic_ver"]) == ep1.optimistic_ver

        # 重启恢复：新引擎从同一 WAL 台账恢复当前禁售版次与续证事实。
        db_path = engine.ledger.ledger_path
        aud_path = engine.fulfill_logger._audit_dir
        engine2 = DentalImplantProcurementEngine(ledger_path=db_path, audit_dir=aud_path)
        _load_renewal_catalog(engine2, skus_doc, scenario)
        restored = engine2.active_cert_epoch is not None
        restored_facts_ok = False
        restart_order = scenario["orders"][0]
        restart_report = None
        if restored and engine2.active_cert_epoch is not None:
            facts = engine2.active_cert_epoch.entry_facts or {}
            safe_cert = facts.get("IMP-STR-BLT-4110")
            restored_facts_ok = (
                safe_cert is not None and safe_cert.renewal_status == "PENDING_REVIEW"
            )
            _, deb2, aud2 = engine2.recall_for_clinic(
                dict(restart_order["query"]),
                logged_ts=int(restart_order["logged_ts"]),
                use_cache=False,
            )
            restart_report = {
                "restored_edition": engine2.active_cert_epoch.edition_name,
                "compliant": [c.fixture_id for c in deb2.compliant_choices],
                "vetoed_severities": dict(deb2.veto_severities),
                "criteria_id": (aud2.gate_criteria or {}).get("criteria_id"),
            }
            restart_retain_ok = "IMP-STR-BLT-4110" in restart_report["compliant"]
        else:
            restart_retain_ok = False

        # 并发换版/重试：同一版次名并发提交相同逻辑发布，必须全部幂等且只落一个版次。
        conc_edition = "renewal-concurrent-ed"
        conc_ledger = ImplantLedgerDB(db_path)
        conc_gate = RegCertVetoGateService(ledger=conc_ledger, policy=engine.policy)

        def _concurrent_publish(_: int) -> dict[str, Any]:
            snap = conc_gate.publish_cert_edition(
                conc_edition, certs, eval_ts=publish_eval_ts
            )
            return {
                "cert_epoch": snap.cert_epoch,
                "config_hash": snap.config_hash,
                "optimistic_ver": snap.optimistic_ver,
                "idempotent_replay": snap.idempotent_replay,
            }

        with ThreadPoolExecutor(max_workers=8) as pool:
            conc_results = list(pool.map(_concurrent_publish, range(12)))
        conc_hashes = {r["config_hash"] for r in conc_results}
        conc_versions = {r["cert_epoch"] for r in conc_results}
        conc_editions = [e for e in conc_gate.list_editions() if e["edition_name"] == conc_edition]
        conc_idempotent_ok = (
            len(conc_hashes) == 1
            and len(conc_versions) == 1
            and len(conc_editions) == 1
            and all(r["optimistic_ver"] == conc_editions[0]["optimistic_ver"] for r in conc_results)
        )

        # 审计单落盘口径检查（原子 JSON 文件中必须可检索到中文口径关键词）。
        audit_files = sorted(Path(aud_path).glob("DENT-AUD-*.json")) if aud_path else []
        json_criteria_ok = False
        if audit_files:
            blob = audit_files[-1].read_text(encoding="utf-8")
            json_criteria_ok = all(
                term in blob for term in ("台账缺登", "采购时刻", "临期", "CERT_LEDGER_MISSING")
            )

        return {
            "task": "renewal-demo",
            "criteria_id": GATE_CRITERIA_ID,
            "orders": order_reports,
            "all_orders_expectations_met": all_orders_ok,
            "all_order_gates_consistent": all_consistent,
            "audit_criteria_documented": criteria_documented and criteria_terms_ok and json_criteria_ok,
            "idempotent_replay": {
                "ok": replay_ok and replay_count_ok and replay_head_ok,
                "replay_flag": replay.idempotent_replay,
                "same_name_edition_rows": len(same_name_editions),
                "head_optimistic_ver": head_after_replay["optimistic_ver"] if head_after_replay else None,
            },
            "restart_restore": {
                "ok": bool(restored and restored_facts_ok and restart_retain_ok),
                "restored": restored,
                "renewal_facts_restored": restored_facts_ok,
                "order_report": restart_report,
            },
            "concurrent_idempotent": {
                "ok": conc_idempotent_ok,
                "calls": len(conc_results),
                "distinct_hashes": len(conc_hashes),
                "distinct_epochs": len(conc_versions),
                "edition_rows": len(conc_editions),
                "replay_calls": sum(1 for r in conc_results if r["idempotent_replay"]),
            },
            "audit_json_files": len(audit_files),
        }
    finally:
        if tmp is not None:
            tmp.cleanup()


# 命名别名：便于外部测试/运维按业务名调用同一套临期续证演示流程
run_renewal_demo = run_renewal_suite
run_renewal_gate_suite = run_renewal_suite


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dental-implant-recall", description="Dental implant recall & NMPA veto CLI")
    parser.add_argument("--ledger", default=None)
    parser.add_argument("--audit-dir", default=None)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("demo", help="Run full 3-channel implant recall, NMPA cert expiry veto, and audit demo")
    sub.add_parser("degraded", help="Run expired-all empty pool, constant-variance, and stale lock checks")
    p_renewal = sub.add_parser(
        "renewal-demo",
        aliases=["renewal", "renewal-check"],
        help="Run near-expiry renewal adjudication, ledger-missing block, restart restore, and idempotent retry demo",
    )

    p_search = sub.add_parser("search-implants", help="Search compliant dental implants for a clinic")
    p_search.add_argument("--clinic", required=True)
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--diameter", type=float, default=4.1)
    p_search.add_argument("--length", type=float, default=10.0)
    p_search.add_argument("--bone", default="D3")
    p_search.add_argument("--conn", default="CONICAL_HEX")

    p_cert = sub.add_parser("update-cert", help="Publish NMPA certificate ledger JSON edition")
    p_cert.add_argument("--cert-file", required=True)
    p_cert.add_argument("--edition", required=True)

    sub.add_parser("audit-log", help="List persisted NMPA compliance exclusion audits")

    args = parser.parse_args(argv)
    if args.subcommand == "demo":
        out = run_demo_suite(args.ledger, args.audit_dir)
    elif args.subcommand == "degraded":
        out = run_degraded_suite(args.ledger, args.audit_dir)
    elif args.subcommand in ("renewal-demo", "renewal", "renewal-check"):
        out = run_renewal_suite(args.ledger, args.audit_dir)
    elif args.subcommand == "search-implants":
        engine, tmp = _open_engine(args.ledger, args.audit_dir)
        try:
            skus_doc = engine.load_sample_doc("implant_skus.json")
            certs_doc = engine.load_sample_doc("nmpa_certificates.json")
            engine.load_implant_master(skus_doc["implants"], skus_doc["alias_equivalences"], skus_doc["clinic_orders"])
            init = certs_doc["initial_cert_ledger"]
            engine.publish_nmpa_certs("cli-init", init["certificates"], eval_ts=int(init["eval_ts"]))
            _, deb, aud = engine.recall_for_clinic(
                {
                    "query_id": "CLI-DENT-1",
                    "clinic_id": args.clinic,
                    "search_text": args.query,
                    "target_diameter_mm": args.diameter,
                    "target_length_mm": args.length,
                    "bone_density": args.bone,
                    "preferred_connection": args.conn,
                },
                logged_ts=int(init["eval_ts"]) + 20,
            )
            out = {
                "gate_status": deb.gate_status,
                "compliant": [c.to_dict() for c in deb.compliant_choices],
                "audit": aud.to_dict(),
            }
        finally:
            if tmp is not None:
                tmp.cleanup()
    elif args.subcommand == "update-cert":
        engine, tmp = _open_engine(args.ledger, args.audit_dir)
        try:
            doc = json.loads(Path(args.cert_file).read_text(encoding="utf-8"))
            ledger_block = doc.get("initial_cert_ledger") or doc
            snap = engine.publish_nmpa_certs(
                edition_name=args.edition,
                raw_certs=ledger_block["certificates"],
                eval_ts=int(ledger_block["eval_ts"]),
            )
            out = {
                "cert_epoch": snap.cert_epoch,
                "config_hash": snap.config_hash,
                "optimistic_ver": snap.optimistic_ver,
                "vetoed_fixtures": sorted(snap.vetoed_fixtures),
            }
        finally:
            if tmp is not None:
                tmp.cleanup()
    else:
        engine, tmp = _open_engine(args.ledger, args.audit_dir)
        try:
            out = {"audits": engine.fulfill_logger.list_audits()}
        finally:
            if tmp is not None:
                tmp.cleanup()

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
