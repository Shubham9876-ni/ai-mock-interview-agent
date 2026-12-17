# MockMate: AI Mock Interview Coach — Workflow, Tech Stack and Project Map

*Written 2026-12-17 from the code on branch `main` (commit `f09fe38`).*

MockMate is a full-stack web app for practising job interviews by voice. A candidate uploads a resume and pastes a job description. The app then:

1. generates five interview questions grounded in both documents;
2. runs a live spoken interview with an AI interviewer that can ask follow-up questions;
3. watches the webcam for attention signals without storing any images;
4. produces a scored feedback report.

---

## 1. Tech stack at a glance

| Layer | Technology | Purpose |
|---|---|---|
| **Frontend** | React 19, TypeScript 7, Vite 8 | Single-page app |
| | Tailwind CSS 4, lucide-react | Styling and icons |
| | React Router 7 | Pages and protected routes |
| | React Hook Form + Zod | Form handling and validation |
| | Axios | HTTP client for the REST API |
| | `@pipecat-ai/client-js`, `client-react`, `small-webrtc-transport` | Browser side of the live voice call (WebRTC + RTVI messages) |
| | Vitest, oxlint | Tests and linting |
| **Backend** | Python 3.13, FastAPI, Uvicorn | REST API and WebRTC signalling |
| | Pydantic 2, pydantic-settings | Request/response schemas and configuration from `.env` |
| | SQLAlchemy 2, Alembic | ORM and database migrations |
| | psycopg 3 | PostgreSQL driver |
| | PyJWT, pwdlib (Argon2) | Login tokens and password hashing |
| | python-multipart | File uploads |
| | PyMuPDF | Reading text from resume PDFs |
| | OpenCV (headless) + YuNet ONNX model | Face detection and head direction from webcam frames |
| | Pipecat 1.18 | Real-time voice pipeline (STT → LLM → TTS) |
| | Groq Python SDK | Question generation and report evaluation |
| | pytest, ruff, pyright | Tests, linting, type checks |
| **Database** | PostgreSQL 16 | All persistent data |
| **Deployment** | Docker Compose, Nginx | Three containers: `db`, `backend`, `frontend` (Nginx serves the build) |
| **Dependency tools** | uv (`server/uv.lock`), npm (`frontend/package-lock.json`) | Reproducible installs |

---

## 2. External services and APIs

| Service | What the app uses it for | Where in the code | Key setting |
|---|---|---|---|
| **Groq** (OpenAI-compatible LLM API) | 1. Generating grounded interview questions (structured JSON output). 2. The live interviewer's replies and follow-ups. 3. The final evaluation report (structured JSON output). | `modules/question_generation.py`, `backend/app/voice/pipeline.py`, `backend/app/services/evaluation_service.py` | `GROQ_API_KEY`, `GROQ_MODEL` (default `openai/gpt-oss-20b`; this PC uses `openai/gpt-oss-120b`) |
| **Deepgram** | Speech-to-text for the candidate's spoken answers (streaming, interim results) | `backend/app/voice/pipeline.py` | `DEEPGRAM_API_KEY`, `VOICE_ENDPOINTING_MS` |
| **Cartesia** | Text-to-speech for the interviewer's voice | `backend/app/voice/pipeline.py` | `CARTESIA_API_KEY`, `CARTESIA_VOICE_ID` |
| **Silero VAD** (runs locally) | Detects when the candidate starts and stops speaking | `backend/app/voice/pipeline.py` | `VOICE_VAD_STOP_SECS`, `VOICE_TURN_SILENCE_SECS` |
| **WebRTC** (SmallWebRTC, peer-to-peer) | Audio between the browser and the backend | `backend/app/api/routes/voice.py` | `PIPECAT_ICE_SERVERS` |
| **Daily** (optional) | Used only by the standalone quickstart bot in `server/bot.py` | `server/bot.py` | `DAILY_API_KEY` |

Groq's free tier limits tokens per minute and per day, per organisation and per model. When the limit is reached the API returns HTTP 429.

---

## 3. End-to-end workflow

```mermaid
flowchart TD
    A[Register / Log in<br/>JWT issued] --> B[New interview<br/>upload resume PDF + paste job description]
    B --> C[Prepare<br/>PyMuPDF extracts text;<br/>resume and JD evidence parsed]
    C --> D[Generate questions<br/>Groq structured output,<br/>grounding validated, max 5]
    D --> E[Live interview<br/>WebRTC voice call]
    E --> F[Answers saved per turn<br/>+ up to 2 follow-ups per question]
    E --> W[Webcam analytics<br/>frame every 2 s → OpenCV YuNet<br/>counters only, no images kept]
    F --> G[End interview]
    W --> G
    G --> H[Evaluation report<br/>Groq structured output:<br/>score, strengths, improvement areas]
    H --> I[Interview details page<br/>questions, answers, report, webcam stats]
```

### Step by step

1. **Sign up and log in** (`/register`, `/login`). Passwords are hashed with Argon2. Login returns a JWT that the frontend sends on every request. Pages behind `ProtectedRoute` require it.
2. **Create an interview** (`/interviews/new`). The candidate uploads a resume (PDF or text) and pastes a job description. The file is saved under `uploads/` and recorded in the `documents` table.
3. **Preparation** (`/interviews/:id/prepare`). `modules/document_ingestion.py` reads the resume with PyMuPDF and splits both documents into sections (skills, experience, responsibilities, requirements, …). The result is a candidate profile with evidence items.
4. **Question generation.** `modules/question_generation.py` asks Groq for questions in a strict JSON schema. Each question must cite evidence from the resume or JD. Questions that fail grounding checks are rejected one by one. At most **5** are kept, ordered by stage: introduction → resume-based → behavioural → technical / job-related.
5. **Live voice interview** (`/interviews/:id/live`).
   - The browser opens a WebRTC connection via `/api/voice/sessions` (an SDP offer/answer plus ICE candidates).
   - The backend runs one Pipecat pipeline per session:
     ```
     mic → Silero VAD → Deepgram STT → user context → turn processor
         → Groq LLM → QuestionReader → Cartesia TTS → speaker → assistant context
     ```
   - The **interview engine** (`backend/app/interview/engine.py`) decides what happens after each answer: a follow-up (at most 2 per question), the next question, skipping a question, or closing.
   - The LLM speaks only a one-sentence acknowledgement. The next question is then **read out word for word** by TTS, so what is spoken always matches what is on screen.
   - The server pushes `interview_question_changed` messages (RTVI) so the screen updates at once. The frontend also polls `/live-state` as a fallback.
   - Turn-taking: the bot waits for **2 s of silence** before replying. Barging in while the bot speaks needs at least 3 words.
   - Every answer is saved to `interview_answers`, with a fingerprint so duplicates are ignored.
6. **Webcam analytics** (optional, runs alongside the interview). The browser sends a frame about every 2 s. OpenCV's YuNet model counts faces and estimates head direction. Only totals are stored (face-present seconds, no-face seconds, multiple-face events, looking-away intervals). **Raw images and video are never stored.**
7. **End and evaluate.** `POST /interviews/:id/end` closes the session. `POST /interviews/:id/evaluation` sends the questions and answers to Groq. Groq returns a structured report: overall score, per-answer feedback, strengths and improvement areas. If the structure is rejected, the request is retried once. The report is stored in `evaluation_reports`.
8. **Review** (`/interviews/:id`). Shows the questions, transcribed answers, the report and the webcam summary. The dashboard lists all of the user's interviews.

---

## 4. REST API

All routes are under the prefix `/api`. Every route except `health`, `register` and `login` needs a JWT bearer token.

| Area | Method and path | Purpose |
|---|---|---|
| Health | `GET /api/health` | Liveness and database check |
| Auth | `POST /api/auth/register` | Create an account |
| | `POST /api/auth/login` | Get a JWT |
| | `GET /api/auth/me` | Current user profile |
| Documents | `POST /api/documents/upload` | Upload and parse a resume |
| Interviews | `POST /api/interviews/` | Create an interview |
| | `GET /api/interviews/` | List my interviews |
| | `GET /api/interviews/{id}` | Read one interview |
| | `PATCH /api/interviews/{id}/status` | Change status |
| | `DELETE /api/interviews/{id}` | Delete an interview |
| | `POST /api/interviews/prepare` | Build the candidate profile from resume + JD |
| | `GET /api/interviews/{id}/preparation` | Read the profile |
| | `POST /api/interviews/generate-questions` | Generate and store questions |
| | `GET /api/interviews/{id}/questions` | List questions |
| Live interview | `GET /api/interviews/{id}/live-state` | Current question, stage, follow-up |
| | `POST /api/interviews/{id}/next-question` | Move to the next question |
| | `POST /api/interviews/{id}/end` | Finish the interview |
| | `POST /api/interviews/{id}/answers` | Save an answer |
| | `GET /api/interviews/{id}/answers` | List answers |
| Evaluation | `POST /api/interviews/{id}/evaluation` | Generate the feedback report |
| | `GET /api/interviews/{id}/evaluation` | Read the report |
| Voice (WebRTC) | `POST /api/voice/sessions` | Start a voice session |
| | `GET /api/voice/sessions/{sid}` | Session status |
| | `POST /api/voice/sessions/{sid}/offer` | SDP offer → answer |
| | `PATCH /api/voice/sessions/{sid}/offer` | Add ICE candidates |
| | `POST /api/voice/sessions/{sid}/end` | End the call |
| | `DELETE /api/voice/sessions/{sid}` | Discard the session |
| Webcam | `POST /api/interviews/{id}/webcam` | Start monitoring |
| | `GET /api/interviews/{id}/webcam` | Read stats |
| | `POST /api/interviews/webcam/sessions/{sid}/frames` | Submit one frame for analysis |
| | `POST /api/interviews/webcam/sessions/{sid}/stop` | Stop monitoring |

Interactive documentation is at `http://localhost:8000/docs` while the backend runs.

---

## 5. Database (PostgreSQL)

Managed by SQLAlchemy models in `backend/app/models/` and Alembic migrations in `backend/alembic/versions/` (`initial_schema` → `a5_auth_interview_management` → `a8_live_interview_engine` → `a11_webcam_analytics`).

```mermaid
erDiagram
    users ||--o{ documents : uploads
    users ||--o{ interview_sessions : owns
    documents |o--o{ interview_sessions : "resume for"
    interview_sessions ||--o{ interview_questions : has
    interview_sessions ||--o{ interview_answers : has
    interview_questions ||--o{ interview_answers : answered_by
    interview_sessions ||--o| evaluation_reports : produces
    interview_sessions ||--o| webcam_sessions : tracks
```

| Table | Main columns | Notes |
|---|---|---|
| `users` | id, name, email, hashed_password, created_at, updated_at | Argon2 hash; plain passwords are never stored |
| `documents` | id, user_id, original_filename, file_type, file_path, document_type, created_at | The file itself lives in `uploads/` |
| `interview_sessions` | id, user_id, document_id, job_description, target_role, interview_status, interview_stage, current_question_id, current_followup_count, started_at, completed_at | State of the live interview engine |
| `interview_questions` | id, interview_id, question_text, category, difficulty, supporting_evidence (JSON), question_order, asked_at | At most 5 per interview |
| `interview_answers` | id, interview_id, question_id, answer_text, answer_stage, turn_fingerprint, answer_duration, created_at | Fingerprint prevents duplicate saves |
| `evaluation_reports` | id, interview_id, overall_score, evaluation_data (JSON), strengths, improvement_areas, created_at | One per interview |
| `webcam_sessions` | id, interview_id, status, monitoring_seconds, face_detected_seconds, no_face_seconds, multiple_face_event_count, looking_away_seconds, looking_away_intervals, head_direction_counts, … | Counters only; no images |

---

## 6. Configuration

| File | Used by | Contains |
|---|---|---|
| `backend/.env` (git-ignored) | Backend (takes priority) | Database URL, JWT secret, Groq/Deepgram/Cartesia keys, voice tuning |
| `server/.env` (git-ignored) | Backend fallback and quickstart bot | Same keys |
| `.env` at the root (git-ignored) | Docker Compose | Postgres credentials, JWT secret, keys |
| `frontend/.env.local` (git-ignored) | Vite | `VITE_API_BASE_URL` |
| `*.env.example` (tracked) | Everyone | Templates with no secrets |

Voice tuning settings in `backend/app/core/config.py`:

| Setting | Default | Meaning |
|---|---|---|
| `VOICE_TURN_SILENCE_SECS` | 2.0 | Silence the bot waits for before it replies |
| `VOICE_VAD_STOP_SECS` | 0.2 | Silence after which VAD marks speech as stopped |
| `VOICE_INTERRUPT_MIN_WORDS` | 3 | Words needed to interrupt the bot while it speaks |
| `VOICE_ENDPOINTING_MS` | 600 | Deepgram endpointing |

Webcam settings: sample interval 2 s; look-away thresholds of 25° yaw and 20° pitch; a look-away must last 4 s to count.

---

## 7. Running it

Local development, from the project root (back up the database before applying migrations):

```bash
uv run --project server alembic -c backend/alembic.ini upgrade head
```

```bash
uv run --project server uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

```bash
cd frontend && npm install && npm run dev
```

The app opens at `http://localhost:5173`.

With Docker (PostgreSQL + backend + Nginx frontend on port 8080):

```bash
docker compose up --build
```

Tests:

```bash
cd backend && ../server/.venv/bin/python -m pytest tests ../tests -q
```

```bash
cd frontend && npx vitest run
```

---

## 8. Project tree

Git-ignored local folders (`.venv`, `node_modules`, `dist`, `uploads/`, caches, `.env` files) are left out.

```text
pipecat-quickstart/
├── README.md                     # Setup and operations guide
├── AGENTS.md / CLAUDE.md         # Guidance for AI coding agents
├── docker-compose.yml            # db (Postgres 16) + backend + frontend (Nginx)
├── .env.example                  # Docker Compose variables template
├── .dockerignore / .gitignore
│
├── backend/                      # FastAPI application
│   ├── Dockerfile
│   ├── .env.example
│   ├── pyproject.toml            # pytest / ruff config
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/             # 4 schema migrations
│   ├── app/
│   │   ├── main.py               # App factory, CORS, routers, error handlers
│   │   ├── api/routes/
│   │   │   ├── auth.py           # register, login, me
│   │   │   ├── documents.py      # resume upload
│   │   │   ├── interviews.py     # CRUD, prepare, questions, live state, answers, evaluation
│   │   │   ├── voice.py          # WebRTC voice sessions
│   │   │   ├── webcam.py         # webcam analytics
│   │   │   └── health.py
│   │   ├── auth/                 # JWT, Argon2 hashing, current-user dependency
│   │   ├── core/config.py        # All settings (pydantic-settings)
│   │   ├── db/                   # SQLAlchemy base and session
│   │   ├── models/               # 7 ORM models (one per table)
│   │   ├── schemas/              # Pydantic request/response models
│   │   ├── services/             # document, preparation, question, evaluation services
│   │   ├── interview/engine.py   # Interview state machine: stages, follow-ups, skip, closing
│   │   ├── voice/
│   │   │   ├── pipeline.py       # Pipecat pipeline: VAD → Deepgram → Groq → Cartesia
│   │   │   ├── turn_processor.py # Saves answers, decides follow-up / next question
│   │   │   ├── session_manager.py# Live voice sessions in this process
│   │   │   ├── context.py        # Interviewer system prompt
│   │   │   └── timing.py         # Per-turn latency logs
│   │   └── vision/
│   │       ├── frame_analyzer.py # OpenCV YuNet face detection + head pose
│   │       ├── session_service.py# Webcam counters and intervals
│   │       └── assets/           # YuNet ONNX model + licence
│   ├── pipecat_demo.py
│   └── tests/                    # 13 pytest files (API, services, voice, webcam, DB)
│
├── modules/                      # Shared AI/document logic
│   ├── document_ingestion.py     # PDF/text parsing, resume & JD section extraction
│   └── question_generation.py    # Grounded question generation with Groq
├── tests/                        # Tests for modules/
│
├── frontend/                     # React + Vite single-page app
│   ├── Dockerfile / nginx.conf
│   ├── package.json / vite.config.ts / tsconfig*.json
│   └── src/
│       ├── main.tsx / App.tsx    # Entry point and routes
│       ├── api/                  # axios client: auth, documents, interviews, voice, webcam
│       ├── context/              # AuthContext, InterviewDraftContext
│       ├── components/
│       │   ├── common/ui.tsx
│       │   ├── forms/AuthFrame.tsx
│       │   ├── interview/        # QuestionCard, WebcamMonitoringPanel
│       │   └── layout/           # AppShell, ProtectedRoute
│       ├── pages/                # Login, Register, Dashboard, NewInterview,
│       │                         # InterviewPreparation, LiveInterviewPlaceholder,
│       │                         # InterviewDetails, NotFound
│       ├── utils/                # live question sync, voice status, webcam media (+ tests)
│       └── types/api.ts
│
├── server/                       # Original Pipecat quickstart bot + Python dependencies
│   ├── bot.py
│   ├── pyproject.toml / uv.lock  # Python dependency source for the backend too
│   ├── Dockerfile / pcc-deploy.toml
│   └── .env.example
│
├── docs/                         # Reports (including this one)
└── stuff/                        # Personal notes and Obsidian files
```

---

## 9. Design rules kept throughout

- **Grounding:** every question must cite real evidence from the resume or JD; questions without it are rejected.
- **Privacy:** no webcam images or video are stored; API keys stay in git-ignored `.env` files; resumes stay in `uploads/`, which is git-ignored.
- **Spoken = shown:** interview questions are read out verbatim by TTS, and the screen is updated by a server message at the same moment.
- **One process for voice:** voice sessions live in memory, so the backend runs one API process and one replica.
