# AI Mock Interview Coach — Project Analysis Report

**Analysis scope:** repository contents inspected on 2026-12-16. This document describes the current files and application behavior; it does not change application code.

## 1. Project overview

This is a full-stack mock interview practice app. Users create accounts, upload a resume, prepare an interview against a job description, generate evidence-grounded questions, practice by voice, save answers, and request a feedback report. The primary application is React + FastAPI + PostgreSQL. Its live voice path is an in-process Pipecat cascade pipeline using SmallWebRTC, Deepgram, Groq, and Cartesia. A separate Pipecat Quickstart runner remains under `server/bot.py`.

The repository also contains resume and question processing modules, a webcam observation feature, Alembic database migrations, tests, Docker deployment files, and planning/reference material under `stuff/`.

## 2. Current repository folder structure

```text
pipecat-quickstart/
├── .env.example                         # Docker Compose root environment template
├── .dockerignore
├── AGENTS.md                            # Pipecat application development guidance
├── CLAUDE.md
├── README.md                            # Setup, operations, architecture and limitations
├── docker-compose.yml                   # PostgreSQL + FastAPI + Nginx frontend
├── package-lock.json                    # Root npm lock (no root package.json in tracked listing)
├── backend/
│   ├── .env.example
│   ├── Dockerfile
│   ├── alembic.ini
│   ├── pyproject.toml                   # Pytest config; Python dependencies are in server/
│   ├── alembic/
│   │   ├── env.py
│   │   ├── script.py.mako
│   │   └── versions/
│   │       ├── 4c01d053913e_initial_schema.py
│   │       ├── a11_webcam_analytics.py
│   │       ├── a5_auth_interview_management.py
│   │       └── a8_live_interview_engine.py
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py                      # FastAPI app, routes, lifespan, errors, CORS
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   └── routes/
│   │   │       ├── __init__.py
│   │   │       ├── auth.py
│   │   │       ├── documents.py
│   │   │       ├── health.py
│   │   │       ├── interviews.py
│   │   │       ├── voice.py
│   │   │       └── webcam.py
│   │   ├── auth/
│   │   │   ├── __init__.py
│   │   │   ├── dependencies.py          # Authenticated-user dependency
│   │   │   ├── jwt.py                   # Token creation/validation
│   │   │   └── passwords.py             # Password hashing/verification
│   │   ├── core/
│   │   │   ├── __init__.py
│   │   │   └── config.py                # Environment configuration and validation
│   │   ├── db/
│   │   │   ├── __init__.py
│   │   │   ├── base.py                  # SQLAlchemy declarative base
│   │   │   └── session.py               # Engine/session management
│   │   ├── interview/
│   │   │   ├── __init__.py
│   │   │   └── engine.py                # Live interview state machine and answer logic
│   │   ├── models/
│   │   │   ├── __init__.py
│   │   │   ├── document.py
│   │   │   ├── evaluation_report.py
│   │   │   ├── interview_answer.py
│   │   │   ├── interview_question.py
│   │   │   ├── interview_session.py
│   │   │   ├── user.py
│   │   │   └── webcam_session.py
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   ├── auth.py
│   │   │   ├── documents.py
│   │   │   ├── interview_results.py
│   │   │   ├── interviews.py
│   │   │   └── questions.py
│   │   ├── services/
│   │   │   ├── __init__.py
│   │   │   ├── document_service.py      # Resume upload, parse, storage and metadata
│   │   │   ├── evaluation_service.py    # Report generation and persistence
│   │   │   ├── interview_preparation_service.py
│   │   │   └── question_service.py      # Groq question generation and validation
│   │   ├── vision/
│   │   │   ├── __init__.py
│   │   │   ├── assets/
│   │   │   │   ├── LICENSE
│   │   │   │   └── face_detection_yunet_2023mar.onnx
│   │   │   ├── frame_analyzer.py        # In-memory YuNet face/head pose analysis
│   │   │   └── session_service.py       # Webcam aggregates and session lifecycle
│   │   └── voice/
│   │       ├── __init__.py
│   │       ├── context.py               # Interview facts and fixed interviewer prompt
│   │       ├── pipeline.py              # Main Pipecat assembly and provider setup
│   │       ├── session_manager.py       # In-process WebRTC/Pipecat session resources
│   │       ├── timing.py                # Per-turn timing events
│   │       └── turn_processor.py        # Persist turns and coordinate spoken prompts
│   └── tests/                           # Backend API, service, voice, DB and webcam tests
├── docs/
│   ├── project-analysis-report.md       # This report
│   └── voice-interview-reliability-audit.md
├── frontend/
│   ├── .env.example
│   ├── Dockerfile
│   ├── index.html
│   ├── nginx.conf                       # SPA serving and API proxy
│   ├── package.json
│   ├── package-lock.json
│   ├── tsconfig*.json
│   ├── vite.config.ts
│   └── src/
│       ├── App.tsx                      # Routes and providers
│       ├── main.tsx
│       ├── index.css
│       ├── assets/hero.png
│       ├── api/                         # Axios client and auth/doc/interview/voice/webcam APIs
│       ├── components/
│       │   ├── common/ui.tsx
│       │   ├── forms/AuthFrame.tsx
│       │   ├── interview/QuestionCard.tsx
│       │   ├── interview/WebcamMonitoringPanel.tsx
│       │   └── layout/{AppShell,ProtectedRoute}.tsx
│       ├── context/{AuthContext,InterviewDraftContext}.tsx
│       ├── pages/                       # Dashboard, auth, preparation, details, live interview
│       ├── types/api.ts
│       └── utils/                       # Error, live sync/completion, status and webcam helpers/tests
├── modules/
│   ├── __init__.py
│   ├── document_ingestion.py            # PDF/text parsing and resume/JD profiles
│   └── question_generation.py           # Grounded question types, validation, Groq generation
├── server/
│   ├── .env.example
│   ├── Dockerfile                       # Standalone Pipecat Cloud runner image
│   ├── bot.py                           # Standalone generated Quickstart bot
│   ├── pcc-deploy.toml
│   ├── pyproject.toml                   # Shared Python runtime/dev dependencies
│   └── uv.lock
├── stuff/                               # Screenshots, pasted images, planning/reference notes
└── tests/                               # Resume ingestion and question-generation tests
```

Runtime-generated directories such as `uploads/`, virtual environments, caches and `node_modules/` are excluded from this source tree listing. The README identifies `uploads/` as local private upload storage and the Compose stack mounts a persistent upload volume.

## 3. Architecture and current workflow

### A. Account and dashboard

1. The React app is routed through `frontend/src/App.tsx`. Login and registration are public routes; dashboard and interview pages sit behind `ProtectedRoute` and `AuthProvider`.
2. The frontend calls `/api/auth/register`, `/api/auth/login`, and `/api/auth/me`. The Axios client adds the bearer token from browser `sessionStorage` to API requests.
3. FastAPI validates credentials, hashes passwords, issues JWT access tokens, and resolves the current owner for protected requests.
4. The dashboard loads the signed-in user's interview list and links to creating, preparing, reviewing, and practicing interviews.

### B. Resume and interview preparation

1. The user uploads a resume via `POST /api/documents/upload` (multipart form). `document_service.py` validates and stores the file, extracts text, calls the ingestion utilities, and persists document metadata associated with the account.
2. Resume parsing in `modules/document_ingestion.py` extracts PDF/text, identifies common sections, creates bounded chunks, and builds a `CandidateProfile`. Job descriptions are parsed into structured role and requirement data.
3. The preparation page sends the resume/document reference and job description to `/api/interviews/prepare`. The service validates ownership and records prepared interview data.
4. `/api/interviews/generate-questions` requests a structured batch from Groq via `modules/question_generation.py`. The app validates the generated question shape and its evidence against the resume and job description, then saves questions linked to the interview.
5. The interview details page displays the prepared interview, question set, and available actions.

### C. Live voice interview

1. The live page loads interview metadata, saved questions, and live state. It requests microphone access and calls `/api/interviews/{id}/next-question` to mark the next saved question active.
2. It starts an authenticated voice session with `POST /api/voice/sessions?interview_id=...`. The backend checks ownership/readiness, loads interview context and saved questions, validates Deepgram/Groq/Cartesia configuration, reserves the session, and marks the interview in progress.
3. The browser creates a `PipecatClient` with `SmallWebRTCTransport`. The authenticated SDP offer is sent to the returned `/offer` URL. ICE candidates are trickled with PATCH requests. Audio media travels over the WebRTC peer connection; it does not travel through the HTTP/Nginx API proxy.
4. `VoiceSessionManager` binds the peer connection to `start_interview_pipeline`. The pipeline is a cascade: browser audio → Pipecat transport input → Deepgram STT → user context/turn aggregation → application turn processor → Groq LLM → Cartesia TTS → transport output → assistant context aggregation.
5. On client ready, the backend queues an opening instruction and runs the LLM. The app's interview engine, not the LLM, chooses the next saved question. Each finalized candidate utterance is passed to the interview engine; it persists answers, detects skips/duplicates, optionally decides on a clarification follow-up, advances state, and gives the Pipecat context a short-lived developer instruction for the next spoken action.
6. The turn processor tracks whether the bot's requested prompt was actually spoken. An interrupted/not-heard question can be retried or held in the correct state. The backend emits an RTVI `interview_question_changed` message when the new prompt starts; the browser then reloads canonical live state. Polling is also used as a fallback and stale requests are gated.
7. User turn start behavior preserves interruptions but filters short noises while the bot is speaking. Silero VAD and Pipecat turn strategies detect speech/silence; Deepgram endpointing/interim transcription and Smart Turn finish user turns. Timing processors record stage markers and counts without logging transcript text or audio.
8. Explicit hangup or a completed closing turn ends the worker and peer connection, releases the active-interview reservation, and persists the terminal interview status. Sessions are held in process memory, so the README correctly says to run one API worker and one replica until session state is externalized.

### D. Optional webcam monitoring

The live screen can start opt-in webcam monitoring independently of the audio transport. It samples frames in the browser and POSTs bounded JPEGs to the authenticated API. The backend checks session ownership, status, and sampling interval, analyzes each frame in memory with YuNet/OpenCV, and discards pixels. It persists aggregate counts and durations (face/no-face, multiple-face events, approximate head direction, looking-away intervals). These observations are not used by the interview evaluation. They are approximate attention signals, not a hiring measure.

### E. Answers and evaluation report

Answers are stored as turns progress (and can also be managed through interview answer routes). When an interview is complete, the user can request `/api/interviews/{id}/evaluation`. `evaluation_service.py` uses Groq to draft rubric-based scores and grounded insights, computes speech statistics from saved text/duration where possible, validates the structured result, and persists an evaluation report. Reports are for practice feedback. Audio and word-level timestamps are not retained, so pause and acoustic delivery analysis is unavailable.

### F. Standalone Pipecat Quickstart path

`server/bot.py` is an independent generic voice assistant entrypoint, not the authenticated interview pipeline. It uses `create_transport` to select its runner transport and assembles Deepgram → LLM context → Groq → Cartesia around Daily or generic WebRTC transport params. It greets the user on RTVI client-ready and cancels the worker when the client disconnects. Run it from `server/` with `uv run bot.py`; it does not read interview data, authenticate users, save interview answers, or replace the FastAPI session manager path.

## 4. Pipecat implementation: full source map and explanation

The complete application Pipecat implementation lives in these existing files (the source of truth; the report intentionally points to them instead of creating a divergent duplicate):

| File | Responsibility |
|---|---|
| `backend/app/voice/pipeline.py` | Main integrated Pipecat pipeline. Builds SmallWebRTC transport, Deepgram STT, bounded-retry Groq LLM, Cartesia TTS, VAD/turn strategies, context aggregators, telemetry processors, RTVI and worker lifecycle. |
| `backend/app/voice/turn_processor.py` | Custom `FrameProcessor` that handles finalized user turns, persists/advances the interview, injects the exact next instruction, trims context, and reconciles whether the instruction was spoken or interrupted. |
| `backend/app/voice/context.py` | Loads owner-scoped candidate/interview/question context and builds the grounding/system prompt. The LLM is explicitly not allowed to choose or invent saved questions. |
| `backend/app/voice/session_manager.py` | Owns per-interview `SmallWebRTCConnection`, request handler, worker resources, state transitions, ICE validation, orderly shutdown, and duplicate-session guard. |
| `backend/app/voice/timing.py` | Per-turn timing timeline used by the custom timing processors and diagnostic logs. |
| `backend/app/api/routes/voice.py` | Authenticated HTTP interface for session start/status, SDP offer, ICE patches, discard, and end. |
| `frontend/src/pages/LiveInterviewPlaceholder.tsx` | Despite the historical component name, this is the live interview UI; it initializes Pipecat JS and its SmallWebRTC transport, handles mic/RTVI callbacks, and syncs canonical interview state. |
| `server/bot.py` | Full standalone scaffolded Pipecat demo bot. |

The pipeline code follows the important Pipecat ordering rule: `assistant_aggregator` comes after `transport.output()`, so assistant context reflects what reached output. The user and assistant aggregators share one `LLMContext`, and the custom turn processor sits after user aggregation and before the LLM request. This gives application code an ordered point to persist the utterance and set the next prompt before generation.

Key implementation decisions visible in the code:

- **Cascade speech architecture:** Deepgram converts incoming audio to text, Groq produces text, and Cartesia speaks it. This is different from a speech-to-speech service.
- **SmallWebRTC transport:** signaling uses authenticated FastAPI endpoints, while live audio is direct WebRTC media.
- **Interview state is authoritative in FastAPI:** saved questions and `engine.py` control question order; the model is instructed to speak the supplied question verbatim and not invent one.
- **Voice-turn reliability:** duplicate turn fingerprints prevent replayed events from double-saving. The turn processor retries the same instruction when the previous prompt was interrupted or not heard, and queues any continuation against the right answer.
- **Latency/reliability:** Groq HTTP retry count and timeout are bounded; the configured timeout notice is spoken if completion times out. Voice timing markers record stages without recording private utterance content.
- **Turn detection:** Silero VAD plus Pipecat's user-turn strategies, Deepgram endpointing, and Smart Turn form the start/stop path. `voice_interrupt_min_words` controls how many words are needed to interrupt during bot speech.
- **Lifecycle:** each active call gets a `PipelineWorker` and `WorkerRunner`; `VoiceSessionManager` serializes negotiation/end operations and cancels/disconnects runtime resources.

For the complete code, read `backend/app/voice/pipeline.py` (352 lines) together with `turn_processor.py`, `context.py`, `session_manager.py`, and `timing.py`; the standalone complete code is `server/bot.py`. This keeps this report accurate to the current code without copying over a thousand lines into a second document.

## 5. API surface (high level)

All endpoints use the configured prefix, `/api` by default.

| Route group | Main operations |
|---|---|
| `/auth` | Register, login, current user profile |
| `/documents` | Upload and process resume |
| `/interviews` | Prepare; fetch preparation; generate questions; create/list/read/update/delete interviews; list questions; fetch/advance live state; end; save/list answers; generate/read evaluation |
| `/voice/sessions` | Create/status voice session; negotiate WebRTC offer; add ICE candidates; discard/end session |
| `/interviews/{id}/webcam` and `/webcam/sessions/...` | Start/read webcam stats; submit frame samples; stop monitoring |
| `/health` | Liveness response; does not verify database/provider readiness |

Ownership checks are performed on account-owned data and voice/webcam sessions. The exact request/response schemas are in `backend/app/schemas/` and the route modules.

## 6. Data and deployment model

- SQLAlchemy models represent users, uploaded documents, interview sessions, questions, answers, evaluation reports, and webcam sessions.
- Alembic migrations under `backend/alembic/versions/` create/evolve the schema.
- Resume content is stored under local `uploads/` or the Compose `resume_uploads` volume; metadata is in PostgreSQL.
- Docker Compose runs PostgreSQL 16, one FastAPI backend process, and a built React site served by Nginx. Nginx proxies HTTP API/signaling requests; WebRTC media is peer-to-peer.
- Voice sessions are in-memory and therefore constrain the backend to a single worker/replica. ICE/TURN reachability must be configured for networks where direct connectivity fails.
- Python dependencies/lock are centrally managed in `server/pyproject.toml` and `server/uv.lock`; backend has pytest configuration in its own pyproject. Frontend uses Vite, React, TypeScript, Vitest and npm lockfiles.

## 7. Environment and external services

The API loads process environment values, then `server/.env`, then `backend/.env` (non-empty backend values take precedence over server file values). Provider keys are server-side. Core integrations are:

- `DATABASE_URL`, PostgreSQL/Psycopg
- `JWT_SECRET`, JWT authentication
- `GROQ_API_KEY`, `GROQ_MODEL`, preparation/question generation and evaluation; also the voice LLM
- `DEEPGRAM_API_KEY`, voice transcription
- `CARTESIA_API_KEY`, `CARTESIA_VOICE_ID`, voice synthesis
- `PIPECAT_ICE_SERVERS`, optional STUN/TURN JSON configuration
- webcam thresholds and timing settings, with defaults in `backend/app/core/config.py`

Templates are present in root, backend, frontend, and server `.env.example` files. Actual `.env` files are local configuration and should not be included in a report or source control.

## 8. Tests and documented constraints

Backend tests cover API/service flows, migrations/database behavior, interview results, voice session signaling and reliability, and webcam analysis. Root tests cover resume ingestion and question generation. Frontend utility tests cover voice status, completion, live question sync, and webcam media helpers. The README documents that automated tests mock external AI/voice providers and use isolated SQLite; they do not prove real credentials, browser microphone permission, TURN reachability, or a complete real-audio call.

The documented production limits are material: one backend worker/replica while voice state is process-local; HTTPS for microphone permission in production; reachable STUN/TURN for real-world WebRTC; readiness monitoring beyond the liveness-only health route if needed; and no actual public deployment in this repository setup.

## 9. Read-only analysis note

The working tree already contained modified and untracked files when inspected, including several voice pipeline files, the live interview page, tests, and planning files. This analysis did not edit those code files. The report is a new Markdown document under `docs/`.
