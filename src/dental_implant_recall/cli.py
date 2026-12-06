"""Command-line interface for dental_implant_recall."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from dental_implant_recall import DentalImplantProcurementEngine
from dental_implant_recall.core import DentalRecallError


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


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dental-implant-recall", description="Dental implant recall & NMPA veto CLI")
    parser.add_argument("--ledger", default=None)
    parser.add_argument("--audit-dir", default=None)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("demo", help="Run full 3-channel implant recall, NMPA cert expiry veto, and audit demo")
    sub.add_parser("degraded", help="Run expired-all empty pool, constant-variance, and stale lock checks")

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
