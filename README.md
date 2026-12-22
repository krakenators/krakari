# Krakari

Self-hosted household AI hub, family knowledge base, and hybrid RAG service backed by **PostgreSQL 18 + `pgvector`**, **Ollama (`nomic-embed-text`, 768-d)**, and pluggable local/S3 storage.

## API Endpoints (V1)

| Method & Path | Purpose |
| :--- | :--- |
| `GET /health` | Checks Postgres connectivity & active embedding/LLM/S3 config |
| `GET /people` / `POST /people` | Manage canonical family member roster + aliases |
| `POST /ingest/note` | Ingest unstructured text note → extract metadata/events → chunk & embed → Postgres |
| `POST /ingest/file` | Upload PDF/text/email → save immutable copy in Garage `family-docs` → extract, chunk, embed |
| `GET /documents` / `GET /documents/{id}` | Browse documents & get presigned Garage download URLs |
| `GET /events` | Browse structured dated family timeline (`?person=Alex&category=doctor_visit`) |
| `POST /search` | Direct hybrid (RRF vector + keyword) + timeline search *(works even without an LLM API key)* |
| `POST /ask` | Tool-calling RAG Q&A (`query_events`, `hybrid_search`, `get_document`) with source citations |

## Quick Local Run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env
uvicorn app.main:app --reload
```

Interactive OpenAPI docs will be available at `http://localhost:8000/docs`.

## Structure

```text
family-brain/
├── Dockerfile                       # Container image for k3s deployment
├── .env.example                     # Configuration template (zero secrets)
├── app/
│   ├── main.py                      # FastAPI routes & DB pool lifespan
│   ├── config.py                    # pydantic-settings configuration
│   ├── db.py                        # psycopg3 pool + pgvector registration
│   ├── embeddings.py                # Local Ollama /v1/embeddings client
│   ├── llm.py                       # OpenAI-compatible extraction & tool-calling RAG
│   ├── storage.py                   # NAS Garage S3 client (path-style + presigned URLs)
│   ├── chunking.py                  # Paragraph/sentence-aware overlapping chunker
│   ├── schemas.py                   # Pydantic request/response & extraction models
│   └── services/
│       ├── ingest.py                # Deduplication, S3 upload, extraction, atomic PG write
│       └── search.py                # Temporal+semantic query_events & RRF hybrid_search
├── alembic/                         # Alembic migration runner
├── docs/
│   └── webui-spec.md                # Web UI (SvelteKit), Household Ontology & Chat History spec
├── migrations/001_initial_schema.sql
├── sql/example_queries.sql
└── tests/test_chunking.py
```

## Changing Embedding Dimensions Later

Because `documents.raw_text` and original files in Garage S3 are preserved separately from vectors, upgrading from `768` (`nomic-embed-text`) to `1024` (`bge-m3`) later only requires a new Alembic migration altering the `vector(...)` columns and running a re-embed job over `documents`.
