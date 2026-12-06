"""Unit tests for M5 implant_rrf_merger."""

from __future__ import annotations

import decimal
import math
import unittest

from dental_implant_recall.clinic_hist_channel.contracts import ClinicHistoryHit
from dental_implant_recall.core import DentalPolicySettings
from dental_implant_recall.fixture_lex_channel.contracts import LexicalRecallHit
from dental_implant_recall.implant_rrf_merger import ImplantRrfMergerService
from dental_implant_recall.reg_cert_veto_gate.contracts import CertEpochSnapshot
from dental_implant_recall.taper_spec_channel.contracts import TaperSpecHit


class TestImplantRrfMerger(unittest.TestCase):
    def _policy(self) -> DentalPolicySettings:
        return DentalPolicySettings(
            catalog_policy_id="merge-test",
            rrf_smooth_k=25,
            channel_blend={"fixture_lex": 0.35, "taper_spec": 0.35, "clinic_hist": 0.30},
            ips_propensity_floor=0.12,
            ips_gamma=0.85,
            variance_eps=1e-8,
            softmax_temperature=0.95,
            veto_severity_order=("RECALLED_BATCH", "CERT_EXPIRED"),
        )

    def test_centered_zscore_stability_at_large_offset_and_constant(self) -> None:
        """Centered variance standardization avoids cancellation at 1e5 offset and constant zero-variance."""
        shifted = [100000.0 + 1e-4, 100000.0 + 3e-4, 100000.0 + 5e-4]
        z_s = ImplantRrfMergerService.zscore_centered(shifted, eps=1e-8)
        self.assertTrue(all(math.isfinite(z) for z in z_s))
        self.assertAlmostEqual(sum(z_s), 0.0, places=6)
        self.assertLess(z_s[0], z_s[1])
        self.assertLess(z_s[1], z_s[2])

        const = [17.0, 17.0, 17.0]
        self.assertEqual(ImplantRrfMergerService.zscore_centered(const, eps=1e-8), [0.0, 0.0, 0.0])

    def test_heterogeneous_channel_scale_invariance(self) -> None:
        """Multiplying lexical channel scores by 1000x leaves RRF + z-score ranking invariant."""
        merger = ImplantRrfMergerService(self._policy())
        lex_a = [LexicalRecallHit("IMP-1", 0.9, (), 1), LexicalRecallHit("IMP-2", 0.6, (), 2)]
        lex_b = [LexicalRecallHit("IMP-1", 900.0, (), 1), LexicalRecallHit("IMP-2", 600.0, (), 2)]
        tap = [TaperSpecHit("IMP-2", 0.95, 0.0, 0.0, True, True, 1), TaperSpecHit("IMP-1", 0.70, 0.2, 0.0, True, False, 2)]
        his = [ClinicHistoryHit("IMP-2", 0.92, 0.95, 30, False, 1), ClinicHistoryHit("IMP-1", 0.60, 0.80, 5, False, 2)]

        m1 = merger.merge("Q1", lex_a, tap, his, use_cache=False)
        m2 = merger.merge("Q1", lex_b, tap, his, use_cache=False)
        self.assertEqual([i.fixture_id for i in m1.items], [i.fixture_id for i in m2.items])
        for a, b in zip(m1.items, m2.items):
            self.assertAlmostEqual(a.merged_logit, b.merged_logit, places=6)

    def test_shifted_softmax_against_decimal_oracle(self) -> None:
        """Max-shifted softmax on ±500 logits produces no NaN/Inf and matches Decimal < 1e-6."""
        logits = [500.0, 498.7, -500.0, 499.4]
        probs = ImplantRrfMergerService.softmax_stable(logits, temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=6)

        with decimal.localcontext() as ctx:
            ctx.prec = 80
            d = [decimal.Decimal(str(v)) for v in logits]
            top = max(d)
            exps = [(v - top).exp() for v in d]
            tot = sum(exps)
            ref = [float(e / tot) for e in exps]

        for got, exp_v in zip(probs, ref):
            self.assertLess(abs(got - exp_v), 1e-6)

    def test_cert_epoch_config_hash_invalidates_merge_cache(self) -> None:
        """Upgrading NMPA cert config_hash evicts stale merged recall pools."""
        merger = ImplantRrfMergerService(self._policy())
        lex = [LexicalRecallHit("IMP-1", 0.9, (), 1)]
        ep1 = CertEpochSnapshot(1, "ed1", "cfg-h1", 1, frozenset(), {}, 100)
        ep2 = CertEpochSnapshot(2, "ed2", "cfg-h2", 2, frozenset({"IMP-1"}), {}, 200)

        p1 = merger.merge("Q1", lex, [], [], cert_epoch=ep1, use_cache=True)
        p1_hit = merger.merge("Q1", lex, [], [], cert_epoch=ep1, use_cache=True)
        self.assertFalse(p1.from_cache)
        self.assertTrue(p1_hit.from_cache)

        p2 = merger.merge("Q1", lex, [], [], cert_epoch=ep2, use_cache=True)
        self.assertFalse(p2.from_cache)
        self.assertEqual(p2.config_hash, "cfg-h2")
        self.assertEqual(merger.cache_count(), 1)

    def test_empty_inputs_produce_empty_pool(self) -> None:
        merger = ImplantRrfMergerService(self._policy())
        pool = merger.merge("Q0", [], [], [], use_cache=False)
        self.assertEqual(pool.items, ())

    def test_posterior_probabilities_sum_to_one(self) -> None:
        merger = ImplantRrfMergerService(self._policy())
        lex = [LexicalRecallHit("I1", 0.9, (), 1), LexicalRecallHit("I2", 0.6, (), 2)]
        pool = merger.merge("Q-P", lex, [], [], use_cache=False)
        self.assertAlmostEqual(sum(i.posterior_prob for i in pool.items), 1.0, places=5)


if __name__ == "__main__":
    unittest.main()
