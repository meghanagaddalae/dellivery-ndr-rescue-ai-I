# Dellivery NDR Rescue AI

Production-style MVP for recovering failed deliveries through an AI-assisted WhatsApp-style conversation.

## Features

- FastAPI evaluation and operations APIs.
- SQLAlchemy SQLite persistence.
- Official Dellivery TMS sandbox client.
- Retry, rate-limit, pagination and idempotency handling.
- English, Hindi, Hinglish and Tamil conversation flows.
- Gemini integration with deterministic fallback.
- PII masking, STOP handling and human takeover.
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
TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net
GEMINI_API_KEY=<optional>
```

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
| `DATABASE_URL` | SQLAlchemy SQLite/database URL |
| `EVAL_API_ENABLED` | Enable mandatory evaluator endpoints |
| `TMS_BASE_URL` | Official sandbox base URL |
| `TMS_TIMEOUT_SECONDS` | TMS HTTP timeout |
| `TMS_MAX_REQUESTS_PER_MINUTE` | Local request limiter |
| `GEMINI_API_KEY` | Optional Gemini API key |
| `GEMINI_MODEL` | Gemini model name |
| `REMINDER_DELAY_SECONDS` | Delay before one reminder |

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

## Evaluation harness

Place a JSON list or CSV in `evaluation/samples/`, then import `evaluation.harness.load_samples`, `calculate_accuracy` and `estimate_ai_cost`.

The sample dataset was not present in the workspace, so no claimed accuracy or rescue metrics are fabricated.

## AI usage log

- Gemini is optional and used only for masked conversational reply assistance.
- Deterministic state-machine rules control permitted actions and TMS write-backs.
- PII is masked before Gemini prompts.
