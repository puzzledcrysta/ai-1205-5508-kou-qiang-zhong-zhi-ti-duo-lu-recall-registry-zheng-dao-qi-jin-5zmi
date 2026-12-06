"""Tests for M8: near-expiry renewal adjudication, ledger-missing blocking,
audit criteria disclosure, edition restoration across restart, and idempotent
concurrent edition retries."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dental_implant_recall.core import CertVersionConflict, ImplantLedgerDB
from dental_implant_recall import DentalImplantProcurementEngine
from dental_implant_recall.cli import run_renewal_suite
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.reg_cert_veto_gate import (
    CERT_LEDGER_MISSING,
    CERT_NEAR_EXPIRY_RENEWAL_PENDING,
    CERT_RENEWAL_REJECTED,
    GATE_CRITERIA_ID,
    OrderGateContext,
    RegCertVetoGateService,
)
from dental_implant_recall.reg_cert_veto_gate.contracts import NmpaCertificateEntry
from dental_implant_recall.reg_cert_veto_gate.renewal_policy import adjudicate_order_gate
from dental_implant_recall.server import start_dental_http_server


def _policy_dict(**overrides) -> dict:
    params = {
        "near_expiry_window_seconds": 10_000,
        "renewal_pending_cover_seconds": 50,
        "renewal_pending_block_on_coverage_gap": True,
        "enforce_ledger_registration": True,
        "veto_severity_order": [
            "RECALLED_BATCH",
            "CERT_EXPIRED",
            CERT_LEDGER_MISSING,
            CERT_RENEWAL_REJECTED,
            "SCOPE_MISMATCH",
            "COLD_STORAGE_HOLD",
            CERT_NEAR_EXPIRY_RENEWAL_PENDING,
        ],
    }
    params.update(overrides)
    return params


def _entry(**overrides) -> NmpaCertificateEntry:
    base = dict(
        cert_no="NMPA-T",
        fixture_id="IMP-T",
        valid_until_ts=1000,
        recalled_batch=False,
        scope_approved=True,
        storage_hold=False,
        renewal_status="PENDING_REVIEW",
        renewal_submitted_ts=800,
    )
    base.update(overrides)
    return NmpaCertificateEntry(**base)


class TestRenewalAdjudicator(unittest.TestCase):
    def test_ledger_missing_fixture_hard_blocked(self) -> None:
        ctx = OrderGateContext(purchase_ts=900)
        result = adjudicate_order_gate(["IMP-GONE"], {}, ctx, _policy_dict())
        self.assertIn("IMP-GONE", result.vetoed_fixtures)
        dec = result.decisions["IMP-GONE"]
        self.assertEqual(dec.severity_code, CERT_LEDGER_MISSING)
        self.assertEqual(dec.admission, "BLOCKED")
        self.assertIn(CERT_LEDGER_MISSING, dec.matched_rules)
        self.assertTrue(any("台账缺登" in line for line in dec.detail["basis"]))

    def test_natural_expiry_boundary_blocks_immediately(self) -> None:
        ctx = OrderGateContext(purchase_ts=1000, surgery_ts=1000)
        dec = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": _entry(valid_until_ts=1000)}, ctx, _policy_dict()
        ).decisions["IMP-T"]
        self.assertTrue(dec.vetoed)
        self.assertEqual(dec.severity_code, "CERT_EXPIRED")

    def test_pending_renewal_covered_by_surgery_date_is_retained(self) -> None:
        # P=900, V=1000（临期），手术日 950 <= V → 现证覆盖手术窗口 → 保留
        ctx = OrderGateContext(purchase_ts=900, surgery_ts=950)
        result = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": _entry()}, ctx, _policy_dict()
        )
        dec = result.decisions["IMP-T"]
        self.assertFalse(dec.vetoed, dec.detail)
        self.assertEqual(dec.severity_code, "COMPLIANT")
        self.assertIn("NEAR_EXPIRY_PENDING_COVERED_RETAINED", dec.advisory_codes)
        self.assertIn("IMP-T", result.admitted_fixtures)

    def test_pending_renewal_coverage_gap_blocks(self) -> None:
        # 手术日 1100 越过到期日 1000，续证未决且无获批事实 → 拦截
        ctx = OrderGateContext(purchase_ts=900, surgery_ts=1100)
        result = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": _entry()}, ctx, _policy_dict()
        )
        dec = result.decisions["IMP-T"]
        self.assertTrue(dec.vetoed)
        self.assertEqual(dec.severity_code, CERT_NEAR_EXPIRY_RENEWAL_PENDING)
        self.assertFalse(dec.detail["coverage_within_validity"])
        self.assertTrue(dec.detail["renewal_timely_filed"])

    def test_pending_without_surgery_uses_purchase_plus_stock_cover(self) -> None:
        retained_ctx = OrderGateContext(purchase_ts=900, stock_cover_seconds=50)
        blocked_ctx = OrderGateContext(purchase_ts=900, stock_cover_seconds=200)
        retained = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": _entry()}, retained_ctx, _policy_dict()
        ).decisions["IMP-T"]
        blocked = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": _entry()}, blocked_ctx, _policy_dict()
        ).decisions["IMP-T"]
        self.assertFalse(retained.vetoed)
        self.assertTrue(blocked.vetoed)
        self.assertEqual(blocked.severity_code, CERT_NEAR_EXPIRY_RENEWAL_PENDING)

    def test_approved_renewal_retains_near_expiry_model(self) -> None:
        ctx = OrderGateContext(purchase_ts=900, surgery_ts=5000)
        entry = _entry(
            renewal_status="APPROVED",
            renewal_submitted_ts=700,
            renewal_decision_ts=850,
            renewed_valid_until_ts=9_999_999,
        )
        dec = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": entry}, ctx, _policy_dict()
        ).decisions["IMP-T"]
        self.assertFalse(dec.vetoed, dec.detail)
        self.assertIn("NEAR_EXPIRY_RENEWAL_APPROVED_RETAINED", dec.advisory_codes)

    def test_rejected_renewal_blocks(self) -> None:
        ctx = OrderGateContext(purchase_ts=900, surgery_ts=950)
        entry = _entry(renewal_status="REJECTED")
        dec = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": entry}, ctx, _policy_dict()
        ).decisions["IMP-T"]
        self.assertEqual(dec.severity_code, CERT_RENEWAL_REJECTED)

    def test_recalled_batch_still_wins_precedence_with_renewal_gap(self) -> None:
        ctx = OrderGateContext(purchase_ts=900, surgery_ts=1100)
        entry = _entry(recalled_batch=True, valid_until_ts=1000)
        dec = adjudicate_order_gate(
            ["IMP-T"], {"IMP-T": entry}, ctx, _policy_dict()
        ).decisions["IMP-T"]
        self.assertEqual(dec.severity_code, "RECALLED_BATCH")
        self.assertIn(CERT_NEAR_EXPIRY_RENEWAL_PENDING, dec.matched_rules)
        self.assertIn("RECALLED_BATCH", dec.matched_rules)

    def test_criteria_payload_documents_policy_and_rules(self) -> None:
        ctx = OrderGateContext(purchase_ts=900, surgery_ts=1100)
        result = adjudicate_order_gate(
            ["IMP-T", "IMP-MISS"],
            {"IMP-T": _entry()},
            ctx,
            _policy_dict(),
        )
        payload = result.criteria_payload()
        self.assertEqual(payload["criteria_id"], GATE_CRITERIA_ID)
        self.assertIn("台账缺登", payload["criteria_summary"])
        self.assertIn("采购时刻", payload["criteria_summary"])
        self.assertIn("临期", payload["criteria_summary"])
        codes = {rule["code"] for rule in payload["rules"]}
        self.assertIn(CERT_LEDGER_MISSING, codes)
        self.assertIn(CERT_NEAR_EXPIRY_RENEWAL_PENDING, codes)
        self.assertEqual(payload["coverage_deadline_ts"], 1100)
        self.assertEqual(len(payload["adjudication"]), 2)


class TestEngineRenewalFlow(unittest.TestCase):
    def _engine(self, tmp: str) -> DentalImplantProcurementEngine:
        return DentalImplantProcurementEngine(
            ledger_path=Path(tmp) / "renewal.db",
            audit_dir=Path(tmp) / "audits",
        )

    def _load_small_catalog(self, engine: DentalImplantProcurementEngine) -> None:
        implants = [
            ImplantSkuSpec(
                "IMP-A", "BrandA", "Model A Ø4.1x10", "SLA", "CONICAL_HEX",
                4.1, 10.0, ("D2", "D3"), ("4.1*10",), 0.9, 1, 0.8, "C-A",
            ),
            ImplantSkuSpec(
                "IMP-MISS", "BrandM", "Model M Ø4.1x10", "SLA", "CONICAL_HEX",
                4.1, 10.0, ("D2",), ("4.1*10",), 0.9, 2, 0.5, "C-MISS",
            ),
        ]
        engine.load_implant_master(
            [s.to_dict() for s in implants],
            alias_equivalences=[["ø4.1x10mm", "4.1*10", "d41_l10"]],
        )

    def _query(self, qid: str, **extra) -> dict:
        doc = {
            "query_id": qid,
            "clinic_id": "CL-1",
            "search_text": "4.1*10",
            "target_diameter_mm": 4.1,
            "target_length_mm": 10.0,
            "bone_density": "D2",
            "preferred_connection": "CONICAL_HEX",
            "purchase_ts": 900,
        }
        doc.update(extra)
        return doc

    def test_recall_entry_blocks_ledger_missing_and_rules_pending(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            engine = self._engine(tmp)
            self._load_small_catalog(engine)
            certs = [
                {
                    "cert_no": "C-A", "fixture_id": "IMP-A", "valid_until_ts": 1000,
                    "renewal_status": "PENDING_REVIEW", "renewal_submitted_ts": 800,
                }
                # IMP-MISS 刻意不进台账
            ]
            engine.publish_nmpa_certs("ed-renew-1", certs, eval_ts=890)

            # 安全备货：手术日 950 在效期内 → IMP-A 保留；缺登 IMP-MISS 硬拦
            _, deb, aud = engine.recall_for_clinic(
                self._query("Q-SAFE", surgery_ts=950), logged_ts=901, use_cache=False
            )
            compliant = [c.fixture_id for c in deb.compliant_choices]
            self.assertIn("IMP-A", compliant)
            self.assertNotIn("IMP-MISS", compliant)
            self.assertIn("IMP-MISS", deb.vetoed_fixtures)
            self.assertEqual(deb.veto_severities["IMP-MISS"], CERT_LEDGER_MISSING)
            self.assertTrue(aud.partition_conserved)
            self.assertTrue(aud.cert_compliance_ok)
            self.assertTrue(aud.order_gate_consistent)
            self.assertEqual(aud.gate_criteria["criteria_id"], GATE_CRITERIA_ID)
            miss_row = next(r for r in aud.adjudication if r["fixture_id"] == "IMP-MISS")
            self.assertEqual(miss_row["severity_code"], CERT_LEDGER_MISSING)
            self.assertTrue(Path(aud.audit_json_path).exists())
            doc = json.loads(Path(aud.audit_json_path).read_text(encoding="utf-8"))
            self.assertIn("台账缺登", doc["gate_criteria"]["criteria_summary"])
            self.assertIn("采购时刻", doc["gate_criteria"]["criteria_summary"])

            # 越期手术：IMP-A 续证未决且窗口越过 V → 拦截
            _, deb_gap, _ = engine.recall_for_clinic(
                self._query("Q-GAP", surgery_ts=1200), logged_ts=902, use_cache=False
            )
            self.assertIn("IMP-A", deb_gap.vetoed_fixtures)
            self.assertEqual(deb_gap.veto_severities["IMP-A"], CERT_NEAR_EXPIRY_RENEWAL_PENDING)

            # 自然到期边界：P == V → CERT_EXPIRED
            _, deb_exp, _ = engine.recall_for_clinic(
                self._query("Q-EXP", purchase_ts=1000), logged_ts=1001, use_cache=False
            )
            self.assertEqual(deb_exp.veto_severities["IMP-A"], "CERT_EXPIRED")

            # 审计台账持久化了口径 JSON 列并可解析回 dict
            audits = engine.fulfill_logger.list_audits()
            self.assertGreaterEqual(len(audits), 3)
            self.assertTrue(any(a.get("gate_criteria", {}).get("criteria_id") == GATE_CRITERIA_ID for a in audits))

    def test_restart_restores_banned_edition_and_renewal_facts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "restart.db"
            aud_dir = Path(tmp) / "audits"
            e1 = DentalImplantProcurementEngine(ledger_path=db, audit_dir=aud_dir)
            self._load_small_catalog(e1)
            certs = [
                {
                    "cert_no": "C-A", "fixture_id": "IMP-A", "valid_until_ts": 1000,
                    "renewal_status": "PENDING_REVIEW", "renewal_submitted_ts": 800,
                },
                {
                    "cert_no": "C-X", "fixture_id": "IMP-MISS", "valid_until_ts": 500,
                    "recalled_batch": True,
                },
            ]
            e1.publish_nmpa_certs("ed-restart-ban", certs, eval_ts=890)

            # 全新进程式引擎：从 WAL 头部恢复禁售版次
            e2 = DentalImplantProcurementEngine(ledger_path=db, audit_dir=aud_dir)
            self._load_small_catalog(e2)
            snap = e2.active_cert_epoch
            self.assertIsNotNone(snap)
            self.assertEqual(snap.edition_name, "ed-restart-ban")
            self.assertIn("IMP-MISS", snap.vetoed_fixtures)
            self.assertEqual(snap.decisions["IMP-MISS"].severity_code, "RECALLED_BATCH")
            self.assertEqual(snap.entry_facts["IMP-A"].renewal_status, "PENDING_REVIEW")

            _, deb, aud = e2.recall_for_clinic(
                self._query("Q-RESTART", surgery_ts=950), logged_ts=901, use_cache=False
            )
            compliant = [c.fixture_id for c in deb.compliant_choices]
            self.assertIn("IMP-A", compliant)
            self.assertNotIn("IMP-MISS", compliant)
            self.assertEqual(deb.veto_severities["IMP-MISS"], "RECALLED_BATCH")
            self.assertEqual(aud.gate_criteria["criteria_id"], GATE_CRITERIA_ID)

    def test_idempotent_edition_replay_and_content_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gate = RegCertVetoGateService(ImplantLedgerDB(Path(tmp) / "idem.db"))
            certs = [{"cert_no": "C-A", "fixture_id": "IMP-A", "valid_until_ts": 1000}]
            ep1 = gate.publish_cert_edition("ed-idem", certs, eval_ts=900)
            self.assertFalse(ep1.idempotent_replay)
            ep2 = gate.publish_cert_edition(
                "ed-idem", certs, eval_ts=900, expected_optimistic_ver=ep1.optimistic_ver
            )
            self.assertTrue(ep2.idempotent_replay)
            self.assertEqual(ep2.config_hash, ep1.config_hash)
            self.assertEqual(ep2.optimistic_ver, ep1.optimistic_ver)
            self.assertEqual(len([e for e in gate.list_editions() if e["edition_name"] == "ed-idem"]), 1)

            # 同名不同内容（eval_ts 变化 → 指纹变化）仍按重复版次冲突处理
            with self.assertRaises(CertVersionConflict) as ctx:
                gate.publish_cert_edition("ed-idem", certs, eval_ts=901)
            self.assertEqual(ctx.exception.err_tag, "DUPLICATE_EDITION_NAME")

            # 显式幂等键：同键同体重试返回首次版次；同键不同内容冲突
            k1 = gate.publish_cert_edition(
                "ed-key", certs, eval_ts=900, idempotency_key="req-001"
            )
            k2 = gate.publish_cert_edition(
                "ed-key", certs, eval_ts=900, idempotency_key="req-001"
            )
            self.assertTrue(k2.idempotent_replay)
            self.assertEqual(k2.cert_epoch, k1.cert_epoch)
            self.assertEqual(k2.config_hash, k1.config_hash)
            with self.assertRaises(CertVersionConflict) as ctx:
                gate.publish_cert_edition(
                    "ed-key", certs, eval_ts=901, idempotency_key="req-001"
                )
            self.assertEqual(ctx.exception.err_tag, "IDEMPOTENCY_KEY_CONTENT_MISMATCH")

    def test_concurrent_same_edition_retries_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ImplantLedgerDB(Path(tmp) / "conc.db")
            certs = [{"cert_no": "C-A", "fixture_id": "IMP-A", "valid_until_ts": 1000}]

            def publish(_: int) -> dict:
                gate = RegCertVetoGateService(ledger)
                snap = gate.publish_cert_edition("ed-conc", certs, eval_ts=900)
                return {
                    "epoch": snap.cert_epoch,
                    "hash": snap.config_hash,
                    "ver": snap.optimistic_ver,
                    "replay": snap.idempotent_replay,
                }

            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(publish, range(16)))
            self.assertEqual(len({r["hash"] for r in results}), 1)
            self.assertEqual(len({r["epoch"] for r in results}), 1)
            self.assertEqual(sum(1 for r in results if not r["replay"]), 1)
            gate = RegCertVetoGateService(ledger)
            rows = [e for e in gate.list_editions() if e["edition_name"] == "ed-conc"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["optimistic_ver"], 1)
            self.assertEqual(gate.current_head()["optimistic_ver"], 1)

    def test_concurrent_distinct_editions_stale_lock_then_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ImplantLedgerDB(Path(tmp) / "race.db")
            base = [{"cert_no": "C-A", "fixture_id": "IMP-A", "valid_until_ts": 1000}]
            gate0 = RegCertVetoGateService(ledger)
            gate0.publish_cert_edition("ed-base", base, eval_ts=900)

            barrier = threading.Barrier(2)
            outcomes: list[tuple[str, int]] = []
            lock = threading.Lock()

            def race(name: str) -> None:
                gate = RegCertVetoGateService(ledger)
                barrier.wait()
                try:
                    snap = gate.publish_cert_edition(
                        name, base, eval_ts=901, expected_optimistic_ver=1
                    )
                    with lock:
                        outcomes.append(("direct", snap.optimistic_ver))
                except CertVersionConflict as exc:
                    self.assertEqual(exc.err_tag, "STALE_CERT_EPOCH_LOCK")
                    snap = gate.publish_cert_edition_with_retry(
                        name, base, eval_ts=901, expected_optimistic_ver=1
                    )
                    with lock:
                        outcomes.append(("retried", snap.optimistic_ver))

            t1 = threading.Thread(target=race, args=("ed-race-a",))
            t2 = threading.Thread(target=race, args=("ed-race-b",))
            t1.start(); t2.start(); t1.join(); t2.join()

            self.assertEqual(len(outcomes), 2)
            final_head = gate0.current_head()
            self.assertEqual(final_head["optimistic_ver"], 3)
            editions = {e["edition_name"] for e in gate0.list_editions()}
            self.assertEqual(editions, {"ed-base", "ed-race-a", "ed-race-b"})

    def test_renewal_demo_suite_function_all_flags_green(self) -> None:
        report = run_renewal_suite()
        self.assertEqual(report["task"], "renewal-demo")
        self.assertTrue(report["all_orders_expectations_met"], report["orders"])
        self.assertTrue(report["all_order_gates_consistent"])
        self.assertTrue(report["audit_criteria_documented"])
        self.assertTrue(report["idempotent_replay"]["ok"], report["idempotent_replay"])
        self.assertTrue(report["restart_restore"]["ok"], report["restart_restore"])
        self.assertTrue(report["concurrent_idempotent"]["ok"], report["concurrent_idempotent"])
        self.assertEqual(report["concurrent_idempotent"]["edition_rows"], 1)


class TestRenewalHttpApi(unittest.TestCase):
    def _call(self, port: int, method: str, path: str, body: dict | None = None):
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=raw, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_http_recall_adjudicate_replay_and_restart_health(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "http-renew.db"
            aud = Path(tmp) / "audits"
            srv = start_dental_http_server(
                address="127.0.0.1", port=0, ledger_path=db, audit_dir=aud
            )
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                scenario = DentalImplantProcurementEngine.load_sample_doc("renewal_scenarios.json")
                st, pub = self._call(
                    port, "POST", "/dental/v1/certs/publish",
                    {
                        "edition_name": scenario["edition_name"],
                        "certificates": scenario["certificates"],
                        "eval_ts": scenario["publish_eval_ts"],
                    },
                )
                self.assertEqual(st, 200, pub)
                self.assertEqual(pub["data"]["optimistic_ver"], 1)

                safe = next(o for o in scenario["orders"] if o["key"] == "safe_pending_covered")
                st, rec = self._call(
                    port, "POST", "/dental/v1/recall",
                    {**safe["query"], "logged_ts": safe["logged_ts"]},
                )
                self.assertEqual(st, 200, rec)
                data = rec["data"]
                compliant = [c["fixture_id"] for c in data["compliant_choices"]]
                self.assertIn("IMP-STR-BLT-4110", compliant)
                self.assertIn("IMP-NOB-ACT-4310", data["vetoed_fixtures"])
                self.assertEqual(
                    data["gate_criteria"]["criteria_id"], GATE_CRITERIA_ID
                )
                sev = next(a for a in data["adjudication"] if a["fixture_id"] == "IMP-NOB-ACT-4310")
                self.assertEqual(sev["severity_code"], CERT_NEAR_EXPIRY_RENEWAL_PENDING)

                # 独立裁定端点：台账缺登
                st, adj = self._call(
                    port, "POST", "/dental/v1/gate/adjudicate",
                    {
                        "purchase_ts": 1800000000,
                        "fixture_ids": ["IMP-REN-MISS-4110", "IMP-OST-TS3-4510"],
                    },
                )
                self.assertEqual(st, 200, adj)
                amap = {a["fixture_id"]: a for a in adj["data"]["adjudication"]}
                self.assertEqual(amap["IMP-REN-MISS-4110"]["severity_code"], CERT_LEDGER_MISSING)
                self.assertEqual(amap["IMP-OST-TS3-4510"]["severity_code"], "CERT_EXPIRED")

                # 同版次重试 → 幂等重放
                st, replay = self._call(
                    port, "POST", "/dental/v1/certs/publish",
                    {
                        "edition_name": scenario["edition_name"],
                        "certificates": scenario["certificates"],
                        "eval_ts": scenario["publish_eval_ts"],
                    },
                )
                self.assertEqual(st, 200, replay)
                self.assertTrue(replay["data"]["idempotent_replay"])

                st, health = self._call(port, "GET", "/healthz")
                self.assertEqual(st, 200)
                self.assertTrue(health["data"]["active_epoch_restored"])

                st, auds = self._call(port, "GET", "/dental/v1/audit/records")
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(auds["data"]["audits"]), 1)
                sample_audit = next(
                    (a for a in auds["data"]["audits"] if a.get("gate_criteria")), None
                )
                self.assertIsNotNone(sample_audit)
                self.assertEqual(
                    sample_audit["gate_criteria"]["criteria_id"], GATE_CRITERIA_ID
                )
            finally:
                srv.shutdown()
                srv.server_close()

            # 新服务进程等价物：同一台账重启后健康检查显示版次恢复
            srv2 = start_dental_http_server(
                address="127.0.0.1", port=0, ledger_path=db, audit_dir=aud
            )
            port2 = srv2.server_address[1]
            t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
            t2.start()
            try:
                st, health = self._call(port2, "GET", "/healthz")
                self.assertEqual(st, 200)
                self.assertTrue(health["data"]["active_epoch_restored"])
                self.assertEqual(
                    health["data"]["active_cert_epoch"]["edition_name"],
                    scenario["edition_name"],
                )
            finally:
                srv2.shutdown()
                srv2.server_close()

    def test_cli_renewal_subprocess(self) -> None:
        proj_root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-m", "dental_implant_recall.cli", "renewal-demo"],
            cwd=str(proj_root),
            env={"PYTHONPATH": str(proj_root / "src"), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["task"], "renewal-demo")
        self.assertTrue(parsed["all_orders_expectations_met"])
        self.assertTrue(parsed["concurrent_idempotent"]["ok"])


if __name__ == "__main__":
    unittest.main()
