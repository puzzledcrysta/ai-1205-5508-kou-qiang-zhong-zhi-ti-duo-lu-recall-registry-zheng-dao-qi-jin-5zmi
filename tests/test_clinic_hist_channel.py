"""Unit tests for M3 clinic_hist_channel."""

from __future__ import annotations

import unittest

from dental_implant_recall.clinic_hist_channel import ClinicHistChannelService
from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec


class TestClinicHistChannel(unittest.TestCase):
    def _implants(self) -> list[ImplantSkuSpec]:
        return [
            ImplantSkuSpec("IMP-1", "B1", "M1", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.90, 1, 0.8, "C1"),
            ImplantSkuSpec("IMP-2", "B2", "M2", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.95, 7, 0.2, "C2"),
            ImplantSkuSpec("IMP-3", "B3", "M3", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2",), (), 0.82, 4, 0.5, "C3"),
        ]

    def _orders(self) -> list[dict]:
        return [
            {"clinic_id": "CL-A", "fixture_id": "IMP-2", "order_count": 40, "success_rate": 0.98},
            {"clinic_id": "CL-A", "fixture_id": "IMP-1", "order_count": 5, "success_rate": 0.90},
            {"clinic_id": "CL-B", "fixture_id": "IMP-3", "order_count": 30, "success_rate": 0.96},
        ]

    def test_clinic_affinity_ranks_frequent_high_success_fixture_first(self) -> None:
        svc = ClinicHistChannelService(self._implants(), raw_orders=self._orders())
        hits = svc.recall("CL-A")
        self.assertEqual(hits[0].fixture_id, "IMP-2")
        self.assertFalse(hits[0].used_global_prior)
        self.assertEqual(hits[0].clinic_orders, 40)

    def test_unknown_clinic_falls_back_to_global_prior(self) -> None:
        svc = ClinicHistChannelService(self._implants(), raw_orders=self._orders())
        hits = svc.recall("CL-NEW-CLINIC")
        self.assertTrue(all(h.used_global_prior for h in hits))
        self.assertEqual(hits[0].fixture_id, "IMP-2")

    def test_empirical_bayes_shrinks_low_sample_order_toward_prior(self) -> None:
        svc = ClinicHistChannelService(self._implants(), raw_orders=[
            {"clinic_id": "CL-X", "fixture_id": "IMP-1", "order_count": 1, "success_rate": 1.0},
            {"clinic_id": "CL-Y", "fixture_id": "IMP-1", "order_count": 50, "success_rate": 0.80},
        ], prior_strength=10.0)
        hits = {h.fixture_id: h for h in svc.recall("CL-X")}
        self.assertLess(hits["IMP-1"].empirical_bayes_rate, 0.90)

    def test_known_clinics_lists_registered_ids(self) -> None:
        svc = ClinicHistChannelService(self._implants(), raw_orders=self._orders())
        self.assertEqual(svc.known_clinics(), ["CL-A", "CL-B"])

    def test_empty_implants_returns_empty_list(self) -> None:
        svc = ClinicHistChannelService([], raw_orders=self._orders())
        self.assertEqual(svc.recall("CL-A"), [])

    def test_top_k_limits_history_results(self) -> None:
        svc = ClinicHistChannelService(self._implants(), raw_orders=self._orders())
        self.assertEqual(len(svc.recall("CL-A", top_k=2)), 2)


if __name__ == "__main__":
    unittest.main()
