"""Lexical retrieval (Okapi BM25) over the chunks of a user's documents."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

_WORD = re.compile(r"[a-z0-9]+")

STOPWORDS = frozenset(
    """
    a about above after again against all am an and any are as at be because been
    before being below between both but by can cannot could did do does doing down
    during each few for from further had has have having he her here hers herself
    him himself his how i if in into is it its itself just me more most my myself
    no nor not now of off on once only or other our ours ourselves out over own same
    she should so some such than that the their theirs them themselves then there
    these they this those through to too under until up very was we were what when
    where which while who whom why will with would you your yours yourself
    yourselves please tell give show explain
    """.split()
)


def stem(token: str) -> str:
    """Very small plural stripper, so "hours" and "hour" match each other."""
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith(("sses", "xes", "zes", "ches", "shes")):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    """Lowercase, stemmed word tokens with stopwords and single characters removed."""
    return [
        stem(token)
        for token in _WORD.findall(text.lower())
        if token not in STOPWORDS and len(token) > 1
    ]


@dataclass(frozen=True)
class Chunk:
    """A stored chunk plus the document facts needed for a citation."""

    id: int
    document_id: int
    document_name: str
    page: int
    ordinal: int
    text: str
    token_count: int


@dataclass(frozen=True)
class ScoredChunk:
    chunk: Chunk
    score: float
    matched_terms: frozenset[str]


def bm25_rank(
    question: str,
    chunks: list[Chunk],
    *,
    top_k: int = 5,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[ScoredChunk]:
    """Rank chunks against the question. Chunks with no matching term are dropped."""
    query_terms = list(dict.fromkeys(tokenize(question)))
    if not query_terms or not chunks:
        return []

    document_tokens = {chunk.id: tokenize(chunk.text) for chunk in chunks}
    total = len(chunks)
    average_length = sum(len(tokens) for tokens in document_tokens.values()) / total or 1.0

    document_frequency = {term: 0 for term in query_terms}
    for tokens in document_tokens.values():
        present = set(tokens)
        for term in query_terms:
            if term in present:
                document_frequency[term] += 1

    scored: list[ScoredChunk] = []
    for chunk in chunks:
        tokens = document_tokens[chunk.id]
        if not tokens:
            continue
        frequencies: dict[str, int] = {}
        for token in tokens:
            if token in document_frequency:
                frequencies[token] = frequencies.get(token, 0) + 1
        if not frequencies:
            continue
        score = 0.0
        for term, frequency in frequencies.items():
            idf = math.log(1 + (total - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
            denominator = frequency + k1 * (1 - b + b * len(tokens) / average_length)
            score += idf * (frequency * (k1 + 1)) / denominator
        if score > 0:
            scored.append(
                ScoredChunk(chunk=chunk, score=round(score, 6), matched_terms=frozenset(frequencies))
            )

    scored.sort(key=lambda item: (-item.score, item.chunk.document_id, item.chunk.ordinal))
    return scored[:top_k]
