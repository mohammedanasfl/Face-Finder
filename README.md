# FaceFind

Find every event photo you're in, from one selfie.

Organizers upload an event's photos (or import a Google Drive folder). Guests open
the event link, agree to the face comparison, take a selfie, and get back every
photo they appear in, with download links. Selfies are never stored.

```
                      ┌──────────────────────────┐
  Browser (React) ──▶ │  API  (FastAPI, uvicorn) │──▶ Redis/Valkey  rate limits, search cache,
  Cloudflare Pages    │  auth · events · uploads │                  live-progress pub/sub
                      │  search (selfie → faces) │──▶ Qdrant        face vectors (one per face)
                      └────────────┬─────────────┘
                                   │ SQLAlchemy 2 async / asyncpg
                                   ▼
                      ┌──────────────────────────┐
                      │  PostgreSQL 18           │   events, photos, imports, tokens …
                      │  (also the job queue)    │   jobs claimed with FOR UPDATE SKIP LOCKED,
                      └────────────┬─────────────┘   woken with LISTEN/NOTIFY
                                   │
                      ┌────────────▼─────────────┐
                      │  Worker (python -m       │──▶ S3 storage (SeaweedFS locally, R2 in prod)
                      │  app.worker)             │    originals + thumbnails, presigned URLs
                      │  detect faces → embed →  │
                      │  thumbnail → Qdrant      │    InsightFace buffalo_l on ONNX Runtime (CPU)
                      └──────────────────────────┘
```

## What it shows off

| Area | Where to look |
| --- | --- |
| FastAPI: lifespan, dependency injection, middleware, Pydantic v2 | `backend/app/main.py`, `*/dependencies.py`, `*/schemas.py` |
| PostgreSQL: CTEs, window functions, `FILTER`, `SKIP LOCKED` queue, advisory locks, `LISTEN/NOTIFY`, `uuidv7()` | `app/events/service.py`, `app/worker/` |
| SQLAlchemy 2 async + Alembic migrations, pool settings | `app/database.py`, `backend/alembic/` |
| REST: idempotency keys, RFC 7807 errors, cursor pagination, SSE | `app/common/`, `app/events/router.py` |
| Auth: OAuth2 password flow, Argon2id, short JWTs, rotating refresh tokens with reuse detection, guest tokens | `app/auth/` |
| Redis: fixed-window rate limits, versioned cache keys, pub/sub | `app/common/rate_limit.py`, `app/search/service.py` |
| Testing: pytest-asyncio against real Postgres/Redis/Qdrant, a fake face engine for fast tests | `backend/tests/` |
| Frontend: React 19, TanStack Query, a typed client generated from the OpenAPI schema | `frontend/src/` |

## Project layout

```
backend/
  app/
    auth/  events/  photos/  imports/  search/   one folder per feature:
                                                  router.py   HTTP endpoints (thin)
                                                  service.py  the logic and SQL
                                                  models.py   database tables
                                                  schemas.py  request/response shapes
    faces/      image decoding, face engine, Qdrant access
    worker/     background jobs: photos, Drive imports, maintenance
    common/     errors, Redis, rate limits, idempotency
  alembic/      database migrations
  scripts/      create an admin, seed data, download the face model
  tests/
frontend/       Vite + React app (deployed to Cloudflare Pages)
docker/         local service config
docker-compose.yml
Makefile        every command you need: run `make help`
```

## Running it locally

You need Docker, [uv](https://docs.astral.sh/uv/) and Node 22.

```bash
make env            # creates backend/.env with fresh local secrets
make up             # Postgres, Redis, Qdrant, S3 storage
make install        # Python packages, including the face model runtime
make models         # downloads the InsightFace buffalo_l model (~280 MB, once)
make migrate        # creates the tables
make create-admin   # your organizer login
```

Then in three terminals:

```bash
make dev            # API on http://127.0.0.1:8000  (docs at /docs)
make worker         # processes uploaded photos
cd frontend && npm install && npm run dev    # app on http://localhost:5173
```

No model download? Set `FACE_ENGINE=fake` in `backend/.env`: it reads gray test
squares instead of real faces, which is what the tests use.

### All in Docker

```bash
make docker-build   # builds the backend image (arm64/amd64)
make docker-models  # copies the downloaded model into the models volume
make docker-up      # migrate, then API + worker
```

## Checks

```bash
make test           # pytest (needs `make up`)
make lint           # ruff + mypy
make openapi        # after an API change: re-export the schema and frontend types
cd frontend && npm run typecheck && npm run lint && npm run build
```

CI (`.github/workflows/ci.yml`) runs all of these, checks that migrations and the
generated frontend types are up to date, and builds the arm64 image.

## What you provide

- **Google API key** (optional, for Drive imports): a key restricted to the Drive
  API, set as `GOOGLE_API_KEY` in `backend/.env`. Folders must be shared as
  "Anyone with the link can view".
- **The face model**: `make models`. InsightFace's pretrained models are for
  **non-commercial use only**; this project is a portfolio piece.
- Secrets live only in `backend/.env` (git-ignored) or in the hosting dashboard.

## Hosting (free tier)

- Frontend: Cloudflare Pages (`frontend/`, build `npm run build`, output `dist`,
  `VITE_API_URL` set to the API's address).
- Backend: an Oracle Cloud Always Free ARM VM running `docker compose --profile app`,
  with photos in Cloudflare R2.
