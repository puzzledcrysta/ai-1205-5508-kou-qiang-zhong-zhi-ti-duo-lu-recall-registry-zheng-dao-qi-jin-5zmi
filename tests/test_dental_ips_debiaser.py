"""Unit tests for M6 dental_ips_debiaser."""

from __future__ import annotations

import unittest

from dental_implant_recall.core import DentalPolicySettings
from dental_implant_recall.dental_ips_debiaser import DentalIpsDebiaserService
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.implant_rrf_merger.contracts import MergedImplantPool, MergedImplantScore
from dental_implant_recall.reg_cert_veto_gate.contracts import CertEpochSnapshot, CertVetoDecision


class TestDentalIpsDebiaser(unittest.TestCase):
    def _policy(self) -> DentalPolicySettings:
        return DentalPolicySettings(
            catalog_policy_id="ips-test",
            rrf_smooth_k=25,
            channel_blend={"fixture_lex": 0.35, "taper_spec": 0.35, "clinic_hist": 0.30},
            ips_propensity_floor=0.12,
            ips_gamma=0.85,
            variance_eps=1e-8,
            softmax_temperature=0.95,
            veto_severity_order=("RECALLED_BATCH", "CERT_EXPIRED"),
        )

    def _catalog(self) -> dict[str, ImplantSkuSpec]:
        return {
            "IMP-TOP": ImplantSkuSpec("IMP-TOP", "B1", "Top", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.80, 1, 0.90, "C-TOP"),
            "IMP-TAIL": ImplantSkuSpec("IMP-TAIL", "B2", "Tail", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.97, 8, 0.18, "C-TAIL"),
        }

    def test_ips_debiasing_elevates_high_clinical_tail_implant(self) -> None:
        """Gamma-clipped IPS debiasing promotes deep-slot high-clinical-score implant."""
        svc = DentalIpsDebiaserService(self._policy())
        pool = MergedImplantPool(
            "Q1",
            1,
            "h1",
            False,
            (
                MergedImplantScore("IMP-TOP", 0.036, 0.4, 4.4, 0.55, {"fixture_lex": 1}, 1),
                MergedImplantScore("IMP-TAIL", 0.034, 0.3, 4.1, 0.45, {"fixture_lex": 2}, 2),
            ),
        )
        deb = svc.debias_and_gate("CL-1", pool, self._catalog(), cert_epoch=None, use_cache=False)
        self.assertEqual(deb.compliant_choices[0].fixture_id, "IMP-TAIL")
        self.assertGreater(deb.compliant_choices[0].ips_multiplier, deb.compliant_choices[1].ips_multiplier)

    def test_empty_compliant_pool_safe_metrics(self) -> None:
        """Empty post-veto compliant pool returns NO_COMPLIANT_FIXTURES safely without 0/0."""
        svc = DentalIpsDebiaserService(self._policy())
        pool = MergedImplantPool("Q-EXP", 1, "h-exp", False, (MergedImplantScore("IMP-TOP", 0.04, 0.0, 4.8, 1.0, {}, 1),))
        epoch = CertEpochSnapshot(
            1,
            "ed-exp",
            "h-exp",
            1,
            frozenset({"IMP-TOP"}),
            {"IMP-TOP": CertVetoDecision("IMP-TOP", "C-TOP", True, "CERT_EXPIRED", ("CERT_EXPIRED",), 100)},
            200,
        )
        deb = svc.debias_and_gate("CL-1", pool, self._catalog(), cert_epoch=epoch, use_cache=False)
        self.assertEqual(deb.gate_status, "NO_COMPLIANT_FIXTURES")
        self.assertEqual(deb.compliant_choices, ())
        metrics = svc.evaluate([deb], {"Q-EXP": ("IMP-TOP",)})
        self.assertEqual(metrics.eval_code, "NO_COMPLIANT_FIXTURES")
        self.assertEqual(metrics.f1_at_k, 0.0)

    def test_cert_hash_change_clears_debias_memo(self) -> None:
        """Cert config_hash upgrade invalidates cached compliant choices."""
        svc = DentalIpsDebiaserService(self._policy())
        p1 = MergedImplantPool("Q1", 1, "cfg-1", False, (MergedImplantScore("IMP-TOP", 0.04, 0.0, 4.8, 1.0, {}, 1),))
        ep1 = CertEpochSnapshot(1, "e1", "cfg-1", 1, frozenset(), {}, 100)
        ep2 = CertEpochSnapshot(2, "e2", "cfg-2", 2, frozenset({"IMP-TOP"}), {}, 200)

        r1 = svc.debias_and_gate("CL-1", p1, self._catalog(), ep1, use_cache=True)
        r1_hit = svc.debias_and_gate("CL-1", p1, self._catalog(), ep1, use_cache=True)
        self.assertFalse(r1.from_cache)
        self.assertTrue(r1_hit.from_cache)

        p2 = MergedImplantPool("Q1", 2, "cfg-2", False, p1.items)
        r2 = svc.debias_and_gate("CL-1", p2, self._catalog(), ep2, use_cache=True)
        self.assertFalse(r2.from_cache)
        self.assertEqual(svc.memo_size(), 1)

    def test_vetoed_fixture_retains_severity_code(self) -> None:
        svc = DentalIpsDebiaserService(self._policy())
        pool = MergedImplantPool("Q1", 1, "h1", False, (MergedImplantScore("IMP-TOP", 0.04, 0.0, 4.8, 1.0, {}, 1),))
        epoch = CertEpochSnapshot(
            1,
            "ed1",
            "h1",
            1,
            frozenset({"IMP-TOP"}),
            {"IMP-TOP": CertVetoDecision("IMP-TOP", "C-TOP", True, "RECALLED_BATCH", ("RECALLED_BATCH",), 9000)},
            200,
        )
        deb = svc.debias_and_gate("CL-1", pool, self._catalog(), epoch, use_cache=False)
        self.assertEqual(deb.vetoed_fixtures, ("IMP-TOP",))
        self.assertEqual(deb.veto_severities["IMP-TOP"], "RECALLED_BATCH")

    def test_propensity_clipped_at_floor(self) -> None:
        svc = DentalIpsDebiaserService(self._policy())
        cat = {"IMP-LOW": ImplantSkuSpec("IMP-LOW", "B", "M", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.9, 10, 0.001, "C")}
        pool = MergedImplantPool("Q1", 1, "h1", False, (MergedImplantScore("IMP-LOW", 0.04, 0.0, 4.8, 1.0, {}, 1),))
        deb = svc.debias_and_gate("CL-1", pool, cat, None, use_cache=False)
        self.assertAlmostEqual(deb.compliant_choices[0].ips_multiplier, 1.0, places=5)

    def test_mixed_eval_reports_partial_empty(self) -> None:
        svc = DentalIpsDebiaserService(self._policy())
        p1 = MergedImplantPool("Q1", 1, "h1", False, (MergedImplantScore("IMP-TAIL", 0.04, 0.0, 4.8, 1.0, {}, 1),))
        p2 = MergedImplantPool("Q2", 1, "h1", False, ())
        r1 = svc.debias_and_gate("CL-1", p1, self._catalog(), None, use_cache=False)
        r2 = svc.debias_and_gate("CL-1", p2, self._catalog(), None, use_cache=False)
        metrics = svc.evaluate([r1, r2], {"Q1": ("IMP-TAIL",), "Q2": ("IMP-TOP",)})
        self.assertEqual(metrics.eval_code, "PARTIAL_EMPTY_COMPLIANT")
        self.assertEqual(metrics.empty_compliant_count, 1)
        self.assertEqual(metrics.evaluated_queries, 1)


if __name__ == "__main__":
    unittest.main()
