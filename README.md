# StudyMate

StudyMate turns your own lecture PDFs into a study app. Upload your notes, ask about them in plain language, and every answer is a sentence from your own pages with the document and page number attached. Around that: a daily plan built from what you actually did, focus sessions, and a quiz generated from the PDF itself.

It runs on your own machine with no account and no API key. The built-in reader quotes your notes; a free local model through Ollama can write the answer instead, translate it into the language you picked, and write quiz questions. The interface is in English, Arabic, Spanish and French, and Arabic notes are searched and cited the same way English ones are.

FastAPI, SQLite and one HTML page with no build step.

```
PDF upload -> per-page text extraction -> overlapping chunks -> BM25 index
                                                                    |
question -> tokenize -> rank chunks -> pick answer sentences -> cited answer
```

## The five screens

Each screen, on a phone (390x844) and on a laptop (1280x800). These are screenshots of the running app, in Arabic, with a demo account.

| | Phone | Laptop |
| --- | --- | --- |
| **Welcome** | <img src="docs/screenshots/welcome-phone.png" width="240" alt="Welcome screen on a phone"> | <img src="docs/screenshots/welcome-laptop.png" width="520" alt="Welcome screen on a laptop"> |
| **Home**: today's plan, subjects | <img src="docs/screenshots/home-phone.png" width="240" alt="Home screen on a phone"> | <img src="docs/screenshots/home-laptop.png" width="520" alt="Home screen on a laptop"> |
| **Focus**: a session running | <img src="docs/screenshots/focus-phone.png" width="240" alt="Focus mode on a phone"> | <img src="docs/screenshots/focus-laptop.png" width="520" alt="Focus mode on a laptop"> |
| **Tutor**: an answer with its source | <img src="docs/screenshots/tutor-phone.png" width="240" alt="Tutor screen on a phone"> | <img src="docs/screenshots/tutor-laptop.png" width="520" alt="Tutor screen on a laptop"> |
| **Quiz**: a question, answered | <img src="docs/screenshots/quiz-phone.png" width="240" alt="Quiz screen on a phone"> | <img src="docs/screenshots/quiz-laptop.png" width="520" alt="Quiz screen on a laptop"> |

A few more, for the parts that are easy to get wrong:

- **Arabic notes, Arabic answer**, with the page it came from: [tutor-arabic-answer.png](docs/screenshots/tutor-arabic-answer.png)
- **Arabic answer inside the English interface**, so the direction follows the text and not the page: [home-english-laptop.png](docs/screenshots/home-english-laptop.png)
- **Several PDFs at once**, with one line per file and the bad one reported on its own: [upload-batch-phone.png](docs/screenshots/upload-batch-phone.png)
- **The local model switch**, which says what is missing before it turns anything on: [model-switch-laptop.png](docs/screenshots/model-switch-laptop.png)
- **Translation without a model**: the answer stays the PDF's own sentence and the card says so: [translation-needs-model-laptop.png](docs/screenshots/translation-needs-model-laptop.png)
- **A brand new account**, which is what a first run actually looks like: [empty-home-arabic-phone.png](docs/screenshots/empty-home-arabic-phone.png)

## What it does

- **Accounts.** Register with an email and password, log in, get a JWT. Every document, question, quiz and focus session belongs to exactly one account, and one account can never read another's.
- **PDF ingestion, one file or twenty.** Upload a single PDF or a batch of up to 20. Each file is checked on its own, so a bad one is reported on its own line while the rest go through: text extracted page by page, split into overlapping chunks that remember their page, then marked `ready`. A scan with no text layer ends up `failed` with a message that says why.
- **Arabic and English notes.** The tokeniser covers both scripts, with Arabic normalisation (diacritics, tatweel, alef/ya/ta-marbuta folding), light stemming and Arabic stopwords, so an Arabic question finds the Arabic sentence that answers it.
- **Retrieval.** BM25 over your chunks, with stopword removal and a small stemmer, so "hours" matches "hour".
- **Answers with citations.** The answer is made of sentences taken word for word from your notes, each with a marker like `[1]` that maps to a citation carrying the document, page, chunk id and the sentence itself.
- **A quiz from your own PDF.** The built-in generator takes a real sentence, blanks one key term, and offers it against three other words from the same document, with the untouched sentence and its page as the explanation. The score is computed on the server by rebuilding the quiz from its seed, not taken from the browser. With a model configured, it asks the model for multiple-choice questions instead and falls back to the blanks.
- **A daily plan and subjects.** A subject is a folder you create; documents are filed into it. Today's plan is counted from today's rows: completed focus sessions, questions asked about each document, quizzes taken on each. The percentage on a subject is your quiz accuracy in it, or a dash when you have not been quizzed yet.
- **Focus sessions that survive a reload.** The session lives on the server, so the remaining time is computed from the start time minus pauses. Reload the page or close the tab and the timer is still right. A session counts as completed only if it actually ran the planned time.
- **Four languages, right to left when it should be.** English, Arabic, Spanish and French for every string in the interface, with the choice remembered and the layout flipped for Arabic. The answer keeps the direction of its own text, so an Arabic sentence inside the English interface still reads right to left.
- **Translation when a model is running, honesty when it is not.** With a local model, the answer is written in the language you pick and the original sentence with its page sits underneath it. Without one, the answer stays the document's own sentence and an amber card says translation needs the model, with the button that turns it on.
- **Free local answers.** The model switch in the page probes Ollama, tells you which of the two things is missing (nothing listening, or the model not pulled, with the exact command), and remembers the choice.
- **Honest "I don't know".** If no sentence covers the question, the response comes back with `grounded: false`, no citations and a short message. A question that only shares one word with your notes is not answered.
- **Input validation and one error shape.** Bad requests return `422`, wrong passwords `401`, other people's documents `404`, oversized uploads `413`, and every error looks like `{"error": {"code": ..., "message": ...}}`.

## Quickstart

### Windows (PowerShell)

```powershell
git clone https://github.com/svifjr/studymate-api.git
cd studymate-api

python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt

# a random signing key instead of the development default
$env:STUDYMATE_JWT_SECRET = python -c "import secrets; print(secrets.token_urlsafe(48))"

uvicorn app.main:app --reload
```

If PowerShell refuses to run the activation script, saying running scripts is disabled on this system, allow it for that one window:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

`-Scope Process` covers the current PowerShell window only and is gone when you close it, so nothing on the machine changes. In `cmd.exe` instead of PowerShell, activate with `.venv\Scripts\activate.bat`. If `python` is not on your PATH, use `py -3` wherever `python` appears above.

### Linux and macOS

```bash
git clone https://github.com/svifjr/studymate-api.git
cd studymate-api
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# a random signing key instead of the development default
export STUDYMATE_JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"

uvicorn app.main:app --reload
```

Then open http://127.0.0.1:8000/ for the app itself. Register, add a subject, upload a PDF, and ask it something. http://127.0.0.1:8000/docs is the interactive API documentation. The database and uploaded PDFs are created on first run in `studymate.db` and `data/uploads/`. Settings live in environment variables; copy `.env.example` to `.env` if you prefer a file, which is read at startup.

## Free generated answers with Ollama (no account, no key)

The default `extractive` provider quotes your notes word for word. If you would rather read an answer in the model's own words, Ollama runs a model on your own laptop and serves an OpenAI-compatible API at `http://localhost:11434/v1`, which this project already speaks. No account, no key, no bill.

### Windows setup

1. **Install.** Download the installer from https://ollama.com/download/windows and run `OllamaSetup.exe`. It installs into your user folder, needs no administrator rights, and starts in the background. The API listens on `http://localhost:11434`.

2. **Pull a model.** Open PowerShell:

```powershell
ollama pull llama3.2:3b
```

   `llama3.2:3b` is a reasonable balance for a laptop. If the machine has 8 GB of RAM or less, pull the smaller `qwen2.5:1.5b` instead. Confirm it landed:

```powershell
ollama list
```

3. **Check the server answers on the endpoint the API calls.**

```powershell
Invoke-RestMethod -Uri http://localhost:11434/v1/chat/completions -Method Post -ContentType 'application/json' -Body '{"model":"llama3.2:3b","messages":[{"role":"user","content":"Say this is a test"}]}'
```

4. **Point StudyMate API at it**, in the same PowerShell window you start the server from:

```powershell
$env:STUDYMATE_ANSWER_PROVIDER="ollama"
$env:STUDYMATE_LLM_MODEL="llama3.2:3b"
uvicorn app.main:app --reload
```

   `GET /health` now reports `"answer_provider": "ollama"` and `"answer_model": "llama3.2:3b"`.

### What to expect

- The first question after a start is slow, because Ollama loads the model into memory. That is why this provider defaults to a 120 second timeout instead of 30.
- The answer is the model's own wording, and each `[n]` it writes is mapped back to the chunk it came from, so the citations still point at a real page.
- Ollama ignores the API key, so none is needed and `STUDYMATE_LLM_API_KEY` stays empty. It is only used if you point the provider at Ollama's hosted endpoint instead of a local server.
- If Ollama is not running, `/ask` still answers. It falls back to the quoting reader, sets `warning` to say the model was unreachable, and the underlying error names the fix: start it with `ollama serve`, or pull the model with `ollama pull llama3.2:3b`.
- The `$env:` lines last for that terminal session. Use `setx` or a `.env` file to keep them.
- To go back to the zero-setup default, set `STUDYMATE_ANSWER_PROVIDER=extractive`.

### A real answer from a local model

This is a real response from `qwen2.5:0.5b` through Ollama, on a CPU-only machine, asking about the sample PDF:

```json
{
  "question": "What does ACID stand for?",
  "answer": "ACID stands for atomicity, consistency, isolation and durability. [1]",
  "grounded": true,
  "provider": "ollama",
  "citations": [
    {
      "marker": 1,
      "document_id": 1,
      "document_name": "sample-lecture.pdf",
      "page": 2,
      "chunk_id": 2,
      "score": 2.09216
    }
  ],
  "latency_ms": 722,
  "warning": null
}
```

A 0.5B model is the weakest case, and it shows why the guard exists. Asked "When are office hours and where?", the same model replied with only `[1]` and no words. The service treated that as a failed generation, answered from the quoted sentence instead, and set `warning` to say so. You never get a bare citation marker as an answer.

## Tests

```bash
pip install -r requirements-dev.txt
python3 -m pytest -q
```

```
83 passed, 3 warnings in 8.15s
```

The suite builds real PDFs with reportlab, including a real Arabic lecture PDF in `examples/sample-lecture-ar.pdf`, and drives the real HTTP surface with `TestClient`, so it covers upload, ingestion, retrieval, citations, quizzes and focus sessions end to end, not just units. The three warnings come from FastAPI's own dependencies, not from this code.

What it checks:

- register, login, `/auth/me`, duplicate emails, weak passwords, wrong passwords
- missing, tampered, forged and expired tokens
- upload rejection: wrong extension, fake PDF, oversized file, page limit, scanned PDF with no text
- ingestion: page count, chunk count, chunks keep their page numbers
- citations: a question about office hours cites page 2 of 3, and the cited sentence is in the PDF
- `grounded: false` for questions the notes do not cover
- per-user isolation: a second account gets `404` for another account's document, chunks, delete and `document_ids`
- document scoping with `document_ids`, delete, and asking again after a delete
- the Ollama path against a stub server that answers on a real socket: the request body, the model name, the absent `Authorization` header, and marker mapping
- the two mistakes everyone makes with Ollama: a model that was never pulled, and a server that is not running. Each error message names the fix
- a model reply that is only a citation marker, an invented marker that points at no passage, and markers cited out of order. All three produce a consistent answer and citation list, or a fallback with a warning
- Arabic: tokenising, the folding of alef/ya/ta-marbuta, the Arabic question mark as a sentence end, and stopwords
- an Arabic PDF end to end: an Arabic question gets the Arabic sentence and its page, an off-topic Arabic question is refused, and a quiz blank lands inside an Arabic sentence
- a quiz question never has two blanks, never starts with one, never contains its own answer, and never offers two options that are the same word with and without a conjunction
- the quiz score is computed on the server: a wrong answer set scores zero, an invented question id scores zero, and the same seed rebuilds the same quiz
- the daily plan and the subject percentages follow real rows: questions asked today, quizzes taken today, completed focus sessions
- a focus session can be paused, resumed, ended early (not completed) and completed when the time really passed
- batch upload: a mixed batch keeps the good files, a file that only looks like a PDF fails on its own line, the cap is 20 and the boundary is tested
- the model switch: built-in by default, an unreachable address reports itself, enabling stores the choice, disabling restores the reader
- unit tests for chunk overlap, BM25 ordering, the plural stemmer, the coverage gate, the chat completions request body, the fallback path, password hashing and JWT verification

## Endpoints

| Method | Path | What it does |
| --- | --- | --- |
| `GET` | `/` | The app itself, one HTML page |
| `GET` | `/ui/config` | The four languages and every interface string |
| `GET` | `/model/status` | Whether a local model is running, and what is missing if not |
| `POST` | `/model/enable` | Check for Ollama and switch to it; `POST /model/disable` goes back |
| `GET` | `/health` | Status, version, answer provider, document and chunk counts |
| `POST` | `/auth/register` | Create an account |
| `POST` | `/auth/login` | Get a JWT (`expires_in` seconds) |
| `GET` | `/auth/me` | The account behind the token |
| `POST` | `/documents` | Upload one PDF (multipart field `file`, optional `subject_id`) |
| `POST` | `/documents/batch` | Upload up to 20 PDFs at once (repeated field `files`), with a result per file |
| `GET` | `/documents` | List your documents |
| `GET` | `/documents/{id}` | One document, including ingestion status and error |
| `GET` | `/documents/{id}/chunks` | The stored chunks with their pages |
| `DELETE` | `/documents/{id}` | Delete a document, its chunks and the stored file |
| `POST` | `/ask` | Ask a question, optionally limited to `document_ids` and an `answer_language` |
| `GET` | `/subjects` | Your subjects, with their lecture counts and quiz accuracy |
| `POST` | `/subjects` | Create a subject |
| `DELETE` | `/subjects/{id}` | Delete a subject, keeping its lectures |
| `GET` | `/study/home` | Today's plan, the subject cards and where to carry on |
| `GET` | `/focus/today` | Today's focus sessions and the running one, if any |
| `POST` | `/focus/sessions` | Start a session |
| `POST` | `/focus/sessions/{id}/pause` | Pause it (`/resume` continues, `/complete` settles it) |
| `POST` | `/quiz` | Build a quiz from one document |
| `POST` | `/quiz/attempts` | Submit answers; the server rebuilds the quiz from its seed and scores it |

Everything except `/`, `/ui/config`, `/static/*`, `/health`, `/auth/register` and `/auth/login` needs `Authorization: Bearer <token>`.

## A real session

The example below is a real run against `examples/sample-lecture.pdf`, a three page PDF included in this repo. Start the server with `uvicorn app.main:app` (port 8000) first.

```bash
curl -s http://127.0.0.1:8000/health
```

```json
{
  "status": "ok",
  "service": "StudyMate API",
  "version": "1.0.0",
  "answer_provider": "extractive",
  "documents": 0,
  "chunks": 0
}
```

```bash
curl -s -X POST http://127.0.0.1:8000/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"saif@example.com","password":"lecture-notes-2026"}'

TOKEN=$(curl -s -X POST http://127.0.0.1:8000/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"saif@example.com","password":"lecture-notes-2026"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
```

Upload the sample PDF, then poll until it is ready:

```bash
curl -s -X POST http://127.0.0.1:8000/documents \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@examples/sample-lecture.pdf;type=application/pdf"

curl -s http://127.0.0.1:8000/documents/1 -H "Authorization: Bearer $TOKEN"
```

```json
{
  "id": 1,
  "filename": "sample-lecture.pdf",
  "byte_size": 3254,
  "page_count": 3,
  "chunk_count": 3,
  "status": "ready",
  "error": null,
  "created_at": "2026-12-14T01:18:01Z",
  "processed_at": "2026-12-14T01:18:01Z"
}
```

Ask something the notes answer, and the citation points at the page it came from:

```bash
curl -s -X POST http://127.0.0.1:8000/ask \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question":"When are office hours and where?"}'
```

```json
{
  "question": "When are office hours and where?",
  "answer": "Office hours are every Tuesday from 14:00 to 16:00 in room B204. [1]",
  "grounded": true,
  "provider": "extractive",
  "citations": [
    {
      "marker": 1,
      "document_id": 1,
      "document_name": "sample-lecture.pdf",
      "page": 3,
      "chunk_id": 3,
      "snippet": "Office hours are every Tuesday from 14:00 to 16:00 in room B204.",
      "score": 1.952957
    }
  ],
  "latency_ms": 0,
  "warning": null,
  "warning_code": null,
  "answer_language": null,
  "translation": "not_requested"
}
```

```bash
curl -s -X POST http://127.0.0.1:8000/ask \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question":"What does ACID stand for?"}'
```

```json
{
  "question": "What does ACID stand for?",
  "answer": "ACID stands for atomicity, consistency, isolation and durability. [1]",
  "grounded": true,
  "provider": "extractive",
  "citations": [
    {
      "marker": 1,
      "document_id": 1,
      "document_name": "sample-lecture.pdf",
      "page": 2,
      "chunk_id": 2,
      "snippet": "ACID stands for atomicity, consistency, isolation and durability.",
      "score": 2.09216
    }
  ],
  "latency_ms": 0,
  "warning": null,
  "warning_code": null,
  "answer_language": null,
  "translation": "not_requested"
}
```

Ask something the notes do not cover, and it says so instead of guessing:

```bash
curl -s -X POST http://127.0.0.1:8000/ask \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question":"Who teaches the operating systems course?"}'
```

```json
{
  "question": "Who teaches the operating systems course?",
  "answer": "I could not find an answer to that in your uploaded documents. Try rephrasing the question, or upload the notes that cover it.",
  "grounded": false,
  "provider": "extractive",
  "citations": [],
  "latency_ms": 0,
  "warning": null,
  "warning_code": null,
  "answer_language": null,
  "translation": "not_requested"
}
```

A bad request tells you which field was wrong:

```bash
curl -s -X POST http://127.0.0.1:8000/ask \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question":"  "}'
```

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request body or parameters are invalid.",
    "details": [{"location": "body.question", "message": "Value error, must be at least 3 characters"}]
  }
}
```

## Configuration

Every value has a working default. Copy `.env.example` if you want them in one place.

| Variable | Default | Meaning |
| --- | --- | --- |
| `STUDYMATE_DB_PATH` | `studymate.db` | SQLite file |
| `STUDYMATE_UPLOAD_DIR` | `data/uploads` | Where uploaded PDFs are kept |
| `STUDYMATE_JWT_SECRET` | `dev-secret-change-me` | JWT signing key. Set a real one outside your laptop |
| `STUDYMATE_TOKEN_TTL_SECONDS` | `3600` | Token lifetime |
| `STUDYMATE_MAX_UPLOAD_MB` | `15` | Upload size limit |
| `STUDYMATE_MAX_PDF_PAGES` | `200` | Page limit per PDF |
| `STUDYMATE_CHUNK_TOKENS` | `180` | Words per chunk |
| `STUDYMATE_CHUNK_OVERLAP_TOKENS` | `40` | Overlap between chunks on the same page |
| `STUDYMATE_DEFAULT_TOP_K` | `5` | Chunks retrieved per question |
| `STUDYMATE_MAX_TOP_K` | `20` | Ceiling for a caller-supplied `top_k` |
| `STUDYMATE_ANSWER_PROVIDER` | `extractive` | `extractive`, `ollama` or `openai` |
| `STUDYMATE_LLM_API_KEY` | empty | Needed only for `openai`. A local Ollama needs none |
| `STUDYMATE_LLM_BASE_URL` | `http://localhost:11434/v1` for `ollama`, `https://api.openai.com/v1` for `openai` | Any OpenAI-compatible base URL |
| `STUDYMATE_LLM_MODEL` | `llama3.2:3b` for `ollama`, `gpt-4o-mini` for `openai` | Model name, spelled the way the server lists it (`ollama list`) |
| `STUDYMATE_LLM_TIMEOUT_SECONDS` | `120` for `ollama`, `30` for `openai` | Request timeout for the model call |

## How the answer is built

1. **Extract.** `pypdf` gives text per page. Blank pages are kept as empty strings so page numbers stay aligned with the PDF. Whitespace is normalized, and a PDF with no text anywhere is rejected as a scan.
2. **Chunk.** Each page is split on sentence boundaries into chunks of about `CHUNK_TOKENS` words, and consecutive chunks on the same page share the trailing sentences up to `CHUNK_OVERLAP_TOKENS`. Chunks never cross a page break, which is what makes an exact page citation possible.
3. **Rank.** BM25 (`k1=1.5`, `b=0.75`) over the chunks in scope, with stopwords removed and a plural stemmer applied. Chunks that share no term with the question are dropped.
4. **Read.** With the `extractive` provider, every sentence in the top chunks is scored by the question terms it contains, weighted by how rare those terms are in the retrieved set. The best sentences are returned word for word, and each distinct document and page becomes one citation.
5. **Gate.** A sentence only counts as an answer if it covers at least 60 percent of the question's content words. This is what stops "who teaches the operating systems course?" from being answered with the one sentence that happens to contain the word "course".
6. **Generate (optional).** With `STUDYMATE_ANSWER_PROVIDER=ollama` or `openai`, the same chunks go to a chat completions endpoint with instructions to answer only from them and mark each claim `[n]`. The markers are mapped back to the same citation objects, so a generated answer cites pages exactly like a quoted one. Both providers share one client: they differ only in base URL, model name and key, and Ollama needs no key. If the call fails, the service falls back to the local reader and says why in `warning` instead of returning a 500.

## Project layout

```
app/
  main.py        ASGI entry point (uvicorn app.main:app)
  factory.py     create_app(settings): migrations, routes, error handlers
  api.py         the routes and the auth dependency
  config.py      Settings.from_env()
  db.py          SQLite connections and versioned migrations
  security.py    PBKDF2 password hashing, HS256 JWTs
  schemas.py     request and response models with validation
  pdf.py         PDF checks and per-page text extraction
  chunking.py    sentence-aware, page-anchored chunks with overlap
  retrieval.py   tokenizer, stemmer and BM25
  answering.py   extractive reader, Ollama/OpenAI client, fallback
  ingest.py      the background pipeline
  quiz.py        quiz generation from a document, and server-side scoring
  study.py       subjects, the daily plan, focus sessions
  localmodel.py  probing and switching the local model
  i18n.py        the four languages, with strings_*.py holding the strings
  web/           index.html, app.css, app.js, the Cairo font
  errors.py      APIError and the error handlers
tests/
  conftest.py    temporary app, real PDFs, logged-in client
  test_api.py    the HTTP surface end to end
  test_units.py  the pieces under it
  test_study.py  subjects, plan, focus, quizzes, the model switch
  test_arabic.py the Arabic path end to end
examples/
  sample-lecture.pdf
  sample-lecture-ar.pdf
docs/
  screenshots/   the stills used above
```

## Design decisions and limits

- **SQLite, no ORM.** One file, no server to install, and plain SQL you can read. Migrations are versioned scripts recorded in `schema_migrations`, so an existing database is upgraded rather than recreated. For a real deployment, the same schema moves to Postgres with `psycopg`.
- **Retrieval is lexical, not vector.** BM25 needs no model download, no key and no GPU, and it is easy to explain in a viva. Its weakness is vocabulary: a question that uses a different word for the same idea will miss. Swapping in embeddings means replacing `bm25_rank` with a vector index; the rest of the pipeline does not change.
- **Answers are quoted, not written.** The extractive provider cannot paraphrase, so an answer can read like your slides. That is the trade for being able to check every sentence against a page. Translation needs a model for the same reason: a quote cannot be translated without writing something new, so the app says so instead of pretending.
- **Quiz questions are made from the document, not from a model.** A blanked key term with three distractors from the same document is checkable, works offline, and cannot invent a fact. It is not a substitute for a model-written question that asks why something is true, which is why a configured model gets asked first.
- **The plan is computed, not stored.** Today's tasks are worked out from today's rows on every request, so the plan cannot drift from what actually happened. The cost is that the task types are fixed: a focus session, two questions per document, one quiz per document, six at most.
- **Duplicate uploads are allowed.** The same PDF can belong to two subjects, so the same file uploaded twice is two documents. Nothing is silently merged.
- **Ingestion runs in the process.** `BackgroundTasks` is enough for one student's notes. A queue (Celery, RQ) is the next step if uploads get big.
- **No OCR.** Scanned PDFs are rejected with a clear message rather than silently producing an empty index.
- **Uploaded files are kept** in `STUDYMATE_UPLOAD_DIR` so a document can be reprocessed; deleting the document deletes the file.
- **Both model paths are optional and off by default.** `ollama` and `openai` share one client class, so they differ only in base URL, model name and key. The `ollama` path was run for real against Ollama 0.40.22 with `qwen2.5:0.5b` while this was built, and the response quoted above is from that run. The test suite uses a stub server on a real socket instead of a downloaded model, so it runs anywhere and takes seconds. The `openai` path is the same code with a key and has no live-key test, because that costs money.
- **Generated answers can be wrong in ways a quote cannot.** A model can write a sentence your notes do not contain. The citations tell you where to check, and the fallback keeps working when the model does not. For exam revision, the `extractive` default is the safer choice.

## Security notes

- Passwords are hashed with PBKDF2-HMAC-SHA256, 260000 iterations, a 16 byte random salt per user, compared in constant time.
- Tokens are HS256 JWTs signed with `STUDYMATE_JWT_SECRET`, checked for signature and expiry on every request. The development default prints a warning at startup; set your own.
- Every document query is scoped by `user_id`, and `document_ids` on `/ask` is checked against the caller's documents before anything is read.
- Uploads are limited by size, checked for the PDF signature, and stored under a random filename so the original name cannot be used to write outside the upload directory.

## Next steps

- Vector search next to BM25, with a reranker on top
- Custom plan tasks, instead of the fixed set the plan computes today
- A sound or a notification when a focus session ends
- An Arabic-aware PDF extractor: `pypdf` reads RTL runs in the order the PDF stores them, so a wrapped Arabic line can come out with a phrase at the wrong end. `pdftotext` reads the same file correctly, but it is an external binary; the fix is a dependency decision rather than a code one.
