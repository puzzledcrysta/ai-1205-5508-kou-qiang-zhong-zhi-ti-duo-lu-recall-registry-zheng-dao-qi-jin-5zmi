"""Unit tests for M4 reg_cert_veto_gate."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dental_implant_recall.core import CertVersionConflict, DentalPolicySettings, ImplantLedgerDB
from dental_implant_recall.reg_cert_veto_gate import RegCertVetoGateService
from dental_implant_recall.reg_cert_veto_gate.nmpa_veto_rules import NMPA_RULE_SET


class TestRegCertVetoGate(unittest.TestCase):
    def _policy(self) -> DentalPolicySettings:
        return DentalPolicySettings(
            catalog_policy_id="nmpa-test",
            rrf_smooth_k=25,
            channel_blend={"fixture_lex": 0.35, "taper_spec": 0.35, "clinic_hist": 0.30},
            ips_propensity_floor=0.12,
            ips_gamma=0.85,
            variance_eps=1e-8,
            softmax_temperature=0.95,
            veto_severity_order=("RECALLED_BATCH", "CERT_EXPIRED", "SCOPE_MISMATCH", "COLD_STORAGE_HOLD"),
        )

    def _multi_violation_cert(self) -> dict:
        return {
            "cert_no": "NMPA-2022-001",
            "fixture_id": "IMP-BAD-1",
            "valid_until_ts": 1000,
            "recalled_batch": True,
            "scope_approved": False,
            "storage_hold": True,
        }

    def test_veto_severity_order_invariant_under_rule_permutation(self) -> None:
        """Reversing NMPA compliance rule order always picks RECALLED_BATCH as primary severity."""
        with tempfile.TemporaryDirectory() as tmp:
            gate = RegCertVetoGateService(ImplantLedgerDB(Path(tmp) / "g.db"), self._policy())
            cert = self._multi_violation_cert()
            dec_fwd = gate.judge_certificates([cert], eval_ts=1500, rules=NMPA_RULE_SET)["IMP-BAD-1"]
            dec_rev = gate.judge_certificates([cert], eval_ts=1500, rules=tuple(reversed(NMPA_RULE_SET)))["IMP-BAD-1"]
            self.assertEqual(dec_fwd.severity_code, "RECALLED_BATCH")
            self.assertEqual(dec_fwd.severity_code, dec_rev.severity_code)
            self.assertEqual(dec_fwd.matched_rules, dec_rev.matched_rules)

    def test_optimistic_lock_rejects_stale_cert_epoch(self) -> None:
        """Stale expected_optimistic_ver on NMPA cert ledger update raises CertVersionConflict."""
        with tempfile.TemporaryDirectory() as tmp:
            gate = RegCertVetoGateService(ImplantLedgerDB(Path(tmp) / "cas.db"), self._policy())
            ep1 = gate.publish_cert_edition("ed-1", [self._multi_violation_cert()], eval_ts=1500)
            self.assertEqual(ep1.optimistic_ver, 1)
            with self.assertRaises(CertVersionConflict):
                gate.publish_cert_edition(
                    "ed-stale",
                    [self._multi_violation_cert()],
                    eval_ts=1600,
                    expected_optimistic_ver=0,
                )

    def test_exact_expiry_timestamp_triggers_cert_expired(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gate = RegCertVetoGateService(ImplantLedgerDB(Path(tmp) / "exp.db"), self._policy())
            cert = {
                "cert_no": "NMPA-EXP",
                "fixture_id": "IMP-EXP",
                "valid_until_ts": 2000,
                "recalled_batch": False,
                "scope_approved": True,
                "storage_hold": False,
            }
            dec_before = gate.judge_certificates([cert], eval_ts=1999)["IMP-EXP"]
            dec_at = gate.judge_certificates([cert], eval_ts=2000)["IMP-EXP"]
            self.assertFalse(dec_before.vetoed)
            self.assertTrue(dec_at.vetoed)
            self.assertEqual(dec_at.severity_code, "CERT_EXPIRED")

    def test_compliant_certificate_not_vetoed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gate = RegCertVetoGateService(ImplantLedgerDB(Path(tmp) / "ok.db"), self._policy())
            cert = {
                "cert_no": "NMPA-OK",
                "fixture_id": "IMP-OK",
                "valid_until_ts": 9000,
                "recalled_batch": False,
                "scope_approved": True,
                "storage_hold": False,
            }
            snap = gate.publish_cert_edition("ed-ok", [cert], eval_ts=1000)
            self.assertEqual(len(snap.vetoed_fixtures), 0)
            self.assertEqual(snap.decisions["IMP-OK"].severity_code, "COMPLIANT")

    def test_cert_head_persists_in_sqlite_wal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "wal.db"
            g1 = RegCertVetoGateService(ImplantLedgerDB(db), self._policy())
            ep1 = g1.publish_cert_edition("ed-wal", [self._multi_violation_cert()], eval_ts=1500)
            g2 = RegCertVetoGateService(ImplantLedgerDB(db), self._policy())
            head = g2.current_head()
            self.assertEqual(head["config_hash"], ep1.config_hash)
            self.assertEqual(len(g2.list_editions()), 1)

    def test_duplicate_edition_name_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gate = RegCertVetoGateService(ImplantLedgerDB(Path(tmp) / "dup.db"), self._policy())
            ep1 = gate.publish_cert_edition("same-ed", [self._multi_violation_cert()], eval_ts=1500)
            with self.assertRaises(CertVersionConflict):
                gate.publish_cert_edition("same-ed", [self._multi_violation_cert()], eval_ts=1600, expected_optimistic_ver=ep1.optimistic_ver)


if __name__ == "__main__":
    unittest.main()
