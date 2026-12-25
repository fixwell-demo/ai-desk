# Contracts

JSON Schemas (draft 2020-12) of what the services send each other. All data is fictional.

| File | What it describes |
|---|---|
| `inquiry.created.json` | The event the website emits; the body of `POST /api/v1/triage` |
| `ai-desk.triage.response.json` | The 201 and 200 answers of that endpoint |
| `ai-desk.approval.item.json` | One item of the approval queue |
| `ai-desk.approval.decision.json` | The body of `POST /api/v1/approvals/decisions` |
| `runs.schema.json` | The hub's shape of `GET /demo/runs?skill=<slug>`: public, unsigned, no free text |

## Signing

Every request is signed by the rule in the description of `inquiry.created.json`:
`X-Fixwell-Timestamp: <unix seconds>` and
`X-Fixwell-Signature: sha256=<lowercase hex HMAC-SHA256 of "<timestamp>.<raw request body>">`,
at most 300 seconds from the server's clock. In addition the caller names itself:
`X-Fixwell-Client: automation` or `ops-app`. Each client has its own secret of at least 32
characters, set here as `HMAC_SECRET_AUTOMATION` and `HMAC_SECRET_OPS_APP`.

- A `GET` is signed over the empty body.
- Sign the exact bytes that are sent: JSON serialised again does not verify.
- The signature covers neither the path nor the query. Nothing that changes data takes its
  target from the URL.
- Every failure answers `401 {"detail": "Unauthorized"}`, whichever check it was.

## Endpoints

| Endpoint | `automation` | `ops-app` |
|---|---|---|
| `POST /api/v1/triage` | yes | yes |
| `GET /api/v1/approvals` | 403 | yes |
| `GET /api/v1/approvals/{id}` | 403 | yes |
| `POST /api/v1/approvals/decisions` | 403 | yes |

All of them: `401` bad signature; `413` body over 64 KB; `429` too many POSTs from one network
(see `Retry-After`); `422` invalid input, as `{"detail": [{"type", "loc"}]}` without the input.

### `POST /api/v1/triage`

Body: an `inquiry.created` event. The message, service and email address are triaged; name,
phone, postcode and preferred date are only stored for staff.

| Status | Meaning |
|---|---|
| 201 | Triaged and queued |
| 200 | This event `id` was queued before: the same body as the 201, and nothing ran |
| 502 | `{"detail": "triage_failed", "error_code"}`: the run gave no draft, nothing queued. Final or not by `error_code`, below |
| 503 | `{"detail": "live_unavailable", "reason"}` with `Retry-After`: nothing stored |

`reason` is `no_api_key`, `daily_budget_reached`, `busy` or `store_unavailable`.

The event `id` is the idempotency key. While one delivery of an event is being triaged, another
gets `503` with `busy`; delivered again afterwards, it gets the answer of the first. Only a few
events are triaged at once: any more get `busy` too.

| `error_code` of a 502 | |
|---|---|
| `refusal`, `max_tokens`, `invalid_output`, `schema_failed`, `too_many_turns` | Final: the same event gets the same `502` and nothing runs. Do not retry; hand it to a person |
| `api_error`, `rate_limited`, `timeout` | Transient: delivering the event again runs it again |

### `GET /api/v1/approvals`

`status` (`pending`, `approved`, `rejected`; all when absent), `limit` (1 to 100, default 50),
`cursor`. Answers `{"items": [...], "next_cursor"}`, newest first; pass `next_cursor` as
`cursor` for the next page, until it is null. The cursor is opaque.

### `GET /api/v1/approvals/{id}`

The item, or `404`.

### `POST /api/v1/approvals/decisions`

Body: `ai-desk.approval.decision.json`. `approve` without a `final_reply` approves the draft.
`decided_by`, `final_reply` and `note` must hold something to read; leave `note` out (or null)
when there is none.

`200` with the item; `404` for an unknown item; `409`
`{"detail": "already_decided", "item"}` when it was decided before. A decision is never changed.

The queue endpoints answer `503 {"detail": "store_unavailable"}` when the database is down.

**Approving sends nothing.** It records the decision and the approved text. No email, webhook or
other call leaves this service; sending is the operations app's business.
