# Discovery Note

## Users and stakeholders

- **Customers:** resolve failed deliveries in English, Hindi, Hinglish or Tamil.
- **Operations agents:** monitor conversations, take control and close cases.
- **Brand managers:** configure permitted actions and customer tone.
- **Logistics / TMS teams:** receive state updates and preserve shipment history.
- **Competition evaluators:** verify exact API contracts and resulting TMS state.

## Current workflow and business problem

For this discovery exercise, an approximately 18% COD first-attempt
failure rate and an estimated ₹150–₹200 RTO cost per shipment are
treated as working assumptions requiring validation against actual
operational data.

Current manual calls require an operator to identify the failure
reason, contact the customer, collect a new slot or address, and
update the TMS. This is slow and difficult to scale.

## Success metrics

- **RTO rate:** RTO-confirmed shipments divided by total NDR shipments, expressed as a percentage.
- **Re-attempt success rate:** Successfully delivered reattempts divided by all reattempts scheduled.
- **Rescue percentage:** Rescued shipments divided by total NDR shipments.
- **Average resolution time:** Average time between conversation initiation and resolution.
- **Pending conversations:** Number of NDR conversations awaiting customer or operator action.
- **Outcome accuracy:** Correctly identified and executed outcomes divided by evaluated conversations.

These metrics will be monitored during the pilot. Baselines and improvement targets should be established using actual operational data.

## Scope and non-scope

**In scope:** four languages, intent collection, permitted delivery outcomes, TMS read/write integration, timeline, opt-out, human takeover and an operations dashboard.

**Out of scope:** physical dispatch, refund authority, discounts, guaranteed delivery promises, unsupported payment processing and an external production WhatsApp provider unless separately integrated.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| TMS 500 or lost write response | Retries, idempotency keys and shipment-state verification |
| Rate limiting | Local 30 RPM limiter and Retry-After support |
| PII exposure | Masked logs/prompts and encrypted stored TMS keys |
| Unsafe promises or changes | Deterministic permitted-action rules and brand configuration |
| Customer opt-out | STOP detection and a persistent automation block |
| Gemini outage | Deterministic fallback state machine |
| Ambiguity or abuse | Clarifying prompts or polite conversation closure |
