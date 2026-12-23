# Architecture

## System diagram

```text
TMS NDR Events
      |
      v
TMS Integration Client
      |
      v
AI Agent Orchestrator
      |
      v
WhatsApp-style Chat
      |
      v
Outcome Processing
      |
      v
Idempotent TMS Write-back
      |
      v
PostgreSQL (Production) / SQLite (Local) + Streamlit Operations Console
```

## Data model

- `shipments`: one row per AWB.
- `ndr_events`: TMS NDR events.
- `conversations`: state and human-takeover status.
- `conversation_messages`: customer and agent messages.
- `structured_outcomes`: delivery outcome fields.
- `shipment_timelines`: audit events and write-back results.
- `idempotency_records`: unique operation scope and response state.
- `customer_optouts`: persistent automation prevention.
- `human_takeovers`: active or completed operator control.

## API flow

The evaluator starts a conversation by supplying AWB and TMS key. The backend retrieves TMS shipment/NDR state, starts or reuses a conversation and returns the exact required message shape. Follow-up text is processed by the state machine and may trigger a permitted TMS write-back.

## TMS integration

- Bearer `Authorization: Bearer <key>`.
- 30 RPM local limiter.
- Retries HTTP 429 and transient 5xx responses.
- `Retry-After` support.
- Paginated NDR lookup through `next_page`.
- Idempotency-Key on write operations.
- Shipment-state verification after uncertain writes.

## Agent workflow

The deterministic state machine owns states and permitted transitions. Gemini receives masked context only and cannot directly execute a TMS operation. If Gemini is unavailable, deterministic replies continue.

## Idempotency strategy

The local database stores operation key, scope, payload and status. The TMS write header uses the same key. Before uncertain retrying, the shipment state is read and compared with the expected outcome.

## Security

- API keys are not stored in source or logs.
- Follow-up TMS keys are encrypted at rest using `APP_SECRET_KEY`.
- PII is masked before Gemini calls and in stored masked message fields.
- STOP blocks future automation.
- Human takeover pauses the agent.
- No refund or discount promises.
- Address writes require explicit customer confirmation of the collected fields.
- Pincodes must be valid and serviceable according to the TMS before city collection.

## Engineering trade-offs

SQLite keeps local development and testing simple, while PostgreSQL provides persistent production database storage through Supabase. The free Render service may sleep during inactivity, so the first request can experience cold-start latency. The deterministic fallback prioritizes reliable state transitions over stylistic variety. Gemini is optional; TMS write operations remain guarded by the deterministic state machine.