"""End-to-end integration tests for dental_implant_recall pipeline, CLI, and HTTP API."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from dental_implant_recall import DentalImplantProcurementEngine
from dental_implant_recall.cli import run_degraded_suite, run_demo_suite
from dental_implant_recall.server import start_dental_http_server


class TestDentalImplantEndToEnd(unittest.TestCase):
    def test_end_to_end_recall_cert_revocation_and_cache_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            eng = DentalImplantProcurementEngine(
                ledger_path=Path(tmp) / "dental.db",
                audit_dir=Path(tmp) / "audits",
            )
            skus_doc = eng.load_sample_doc("implant_skus.json")
            queries = eng.load_sample_doc("clinic_queries.json")["queries"]
            certs_doc = eng.load_sample_doc("nmpa_certificates.json")

            eng.load_implant_master(skus_doc["implants"], skus_doc["alias_equivalences"], skus_doc["clinic_orders"])
            init = certs_doc["initial_cert_ledger"]
            ep1 = eng.publish_nmpa_certs("e2e-ed1", init["certificates"], eval_ts=int(init["eval_ts"]))
            self.assertEqual(ep1.vetoed_fixtures, frozenset({"IMP-OST-TS3-4510"}))

            pools1, eval1 = eng.evaluate_clinic_queries(queries, logged_ts=int(init["eval_ts"]) + 20)
            pools1_cached, _ = eng.evaluate_clinic_queries(queries, logged_ts=int(init["eval_ts"]) + 30)
            self.assertTrue(all(p.from_cache for p in pools1_cached))
            self.assertGreater(eval1.ndcg_at_k, 0.5)
            self.assertNotIn("IMP-OST-TS3-4510", [c.fixture_id for c in pools1[0].compliant_choices])

            upd = certs_doc["updated_cert_revocation"]
            merged = {c["fixture_id"]: c for c in init["certificates"]}
            for c in upd["certificates"]:
                merged[c["fixture_id"]] = c
            ep2 = eng.publish_nmpa_certs(
                "e2e-ed2",
                list(merged.values()),
                eval_ts=int(upd["eval_ts"]),
                expected_optimistic_ver=ep1.optimistic_ver,
            )
            self.assertIn("IMP-STR-BLT-4110", ep2.vetoed_fixtures)

            pools2, _ = eng.evaluate_clinic_queries(queries, logged_ts=int(upd["eval_ts"]) + 20)
            self.assertTrue(all(not p.from_cache for p in pools2))
            self.assertNotIn("IMP-STR-BLT-4110", [c.fixture_id for c in pools2[0].compliant_choices])
            self.assertIn("IMP-STR-BLT-3312", pools2[1].vetoed_fixtures)
            self.assertNotIn("IMP-STR-BLT-3312", [c.fixture_id for c in pools2[1].compliant_choices])

    def test_cli_demo_and_degraded_functions(self) -> None:
        demo = run_demo_suite()
        self.assertTrue(demo["ep1_cache_hit"])
        self.assertTrue(demo["ep2_cache_invalidated"])
        self.assertGreaterEqual(demo["audit_count"], 4)

        deg = run_degraded_suite()
        self.assertTrue(deg["stale_lock_rejected"])
        self.assertEqual(deg["eval_code"], "NO_COMPLIANT_FIXTURES")
        self.assertEqual(deg["constant_zscore"], [0.0, 0.0, 0.0])

    def test_cli_subprocess_demo_and_degraded(self) -> None:
        proj_root = Path(__file__).resolve().parents[1]
        for sub in ("demo", "degraded"):
            proc = subprocess.run(
                [sys.executable, "-m", "dental_implant_recall.cli", sub],
                cwd=str(proj_root),
                env={"PYTHONPATH": str(proj_root / "src")},
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["task"], sub)

    def test_live_http_endpoints_and_cert_version_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = start_dental_http_server(
                address="127.0.0.1",
                port=0,
                ledger_path=Path(tmp) / "http_dental.db",
                audit_dir=Path(tmp) / "auds",
            )
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
                    raw = json.dumps(body).encode("utf-8") if body is not None else None
                    hdr = {"Content-Type": "application/json"} if body is not None else {}
                    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=raw, headers=hdr, method=method)
                    try:
                        with urllib.request.urlopen(req, timeout=3) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as err:
                        return err.code, json.loads(err.read().decode("utf-8"))

                st, health = call("GET", "/healthz")
                self.assertEqual(st, 200)
                self.assertTrue(health["ok"])

                st, routes = call("GET", "/routes")
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(routes["data"]["routes"]), 8)

                certs = DentalImplantProcurementEngine.load_sample_doc("nmpa_certificates.json")["initial_cert_ledger"]
                queries = DentalImplantProcurementEngine.load_sample_doc("clinic_queries.json")["queries"]

                st, pub = call(
                    "POST",
                    "/dental/v1/certs/publish",
                    {"edition_name": "http-ed1", "certificates": certs["certificates"], "eval_ts": certs["eval_ts"]},
                )
                self.assertEqual(st, 200)
                self.assertEqual(pub["data"]["optimistic_ver"], 1)

                st, rec = call("POST", "/dental/v1/recall", queries[0])
                self.assertEqual(st, 200)
                self.assertEqual(rec["data"]["gate_status"], "COMPLIANT_AVAILABLE")

                st, stale = call(
                    "POST",
                    "/dental/v1/certs/revoke",
                    {
                        "edition_name": "http-stale-rev",
                        "revocations": [{"fixture_id": "IMP-DEN-SL-4110"}],
                        "expected_optimistic_ver": 0,
                    },
                )
                self.assertEqual(st, 409)
                self.assertEqual(stale["code"], "STALE_CERT_EPOCH_LOCK")

                st, ev = call("POST", "/dental/v1/eval/metrics", {"queries": queries})
                self.assertEqual(st, 200)
                self.assertEqual(ev["data"]["metrics"]["eval_code"], "OK")

                st, auds = call("GET", "/dental/v1/audit/records")
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(auds["data"]["audits"]), 1)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_wal_persists_cert_head_across_restarts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "reopen.db"
            e1 = DentalImplantProcurementEngine(ledger_path=db, audit_dir=Path(tmp) / "a")
            certs = e1.load_sample_doc("nmpa_certificates.json")["initial_cert_ledger"]
            snap = e1.publish_nmpa_certs("persist-ed", certs["certificates"], eval_ts=int(certs["eval_ts"]))

            e2 = DentalImplantProcurementEngine(ledger_path=db, audit_dir=Path(tmp) / "a")
            head = e2.cert_gate.current_head()
            self.assertEqual(head["config_hash"], snap.config_hash)

    def test_alias_normalize_http_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = start_dental_http_server(address="127.0.0.1", port=0, ledger_path=Path(tmp) / "al.db")
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/dental/v1/aliases/normalize",
                    data=json.dumps({"terms": ["士卓曼骨水平", "straumann blt", "Ø4.1x10mm", "4.1*10"]}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                norm = body["data"]["normalized"]
                self.assertEqual(norm["士卓曼骨水平"], norm["straumann blt"])
                self.assertEqual(norm["Ø4.1x10mm"], norm["4.1*10"])
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
