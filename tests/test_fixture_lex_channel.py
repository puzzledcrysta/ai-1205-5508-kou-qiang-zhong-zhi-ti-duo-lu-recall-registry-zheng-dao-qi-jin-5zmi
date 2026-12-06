"""Unit tests for M1 fixture_lex_channel."""

from __future__ import annotations

import unittest

from dental_implant_recall.core import SpecCanonicalizationError
from dental_implant_recall.fixture_lex_channel import FixtureLexChannelService, ImplantSkuSpec


class TestFixtureLexChannel(unittest.TestCase):
    def _implants(self) -> list[ImplantSkuSpec]:
        return [
            ImplantSkuSpec("IMP-STR", "Straumann BLT", "士卓曼骨水平 Ø4.1x10mm", "SLActive", "CONICAL_CROSSFIT", 4.1, 10.0, ("D2", "D3"), ("4.1*10", "士卓曼骨水平"), 0.94, 1, 0.89, "C1"),
            ImplantSkuSpec("IMP-NOB", "Nobel Active", "诺贝尔Active Ø4.3x10mm", "TiUnite", "CONICAL_HEX", 4.3, 10.0, ("D3", "D4"), ("4.3*10", "诺贝尔active"), 0.96, 7, 0.22, "C2"),
            ImplantSkuSpec("IMP-DEN", "Dentium SuperLine", "登腾双螺纹 Ø4.1x10mm", "SLA", "CONICAL_HEX", 4.1, 10.0, ("D2", "D3"), ("4.1x10",), 0.92, 8, 0.19, "C3"),
        ]

    def test_brand_and_dimension_alias_order_invariance(self) -> None:
        """Shuffling brand and diameter/length equivalence sets yields identical canonical tokens."""
        eq_a = [["straumann blt", "士卓曼骨水平", "士卓曼blt"], ["Ø4.1x10mm", "4.1*10", "4.1x10"]]
        eq_b = [["4.1x10", "4.1*10", "Ø4.1x10mm"], ["士卓曼blt", "士卓曼骨水平", "straumann blt"]]
        svc_a = FixtureLexChannelService(self._implants(), alias_equivalences=eq_a)
        svc_b = FixtureLexChannelService(self._implants(), alias_equivalences=eq_b)

        for term in ("straumann blt", "士卓曼骨水平", "士卓曼blt", "Ø4.1x10mm", "4.1*10", "4.1x10"):
            self.assertEqual(svc_a.canonicalize_spec(term), svc_b.canonicalize_spec(term))

        hits_a = svc_a.recall("士卓曼骨水平 4.1*10")
        hits_b = svc_b.recall("straumann blt Ø4.1x10mm")
        self.assertEqual([(h.fixture_id, h.tfidf_bm25_score) for h in hits_a], [(h.fixture_id, h.tfidf_bm25_score) for h in hits_b])

    def test_straumann_alias_matches_blt_implant_first(self) -> None:
        svc = FixtureLexChannelService(
            self._implants(),
            alias_equivalences=[["straumann blt", "士卓曼骨水平"], ["Ø4.1x10mm", "4.1*10"]],
        )
        hits = svc.recall("士卓曼骨水平 4.1*10")
        self.assertEqual(hits[0].fixture_id, "IMP-STR")

    def test_empty_alias_group_raises_spec_error(self) -> None:
        svc = FixtureLexChannelService()
        with self.assertRaises(SpecCanonicalizationError):
            svc.load_alias_equivalences([["  ", ""]])

    def test_empty_catalog_returns_empty_hits(self) -> None:
        svc = FixtureLexChannelService([])
        self.assertEqual(svc.recall("4.1*10"), [])

    def test_top_k_caps_returned_results(self) -> None:
        svc = FixtureLexChannelService(self._implants())
        hits = svc.recall("4.1*10", top_k=2)
        self.assertEqual(len(hits), 2)

    def test_dimension_normalization_unifies_formats(self) -> None:
        svc = FixtureLexChannelService()
        self.assertEqual(svc.canonicalize_spec("Ø4.1x10mm"), svc.canonicalize_spec("4.1 * 10"))


if __name__ == "__main__":
    unittest.main()
