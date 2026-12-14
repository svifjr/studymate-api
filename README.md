# StudyMate API

A small backend that turns your own lecture PDFs into something you can ask questions. You upload notes, ask a question in plain language, and get an answer built from your own pages, with the document name and page number attached to every sentence it uses.

Built with FastAPI, SQLite and the Python standard library. It runs offline with no API key, and can be pointed at any OpenAI-compatible model if you want generated answers instead of quoted ones.

```
PDF upload -> per-page text extraction -> overlapping chunks -> BM25 index
                                                                    |
question -> tokenize -> rank chunks -> pick answer sentences -> cited answer
```

## What it does

- **Accounts.** Register with an email and password, log in, get a JWT. Every document and every question belongs to exactly one account, and one account can never read another's documents.
- **PDF ingestion.** Upload a PDF, get a document back immediately with status `pending`. A background task extracts the text page by page, splits it into overlapping chunks that remember their page, and marks the document `ready`. If the PDF is a scan with no text layer, the document ends up `failed` with a message that says so.
- **Retrieval.** BM25 over your chunks, with stopword removal and a small plural stemmer, so "hours" matches "hour".
- **Answers with citations.** The answer is made of sentences taken word for word from your notes. Each one carries a marker like `[1]` that maps to a citation with the document, page, chunk id and the sentence itself.
- **Honest "I don't know".** If no sentence covers the question, the response comes back with `grounded: false`, no citations, and a short message. A question that only shares one word with your notes is not answered.
- **Input validation and one error shape.** Bad requests return `422`, wrong passwords `401`, other people's documents `404`, oversized uploads `413`, and every error looks like `{"error": {"code": ..., "message": ...}}`.

## Quickstart

```bash
git clone https://github.com/svifjr/studymate-api.git
cd studymate-api
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# a random signing key instead of the development default
export STUDYMATE_JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"

uvicorn app.main:app --reload
```

Then open http://127.0.0.1:8000/docs for the interactive API docs. The database and uploaded PDFs are created on first run in `studymate.db` and `data/uploads/`.

## Tests

```bash
pip install -r requirements-dev.txt
python3 -m pytest -q
```

```
45 passed, 3 warnings in 2.32s
```

The suite builds real PDFs with reportlab and drives the real HTTP surface with `TestClient`, so it covers upload, ingestion, retrieval and citations end to end, not just units. The three warnings come from FastAPI's own dependencies, not from this code.

What it checks:

- register, login, `/auth/me`, duplicate emails, weak passwords, wrong passwords
- missing, tampered, forged and expired tokens
- upload rejection: wrong extension, fake PDF, oversized file, page limit, scanned PDF with no text
- ingestion: page count, chunk count, chunks keep their page numbers
- citations: a question about office hours cites page 2 of 3, and the cited sentence is in the PDF
- `grounded: false` for questions the notes do not cover
- per-user isolation: a second account gets `404` for another account's document, chunks, delete and `document_ids`
- document scoping with `document_ids`, delete, and asking again after a delete
- unit tests for chunk overlap, BM25 ordering, the plural stemmer, the coverage gate, the OpenAI request body and marker mapping, the fallback path, password hashing and JWT verification

## Endpoints

| Method | Path | What it does |
| --- | --- | --- |
| `GET` | `/` | Service name and links |
| `GET` | `/health` | Status, version, answer provider, document and chunk counts |
| `POST` | `/auth/register` | Create an account |
| `POST` | `/auth/login` | Get a JWT (`expires_in` seconds) |
| `GET` | `/auth/me` | The account behind the token |
| `POST` | `/documents` | Upload a PDF (multipart field `file`) |
| `GET` | `/documents` | List your documents |
| `GET` | `/documents/{id}` | One document, including ingestion status and error |
| `GET` | `/documents/{id}/chunks` | The stored chunks with their pages |
| `DELETE` | `/documents/{id}` | Delete a document, its chunks and the stored file |
| `POST` | `/ask` | Ask a question, optionally limited to `document_ids` |

Everything except `/`, `/health`, `/auth/register` and `/auth/login` needs `Authorization: Bearer <token>`.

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
  "warning": null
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
  "warning": null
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
  "warning": null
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
| `STUDYMATE_ANSWER_PROVIDER` | `extractive` | `extractive` or `openai` |
| `STUDYMATE_LLM_API_KEY` | empty | Needed only when the provider is `openai` |
| `STUDYMATE_LLM_BASE_URL` | `https://api.openai.com/v1` | Any OpenAI-compatible base URL |
| `STUDYMATE_LLM_MODEL` | `gpt-4o-mini` | Model name |
| `STUDYMATE_LLM_TIMEOUT_SECONDS` | `30` | Request timeout for the model call |

## How the answer is built

1. **Extract.** `pypdf` gives text per page. Blank pages are kept as empty strings so page numbers stay aligned with the PDF. Whitespace is normalized, and a PDF with no text anywhere is rejected as a scan.
2. **Chunk.** Each page is split on sentence boundaries into chunks of about `CHUNK_TOKENS` words, and consecutive chunks on the same page share the trailing sentences up to `CHUNK_OVERLAP_TOKENS`. Chunks never cross a page break, which is what makes an exact page citation possible.
3. **Rank.** BM25 (`k1=1.5`, `b=0.75`) over the chunks in scope, with stopwords removed and a plural stemmer applied. Chunks that share no term with the question are dropped.
4. **Read.** With the `extractive` provider, every sentence in the top chunks is scored by the question terms it contains, weighted by how rare those terms are in the retrieved set. The best sentences are returned word for word, and each distinct document and page becomes one citation.
5. **Gate.** A sentence only counts as an answer if it covers at least 60 percent of the question's content words. This is what stops "who teaches the operating systems course?" from being answered with the one sentence that happens to contain the word "course".
6. **Generate (optional).** With `STUDYMATE_ANSWER_PROVIDER=openai`, the same chunks go to a chat completions endpoint with instructions to answer only from them and mark each claim `[n]`. The markers are mapped back to the same citation objects. If the call fails, the service falls back to the local reader and says so in `warning` instead of returning a 500.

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
  answering.py   extractive reader, OpenAI provider, fallback
  ingest.py      the background pipeline
  errors.py      APIError and the error handlers
tests/
  conftest.py    temporary app, real PDFs, logged-in client
  test_api.py    the HTTP surface end to end
  test_units.py  the pieces under it
examples/
  sample-lecture.pdf
```

## Design decisions and limits

- **SQLite, no ORM.** One file, no server to install, and plain SQL you can read. Migrations are versioned scripts recorded in `schema_migrations`, so an existing database is upgraded rather than recreated. For a real deployment, the same schema moves to Postgres with `psycopg`.
- **Retrieval is lexical, not vector.** BM25 needs no model download, no key and no GPU, and it is easy to explain in a viva. Its weakness is vocabulary: a question that uses a different word for the same idea will miss. Swapping in embeddings means replacing `bm25_rank` with a vector index; the rest of the pipeline does not change.
- **Answers are quoted, not written.** The extractive provider cannot paraphrase, so an answer can read like your slides. That is the trade for being able to check every sentence against a page.
- **Ingestion runs in the process.** `BackgroundTasks` is enough for one student's notes. A queue (Celery, RQ) is the next step if uploads get big.
- **No OCR.** Scanned PDFs are rejected with a clear message rather than silently producing an empty index.
- **Uploaded files are kept** in `STUDYMATE_UPLOAD_DIR` so a document can be reprocessed; deleting the document deletes the file.
- **The OpenAI path is optional and off by default.** It is unit tested with a stubbed HTTP call (request body, marker mapping, refusal handling, fallback), but this repo has no CI job that spends money on a live key.

## Security notes

- Passwords are hashed with PBKDF2-HMAC-SHA256, 260000 iterations, a 16 byte random salt per user, compared in constant time.
- Tokens are HS256 JWTs signed with `STUDYMATE_JWT_SECRET`, checked for signature and expiry on every request. The development default prints a warning at startup; set your own.
- Every document query is scoped by `user_id`, and `document_ids` on `/ask` is checked against the caller's documents before anything is read.
- Uploads are limited by size, checked for the PDF signature, and stored under a random filename so the original name cannot be used to write outside the upload directory.

## Next steps

- Vector search next to BM25, with a reranker on top
- Per-document question history from `query_logs`, which the schema already writes
- A small web page on top of `/ask`, so a phone can use it without curl
