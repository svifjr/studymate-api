"""End-to-end tests over the real HTTP surface."""

from __future__ import annotations

from conftest import LECTURE_PAGES, PASSWORD, build_pdf

from app.security import create_access_token


def test_health_and_index(client):
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["answer_provider"] == "extractive"
    assert body["answer_model"] is None
    assert body["documents"] == 0

    index = client.get("/")
    assert index.status_code == 200
    assert index.headers["content-type"].startswith("text/html")
    assert "StudyMate API" in index.text
    assert "/ui/config" in index.text

    config = client.get("/ui/config")
    assert config.status_code == 200
    body = config.json()
    assert [item["code"] for item in body["languages"]] == ["en", "ar", "es", "fr"]
    assert body["languages"][1]["dir"] == "rtl"
    assert body["strings"]["ar"]["ask_button"] == "اسأل"


def test_register_login_and_me(client):
    registered = client.post("/auth/register", json={"email": "Saif@Example.com ", "password": PASSWORD})
    assert registered.status_code == 201
    assert registered.json()["email"] == "saif@example.com"

    login = client.post("/auth/login", json={"email": "saif@example.com", "password": PASSWORD})
    assert login.status_code == 200
    token = login.json()
    assert token["token_type"] == "bearer"
    assert token["expires_in"] == 3600
    assert token["access_token"].count(".") == 2

    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token['access_token']}"})
    assert me.status_code == 200
    assert me.json()["email"] == "saif@example.com"


def test_duplicate_email_is_rejected(client):
    assert client.post("/auth/register", json={"email": "a@b.co", "password": PASSWORD}).status_code == 201
    duplicate = client.post("/auth/register", json={"email": "A@B.co", "password": PASSWORD})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "email_taken"


def test_validation_errors_have_a_stable_shape(client):
    weak = client.post("/auth/register", json={"email": "a@b.co", "password": "short"})
    assert weak.status_code == 422
    assert weak.json()["error"]["code"] == "validation_error"

    bad_email = client.post("/auth/register", json={"email": "not-an-email", "password": PASSWORD})
    assert bad_email.status_code == 422

    extra = client.post("/auth/register", json={"email": "a@b.co", "password": PASSWORD, "admin": True})
    assert extra.status_code == 422


def test_login_with_wrong_password(client):
    client.post("/auth/register", json={"email": "a@b.co", "password": PASSWORD})
    wrong = client.post("/auth/login", json={"email": "a@b.co", "password": "wrong-password"})
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_credentials"

    unknown = client.post("/auth/login", json={"email": "nobody@b.co", "password": PASSWORD})
    assert unknown.status_code == 401


def test_missing_tampered_and_expired_tokens(client, auth, settings):
    missing = client.get("/documents")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"

    token = auth["Authorization"].split(" ", 1)[1]
    tampered = client.get("/documents", headers={"Authorization": f"Bearer {token[:-2]}xy"})
    assert tampered.status_code == 401

    expired = create_access_token(subject="1", secret=settings.jwt_secret, ttl_seconds=-60)
    expired_response = client.get("/documents", headers={"Authorization": f"Bearer {expired}"})
    assert expired_response.status_code == 401

    forged = create_access_token(subject="1", secret="not-the-server-secret", ttl_seconds=600)
    forged_response = client.get("/documents", headers={"Authorization": f"Bearer {forged}"})
    assert forged_response.status_code == 401


def test_upload_ingests_and_answers_with_page_citations(client, auth, upload_pdf):
    document = upload_pdf(auth)
    assert document["status"] == "ready", document
    assert document["page_count"] == 3
    assert document["chunk_count"] >= 3
    assert document["error"] is None

    listing = client.get("/documents", headers=auth).json()
    assert [item["id"] for item in listing] == [document["id"]]

    chunks = client.get(f"/documents/{document['id']}/chunks", headers=auth).json()
    assert {chunk["page"] for chunk in chunks} == {1, 2, 3}
    assert all(chunk["text"].strip() for chunk in chunks)

    answer = client.post("/ask", headers=auth, json={"question": "Where are office hours held?"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["grounded"] is True
    assert body["provider"] == "extractive"
    assert body["citations"], body
    assert body["citations"][0]["page"] == 2
    assert body["citations"][0]["document_name"] == "lecture.pdf"
    assert "B204" in body["answer"]
    assert body["answer"].rstrip().endswith("[1]")
    assert body["latency_ms"] >= 0


def test_answers_are_quoted_from_the_source_pdf(client, auth, upload_pdf):
    upload_pdf(auth)
    body = client.post(
        "/ask", headers=auth, json={"question": "How many lectures are there every week?"}
    ).json()
    assert body["grounded"] is True
    citation = body["citations"][0]
    assert citation["page"] == 1
    assert "three lectures and one lab every week" in citation["snippet"]
    assert "three lectures and one lab every week" in body["answer"]


def test_question_outside_the_notes_is_not_grounded(client, auth, upload_pdf):
    upload_pdf(auth)
    for question in (
        "Who won the 1998 world cup?",
        "Who teaches the operating systems course?",
        "What is the capital of France?",
    ):
        body = client.post("/ask", headers=auth, json={"question": question}).json()
        assert body["grounded"] is False, (question, body)
        assert body["citations"] == [], (question, body)
        assert "could not find" in body["answer"].lower()


def test_ask_can_be_limited_to_specific_documents(client, auth, upload_pdf):
    first = upload_pdf(auth, name="lecture.pdf")
    second = upload_pdf(
        auth,
        name="lab.pdf",
        pages=[["Lab 4 covers indexing with B-trees and hash tables.", "Submit lab 4 before Friday at 23:59."]],
    )
    assert second["status"] == "ready"

    only_lab = client.post(
        "/ask",
        headers=auth,
        json={"question": "When should I submit lab 4?", "document_ids": [second["id"]]},
    ).json()
    assert only_lab["grounded"] is True
    assert {citation["document_id"] for citation in only_lab["citations"]} == {second["id"]}
    assert "Friday" in only_lab["answer"]

    everything = client.post(
        "/ask", headers=auth, json={"question": "When should I submit lab 4?"}
    ).json()
    assert everything["grounded"] is True
    assert {citation["document_id"] for citation in everything["citations"]} == {second["id"]}
    assert first["id"] != second["id"]


def test_ask_validation(client, auth, upload_pdf):
    upload_pdf(auth)
    empty = client.post("/ask", headers=auth, json={"question": "   "})
    assert empty.status_code == 422

    too_long = client.post("/ask", headers=auth, json={"question": "a" * 600})
    assert too_long.status_code == 422

    bad_top_k = client.post("/ask", headers=auth, json={"question": "office hours", "top_k": 0})
    assert bad_top_k.status_code == 422

    empty_ids = client.post("/ask", headers=auth, json={"question": "office hours", "document_ids": []})
    assert empty_ids.status_code == 422


def test_ask_without_documents_is_a_clear_error(client, auth):
    response = client.post("/ask", headers=auth, json={"question": "Where are office hours?"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "no_ready_documents"


def test_upload_rejects_a_non_pdf(client, auth):
    response = client.post(
        "/documents",
        headers=auth,
        files={"file": ("notes.txt", b"just some text, not a pdf", "text/plain")},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "not_a_pdf"

    disguised = client.post(
        "/documents",
        headers=auth,
        files={"file": ("notes.pdf", b"just some text, not a pdf", "application/pdf")},
    )
    assert disguised.status_code == 400
    assert disguised.json()["error"]["code"] == "not_a_pdf"


def test_upload_rejects_a_file_over_the_limit(tmp_path):
    from conftest import make_settings
    from fastapi.testclient import TestClient

    from app.factory import create_app

    small = make_settings(tmp_path / "small", max_upload_bytes=1024)
    (tmp_path / "small").mkdir(parents=True, exist_ok=True)
    with TestClient(create_app(small)) as limited:
        headers = __import__("conftest")._register_and_login(limited, "limit@example.com")
        payload = build_pdf(LECTURE_PAGES) * 4
        response = limited.post(
            "/documents", headers=headers, files={"file": ("big.pdf", payload, "application/pdf")}
        )
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "file_too_large"


def test_scanned_pdf_without_a_text_layer_fails_cleanly(client, auth, upload_pdf):
    document = upload_pdf(auth, pages=[["", ""]], name="scan.pdf")
    assert document["status"] == "failed"
    assert "OCR" in (document["error"] or "")


def test_documents_are_private_to_their_owner(client, auth, other_client, upload_pdf, register):
    document = upload_pdf(auth)
    stranger = register(other_client, "stranger@example.com")

    assert other_client.get(f"/documents/{document['id']}", headers=stranger).status_code == 404
    assert other_client.get(f"/documents/{document['id']}/chunks", headers=stranger).status_code == 404
    assert other_client.delete(f"/documents/{document['id']}", headers=stranger).status_code == 404
    assert other_client.get("/documents", headers=stranger).json() == []

    cross_ask = other_client.post(
        "/ask", headers=stranger, json={"question": "office hours", "document_ids": [document["id"]]}
    )
    assert cross_ask.status_code == 404
    assert cross_ask.json()["error"]["details"]["missing_document_ids"] == [document["id"]]


def test_ask_rejects_unknown_document_ids(client, auth, upload_pdf):
    upload_pdf(auth)
    response = client.post("/ask", headers=auth, json={"question": "office hours", "document_ids": [999]})
    assert response.status_code == 404
    assert response.json()["error"]["details"]["missing_document_ids"] == [999]


def test_delete_removes_the_document_and_its_chunks(client, auth, upload_pdf):
    document = upload_pdf(auth)
    deleted = client.delete(f"/documents/{document['id']}", headers=auth)
    assert deleted.status_code == 204

    assert client.get(f"/documents/{document['id']}", headers=auth).status_code == 404
    assert client.get("/documents", headers=auth).json() == []
    after = client.post("/ask", headers=auth, json={"question": "Where are office hours?"})
    assert after.status_code == 400
    assert after.json()["error"]["code"] == "no_ready_documents"


def test_unknown_route_uses_the_error_shape(client):
    response = client.get("/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_ask_accepts_an_answer_language(client, auth, upload_pdf):
    upload_pdf(auth)
    ok = client.post(
        "/ask", headers=auth, json={"question": "Where are office hours?", "answer_language": "ar"}
    )
    assert ok.status_code == 200
    assert ok.json()["grounded"] is True

    bad = client.post(
        "/ask", headers=auth, json={"question": "Where are office hours?", "answer_language": "de"}
    )
    assert bad.status_code == 422


def test_ui_strings_are_complete_in_every_language():
    from app.i18n import SUPPORTED_LANGUAGES, TRANSLATIONS

    base = set(TRANSLATIONS["en"])
    assert set(TRANSLATIONS) == set(SUPPORTED_LANGUAGES)
    for code, table in TRANSLATIONS.items():
        assert set(table) == base, code
        assert all(value.strip() for value in table.values()), code
