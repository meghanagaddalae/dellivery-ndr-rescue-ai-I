# Dellivery NDR Rescue AI

## Live Demo

- Customer Chat: https://dellivery-ndr-rescue-ai-i-yl9rjcphdv9nzvt9378cwx.streamlit.app/
- Operations Dashboard: https://dellivery-ndr-rescue-ai-i-lkkvafmntwmpjvq3ypzewa.streamlit.app/
- Backend Health: https://dellivery-ndr-rescue-ai-i.onrender.com/health
- GitHub Repository: https://github.com/meghanagaddalae/dellivery-ndr-rescue-ai-I

---

Production-style MVP for recovering failed deliveries through an AI-assisted WhatsApp-style conversation.

## Features

- FastAPI evaluation and operations APIs.
- SQLAlchemy persistence (SQLite locally; PostgreSQL through Supabase in production).
- Official Dellivery TMS sandbox client.
- Retry, rate-limit, pagination and idempotency handling.
- English, Hindi, Hinglish and Tamil conversation flows.
- Optional Gemini provider infrastructure; inactive in the normal customer-response workflow.
- PII masking, STOP handling and human takeover.
- Bounded internal reminder dispatch with one reminder per eligible conversation.
- Streamlit customer chat and operations dashboard.
- Evaluation harness and basic cost report.

## Setup

Requirements: Python 3.11.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Set at minimum:

```text
APP_SECRET_KEY=<long-random-secret>
EVAL_API_ENABLED=true
OPERATIONS_API_KEY=<generate-a-long-random-key>
TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net
PAYMENT_LINK_ALLOWED_HOSTS=[]
GEMINI_API_KEY=<optional>
```

For production, set `APP_ENV=production` and provide a nonblank, private
`APP_SECRET_KEY`; the public development placeholder is rejected. Keep the
existing key stable because stored TMS credentials are encrypted with it.
Payment links require an explicitly configured approved HTTPS hostname.
`PAYMENT_LINK_ALLOWED_HOSTS` is a JSON array of exact hostnames independently
verified against your TMS contract (for example, `["approved.example"]` only
after verification). It defaults to an empty list, which disables sharing
payment URLs. Only HTTPS URLs on an exact approved host and standard HTTPS port
are accepted.
The customer-chat backend URL may use HTTP only for `localhost`, `127.0.0.1`,
or `::1`; remote backend URLs must use HTTPS before the sandbox TMS key is sent.
Shipment rescue write-backs for reattempt scheduling, address updates, prepaid
mode conversion, RTO confirmation, and customer opt-out are only marked complete
after a read-only shipment lookup confirms the expected state. If that
confirmation is unavailable, the operation remains uncertain and is not
automatically repeated; review it against the TMS manually. Separate sandbox
tenant, webhook, and test-NDR helper POST methods have no verified read-back
contract and are not part of the verified customer shipment-rescue workflow;
their raw responses must not be treated as confirmed state.

Set `OPERATIONS_API_KEY` in the server environment for both the API and the
Streamlit operations dashboard. Use a randomly generated value and keep it out
of URLs, browser inputs, and logs. In production the application will refuse to
start without this key. For local development, set the same variable in the
environment used to launch both processes. `OPERATIONS_API_URL` optionally
selects the API URL used by the dashboard (default `http://127.0.0.1:8000`);
remote operations API URLs must use HTTPS. Production keys must be at least
32 characters.

## Run

Start the API without file watching by default:

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
.venv\Scripts\streamlit run app\frontend\dashboard.py --server.port 8501
.venv\Scripts\streamlit run app\frontend\customer_chat.py --server.port 8502
```

For local development only, enable hot reload while watching just `app`. These
exclusions also guard against generated or dependency folders if the watched
directory is changed later:

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --reload --reload-dir app --reload-exclude ".venv" --reload-exclude "**/.venv/**" --reload-exclude "__pycache__" --reload-exclude "**/__pycache__/**" --reload-exclude ".git" --reload-exclude "**/.git/**" --reload-exclude ".pytest_cache" --reload-exclude "**/.pytest_cache/**" --reload-exclude "site-packages" --reload-exclude "**/site-packages/**" --reload-exclude "build" --reload-exclude "**/build/**" --reload-exclude "dist" --reload-exclude "**/dist/**" --port 8000
```

Run commands from the project root. Do not enable reload in production.

## Environment variables

| Variable | Purpose |
|---|---|
| `APP_SECRET_KEY` | Encrypt locally retained TMS keys |
| `APP_ENV` | Runtime environment label |
| `DATABASE_URL` | SQLAlchemy database URL (SQLite locally; PostgreSQL in production) |
| `EVAL_API_ENABLED` | Enable mandatory evaluator endpoints |
| `OPERATIONS_API_KEY` | Required shared key for operations API and dashboard |
| `OPERATIONS_API_URL` | Operations API base URL used by the dashboard |
| `TMS_BASE_URL` | Official sandbox base URL |
| `TMS_TIMEOUT_SECONDS` | TMS HTTP timeout |
| `TMS_MAX_REQUESTS_PER_MINUTE` | Local request limiter |
| `PAYMENT_LINK_ALLOWED_HOSTS` | JSON array of exact approved payment-link hostnames; empty disables links |
| `GEMINI_API_KEY` | Optional provider key; setting it alone does not activate generation |
| `GEMINI_MODEL` | Model used by the standalone Gemini provider |
| `REMINDER_DELAY_SECONDS` | Delay before one reminder; `0` disables reminder dispatch |
| `REMINDER_POLL_INTERVAL_SECONDS` | Interval between reminder scheduler sweeps |

The reminder scheduler starts and stops with the API process. It atomically
claims eligible conversations and persists a single reminder in the
conversation history; no WhatsApp/SMS provider is integrated, so reminders are
not delivered to customers externally. It excludes opted-out, human-takeover,
terminal, already-reminded, and non-customer-waiting conversations. A database
lease prevents duplicate schedulers when processes share one transactional
database. Independent replicas using separate SQLite files cannot coordinate;
use a shared transactional database before running multiple replicas.

## Evaluation APIs

```http
POST /api/eval/conversations
Content-Type: application/json

{"awb":"shipment_aww","tms_api_key":"sandbox_api_key"}
```

```http
POST /api/eval/conversations/{id}/messages
Content-Type: application/json

{"text":"customer response"}
```

The `TMS base URL` is fixed by default to the official sandbox. Never commit real keys.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
```

## Synthetic evaluation benchmark

Run the deterministic synthetic dialogue benchmark from the project root:

```powershell
.venv\Scripts\python.exe -m evaluation.run
```

By default this reads `evaluation/samples/synthetic_dialogues.json` and writes
the machine-readable report to
`evaluation/reports/synthetic_dialogues_report.json`. Override either path with
`--dataset` or `--output`. Each sample declares its expected outcome, state
sequence, final state, and required reply text. The report includes outcome and
behavior accuracy, per-sample results, and categorized failures.

This is an offline benchmark of the deterministic conversation state machine.
It uses fictional inputs, does not call the evaluation API, Gemini, or TMS, and
performs no TMS writes. It does not validate TMS-dependent behavior such as
pincode serviceability, and its results are synthetic benchmark measurements,
not evidence of production or real-world performance.

## AI usage log

- The Gemini provider exists as optional infrastructure. The normal customer
  response workflow does not initialize or call it, and setting
  `GEMINI_API_KEY` alone does not activate generation.
- Customer responses, conversation states, intent handling, confirmations, and
  business decisions remain controlled by the deterministic state machine;
  Gemini does not generate customer-facing replies.
- Gemini output is free-form and has no semantic validation or explicit
  request-timeout protection, so it is not safe to substitute into
  customer-facing replies without a stricter response design.
- Deterministic state-machine rules control permitted actions and TMS write-backs.

## Feature Status

| Feature | Status |
|---|---|
| FastAPI evaluation endpoints | Implemented |
| TMS sandbox integration | Implemented and tested |
| Retry, rate limiting and pagination | Implemented |
| Idempotent TMS write-back with read-back verification | Implemented; demonstrated reattempt flow tested |
| English, Hindi, Hinglish and Tamil conversation flows | Implemented |
| PII masking and STOP handling | Implemented |
| Human takeover and agent resume | Implemented |
| Streamlit customer chat | Deployed |
| Streamlit operations dashboard | Deployed |
| PostgreSQL production persistence | Configured |
| Gemini-generated customer replies | Not active |
| External WhatsApp/SMS delivery | Not integrated |
| External reminder delivery | Not integrated |
| Physical delivery confirmation | Not verified by this application |