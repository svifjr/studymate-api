"""Unit tests for the pieces under the HTTP layer."""

from __future__ import annotations

import pytest
from conftest import build_pdf

from app.answering import (
    AnswererError,
    content_terms,
    ExtractiveAnswerer,
    FallbackAnswerer,
    ChatCompletionsAnswerer,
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
    answerer = ChatCompletionsAnswerer(api_key="test-key", model="test-model")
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
    answerer = ChatCompletionsAnswerer(api_key="test-key")
    monkeypatch.setattr(
        answerer,
        "_post_json",
        lambda path, payload: {"choices": [{"message": {"content": "I could not find that in your notes."}}]},
    )
    result = answerer.answer("who won", [scored(1, 1, "Office hours are Tuesday.")])
    assert result.grounded is False


def test_openai_answerer_raises_on_a_broken_response(monkeypatch):
    answerer = ChatCompletionsAnswerer(api_key="test-key")
    monkeypatch.setattr(answerer, "_post_json", lambda path, payload: {"unexpected": True})
    with pytest.raises(AnswererError):
        answerer.answer("office hours", [scored(1, 1, "Office hours are Tuesday.")])


def test_fallback_answerer_uses_the_local_reader_when_the_api_fails(monkeypatch):
    class Broken:
        name = "openai"

        def answer(self, question, ranked, language=None):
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


# --- the local model path (Ollama) ------------------------------------------

import http.server  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import pathlib  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import urllib.request  # noqa: E402

from app.answering import build_answerer  # noqa: E402
from app.config import ConfigError, Settings  # noqa: E402


def settings_for(provider: str, **overrides) -> Settings:
    from conftest import make_settings

    return make_settings(pathlib.Path(tempfile.mkdtemp()), answer_provider=provider, **overrides)


def test_ollama_needs_no_api_key_and_gets_its_own_defaults(monkeypatch):
    monkeypatch.setenv("STUDYMATE_ANSWER_PROVIDER", "ollama")
    for name in ("STUDYMATE_LLM_BASE_URL", "STUDYMATE_LLM_MODEL", "STUDYMATE_LLM_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings.from_env()
    assert settings.answer_provider == "ollama"
    assert settings.llm_base_url == "http://localhost:11434/v1"
    assert settings.llm_model == "llama3.2:3b"
    assert settings.llm_timeout_seconds == 120
    assert settings.llm_api_key == ""
    assert settings.is_local_model is True


def test_openai_still_requires_a_key(monkeypatch):
    monkeypatch.setenv("STUDYMATE_ANSWER_PROVIDER", "openai")
    monkeypatch.delenv("STUDYMATE_LLM_API_KEY", raising=False)
    with pytest.raises(ConfigError):
        Settings.from_env()


def test_unknown_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("STUDYMATE_ANSWER_PROVIDER", "gpt5-magic")
    with pytest.raises(ConfigError):
        Settings.from_env()


def test_build_answerer_choices():
    assert isinstance(build_answerer(settings_for("extractive")), ExtractiveAnswerer)
    ollama = build_answerer(settings_for("ollama", llm_model="llama3.2:3b"))
    assert isinstance(ollama, FallbackAnswerer)
    assert ollama.primary.name == "ollama"
    assert ollama.primary.base_url == "http://localhost:11434/v1"
    assert ollama.primary.model == "llama3.2:3b"
    assert ollama.primary.api_key == ""


def test_no_authorization_header_when_there_is_no_key(monkeypatch):
    answerer = ChatCompletionsAnswerer(base_url="http://localhost:11434/v1", provider_name="ollama")
    seen: dict = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "Office hours are Tuesday [1]."}}]}).encode()

    def fake_urlopen(request, timeout=None):
        seen["request"] = request
        seen["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = answerer.answer("office hours", [scored(1, 2, "Office hours are Tuesday.")])

    assert seen["request"].get_header("Authorization") is None
    assert seen["request"].get_header("Content-type") == "application/json"
    assert seen["request"].full_url == "http://localhost:11434/v1/chat/completions"
    assert result.provider == "ollama"
    assert [citation.page for citation in result.citations] == [2]


def test_authorization_header_is_sent_when_a_key_exists(monkeypatch):
    answerer = ChatCompletionsAnswerer(api_key="secret-key", provider_name="openai")
    seen: dict = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "Office hours are on Tuesday [1]."}}]}).encode()

    def fake_urlopen(request, timeout=None):
        seen["request"] = request
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    answerer.answer("office hours", [scored(1, 2, "Office hours are Tuesday.")])
    assert seen["request"].get_header("Authorization") == "Bearer secret-key"


def test_ollama_model_not_pulled_gets_a_useful_message(monkeypatch):
    import urllib.error

    answerer = ChatCompletionsAnswerer(base_url="http://localhost:11434/v1", model="llama3.2:3b", provider_name="ollama")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", {}, io.BytesIO(b'{"error":"model \'llama3.2:3b\' not found"}')
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(AnswererError) as error:
        answerer.answer("office hours", [scored(1, 2, "Office hours are Tuesday.")])
    assert "ollama pull llama3.2:3b" in str(error.value)


def test_ollama_not_running_gets_a_useful_message():
    # port 1 on localhost refuses connections, which is what a stopped Ollama looks like
    answerer = ChatCompletionsAnswerer(
        base_url="http://127.0.0.1:1/v1", timeout_seconds=2, provider_name="ollama"
    )
    with pytest.raises(AnswererError) as error:
        answerer.answer("office hours", [scored(1, 2, "Office hours are Tuesday.")])
    assert "ollama serve" in str(error.value)


def test_falling_back_when_ollama_is_not_running():
    answerer = build_answerer(settings_for("ollama"))
    result = answerer.answer("Where are office hours?", [scored(1, 2, "Office hours are in room B204.")])
    assert result.grounded is True
    assert result.provider == "extractive"
    assert result.warning and "ollama" in result.warning
    assert "B204" in result.answer


class _FakeOllama(http.server.BaseHTTPRequestHandler):
    """A stand-in for Ollama's /v1/chat/completions, over a real socket."""

    received: dict = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode())
        type(self).received = {
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "body": body,
        }
        reply = {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "model": body.get("model"),
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Office hours are every Tuesday in room B204 [1]. The final exam is worth 60 percent [2].",
                    },
                    "finish_reason": "stop",
                }
            ],
        }
        payload = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def test_answerer_over_a_real_socket_against_a_stubbed_ollama():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllama)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        answerer = ChatCompletionsAnswerer(
            base_url=f"http://127.0.0.1:{port}/v1", model="llama3.2:3b", provider_name="ollama"
        )
        ranked = [
            scored(1, 3, "Office hours are every Tuesday from 14:00 to 16:00 in room B204."),
            scored(2, 3, "The final exam is worth 60 percent of the grade.", score=0.5),
        ]
        result = answerer.answer("office hours and the final exam", ranked)
    finally:
        server.shutdown()
        server.server_close()

    assert _FakeOllama.received["path"] == "/v1/chat/completions"
    assert _FakeOllama.received["authorization"] is None
    assert _FakeOllama.received["body"]["model"] == "llama3.2:3b"
    assert _FakeOllama.received["body"]["messages"][0]["role"] == "system"
    assert "page 3" in _FakeOllama.received["body"]["messages"][1]["content"]
    assert result.grounded is True
    assert result.provider == "ollama"
    assert [citation.marker for citation in result.citations] == [1, 2]
    assert result.answer.startswith("Office hours are every Tuesday")


def test_a_reply_that_is_only_a_marker_is_rejected(monkeypatch):
    answerer = ChatCompletionsAnswerer(provider_name="ollama")
    monkeypatch.setattr(
        answerer, "_post_json", lambda path, payload: {"choices": [{"message": {"content": "[1]"}}]}
    )
    with pytest.raises(AnswererError):
        answerer.answer("office hours", [scored(1, 3, "Office hours are Tuesday in room B204.")])


def test_marker_only_reply_falls_back_to_the_quoted_answer():
    class MarkerOnly:
        name = "ollama"

        def answer(self, question, ranked, language=None):
            raise AnswererError("the model returned no usable answer text")

    result = FallbackAnswerer(MarkerOnly(), ExtractiveAnswerer()).answer(
        "Where are office hours?", [scored(1, 2, "Office hours are in room B204.")]
    )
    assert result.grounded is True
    assert result.provider == "extractive"
    assert "B204" in result.answer
    assert result.warning


def test_invented_marker_is_dropped_and_the_citation_is_renumbered(monkeypatch):
    answerer = ChatCompletionsAnswerer()
    monkeypatch.setattr(
        answerer,
        "_post_json",
        lambda path, payload: {
            "choices": [{"message": {"content": "Office hours are Tuesday in room B204 [7]."}}]
        },
    )
    result = answerer.answer("office hours", [scored(1, 3, "Office hours are Tuesday in room B204.")])
    assert [citation.marker for citation in result.citations] == [1]
    assert result.citations[0].page == 3
    assert "[7]" not in result.answer
    assert result.answer.endswith("[1]")


def test_markers_are_renumbered_in_the_order_they_first_appear(monkeypatch):
    answerer = ChatCompletionsAnswerer()
    monkeypatch.setattr(
        answerer,
        "_post_json",
        lambda path, payload: {
            "choices": [
                {"message": {"content": "The exam is worth 60 percent [2]. Office hours are Tuesday [1]."}}
            ]
        },
    )
    result = answerer.answer(
        "office hours and exam",
        [scored(1, 3, "Office hours are Tuesday."), scored(2, 3, "The exam is worth 60 percent.")],
    )
    assert [citation.marker for citation in result.citations] == [1, 2]
    assert result.citations[0].page == 3
    assert result.answer.startswith("The exam is worth 60 percent [1]")
    assert result.answer.endswith("Office hours are Tuesday [2].")


def test_the_model_is_asked_to_answer_in_the_chosen_language(monkeypatch):
    answerer = ChatCompletionsAnswerer(provider_name="ollama")
    seen = {}

    def fake_post(path, payload):
        seen["payload"] = payload
        return {"choices": [{"message": {"content": "Office hours are on Tuesday in room B204 [1]."}}]}

    monkeypatch.setattr(answerer, "_post_json", fake_post)
    answerer.answer("office hours", [scored(1, 3, "Office hours are Tuesday in room B204.")], language="ar")
    system = seen["payload"]["messages"][0]["content"]
    assert "Arabic" in system

    answerer.answer("office hours", [scored(1, 3, "Office hours are Tuesday in room B204.")])
    assert "Arabic" not in seen["payload"]["messages"][0]["content"]


def test_the_quoted_answer_ignores_the_language_and_stays_in_the_document_language():
    result = ExtractiveAnswerer().answer(
        "Where are office hours?",
        [scored(1, 2, "Office hours are in room B204.")],
        language="fr",
    )
    assert "B204" in result.answer
    assert result.provider == "extractive"
