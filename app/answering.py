"""Turn retrieved chunks into a cited answer.

Two providers share one interface:

``extractive`` (default) needs no API key and no network. It reads the top
ranked chunks, scores their sentences against the question and returns the
best sentences verbatim, each tagged with the document and page it came from.
That keeps every answer traceable to a real line of the student's own notes.

``openai`` sends the same chunks to any OpenAI-compatible chat completions
endpoint and maps the ``[n]`` markers in the reply back to chunks. If the call
fails, the service falls back to the extractive provider and says so.
"""

from __future__ import annotations

import json
import logging
import math
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .retrieval import ScoredChunk, stem, tokenize

logger = logging.getLogger("studymate")

NOT_FOUND_ANSWER = (
    "I could not find an answer to that in your uploaded documents. "
    "Try rephrasing the question, or upload the notes that cover it."
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_MAX_SNIPPET_CHARS = 320

# Words that ask for something rather than name it. They are dropped before
# measuring how much of the question an answer sentence actually covers.
QUESTION_WORDS = frozenset(stem(word) for word in """
    when where what which who whom whose why how does do did is are was were am
    will would should could can may might must tell give show explain
""".split())


def content_terms(question: str) -> list[str]:
    """The words in the question that a matching sentence has to cover."""
    terms = [term for term in tokenize(question) if term not in QUESTION_WORDS]
    return list(dict.fromkeys(terms or tokenize(question)))


@dataclass(frozen=True)
class Citation:
    marker: int
    document_id: int
    document_name: str
    page: int
    chunk_id: int
    snippet: str
    score: float


@dataclass
class AnswerResult:
    answer: str
    grounded: bool
    citations: list[Citation] = field(default_factory=list)
    provider: str = "extractive"
    warning: str | None = None


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT.split(text) if part.strip()]


def _clip(text: str, limit: int = _MAX_SNIPPET_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def not_found(provider: str, warning: str | None = None) -> AnswerResult:
    return AnswerResult(answer=NOT_FOUND_ANSWER, grounded=False, citations=[], provider=provider, warning=warning)


class ExtractiveAnswerer:
    """Selects the sentences that best answer the question, quoted verbatim."""

    name = "extractive"

    def __init__(
        self,
        *,
        max_sentences: int = 4,
        min_relative_score: float = 0.45,
        min_coverage: float = 0.6,
    ) -> None:
        self.max_sentences = max_sentences
        self.min_relative_score = min_relative_score
        self.min_coverage = min_coverage

    def answer(self, question: str, ranked: list[ScoredChunk]) -> AnswerResult:
        if not ranked:
            return not_found(self.name)

        query_terms = set(tokenize(question))
        if not query_terms:
            return not_found(self.name)

        # Term weight: how many of the retrieved chunks the term appears in,
        # so a term that shows up everywhere counts for less than a rare one.
        appearances: dict[str, int] = {}
        for item in ranked:
            for term in query_terms:
                if term in item.matched_terms:
                    appearances[term] = appearances.get(term, 0) + 1
        weight = {
            term: math.log(1 + len(ranked) / max(1, appearances.get(term, 0))) + 0.5
            for term in query_terms
        }

        candidates: list[tuple[float, ScoredChunk, str, tuple[str, ...]]] = []
        for item in ranked:
            for sentence in _sentences(item.chunk.text):
                tokens = set(tokenize(sentence))
                hits = tuple(sorted(term for term in query_terms if term in tokens))
                if not hits:
                    continue
                length_penalty = 1 + math.log(len(tokenize(sentence)) + 1)
                score = sum(weight[term] for term in hits) / length_penalty
                # Reward sentences that cover more of the question at once.
                score *= 1 + 0.35 * (len(hits) - 1)
                candidates.append((score, item, sentence, hits))

        if not candidates:
            return not_found(self.name)

        candidates.sort(key=lambda entry: -entry[0])

        # An absolute relevance gate: a sentence that only happens to share one
        # word with the question ("course" in "who teaches the operating
        # systems course?") must not be presented as an answer.
        wanted = content_terms(question)
        if wanted:
            best_tokens = set(tokenize(candidates[0][2]))
            coverage = len(set(wanted) & best_tokens) / len(set(wanted))
            if coverage < self.min_coverage:
                return not_found(self.name)

        best = candidates[0][0]
        chosen: list[tuple[ScoredChunk, str]] = []
        seen_sentences: set[str] = set()
        for score, item, sentence, _hits in candidates:
            if len(chosen) >= self.max_sentences:
                break
            if score < best * self.min_relative_score:
                break
            fingerprint = sentence.lower()
            if fingerprint in seen_sentences:
                continue
            seen_sentences.add(fingerprint)
            chosen.append((item, sentence))

        if not chosen:
            return not_found(self.name)

        citations: list[Citation] = []
        by_source: dict[tuple[int, int], int] = {}
        parts: list[str] = []
        for item, sentence in chosen:
            key = (item.chunk.document_id, item.chunk.page)
            marker = by_source.get(key)
            if marker is None:
                marker = len(citations) + 1
                by_source[key] = marker
                citations.append(
                    Citation(
                        marker=marker,
                        document_id=item.chunk.document_id,
                        document_name=item.chunk.document_name,
                        page=item.chunk.page,
                        chunk_id=item.chunk.id,
                        snippet=_clip(sentence),
                        score=item.score,
                    )
                )
            parts.append(f"{sentence.rstrip()} [{marker}]")

        return AnswerResult(
            answer=" ".join(parts),
            grounded=True,
            citations=citations,
            provider=self.name,
        )


_REFUSAL_MARKERS = (
    "could not find",
    "couldn't find",
    "cannot find",
    "can't find",
    "not in your notes",
    "do not have enough information",
    "don't have enough information",
)


def _looks_like_refusal(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _REFUSAL_MARKERS)


class AnswererError(RuntimeError):
    """The remote model could not produce an answer."""


class OpenAIAnswerer:
    """Asks any OpenAI-compatible chat completions endpoint, citing chunks by index."""

    name = "openai"

    SYSTEM_PROMPT = (
        "You are a study assistant. Answer the student's question using only the "
        "numbered context passages provided. Cite every claim with the passage "
        "number in square brackets, like [1] or [2]. If the passages do not "
        "contain the answer, reply exactly: I could not find that in your notes."
    )

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        timeout_seconds: int = 30,
        max_sentences: int = 4,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_sentences = max_sentences

    def _build_payload(self, question: str, ranked: list[ScoredChunk]) -> dict:
        blocks = []
        for index, item in enumerate(ranked, start=1):
            blocks.append(
                f"[{index}] ({item.chunk.document_name}, page {item.chunk.page})\n{item.chunk.text}"
            )
        return {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": "Context passages:\n\n"
                    + "\n\n".join(blocks)
                    + f"\n\nQuestion: {question}",
                },
            ],
        }

    def _post_json(self, path: str, payload: dict) -> dict:
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            raise AnswererError(f"model provider returned HTTP {exc.code}: {body}") from None
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise AnswererError(f"model provider call failed: {exc}") from None

    def answer(self, question: str, ranked: list[ScoredChunk]) -> AnswerResult:
        if not ranked:
            return not_found(self.name)
        response = self._post_json("/chat/completions", self._build_payload(question, ranked))
        try:
            text = response["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError, AttributeError):
            raise AnswererError("model provider returned an unexpected response body") from None
        if not text:
            raise AnswererError("model provider returned an empty answer")

        markers = [int(value) for value in re.findall(r"\[(\d+)\]", text)]
        if not markers and _looks_like_refusal(text):
            return not_found(self.name)
        citations: list[Citation] = []
        seen: set[int] = set()
        for marker in markers:
            if marker in seen or not 1 <= marker <= len(ranked):
                continue
            seen.add(marker)
            item = ranked[marker - 1]
            citations.append(
                Citation(
                    marker=len(citations) + 1,
                    document_id=item.chunk.document_id,
                    document_name=item.chunk.document_name,
                    page=item.chunk.page,
                    chunk_id=item.chunk.id,
                    snippet=_clip(item.chunk.text),
                    score=item.score,
                )
            )
        if not citations:
            # The model answered without markers: attribute it to the best chunk.
            top = ranked[0]
            citations = [
                Citation(
                    marker=1,
                    document_id=top.chunk.document_id,
                    document_name=top.chunk.document_name,
                    page=top.chunk.page,
                    chunk_id=top.chunk.id,
                    snippet=_clip(top.chunk.text),
                    score=top.score,
                )
            ]
        return AnswerResult(answer=text, grounded=True, citations=citations, provider=self.name)


class FallbackAnswerer:
    """Tries the primary provider, then the extractive one, and says if it fell back."""

    def __init__(self, primary: object, fallback: ExtractiveAnswerer) -> None:
        self.primary = primary
        self.fallback = fallback
        self.name = f"{getattr(primary, 'name', 'primary')} (fallback: extractive)"

    def answer(self, question: str, ranked: list[ScoredChunk]) -> AnswerResult:
        try:
            return self.primary.answer(question, ranked)  # type: ignore[attr-defined]
        except AnswererError as exc:
            logger.warning("Primary answerer failed, falling back to extractive: %s", exc)
            result = self.fallback.answer(question, ranked)
            result.provider = "extractive"
            result.warning = f"The {getattr(self.primary, 'name', 'primary')} provider failed, so this answer was built locally: {exc}"
            return result


def build_answerer(settings) -> object:
    """Pick the answer provider from settings."""
    extractive = ExtractiveAnswerer()
    if settings.answer_provider == "openai":
        return FallbackAnswerer(
            OpenAIAnswerer(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                model=settings.llm_model,
                timeout_seconds=settings.llm_timeout_seconds,
            ),
            extractive,
        )
    return extractive
