"""Subjects, the daily plan, focus sessions, quizzes and the local model switch."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from conftest import build_pdf

DAY = {"utc_offset_minutes": 120}


def _home(client, auth):
    response = client.get("/study/home", params=DAY, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def _kinds(home):
    return [task["kind"] for task in home["plan"]["tasks"]]


def _task(home, kind, document_id=None):
    for task in home["plan"]["tasks"]:
        if task["kind"] == kind and (document_id is None or task["document_id"] == document_id):
            return task
    return None


def test_subjects_are_rows_the_student_creates(client, auth):
    created = client.post("/subjects", json={"name": "  رياضيات  "}, headers=auth)
    assert created.status_code == 201, created.text
    subject = created.json()
    assert subject["name"] == "رياضيات"
    assert subject["initial"] == "ر"
    assert subject["color"] == "indigo"
    assert subject["document_count"] == 0
    assert subject["accuracy"] is None
    assert subject["lesson"] is None

    duplicate = client.post("/subjects", json={"name": "رياضيات"}, headers=auth)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "subject_exists"

    second = client.post("/subjects", json={"name": "فيزياء"}, headers=auth).json()
    assert second["color"] == "amber"

    listed = client.get("/subjects", headers=auth).json()
    assert [item["name"] for item in listed] == ["رياضيات", "فيزياء"]

    removed = client.delete(f"/subjects/{second['id']}", headers=auth)
    assert removed.status_code == 204
    assert [item["name"] for item in client.get("/subjects", headers=auth).json()] == ["رياضيات"]


def test_an_empty_account_says_what_to_do_first(client, auth):
    home = _home(client, auth)
    assert home["subjects"] == []
    assert home["documents_total"] == 0
    assert _kinds(home) == ["focus", "upload"]
    assert home["plan"]["done"] == 0
    assert home["plan"]["total"] == 2
    assert home["resume"] == {"screen": "home", "document_id": None}


def test_the_plan_and_the_resume_point_follow_real_activity(client, auth, upload_pdf):
    subject = client.post("/subjects", json={"name": "Databases"}, headers=auth).json()
    document = upload_pdf(auth, subject_id=subject["id"])
    assert document["status"] == "ready"

    home = _home(client, auth)
    ask_task = _task(home, "ask", document["id"])
    quiz_task = _task(home, "quiz", document["id"])
    assert ask_task["progress"] == 0 and ask_task["done"] is False
    assert ask_task["target"] == 2
    assert quiz_task["done"] is False
    assert home["resume"]["screen"] == "tutor"

    for question in ("When are office hours held?", "What does the final exam cover?"):
        answered = client.post(
            "/ask", json={"question": question, "document_ids": [document["id"]]}, headers=auth
        )
        assert answered.status_code == 200, answered.text

    home = _home(client, auth)
    assert _task(home, "ask", document["id"])["done"] is True
    assert home["plan"]["done"] == 1

    quiz = client.post(
        "/quiz", json={"document_id": document["id"], "question_count": 3}, headers=auth
    ).json()
    attempt = client.post(
        "/quiz/attempts",
        json={
            "document_id": document["id"],
            "seed": quiz["seed"],
            "question_count": 3,
            "answers": [
                {"question_id": question["id"], "chosen_index": question["correct_index"]}
                for question in quiz["questions"]
            ],
        },
        headers=auth,
    )
    assert attempt.status_code == 201, attempt.text
    assert attempt.json()["correct_count"] == len(quiz["questions"])

    home = _home(client, auth)
    assert _task(home, "quiz", document["id"])["done"] is True
    assert home["plan"]["done"] == 2
    assert home["resume"]["screen"] == "quiz"
    assert home["subjects"][0]["accuracy"] == 100
    assert home["subjects"][0]["document_count"] == 1
    assert home["subjects"][0]["lesson"] == "lecture"


def test_a_focus_session_can_be_paused_and_ended_early(client, auth):
    started = client.post("/focus/sessions", params=DAY, json={"minutes": 25}, headers=auth)
    assert started.status_code == 201, started.text
    state = started.json()
    assert state["target"] == 4
    assert state["completed_today"] == 0
    assert state["active"]["remaining_seconds"] > 1400
    assert state["active"]["paused"] is False

    second = client.post("/focus/sessions", params=DAY, json={"minutes": 25}, headers=auth)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "focus_session_active"

    session_id = state["active"]["id"]
    paused = client.post(f"/focus/sessions/{session_id}/pause", params=DAY, headers=auth).json()
    assert paused["active"]["paused"] is True
    resumed = client.post(f"/focus/sessions/{session_id}/resume", params=DAY, headers=auth).json()
    assert resumed["active"]["paused"] is False

    ended = client.post(f"/focus/sessions/{session_id}/complete", params=DAY, headers=auth).json()
    assert ended["active"] is None
    assert ended["sessions"][0]["completed"] is False
    assert ended["completed_today"] == 0

    again = client.post(f"/focus/sessions/{session_id}/complete", params=DAY, headers=auth)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "focus_session_ended"


def test_a_session_that_really_ran_counts_for_the_plan(client, auth, settings):
    started = client.post(
        "/focus/sessions", params=DAY, json={"minutes": 1, "label": "Revision"}, headers=auth
    ).json()
    session_id = started["active"]["id"]

    # The clock is the server's: move the start back so the minute has passed.
    past = (datetime.now(timezone.utc) - timedelta(seconds=70)).isoformat(timespec="seconds")
    conn = sqlite3.connect(settings.database_path)
    conn.execute(
        "UPDATE focus_sessions SET started_at = ? WHERE id = ?", (past.replace("+00:00", "Z"), session_id)
    )
    conn.commit()
    conn.close()

    ended = client.post(f"/focus/sessions/{session_id}/complete", params=DAY, headers=auth).json()
    assert ended["sessions"][0]["completed"] is True
    assert ended["completed_today"] == 1

    home = _home(client, auth)
    focus_task = _task(home, "focus")
    assert focus_task["done"] is True
    assert focus_task["progress"] == 1


def test_a_quiz_comes_from_the_document_and_is_scored_on_the_server(client, auth, upload_pdf):
    document = upload_pdf(auth)
    quiz = client.post(
        "/quiz", json={"document_id": document["id"], "question_count": 5}, headers=auth
    )
    assert quiz.status_code == 200, quiz.text
    body = quiz.json()
    assert body["document_name"] == "lecture.pdf"
    assert body["questions"], "a quiz needs at least one question"
    for question in body["questions"]:
        assert question["question"].count("____") == 1
        assert len(question["options"]) == 4
        assert len(set(question["options"])) == 4
        assert 0 <= question["correct_index"] <= 3
        assert question["explanation"]
        assert question["page"] >= 1
        assert question["options"][question["correct_index"]] not in question["question"]

    # The same seed rebuilds the same quiz, which is how the score is checked.
    repeat = client.post(
        "/quiz", json={"document_id": document["id"], "question_count": 5}, headers=auth
    ).json()
    assert repeat["seed"] != body["seed"]

    wrong = client.post(
        "/quiz/attempts",
        json={
            "document_id": document["id"],
            "seed": body["seed"],
            "question_count": 5,
            "answers": [
                {"question_id": question["id"], "chosen_index": (question["correct_index"] + 1) % 4}
                for question in body["questions"]
            ],
        },
        headers=auth,
    ).json()
    assert wrong["correct_count"] == 0

    invented = client.post(
        "/quiz/attempts",
        json={
            "document_id": document["id"],
            "seed": body["seed"],
            "question_count": 5,
            "answers": [{"question_id": "not-a-real-question", "chosen_index": 0}],
        },
        headers=auth,
    ).json()
    assert invented["correct_count"] == 0


def test_the_model_switch_reports_what_is_missing(client, auth, monkeypatch):
    status = client.get("/model/status", headers=auth)
    assert status.status_code == 200
    assert status.json()["mode"] == "built_in"
    assert status.json()["reason"] == "off"

    unreachable = client.post(
        "/model/enable", json={"base_url": "http://127.0.0.1:9/v1"}, headers=auth
    )
    assert unreachable.status_code == 409
    assert unreachable.json()["error"]["code"] == "ollama_not_running"
    assert "127.0.0.1:9" in unreachable.json()["error"]["message"]

    import app.localmodel as localmodel

    monkeypatch.setattr(
        localmodel,
        "probe",
        lambda base_url, model, timeout_seconds=2.5: {
            "reachable": True,
            "models": [model],
            "model_installed": True,
            "detail": "stub",
        },
    )
    enabled = client.post("/model/enable", json={}, headers=auth)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["mode"] == "local_model"
    assert enabled.json()["provider"] == "ollama"
    assert enabled.json()["reason"] == "ready"

    disabled = client.post("/model/disable", headers=auth)
    assert disabled.json()["mode"] == "built_in"


def test_asking_in_another_language_says_translation_needs_a_model(client, auth, upload_pdf):
    document = upload_pdf(auth)
    answered = client.post(
        "/ask",
        json={
            "question": "When are office hours held?",
            "document_ids": [document["id"]],
            "answer_language": "ar",
        },
        headers=auth,
    )
    assert answered.status_code == 200, answered.text
    body = answered.json()
    assert body["grounded"] is True
    assert body["translation"] == "unavailable"
    assert body["warning_code"] == "translation_needs_model"
    assert body["answer_language"] == "ar"
    # The quoted sentence and its page are still there, unchanged.
    assert "Tuesday" in body["answer"]
    assert body["citations"][0]["page"] == 2

    without = client.post(
        "/ask", json={"question": "When are office hours held?"}, headers=auth
    ).json()
    assert without["translation"] == "not_requested"


def test_uploads_can_go_straight_into_a_subject(client, auth, upload_pdf):
    subject = client.post("/subjects", json={"name": "Physics"}, headers=auth).json()
    document = upload_pdf(auth, subject_id=subject["id"])
    home = _home(client, auth)
    assert home["subjects"][0]["document_id"] == document["id"]
    assert home["subjects"][0]["lesson"] == "lecture"

    client.delete(f"/subjects/{subject['id']}", headers=auth)
    home = _home(client, auth)
    assert home["subjects"] == []
    assert home["documents_total"] == 1, "deleting a subject keeps its lectures"


def test_a_quiz_for_someone_elses_document_is_refused(client, auth, other_client, upload_pdf, register):
    document = upload_pdf(auth)
    other_auth = register(other_client, "someone@example.com")
    refused = other_client.post(
        "/quiz", json={"document_id": document["id"], "question_count": 3}, headers=other_auth
    )
    assert refused.status_code == 404
    assert refused.json()["error"]["code"] == "document_not_found"


def test_a_pdf_without_long_sentences_cannot_be_quizzed(client, auth, upload_pdf):
    thin = build_pdf([["A B C.", "D E F.", "G H I."]])
    document = upload_pdf(auth, data=thin, name="thin.pdf")
    response = client.post("/quiz", json={"document_id": document["id"]}, headers=auth)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "quiz_not_possible"


def test_a_batch_upload_keeps_the_good_files_and_reports_the_bad_one(client, auth, register):
    subject = client.post("/subjects", json={"name": "Biology"}, headers=auth).json()
    good = build_pdf([["Mitosis has four phases and each phase has a name."]])
    response = client.post(
        "/documents/batch",
        headers=auth,
        data={"subject_id": str(subject["id"])},
        files=[
            ("files", ("lecture-a.pdf", good, "application/pdf")),
            ("files", ("notes.txt", b"not a pdf at all", "text/plain")),
            ("files", ("lecture-b.pdf", good, "application/pdf")),
        ],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert [entry["filename"] for entry in body["accepted"]] == ["lecture-a.pdf", "lecture-b.pdf"]
    assert len(body["rejected"]) == 1
    assert body["rejected"][0]["filename"] == "notes.txt"
    assert body["rejected"][0]["code"] == "not_a_pdf"

    for entry in body["accepted"]:
        document = entry["document"]
        for _ in range(100):
            current = client.get(f"/documents/{document['id']}", headers=auth).json()
            if current["status"] in {"ready", "failed"}:
                break
        assert current["status"] == "ready"

    home = _home(client, auth)
    assert home["subjects"][0]["document_count"] == 2


def test_a_file_that_only_looks_like_a_pdf_fails_on_its_own(client, auth):
    """The header passes the check, the reader then fails: one row says so, the batch survives."""
    response = client.post(
        "/documents/batch",
        headers=auth,
        files=[
            ("files", ("fake.pdf", b"%PDF-1.4 but truncated", "application/pdf")),
            ("files", ("real.pdf", build_pdf([["Photosynthesis happens in the chloroplast."]]), "application/pdf")),
        ],
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert [entry["filename"] for entry in body["accepted"]] == ["fake.pdf", "real.pdf"]
    assert body["rejected"] == []

    statuses = {}
    for entry in body["accepted"]:
        for _ in range(100):
            current = client.get(f"/documents/{entry['document']['id']}", headers=auth).json()
            if current["status"] in {"ready", "failed"}:
                break
        statuses[entry["filename"]] = current["status"]
    assert statuses["fake.pdf"] == "failed"
    assert statuses["real.pdf"] == "ready"


def test_a_batch_is_capped(client, auth):
    many = [("files", (f"f{index}.pdf", build_pdf([["A sentence about cells."]]), "application/pdf")) for index in range(21)]
    response = client.post("/documents/batch", headers=auth, files=many)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "too_many_files"


def test_a_batch_at_the_cap_is_accepted(client, auth):
    at_cap = [("files", (f"lecture-{index}.pdf", build_pdf([["Cells divide during mitosis."]]), "application/pdf")) for index in range(20)]
    response = client.post("/documents/batch", headers=auth, files=at_cap)
    assert response.status_code == 201, response.text
    assert len(response.json()["accepted"]) == 20
    assert response.json()["rejected"] == []
