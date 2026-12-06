"""Unit tests for M7 implant_fulfill_log."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from dental_implant_recall.core import ImplantLedgerDB
from dental_implant_recall.dental_ips_debiaser.contracts import CompliantImplantChoice, DebiasedImplantPool
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.implant_fulfill_log import ImplantFulfillLogService
from dental_implant_recall.implant_rrf_merger.contracts import MergedImplantPool, MergedImplantScore
from dental_implant_recall.reg_cert_veto_gate.contracts import CertEpochSnapshot


class TestImplantFulfillLog(unittest.TestCase):
    def _catalog(self) -> dict[str, ImplantSkuSpec]:
        return {
            "IMP-1": ImplantSkuSpec("IMP-1", "B1", "M1", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.9, 1, 0.8, "NMPA-1"),
            "IMP-2": ImplantSkuSpec("IMP-2", "B2", "M2", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.9, 2, 0.5, "NMPA-2"),
        }

    def test_compliant_and_excluded_partition_conserved(self) -> None:
        svc = ImplantFulfillLogService()
        merged = MergedImplantPool(
            "Q1",
            1,
            "h1",
            False,
            (
                MergedImplantScore("IMP-1", 0.04, 0.0, 4.8, 0.6, {}, 1),
                MergedImplantScore("IMP-2", 0.03, 0.0, 3.6, 0.4, {}, 2),
            ),
        )
        deb = DebiasedImplantPool(
            "Q1",
            "CL-1",
            1,
            "h1",
            "COMPLIANT_AVAILABLE",
            False,
            (CompliantImplantChoice("IMP-1", "NMPA-1", 5.0, 1.0, 1, 0.8, 1),),
            ("IMP-2",),
            {"IMP-2": "CERT_EXPIRED"},
        )
        epoch = CertEpochSnapshot(1, "ed1", "h1", 1, frozenset({"IMP-2"}), {}, 100)
        aud = svc.record_audit(merged, deb, self._catalog(), epoch, logged_ts=200)
        self.assertTrue(aud.partition_conserved)
        self.assertTrue(aud.cert_compliance_ok)
        self.assertEqual(aud.exclusions[0].cert_no, "NMPA-2")

    def test_detects_expired_fixture_leaked_to_compliant(self) -> None:
        svc = ImplantFulfillLogService()
        merged = MergedImplantPool("Q1", 1, "h1", False, (MergedImplantScore("IMP-2", 0.04, 0.0, 4.8, 1.0, {}, 1),))
        deb = DebiasedImplantPool(
            "Q1",
            "CL-1",
            1,
            "h1",
            "COMPLIANT_AVAILABLE",
            False,
            (CompliantImplantChoice("IMP-2", "NMPA-2", 5.0, 1.0, 2, 0.5, 1),),
            (),
            {},
        )
        epoch = CertEpochSnapshot(1, "ed1", "h1", 1, frozenset({"IMP-2"}), {}, 100)
        aud = svc.record_audit(merged, deb, self._catalog(), epoch, logged_ts=200)
        self.assertFalse(aud.cert_compliance_ok)

    def test_detects_partition_conservation_mismatch(self) -> None:
        svc = ImplantFulfillLogService()
        merged = MergedImplantPool(
            "Q1",
            1,
            "h1",
            False,
            (
                MergedImplantScore("IMP-1", 0.04, 0.0, 4.8, 0.6, {}, 1),
                MergedImplantScore("IMP-2", 0.03, 0.0, 3.6, 0.4, {}, 2),
            ),
        )
        deb = DebiasedImplantPool(
            "Q1",
            "CL-1",
            1,
            "h1",
            "COMPLIANT_AVAILABLE",
            False,
            (CompliantImplantChoice("IMP-1", "NMPA-1", 5.0, 1.0, 1, 0.8, 1),),
            (),
            {},
        )
        aud = svc.record_audit(merged, deb, self._catalog(), None, logged_ts=200)
        self.assertFalse(aud.partition_conserved)

    def test_audit_persisted_to_wal_and_atomic_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = ImplantLedgerDB(Path(tmp) / "aud.db")
            aud_dir = Path(tmp) / "audits"
            svc = ImplantFulfillLogService(ledger=ledger, audit_dir=aud_dir)
            merged = MergedImplantPool("Q1", 1, "h1", False, (MergedImplantScore("IMP-1", 0.04, 0.0, 4.8, 1.0, {}, 1),))
            deb = DebiasedImplantPool("Q1", "CL-1", 1, "h1", "COMPLIANT_AVAILABLE", False, (CompliantImplantChoice("IMP-1", "NMPA-1", 5.0, 1.0, 1, 0.8, 1),), (), {})
            aud = svc.record_audit(merged, deb, self._catalog(), None, logged_ts=300)
            self.assertIsNotNone(aud.audit_json_path)
            doc = json.loads(Path(aud.audit_json_path).read_text(encoding="utf-8"))
            self.assertEqual(doc["audit_ref"], aud.audit_ref)
            self.assertEqual(len(svc.list_audits()), 1)

    def test_detects_config_hash_drift_as_compliance_error(self) -> None:
        svc = ImplantFulfillLogService()
        merged = MergedImplantPool("Q1", 1, "h-old", False, ())
        deb = DebiasedImplantPool("Q1", "CL-1", 1, "h-old", "NO_COMPLIANT_FIXTURES", False, (), (), {})
        epoch = CertEpochSnapshot(2, "ed2", "h-new", 2, frozenset(), {}, 200)
        aud = svc.record_audit(merged, deb, self._catalog(), epoch, logged_ts=300)
        self.assertFalse(aud.cert_compliance_ok)

    def test_all_vetoed_pool_maintains_partition_conservation(self) -> None:
        svc = ImplantFulfillLogService()
        merged = MergedImplantPool("Q1", 1, "h1", False, (MergedImplantScore("IMP-2", 0.04, 0.0, 4.8, 1.0, {}, 1),))
        deb = DebiasedImplantPool("Q1", "CL-1", 1, "h1", "NO_COMPLIANT_FIXTURES", False, (), ("IMP-2",), {"IMP-2": "RECALLED_BATCH"})
        epoch = CertEpochSnapshot(1, "ed1", "h1", 1, frozenset({"IMP-2"}), {}, 100)
        aud = svc.record_audit(merged, deb, self._catalog(), epoch, logged_ts=400)
        self.assertTrue(aud.partition_conserved)
        self.assertTrue(aud.cert_compliance_ok)


if __name__ == "__main__":
    unittest.main()
