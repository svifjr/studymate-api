"""Arabic lecture notes: the same path as English, not a second-class one."""

from __future__ import annotations

from pathlib import Path

from app.retrieval import normalize_arabic, tokenize

ARABIC_PDF = Path(__file__).resolve().parents[1] / "examples" / "sample-lecture-ar.pdf"


def test_arabic_words_are_tokenised_and_stopwords_dropped():
    tokens = tokenize("ما هو قانون أوم في الدوائر الكهربائية؟")
    assert tokens == ["قانون", "اوم", "دوائر", "كهربائيه"]


def test_arabic_forms_fold_together():
    assert normalize_arabic("المحاضرة") == "المحاضره"
    assert tokenize("المحاضرة") == tokenize("محاضره")


def test_english_tokenising_is_unchanged():
    assert tokenize("When are the office hours held?") == ["office", "hour", "held"]


def _upload_arabic(client, auth):
    data = ARABIC_PDF.read_bytes()
    created = client.post(
        "/documents", headers=auth, files={"file": ("lecture-ar.pdf", data, "application/pdf")}
    )
    assert created.status_code == 201, created.text
    document = created.json()
    for _ in range(100):
        document = client.get(f"/documents/{document['id']}", headers=auth).json()
        if document["status"] in {"ready", "failed"}:
            break
    assert document["status"] == "ready", document.get("error")
    return document


def test_an_arabic_question_gets_an_arabic_answer_with_its_page(client, auth):
    document = _upload_arabic(client, auth)
    answered = client.post(
        "/ask", json={"question": "ما هو قانون أوم؟", "document_ids": [document["id"]]}, headers=auth
    )
    assert answered.status_code == 200, answered.text
    body = answered.json()
    assert body["grounded"] is True
    assert "قانون أوم" in body["answer"]
    assert body["citations"][0]["page"] >= 1
    assert "قانون أوم" in body["citations"][0]["snippet"]

    outside = client.post(
        "/ask", json={"question": "ما هي عاصمة فرنسا؟", "document_ids": [document["id"]]}, headers=auth
    ).json()
    assert outside["grounded"] is False


def test_a_quiz_blank_lands_inside_an_arabic_sentence(client, auth):
    document = _upload_arabic(client, auth)
    quiz = client.post(
        "/quiz", json={"document_id": document["id"], "question_count": 3}, headers=auth
    )
    assert quiz.status_code == 200, quiz.text
    questions = quiz.json()["questions"]
    assert questions
    for question in questions:
        assert question["question"].count("____") == 1
        assert not question["question"].startswith("____")
        assert len(question["options"]) == 4
        assert any("\u0600" <= character <= "\u06FF" for character in question["question"])
        keys = {_option_key(option) for option in question["options"]}
        assert len(keys) == 4, "two options must not be the same word"
        assert question["options"][question["correct_index"]] not in question["question"]


def _option_key(word: str) -> str:
    from app.quiz import _option_key as key

    return key(word)
