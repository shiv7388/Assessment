# Concurrent Execution & State Consistency Assessment

A conversational AI support service that stays correct when many customers chat at the same time, across
several worker processes behind a load balancer. It includes a reconstructed **legacy** version with the
bugs from the brief, so the failures and the fixes can be compared side by side.

**Stack:** Python · FastAPI · SQLite (WAL, SQLAlchemy async) · React + Vite + TypeScript + Tailwind ·
Nginx (load balancer) · Gunicorn/Uvicorn workers · Docker Compose · pytest · Locust · structlog · GitHub Actions

## Deliverables

| Deliverable | Where |
|---|---|
| Root-cause analysis | [docs/ROOT_CAUSE.md](docs/ROOT_CAUSE.md) |
| State ownership analysis | [docs/STATE_OWNERSHIP.md](docs/STATE_OWNERSHIP.md) |
| Concurrency architecture | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Production-safe implementation | [backend/app](backend/app) (legacy baseline in [backend/app/legacy](backend/app/legacy)) |
| Automated concurrency tests | [backend/tests](backend/tests), [backend/locustfile.py](backend/locustfile.py) |
| Multi-worker / process considerations | [docs/MULTI_WORKER.md](docs/MULTI_WORKER.md) |
| Trade-offs | [docs/TRADEOFFS.md](docs/TRADEOFFS.md) |
| Engineering changelog | [ENGINEERING_CHANGELOG.md](ENGINEERING_CHANGELOG.md) |
| Additional issues discovered | [docs/ADDITIONAL_ISSUES.md](docs/ADDITIONAL_ISSUES.md) |

> The brief refers to a "provided system", but no code came with it. `backend/app/legacy/service.py`
> reconstructs a service with exactly the symptoms described (bugs L1–L9) so they can be reproduced,
> measured and fixed. If you have the original codebase, map its components onto the L1–L9 table in
> ROOT_CAUSE.md.

## Project layout

```
backend/
  app/
    config.py            frozen settings + tier policies (immutable)
    context.py           RequestContext (ContextVar) + isolation guard
    db/                  SQLite engine (WAL, BEGIN IMMEDIATE) + schema
    repositories/        the ONLY writers of business state
    services/            chat orchestration + cross-process conversation lease
    ai/                  LLM providers, stateless tools, per-request agent
    legacy/              buggy baseline (for comparison)
    api/                 routes + schemas
  tests/
    unit/                isolation primitives
    concurrency/         parallel customers: fixed (must pass) + legacy (must show the bug)
    multiprocess/        real 3-worker server
  locustfile.py          load test with leak detection
frontend/                React app: Concurrency Lab, Chat, Consistency & Metrics, AI Settings
deploy/                  nginx.conf, nginx + frontend Dockerfile
docs/                    analysis documents
docker-compose.yml       Nginx → 3 API containers × 2 workers → shared SQLite volume
```

## Run it

### Quickest: double-click `start.bat` (Windows)

Needs Python 3.11+ and Node.js 20+ installed. `start.bat`:

1. creates `backend\.venv` and installs the backend packages (first run only),
2. runs `npm install` for the frontend (first run only),
3. opens two windows: the API (3 worker processes on port 8000) and the frontend (port 5173),
4. waits until both answer, then opens http://127.0.0.1:5173 in your browser.

The first run needs internet and takes a few minutes; later runs start in seconds.
To stop, close the "Support Bot API" and "Support Bot Frontend" windows.

### Option A: Docker (full stack with load balancer)

Needs Docker Desktop.

```powershell
docker compose up --build
```

* App: http://localhost:8080 (Nginx serves the React app and balances `/api` over 3 containers × 2 workers)
* Load test with the Locust UI: `docker compose --profile loadtest up --build`, then open http://localhost:8089
  (use `$env:MODE="legacy"` before the command to load-test the legacy baseline)

### Option B: Local, no Docker (Windows PowerShell)

Backend (Python 3.11+):

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
uvicorn app.main:app --port 8000 --workers 3
```

Gunicorn does not run on Windows; `uvicorn --workers` gives you the same multi-process setup.
On macOS/Linux you can use `source .venv/bin/activate` and either command.

Frontend (Node 20+), in a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. Vite proxies `/api` to `http://localhost:8000`
(set `VITE_API_TARGET` to change it, e.g. `http://localhost:8080` for the Docker stack).

## Tests

```powershell
cd backend
pytest -q                                   # everything (31 tests, ~50 s)
pytest -q -m "not multiprocess"             # skip the real multi-worker server test
pytest -q -m legacy -s                      # show the legacy bugs being reproduced
pytest -q tests/concurrency/test_fixed_concurrency.py   # run repeatedly: races are probabilistic
```

What the tests prove:

* **Fixed:** 60 customers × 4 turns × 3 rounds in parallel with no leaks; 40 parallel credits with the exact balance;
  25 parallel messages in one conversation in order; no tier policy leaking; retries applied exactly once;
  no cross-customer conversation access; 50 conversations in ~1 s, so no global lock.
* **Legacy:** passes sequential tests, but under concurrency leaks data (~60% of replies), loses credit
  updates, leaks premium policy and duplicates message numbers. Across workers, its caches diverge.
* **Multi-process:** a real `uvicorn --workers 3` server with requests spread over all processes:
  no leaks, exact balances, ordered conversations, consistency report clean.

## Load test (Locust)

```powershell
cd backend
locust -f locustfile.py --host http://localhost:8080 --headless -u 100 -r 20 -t 2m --csv ../results/fixed
$env:MODE="legacy"; locust -f locustfile.py --host http://localhost:8080 --headless -u 100 -r 20 -t 2m --csv ../results/legacy
```

Replies containing another customer's data are counted as failures named `LEAK`. A consistency report is
saved next to the CSVs at the end of the run.

## Using a real OpenAI model

The app starts with a free, built-in **fake model** (deterministic replies with random delays, ideal for
reproducing race conditions). To use OpenAI instead:

1. Open the app and go to the **AI Settings** tab.
2. Choose **OpenAI**, paste your API key, and optionally change the model (default `gpt-4o-mini`).
3. Click **Test connection**, then **Save**.

The settings are saved to **`backend/key.env`** and read from there. Every worker process picks up a change
on its next request, with no restart. The full key is never sent back to the browser (only `sk-…abcd`), the
file is git-ignored, and the page only accepts changes from the computer that runs the app.
Any OpenAI-compatible service also works (Groq, a local Ollama server, ...): change the Base URL.

You can also edit `backend/key.env` by hand:

```
LLM_PROVIDER="openai"
OPENAI_API_KEY="sk-..."
OPENAI_BASE_URL="https://api.openai.com/v1"
OPENAI_MODEL="gpt-4o-mini"
```

Use the fake model for the Concurrency Lab and Locust: with OpenAI, every chat message is a paid API call.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/health` | Health check + which worker answered |
| POST | `/api/v1/customers` | Create customer `{name, tier}` |
| GET | `/api/v1/customers[/{id}]` | List / get customers |
| POST | `/api/v1/chat` | `{customer_id, conversation_id?, message, idempotency_key?}` |
| GET | `/api/v1/conversations/{id}/messages?customer_id=` | Conversation history (owner only) |
| GET | `/api/v1/consistency` | Invariant report for the fixed database |
| GET/PUT | `/api/v1/settings/llm` | Read (key masked) / save the AI model settings to `key.env` |
| POST | `/api/v1/settings/llm/test` | Test the AI settings with one tiny request |
| POST/GET | `/api/v1/legacy/customers`, `/api/v1/legacy/chat`, `/api/v1/legacy/consistency` | Legacy baseline |

Interactive API docs (local run): http://localhost:8000/docs

Chat messages understood by the tools: "what is my balance?", "add 30 credit".
