"""Public service facade for dental implant lexical recall and alias normalization."""

from __future__ import annotations

from dental_implant_recall.fixture_lex_channel.contracts import (
    FixtureAliasGroup,
    ImplantSkuSpec,
    LexicalRecallHit,
)
from dental_implant_recall.fixture_lex_channel.lexical_matcher import (
    SpecAliasGraph,
    score_lexical_implants,
)


class FixtureLexChannelService:
    """Provides TF-IDF lexical recall and order-independent spec alias normalization."""

    def __init__(
        self,
        implants: list[ImplantSkuSpec] | None = None,
        alias_equivalences: list[list[str]] | None = None,
    ) -> None:
        self._implants: list[ImplantSkuSpec] = list(implants) if implants else []
        self._alias_graph = SpecAliasGraph()
        if alias_equivalences:
            self.load_alias_equivalences(alias_equivalences)

    def load_alias_equivalences(self, equivalences: list[list[str]]) -> list[FixtureAliasGroup]:
        for eq in equivalences:
            self._alias_graph.add_equivalence_set(eq)
        return self._alias_graph.groups()

    def register_implants(self, implants: list[ImplantSkuSpec]) -> int:
        self._implants = list(implants)
        return len(self._implants)

    def canonicalize_spec(self, term: str) -> str:
        return self._alias_graph.resolve(term)

    def recall(self, query_text: str, top_k: int = 10) -> list[LexicalRecallHit]:
        return score_lexical_implants(
            query_text=query_text,
            implants=self._implants,
            alias_graph=self._alias_graph,
            top_k=top_k,
        )
