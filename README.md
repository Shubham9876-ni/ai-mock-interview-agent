# AI Mock Interview Coach

A full-stack interview practice application. It stores user accounts, resumes, prepared interviews, grounded questions, live interview answers, and practice evaluation reports. The live voice path uses the existing Pipecat SmallWebRTC integration.

## Architecture

- **Frontend:** React, TypeScript, Vite, Tailwind CSS, React Router, Axios
- **Application API:** FastAPI, Pydantic Settings, SQLAlchemy 2, PostgreSQL, Alembic
- **Resume and question processing:** PyMuPDF, Pydantic, Groq
- **Live voice:** Pipecat cascade pipeline, SmallWebRTC, Deepgram STT, Groq LLM, Cartesia TTS
- **Python dependency management:** uv, with the shared manifest and lockfile in `server/`

The FastAPI service owns application APIs and starts one in-process Pipecat worker for each active voice session. The separate `server/bot.py` Quickstart runner is preserved and remains available for its existing run/deploy workflow.

## Project layout

```text
pipecat-quickstart/
├── backend/
│   ├── app/                  # API, auth, database, interview, voice, and services
│   ├── alembic/              # PostgreSQL schema revisions
│   ├── tests/                # API, persistence, voice, and evaluation tests
│   ├── Dockerfile
│   ├── alembic.ini
│   └── .env.example
├── frontend/
│   ├── src/                  # React application and API clients
│   ├── Dockerfile
│   ├── nginx.conf             # SPA hosting and /api reverse proxy
│   └── package.json
├── modules/                  # Resume ingestion and grounded question generation
├── server/
│   ├── .env.example
│   ├── bot.py                 # Existing standalone Pipecat bot
│   ├── Dockerfile             # Existing Pipecat Cloud image
│   ├── pyproject.toml         # Shared Python dependencies
│   ├── uv.lock
│   └── pcc-deploy.toml
├── tests/                     # Phase 2 and Phase 3 tests
├── uploads/                   # Local private upload storage (git-ignored)
├── docker-compose.yml
├── .dockerignore
└── README.md
```

## Implemented application workflows

The backend provides registration, login, authenticated document upload, interview preparation and question generation, interview history and status, live question progression and answer persistence, authenticated SmallWebRTC signaling, and Groq-backed evaluation/report retrieval. Data access routes check authenticated ownership. The evaluation provides practice feedback and does not make hiring decisions. The live interview page also offers opt-in webcam preview and aggregate face/head-direction observations; sampled frames are discarded after processing and webcam metrics do not affect interview evaluation.

## Prerequisites

For local development:

- Python 3.11–3.14 and [uv](https://docs.astral.sh/uv/)
- Node.js 22 and npm
- PostgreSQL
- Groq, Deepgram, and Cartesia credentials for their respective AI/voice features

For Docker: Docker Engine and Docker Compose v2.

## Local setup

### 1. Install Python dependencies

From the project root:

```bash
uv sync --project server
```

The existing `server/pyproject.toml` and `server/uv.lock` are the only Python dependency environment. Pytest and lint tools are in the development dependency group; the backend container omits that group.

### 2. Configure the backend

If `backend/.env` does not already exist, create it from the template and edit the placeholders. Keep existing `.env` files and credentials intact.

```bash
cp backend/.env.example backend/.env
```

Set at least:

- `DATABASE_URL` to the PostgreSQL `ai_mock_interview_coach` database
- `JWT_SECRET` to a unique random value (at least 32 characters in production)

For resume/question/evaluation features, set `GROQ_API_KEY` and `GROQ_MODEL`. For live voice, also set `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY`, and `CARTESIA_VOICE_ID`. Provider keys stay on the server.

The API loads environment values from the process first, then `server/.env`, then `backend/.env`; non-empty values in `backend/.env` override those in `server/.env`. Blank placeholders are ignored. The FastAPI health route is a liveness check and does not test the database or provider APIs.

### 3. Check and apply database migrations

First verify that `DATABASE_URL` names the application database. Never point this command at the legacy `AI_Interview_Agent` database.

```bash
uv run --project server alembic -c backend/alembic.ini current
uv run --project server alembic -c backend/alembic.ini upgrade head
```

The migration command changes schema only when the configured database is behind the migration head. Back up a production database before applying pending migrations. The current project schema revisions are in `backend/alembic/versions/`.

### 4. Start FastAPI

```bash
uv run --project server uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

- Health: `http://localhost:8000/api/health`
- OpenAPI: `http://localhost:8000/docs`

### 5. Start the React application

In another terminal:

```bash
cd frontend
npm ci
npm run dev
```

Vite runs at `http://localhost:5173` and uses `VITE_API_BASE_URL` from `frontend/.env.local` if configured; its development default is `http://localhost:8000`. The backend allows the explicit `FRONTEND_ORIGIN` and optional comma-separated `FRONTEND_ADDITIONAL_ORIGINS`; it does not use wildcard CORS.

### 6. Run verification suites

From the project root:

```bash
uv run --project server python -m pytest -c backend/pyproject.toml backend/tests tests -q
uv run --project server python -m compileall -q backend modules server tests
uv run --project server ruff check --config server/pyproject.toml \
  backend/app/core/config.py backend/app/main.py backend/app/api/routes/voice.py \
  backend/app/voice/session_manager.py backend/app/services/evaluation_service.py \
  backend/tests/test_health.py backend/tests/test_a7_voice.py backend/tests/test_interview_results.py
```

Frontend checks:

```bash
cd frontend
npm test
npm run lint
npm run build
```

## Voice and WebRTC deployment

The browser obtains microphone permission, then sends authenticated SDP and ICE signaling requests through the FastAPI API. Audio media is sent over WebRTC directly between peers; it does not pass through Nginx's HTTP proxy. The integrated backend voice session manager stores active connection state in process memory, so run **one Uvicorn worker and one backend replica**. The provided container command sets one worker. Multiple workers or replicas require moving voice-session state and signaling to shared infrastructure first.

Use HTTPS in production so browsers can grant microphone access. Docker bridge networking and ordinary HTTP port mapping do not guarantee WebRTC media connectivity. For users outside the host's reachable network, configure public STUN/TURN ICE servers using `PIPECAT_ICE_SERVERS` as a JSON array, for example:

```json
[{"urls":["stun:stun.example.net:3478"]},{"urls":["turn:turn.example.net:3478"],"username":"short-lived-user","credential":"short-lived-password"}]
```

The same configured ICE servers are applied to the Pipecat server and returned to the authenticated browser session. TURN credentials are necessarily visible to that session, so issue short-lived credentials; do not use permanent TURN passwords. A reachable TURN relay is normally needed when Docker's private address cannot be reached by the browser. Configure the firewall and TURN service for its UDP/TLS media ports as well as the web application HTTPS port.

## Docker Compose

The Compose stack runs PostgreSQL, FastAPI, and a production-built React site served by Nginx. PostgreSQL and uploaded resumes use named persistent volumes. The database and API ports are internal to the Compose network; only the frontend port is published by default.

Create the root Compose environment file only if one does not already exist, then replace all placeholders:

```bash
cp .env.example .env
```

Generate values without putting them in source code:

```bash
python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Use one generated value for `JWT_SECRET` and a URL-safe value for `POSTGRES_PASSWORD` (letters, digits, `-`, `_`). Set provider keys if those features will be used. Configure `PIPECAT_ICE_SERVERS` for the target network; Compose treats `$` specially, so write it as `$$` in the root `.env` file when present in a credential.

Build the backend/frontend images, migrate the Compose PostgreSQL database, and start services:

```bash
docker compose build
docker compose run --rm backend alembic -c backend/alembic.ini upgrade head
docker compose up -d
curl http://localhost:8080/api/health
```

Open `http://localhost:8080`. The root Compose `.env` is not copied into either image. `.dockerignore` excludes environment files, local uploads, local databases, caches, `node_modules`, and the unrelated `stuff/` directory. The backend image runs as a non-root user and mounts uploads separately.

The Compose PostgreSQL service is a **separate, persistent Docker database**. It does not import or overwrite a PostgreSQL database already installed on the host. The local `backend/.env` database configuration is used for the non-Docker workflow above. To point the container backend at an existing managed PostgreSQL instance, set `DATABASE_URL` in the root Compose `.env`; it overrides the bundled database URL. Review the target before running migrations. The Compose database service may still start as a dependency, but the backend will connect only to the URL supplied in `DATABASE_URL`.

Stop the stack without deleting its data volumes:

```bash
docker compose down
```

Do not use `docker compose down -v` unless you intentionally want to delete the Compose PostgreSQL and upload data.

## Production deployment notes

- Terminate TLS at a trusted reverse proxy or load balancer and set `FRONTEND_ORIGIN` and the frontend build-time `VITE_API_BASE_URL` to the public HTTPS origin.
- Configure a managed PostgreSQL database, backups, provider credentials, and short-lived TURN credentials outside source control.
- Keep the backend at one worker/replica while voice session state remains in memory.
- Allow WebRTC media through a reachable STUN/TURN service; the Nginx HTTP proxy only carries API signaling.
- The current `/api/health` endpoint is liveness-only. Add an external database readiness/monitoring check in the deployment platform if required.
- Page components are lazy-loaded. The latest Vite build's initial JavaScript chunk is about 336 kB before gzip (110 kB gzip); the live interview route is a separate 483 kB chunk, below Vite's 500 kB warning threshold.
- No public deployment is performed by this project setup.

## Known verification limits

Automated backend tests use isolated SQLite databases and mocked AI/voice providers. Frontend tests are local Vitest tests. They verify API ownership and persistence behavior, report generation and storage, interview progression, and voice signaling contracts without creating real candidate data. They do not prove provider credentials, microphone permissions, public ICE/TURN reachability, or a complete browser voice interview. Test these in a private staging environment with a real browser and non-production account before a public release.

The evaluation service needs Groq credentials to create a report. It evaluates saved transcripts; word-rate and filler-word metrics are computed only from saved transcript text and answer duration. Long pauses and audio speaking patterns remain unavailable because audio and word-level timing are not stored.

## Existing standalone Pipecat runner

The original Pipecat Quickstart is retained. From the project root:

```bash
cd server
uv sync
uv run bot.py
```

It reads the existing `server/.env` provider configuration. This standalone runner remains separate from the FastAPI application and does not replace the authenticated interview voice path.
