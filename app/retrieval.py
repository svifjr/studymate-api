"""Lexical retrieval (Okapi BM25) over the chunks of a user's documents."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

# Latin and Arabic in one pattern: an Arabic lecture is tokenised the same way
# an English one is, which it was not before.
_WORD = re.compile(r"[a-z0-9\u0621-\u064A\u0660-\u0669\u066E-\u06D3\u06FA-\u06FF]+")

# Harakat, tatweel and the Quranic marks: stripped before matching.
_ARABIC_MARKS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")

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
    # Arabic function words, so a question like "ما هو قانون أوم؟" is matched on
    # "قانون" and "أوم" rather than on "ما" and "هو".
    + """
    أو او إلى الى أن ان إن انا احنا التي الذي الذين التى هذه هذا تلك ذلك هو هي هم هن
    أنت انت أنتم نحن كان كانت يكون تكون وقد قد لقد كل بعض غير بين بعد قبل حيث كما
    لكن ثم إذا اذا حتى عند لدى ليس ليست وهو وهي ولا وما ومن وفي وعلى أي اي كذلك
    أيضا أيضاً فقط جدا هناك هنا الآن الان عليه عليها فيه فيها منه منها له لها به بها
    عن في من على ما لا لم لن هل كيف متى اين أين ماذا لماذا
    """.split()
)


def _is_arabic(token: str) -> bool:
    return any("\u0600" <= character <= "\u06FF" for character in token)


def normalize_arabic(token: str) -> str:
    """Fold the forms of alef, ta marbuta and ya that are written differently.

    "المحاضرة" and "محاضره" then match, which is what a student typing quickly
    expects. Diacritics and the tatweel are dropped first.
    """
    token = _ARABIC_MARKS.sub("", token)
    token = (
        token.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ٱ", "ا")
        .replace("ى", "ي")
        .replace("ة", "ه")
    )
    return token


def stem(token: str) -> str:
    """Very small plural stripper, so "hours" and "hour" match each other."""
    if len(token) <= 3:
        return token
    if _is_arabic(token):
        # Light Arabic stemming: drop the definite article and the plural ending,
        # and stop there so unrelated words are not merged.
        if len(token) > 5 and token.startswith("ال"):
            token = token[2:]
        if len(token) > 5 and token.endswith(("ات", "ون", "ين")):
            token = token[:-2]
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
    tokens = []
    for token in _WORD.findall(text.lower()):
        token = normalize_arabic(token) if _is_arabic(token) else token
        if token in STOPWORDS or len(token) < 2:
            continue
        tokens.append(stem(token))
    return tokens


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
