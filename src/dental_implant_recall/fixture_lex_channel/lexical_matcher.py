"""Order-independent implant alias graph canonicalizer and TF-IDF lexical scorer."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from dental_implant_recall.core import SpecCanonicalizationError
from dental_implant_recall.fixture_lex_channel.contracts import (
    FixtureAliasGroup,
    ImplantSkuSpec,
    LexicalRecallHit,
)

DIM_PATTERN = re.compile(r"[øφ]?\s*(\d+(?:\.\d+)?)\s*[*×x]\s*(\d+(?:\.\d+)?)\s*(?:mm)?", re.I)
TERM_SPLIT_RE = re.compile(r"[\s,;/|]+")


class SpecAliasGraph:
    """Connected-component alias canonicalizer picking smallest lexicographic representative."""

    def __init__(self) -> None:
        self._edges: dict[str, set[str]] = defaultdict(set)
        self._rep_cache: dict[str, str] = {}

    @staticmethod
    def normalize_surface(raw_term: str) -> str:
        text = raw_term.strip().lower()
        m = DIM_PATTERN.fullmatch(text)
        if m:
            d_val = float(m.group(1))
            l_val = float(m.group(2))
            return f"d{int(round(d_val * 10))}_l{int(round(l_val * 10))}"
        return re.sub(r"\s+", " ", text)

    def add_equivalence_set(self, aliases: list[str] | tuple[str, ...]) -> str:
        cleaned = [self.normalize_surface(a) for a in aliases if a.strip()]
        if not cleaned:
            raise SpecCanonicalizationError("EMPTY_ALIAS_SET", "alias equivalence group cannot be empty")
        anchor = cleaned[0]
        for alias in cleaned[1:]:
            self._edges[anchor].add(alias)
            self._edges[alias].add(anchor)
        self._edges.setdefault(anchor, set())
        self._rebuild_components()
        return self._rep_cache[anchor]

    def _rebuild_components(self) -> None:
        self._rep_cache.clear()
        visited: set[str] = set()
        for node in sorted(self._edges):
            if node in visited:
                continue
            stack = [node]
            comp: list[str] = []
            visited.add(node)
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for nxt in self._edges.get(cur, ()):
                    if nxt not in visited:
                        visited.add(nxt)
                        stack.append(nxt)
            rep = min(comp)
            for member in comp:
                self._rep_cache[member] = rep

    def resolve(self, term: str) -> str:
        norm = self.normalize_surface(term)
        return self._rep_cache.get(norm, norm)

    def groups(self) -> list[FixtureAliasGroup]:
        buckets: dict[str, list[str]] = defaultdict(list)
        for member, rep in sorted(self._rep_cache.items()):
            buckets[rep].append(member)
        return [
            FixtureAliasGroup(canonical_rep=rep, alias_members=tuple(sorted(members)))
            for rep, members in sorted(buckets.items())
        ]


def tokenize_implant_text(text: str, alias_graph: SpecAliasGraph) -> list[str]:
    normalized_text = DIM_PATTERN.sub(
        lambda m: f" d{int(round(float(m.group(1)) * 10))}_l{int(round(float(m.group(2)) * 10))} ",
        text,
    )
    parts = [p for p in TERM_SPLIT_RE.split(normalized_text.strip()) if p]
    tokens: list[str] = []
    idx = 0
    while idx < len(parts):
        if idx + 1 < len(parts):
            phrase = f"{parts[idx]} {parts[idx + 1]}"
            resolved_phrase = alias_graph.resolve(phrase)
            if resolved_phrase != alias_graph.normalize_surface(phrase) or phrase.lower() == resolved_phrase:
                if alias_graph.normalize_surface(phrase) in alias_graph._rep_cache:
                    tokens.append(resolved_phrase)
                    idx += 2
                    continue
        tokens.append(alias_graph.resolve(parts[idx]))
        idx += 1
    return tokens


def score_lexical_implants(
    query_text: str,
    implants: list[ImplantSkuSpec],
    alias_graph: SpecAliasGraph,
    top_k: int = 10,
) -> list[LexicalRecallHit]:
    if not implants:
        return []

    doc_tf: dict[str, Counter[str]] = {}
    df: Counter[str] = Counter()
    for imp in implants:
        combined = f"{imp.brand} {imp.model_name} {imp.surface} {' '.join(imp.spec_aliases)}"
        toks = tokenize_implant_text(combined, alias_graph)
        tf = Counter(toks)
        doc_tf[imp.fixture_id] = tf
        for term in tf:
            df[term] += 1

    n_docs = len(implants)
    q_toks = tokenize_implant_text(query_text, alias_graph)
    q_tf = Counter(q_toks)
    q_vec: dict[str, float] = {}
    for term, cnt in q_tf.items():
        idf = math.log((n_docs + 1.0) / (df.get(term, 0) + 0.5)) + 1.0
        q_vec[term] = (1.0 + math.log(cnt)) * idf
    q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

    scored: list[tuple[str, float, tuple[str, ...]]] = []
    for imp in implants:
        tf = doc_tf[imp.fixture_id]
        d_vec: dict[str, float] = {}
        for term, cnt in tf.items():
            idf = math.log((n_docs + 1.0) / (df.get(term, 0) + 0.5)) + 1.0
            d_vec[term] = (1.0 + math.log(cnt)) * idf
        d_norm = math.sqrt(sum(v * v for v in d_vec.values())) or 1.0
        dot = sum(q_vec[t] * d_vec[t] for t in q_vec if t in d_vec)
        cos = dot / (q_norm * d_norm)
        matched = tuple(sorted(set(q_vec) & set(d_vec)))
        # Subtle boost for exact canonical token match density
        score = cos + 0.05 * len(matched)
        scored.append((imp.fixture_id, round(score, 8), matched))

    scored.sort(key=lambda item: (-item[1], item[0]))
    return [
        LexicalRecallHit(
            fixture_id=fid,
            tfidf_bm25_score=sc,
            matched_canonical_tokens=matched,
            rank=idx,
        )
        for idx, (fid, sc, matched) in enumerate(scored[:top_k], start=1)
    ]
