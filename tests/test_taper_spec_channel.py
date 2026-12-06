"""Unit tests for M2 taper_spec_channel."""

from __future__ import annotations

import unittest

from dental_implant_recall.fixture_lex_channel.contracts import ImplantSkuSpec
from dental_implant_recall.taper_spec_channel import TaperQuerySpec, TaperSpecChannelService


class TestTaperSpecChannel(unittest.TestCase):
    def _implants(self) -> list[ImplantSkuSpec]:
        return [
            ImplantSkuSpec("IMP-4110-HEX", "BrandA", "M1", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2", "D3"), (), 0.9, 1, 0.5, "C1"),
            ImplantSkuSpec("IMP-4110-CF", "BrandB", "M2", "SLA", "CONICAL_CROSSFIT", 4.1, 10.0, ("D2", "D3"), (), 0.9, 2, 0.5, "C2"),
            ImplantSkuSpec("IMP-3312-CF", "BrandC", "M3", "SLA", "CONICAL_CROSSFIT", 3.3, 12.0, ("D1", "D2"), (), 0.9, 3, 0.5, "C3"),
        ]

    def test_exact_diameter_length_connection_ranks_first(self) -> None:
        svc = TaperSpecChannelService(self._implants())
        hits = svc.recall(TaperQuerySpec(4.1, 10.0, "D3", "CONICAL_HEX"))
        self.assertEqual(hits[0].fixture_id, "IMP-4110-HEX")
        self.assertTrue(hits[0].connection_matched)
        self.assertTrue(hits[0].bone_compatible)

    def test_strict_tolerance_filters_out_mismatch_diameters(self) -> None:
        svc = TaperSpecChannelService(self._implants())
        hits = svc.recall(TaperQuerySpec(4.1, 10.0, "D2", "CONICAL_HEX"), strict_tolerance=True)
        self.assertEqual({h.fixture_id for h in hits}, {"IMP-4110-HEX", "IMP-4110-CF"})

    def test_bone_incompatible_receives_lower_score(self) -> None:
        svc = TaperSpecChannelService(self._implants())
        h_d3 = svc.inspect_fit("IMP-4110-HEX", TaperQuerySpec(4.1, 10.0, "D3", "CONICAL_HEX"))
        h_d4 = svc.inspect_fit("IMP-4110-HEX", TaperQuerySpec(4.1, 10.0, "D4", "CONICAL_HEX"))
        self.assertGreater(h_d3.geometry_score, h_d4.geometry_score)

    def test_inspect_fit_missing_fixture_returns_none(self) -> None:
        svc = TaperSpecChannelService(self._implants())
        self.assertIsNone(svc.inspect_fit("NO-SUCH-ID", TaperQuerySpec(4.1, 10.0, "D2", "CONICAL_HEX")))

    def test_empty_implant_list_returns_empty_hits(self) -> None:
        svc = TaperSpecChannelService([])
        self.assertEqual(svc.recall(TaperQuerySpec(4.1, 10.0, "D2", "CONICAL_HEX")), [])

    def test_register_implants_replaces_catalog(self) -> None:
        svc = TaperSpecChannelService([])
        count = svc.register_implants(self._implants()[:1])
        self.assertEqual(count, 1)
        self.assertEqual(len(svc.recall(TaperQuerySpec(4.1, 10.0, "D2", "CONICAL_HEX"))), 1)


if __name__ == "__main__":
    unittest.main()
