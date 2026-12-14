"""Split page text into overlapping, page-anchored chunks."""

from __future__ import annotations

import re
from dataclasses import dataclass

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD = re.compile(r"\S+")


@dataclass(frozen=True)
class TextChunk:
    page: int
    ordinal: int
    text: str
    token_count: int


def count_tokens(text: str) -> int:
    return len(_WORD.findall(text))


def split_sentences(text: str) -> list[str]:
    """Split text into sentences, keeping sentence punctuation."""
    sentences = [part.strip() for part in _SENTENCE_SPLIT.split(text)]
    return [sentence for sentence in sentences if sentence]


def _split_long_sentence(sentence: str, max_tokens: int) -> list[str]:
    words = _WORD.findall(sentence)
    if len(words) <= max_tokens:
        return [sentence]
    return [" ".join(words[i : i + max_tokens]) for i in range(0, len(words), max_tokens)]


def chunk_pages(
    pages: list[str],
    *,
    chunk_tokens: int = 180,
    overlap_tokens: int = 40,
) -> list[TextChunk]:
    """Chunk every page on sentence boundaries, never crossing a page break.

    A chunk holds whole sentences up to ``chunk_tokens`` words. Consecutive
    chunks on the same page share roughly ``overlap_tokens`` words of trailing
    sentences so a fact that straddles a boundary is still retrievable.
    """
    if chunk_tokens < 10:
        raise ValueError("chunk_tokens must be at least 10")
    if not 0 <= overlap_tokens < chunk_tokens:
        raise ValueError("overlap_tokens must be >= 0 and smaller than chunk_tokens")

    chunks: list[TextChunk] = []
    ordinal = 0
    for page_number, page_text in enumerate(pages, start=1):
        sentences: list[str] = []
        for sentence in split_sentences(page_text):
            sentences.extend(_split_long_sentence(sentence, chunk_tokens))
        if not sentences:
            continue

        current: list[str] = []
        current_tokens = 0
        for sentence in sentences:
            sentence_tokens = count_tokens(sentence)
            if current and current_tokens + sentence_tokens > chunk_tokens:
                ordinal += 1
                chunks.append(
                    TextChunk(
                        page=page_number,
                        ordinal=ordinal,
                        text=" ".join(current),
                        token_count=current_tokens,
                    )
                )
                carried: list[str] = []
                carried_tokens = 0
                for previous in reversed(current):
                    previous_tokens = count_tokens(previous)
                    if carried_tokens + previous_tokens > overlap_tokens:
                        break
                    carried.insert(0, previous)
                    carried_tokens += previous_tokens
                current = carried
                current_tokens = carried_tokens
            current.append(sentence)
            current_tokens += sentence_tokens

        if current:
            ordinal += 1
            chunks.append(
                TextChunk(
                    page=page_number,
                    ordinal=ordinal,
                    text=" ".join(current),
                    token_count=current_tokens,
                )
            )
    return chunks
