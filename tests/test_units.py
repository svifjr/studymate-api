"""Unit tests for the pieces under the HTTP layer."""

from __future__ import annotations

import pytest
from conftest import build_pdf

from app.answering import (
    AnswererError,
    content_terms,
    ExtractiveAnswerer,
    FallbackAnswerer,
    OpenAIAnswerer,
    not_found,
)
from app.chunking import chunk_pages, count_tokens, split_sentences
from app.pdf import PdfError, extract_pages, looks_like_pdf
from app.retrieval import Chunk, ScoredChunk, bm25_rank, stem, tokenize
from app.security import (
    TokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def scored(chunk_id: int, page: int, text: str, score: float = 1.0, document_id: int = 1) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            id=chunk_id,
            document_id=document_id,
            document_name="lecture.pdf",
            page=page,
            ordinal=chunk_id,
            text=text,
            token_count=count_tokens(text),
        ),
        score=score,
        matched_terms=frozenset(),
    )


# --- tokenizing and ranking -------------------------------------------------


def test_tokenize_drops_stopwords_and_short_tokens():
    assert tokenize("Where are the office hours held?") == ["office", "hour", "held"]
    assert tokenize("") == []


def test_bm25_ranks_the_matching_chunk_first():
    chunks = [
        Chunk(1, 1, "lecture.pdf", 1, 1, "A database is an organized collection of data.", 9),
        Chunk(2, 1, "lecture.pdf", 2, 2, "Office hours are every Tuesday in room B204.", 8),
        Chunk(3, 1, "lecture.pdf", 3, 3, "The final exam is worth 60 percent of the grade.", 10),
    ]
    ranked = bm25_rank("When are office hours?", chunks, top_k=3)
    assert ranked
    assert ranked[0].chunk.page == 2
    assert "office" in ranked[0].matched_terms


def test_bm25_returns_nothing_for_an_unrelated_question():
    chunks = [Chunk(1, 1, "lecture.pdf", 1, 1, "Office hours are every Tuesday.", 5)]
    assert bm25_rank("Who won the world cup?", chunks) == []


def test_bm25_respects_top_k():
    chunks = [
        Chunk(i, 1, "lecture.pdf", i, i, f"Office hours number {i} are on Tuesday.", 7)
        for i in range(1, 8)
    ]
    assert len(bm25_rank("office hours tuesday", chunks, top_k=3)) == 3


# --- chunking ---------------------------------------------------------------


def test_sentences_and_token_count():
    assert split_sentences("One. Two! Three?") == ["One.", "Two!", "Three?"]
    assert count_tokens("a b c") == 3


def test_chunks_never_cross_pages():
    chunks = chunk_pages(["Page one text about databases.", "Page two text about exams."], chunk_tokens=50, overlap_tokens=0)
    assert [chunk.page for chunk in chunks] == [1, 2]


def test_chunks_overlap_between_consecutive_windows():
    page = " ".join(f"Sentence number {index} is short." for index in range(1, 13))
    chunks = chunk_pages([page], chunk_tokens=20, overlap_tokens=8)
    assert len(chunks) >= 3
    for current, following in zip(chunks, chunks[1:]):
        current_sentences = set(split_sentences(current.text))
        following_sentences = set(split_sentences(following.text))
        assert current_sentences & following_sentences, (current.text, following.text)


def test_long_sentence_is_split_to_fit_the_budget():
    page = " ".join(["word"] * 100) + "."
    chunks = chunk_pages([page], chunk_tokens=30, overlap_tokens=0)
    assert all(chunk.token_count <= 30 for chunk in chunks)
    assert sum(chunk.token_count for chunk in chunks) == 100


def test_chunk_arguments_are_validated():
    with pytest.raises(ValueError):
        chunk_pages(["text"], chunk_tokens=5)
    with pytest.raises(ValueError):
        chunk_pages(["text"], chunk_tokens=50, overlap_tokens=50)


# --- pdf --------------------------------------------------------------------


def test_looks_like_pdf():
    assert looks_like_pdf(build_pdf([["hello"]]))
    assert not looks_like_pdf(b"plain text")


def test_extract_pages_returns_one_entry_per_page():
    pages = extract_pages(build_pdf([["First page."], ["Second page."]]), max_pages=10)
    assert len(pages) == 2
    assert "First page." in pages[0]
    assert "Second page." in pages[1]


def test_extract_pages_rejects_non_pdf():
    with pytest.raises(PdfError) as error:
        extract_pages(b"not a pdf at all", max_pages=10)
    assert error.value.code == "not_a_pdf"


def test_extract_pages_rejects_a_blank_pdf():
    with pytest.raises(PdfError) as error:
        extract_pages(build_pdf([[""]]), max_pages=10)
    assert error.value.code == "no_text_layer"


def test_extract_pages_enforces_the_page_limit():
    with pytest.raises(PdfError) as error:
        extract_pages(build_pdf([["one"], ["two"], ["three"]]), max_pages=2)
    assert error.value.code == "too_many_pages"
    assert error.value.status_code == 413


# --- answerers --------------------------------------------------------------


def test_extractive_answer_quotes_the_sentence_and_cites_its_page():
    ranked = [
        scored(1, 2, "Office hours are held every Tuesday from 14:00 to 16:00 in room B204."),
        scored(2, 3, "The final exam is worth 60 percent of the grade.", score=0.2),
    ]
    result = ExtractiveAnswerer().answer("Where are office hours?", ranked)
    assert result.grounded is True
    assert "B204" in result.answer
    assert result.answer.endswith("[1]")
    assert result.citations[0].page == 2
    assert result.citations[0].marker == 1


def test_extractive_answer_without_any_match_is_not_grounded():
    ranked = [scored(1, 1, "A database is an organized collection of data.")]
    result = ExtractiveAnswerer().answer("Who won the world cup?", ranked)
    assert result.grounded is False
    assert result.citations == []


def test_openai_answerer_sends_context_and_maps_markers(monkeypatch):
    answerer = OpenAIAnswerer(api_key="test-key", model="test-model")
    captured: dict = {}

    def fake_post(path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return {"choices": [{"message": {"content": "Office hours are Tuesday [1]. The exam is worth 60 percent [2]."}}]}

    monkeypatch.setattr(answerer, "_post_json", fake_post)
    ranked = [
        scored(1, 2, "Office hours are held every Tuesday."),
        scored(2, 3, "The final exam is worth 60 percent of the grade."),
    ]
    result = answerer.answer("office hours and exam", ranked)

    assert captured["path"] == "/chat/completions"
    user_message = captured["payload"]["messages"][1]["content"]
    assert "page 2" in user_message and "page 3" in user_message
    assert captured["payload"]["model"] == "test-model"
    assert [citation.page for citation in result.citations] == [2, 3]
    assert result.provider == "openai"


def test_openai_answerer_treats_a_refusal_as_not_grounded(monkeypatch):
    answerer = OpenAIAnswerer(api_key="test-key")
    monkeypatch.setattr(
        answerer,
        "_post_json",
        lambda path, payload: {"choices": [{"message": {"content": "I could not find that in your notes."}}]},
    )
    result = answerer.answer("who won", [scored(1, 1, "Office hours are Tuesday.")])
    assert result.grounded is False


def test_openai_answerer_raises_on_a_broken_response(monkeypatch):
    answerer = OpenAIAnswerer(api_key="test-key")
    monkeypatch.setattr(answerer, "_post_json", lambda path, payload: {"unexpected": True})
    with pytest.raises(AnswererError):
        answerer.answer("office hours", [scored(1, 1, "Office hours are Tuesday.")])


def test_fallback_answerer_uses_the_local_reader_when_the_api_fails(monkeypatch):
    class Broken:
        name = "openai"

        def answer(self, question, ranked):
            raise AnswererError("HTTP 500")

    result = FallbackAnswerer(Broken(), ExtractiveAnswerer()).answer(
        "Where are office hours?", [scored(1, 2, "Office hours are in room B204.")]
    )
    assert result.grounded is True
    assert result.provider == "extractive"
    assert "B204" in result.answer
    assert result.warning and "openai" in result.warning


def test_not_found_helper():
    result = not_found("extractive")
    assert result.grounded is False
    assert result.citations == []


# --- security ---------------------------------------------------------------


def test_password_hash_is_salted_and_verifies():
    first = hash_password("correct horse battery")
    second = hash_password("correct horse battery")
    assert first != second
    assert verify_password("correct horse battery", first)
    assert not verify_password("wrong password", first)
    assert not verify_password("correct horse battery", "garbage")


def test_token_roundtrip_and_rejections():
    token = create_access_token(subject="42", secret="secret", ttl_seconds=60)
    assert decode_access_token(token, secret="secret")["sub"] == "42"

    with pytest.raises(TokenError):
        decode_access_token(token, secret="other-secret")
    with pytest.raises(TokenError):
        decode_access_token(token[:-3] + "abc", secret="secret")
    with pytest.raises(TokenError):
        decode_access_token("not-a-token", secret="secret")

    expired = create_access_token(subject="42", secret="secret", ttl_seconds=-1)
    with pytest.raises(TokenError):
        decode_access_token(expired, secret="secret")


def test_stemming_matches_plurals():
    assert stem("hours") == "hour"
    assert stem("indexes") == "index"
    assert stem("databases") == "database"
    assert stem("classes") == "class"
    assert stem("processes") == "process"
    assert stem("class") == "class"
    assert stem("analysis") == "analysis"
    assert tokenize("Office hours") == tokenize("office hour")


def test_content_terms_drop_question_words():
    assert content_terms("When are office hours and where?") == ["office", "hour"]
    assert content_terms("What does ACID stand for?") == ["acid", "stand"]
    assert content_terms("Tell me about indexes") == ["index"]
    assert content_terms("who?") == []


def test_one_shared_word_is_not_enough_to_answer():
    ranked = [scored(1, 3, "CS 201 Databases - Course logistics The final exam is worth 60 percent.")]
    result = ExtractiveAnswerer().answer("Who teaches the operating systems course?", ranked)
    assert result.grounded is False
    assert result.citations == []
