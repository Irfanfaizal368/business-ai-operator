# Coolline | Business AI Operator

**Two customers want the last AC repair visit. Who gets the confirmation?** Coolline is a working dispatch sandbox for one technician in Dubai. It sorts inquiries, follows up by email and reserves calendar time without letting the model write an appointment.

**Python · FastAPI · SQLite · Groq · CalDAV · SMTP**

[Watch the 41-second demo](evidence/demo.mp4) · [Run offline](#run-locally) · [Architecture](#architecture) · [Booking logic](desk.py)

In the recording, Groq reads Maya’s AC problem. Mailpit captures the follow-up, Radicale verifies her 15:00 visit, and Omar’s request for the same slot gets a conflict. The video shows a **sequential** conflict. The separate concurrency test races 16 requests.

![The service desk rejects Omar’s request for a slot already reserved for Maya](evidence/booking.webp)

**What makes this hard:** two tabs can show the same available time, and a calendar can save a visit even when the network loses its reply. SQLite arbitrates the first case. In connected mode the desk reads back the calendar event before queuing a confirmation.

## Measurements

| Experiment | Observed result | Evidence |
|---|---|---|
| 16 simultaneous service calls to the booking logic, different prospects, one SQLite file, same slot | 1 confirmed visit, 15 conflicts, 1 local confirmation record | [Race](evidence/race.json) |
| Simulate losing the reply after a real CalDAV write, reopen SQLite, retry twice | Same event bytes before and after; 2 distinct messages matched by ID in Mailpit (inquiry + confirmation) | [Recovery](evidence/connected.json) |
| Classify 16 hand-labeled synthetic inquiries, one call per case | Rules: 9 correct. Groq GPT-OSS 20B: 13 correct, 3 unavailable. Replaying the rules fallback on those 3 gives 15 correct overall. | [Inputs](evidence/inquiries.csv) · [Outputs and timings](evidence/qualification.json) |

Example: “Our air conditioner trips off after a minute every time” didn’t match the rule vocabulary; Groq classified it as repair. When Groq was unavailable for a refrigerator question, the fallback wanted clarification instead of routing to human review. The replay isn't a second model run. This small English smoke test doesn't estimate production accuracy, conversion lift or time saved.

## Run locally

Python 3.10 or 3.11, from the repository root (POSIX shell):

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app:factory --factory --host 127.0.0.1 --port 8000
```

Open [the desk](http://127.0.0.1:8000) or [interactive API docs](http://127.0.0.1:8000/docs). Without credentials, local rules classify messages, SQLite stores reservations, and emails are **previews**. Calendar downloads work in either mode.

1. On an empty desk, select **Prepare last-slot demo**. This books Leila and Sara through the same API as manual bookings.
2. Select **Qualify & follow up** for Maya. Review the classification and email. Book **15:00**, then download the `.ics` event.
3. Qualify Omar and select **Try taken 15:00**. The server rejects him, even if his browser had stale availability.
4. Try Ravi’s vague request, or uncheck permission. Select a prospect to inspect history. **New desk** switches to a fresh workspace without deleting prior data.

### Connected demonstration

Use **only fictional messages**. The optional `GROQ_API_KEY` belongs in the server process environment, never in JavaScript or a commit. With AI enabled and contact permitted, the message text goes to [Groq structured outputs](https://console.groq.com/docs/structured-outputs). API errors and invalid responses fall back to labeled local rules. The model doesn't receive the separate prospect or area fields.

Stop the offline app. Start each test provider in a separate terminal:

```sh
docker run --rm --name desk-inbox -p 127.0.0.1:8025:8025 \
  -p 127.0.0.1:1025:1025 axllent/mailpit:v1.27.8
```

```sh
.venv/bin/python -m radicale --auth-type none --server-hosts 127.0.0.1:5232 \
  --storage-filesystem-folder .calendar
```

With your virtual environment activated:

```sh
python setup_calendar.py
CONNECTED=1 DESK_DB=connected.db uvicorn app:factory --factory --host 127.0.0.1 --port 8000
```

[Mailpit](http://127.0.0.1:8025) captures SMTP to reserved `.test` addresses. [Radicale](https://radicale.org/) stores events in the local `/desk/visits/` collection. Keep both loopback-only: this setup has no authentication. `/health` reports configured modes, **not** provider availability. Never use a real SMTP relay here.

## Architecture

```mermaid
flowchart TD
    UI[Dispatcher] --> API[FastAPI]
    API --> Gate{Contact allowed?}
    Gate -->|No| Paused[Paused]
    Gate -->|Yes| Triage[Groq or rules]
    Triage --> Policy[Area and service policy]
    Policy --> DB[(SQLite leads and outbox)]
    API -->|Explicit booking| Hold[(SQLite slot hold)]
    Hold -->|Offline reservation| DB
    Hold -->|Conditional PUT| Cal[Radicale]
    Cal -->|Read back UID and times| DB
    DB -->|Connected SMTP| Inbox[Mailpit]
    DB -->|Offline| Preview[Email preview]
```

- **Intake** — [qualification](qualify.py) returns one of six labels, not free-form email, prices or actions. Explicitly withheld contact permission skips inference and all email. Common opt-out phrases are checked locally. Only repair, maintenance and installation in Dubai qualify. Vague requests trigger a clarification template; unrelated messages go to review.
- **Reservation** — `BEGIN IMMEDIATE` plus unique `(space, slot)` and `(space, person)` constraints protect a one-hour visit. A repeat request reuses the saved UID. Network calls happen outside the write lock. The only offered times are tomorrow at 09:00, 12:00 and 15:00 UTC+4.
- **Calendar recovery** — [provider code](providers.py) checks canonical per-desk slot resources. A [conditional PUT](https://www.rfc-editor.org/rfc/rfc9110.html#name-if-none-match) cannot overwrite an existing resource. Even after HTTP 412, read back the event and compare UID, start and end. A mismatch or timeout leaves the hold pending; retry the **same** appointment. A single pending-to-confirmed transition queues a single confirmation.
- **Email recovery** — the message and corresponding business change commit together. One sender claims each row. SMTP failure shows `check inbox` without rolling back a verified appointment. Delivery is not exactly-once: a crash can leave `queued` or `sending` rows. Check the inbox by Message-ID before manual recovery; there is no unattended resend worker.

### API

Use a random UUID as `{space}`. Browser tabs on the same origin share a desk via local storage. [FastAPI definitions](app.py) include the allowed fictional prospects and strict consent flag.

| Endpoint | Purpose |
|---|---|
| `GET /api/{space}` | Prospects, follow-ups, holds, remote occupancy and available times |
| `POST /api/{space}/inquiries` | `{"person":"Maya","area":"Dubai","message":"My AC is leaking","consent":true,"ai":false}` |
| `POST /api/{space}/appointments` | `person` and a `slot` copied verbatim from the schedule |
| `GET /api/{space}/calendar/{person}.ics` | Download a confirmed visit only |

`409` indicates a conflict or ineligible booking, `422` invalid input, and `503` an unverified calendar write. The local inbox and calendar are test systems, not third-party customer accounts.

## Reproduce

```sh
ruff check .
ruff format --check .
python -m unittest discover -s tests -v
python measure.py race
python measure.py connected  # needs both local providers and setup_calendar.py
python measure.py groq       # optional: 16 billable/quota-consuming calls; set GROQ_API_KEY
```

[CI](.github/workflows/checks.yml) runs offline tests plus a fresh Mailpit/Radicale recovery check. It never calls Groq. Measurements print JSON, leaving the checked-in evidence intact.

## Boundaries

This is a **private sandbox**, not a public customer portal. Workspace IDs are not authentication. Each workspace models an independent technician, six fictional customers and one inquiry per person. Clarifications are outbound only; there is no inbound reply processing, cancellation, rescheduling or automatic hold expiry. Use a new desk to start another scenario.

The application owns its calendar namespace. It doesn't discover arbitrary or recurring events written by other clients, or synchronize later manual edits. In production, add authenticated staff access, explicit consent history, rate limits, retention controls, free/busy integration, a durable delivery worker and an operator queue for unresolved holds. No production customers or revenue were measured.
