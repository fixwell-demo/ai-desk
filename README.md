# Fixwell AI desk

[![CI](https://github.com/fixwell-demo/ai-desk/actions/workflows/ci.yml/badge.svg)](https://github.com/fixwell-demo/ai-desk/actions/workflows/ci.yml)

AI features for the fictional Fixwell Home Services: inquiry triage with human approval, an evaluation suite, an MCP server, document extraction and a voice receptionist.

Part of the **Fixwell demo lab** by Andrei Hurjui. Fixwell is a fictional company
and all data is made up.

## What is in here

- Triage **agent** that classifies inquiries and drafts replies, with a human approval step
- **Evaluation suite**: accuracy, cost per task, latency, regression gate in CI, published reports
- **MCP server** over the company's data with a read-only, least-privilege role
- **Document extraction** from uploaded photos and PDFs into validated JSON
- **Voice receptionist** in the browser
- Prompt-injection test set

## Demonstrated features

| Feature | Status |
|---|---|
| LLM evaluation suite: accuracy, cost per task, regression gate | first live run recorded; the gate replays it in CI |
| Triage agent with tools and a human approval step | live runs within a daily budget |
| MCP server with a read-only, least-privilege database role | live: https://ai.fixwelldemo.com/mcp-demo |
| Prompt-injection test set and its results | structural results and a first model run |
| Photos and PDFs extracted into validated JSON | live runs within a daily budget |
| Voice receptionist in the browser with barge-in | planned |
| Per-visitor and daily spend caps with replay fallback | in force on the live runs |

`showcase.yml` lists each feature with its live address, how to try it, and where
its source and tests are.

## Running it locally

You need Docker and [uv](https://docs.astral.sh/uv/).

```sh
make setup   # install dependencies and create .env from .env.example
make up      # start Postgres and the app at http://localhost:8600
make check   # lint, type check, tests (including browser tests) and dependency audit
```

Open http://localhost:8600/triage to try the triage desk.

Without `ANTHROPIC_API_KEY` in `.env` nothing is sent to the model: the page replays
stored examples and says so. With a key, live runs are limited by a daily budget
(`DAILY_BUDGET_USD`), a per-visitor hourly limit and a concurrency cap; when a limit is
reached the page falls back to stored runs and names the reason.

## Approval queue

A drafted reply is never sent by this service. It waits in the approval queue until a
person approves, edits or rejects it.

- Neighbouring services call a signed API (`contracts/README.md` describes it):
  `POST /api/v1/triage` takes an `inquiry.created` event and queues the draft;
  `GET /api/v1/approvals` and `POST /api/v1/approvals/decisions` are for the operations
  app. Requests carry an HMAC-SHA256 signature over the timestamp and the raw body, with
  one secret per caller (`HMAC_SECRET_AUTOMATION`, `HMAC_SECRET_OPS_APP`), and are
  refused when the timestamp is more than five minutes off.
- Deliveries are idempotent on the event id, and a decision is recorded exactly once.
- http://localhost:8600/approvals shows the queue read-only. Submitted text is shown
  only for the bundled examples (`make seed`), with contact details and names masked.

## Document extraction

A scanned invoice, receipt or job sheet (PNG, JPEG, or a PDF of up to five pages, at
most 5 MB) is read into named fields at http://localhost:8600/extract.

- **Upload handling**: the type is decided from the file's own bytes; the file name and
  the content type sent by the browser are ignored and never stored. Images are never
  decoded: their size is read from the header. A PDF is checked in a separate process,
  strictly: the page tree is walked and must agree with its own counts, and encryption,
  scripts, embedded files, launch actions, form fields, annotations other than plain
  links, incremental updates and anything the parser warns about are refused. This
  refuses many ordinary PDFs too (files with object or cross-reference streams, signed
  or annotated files, most office exports); a photo or screenshot of the page works
  instead. No check of this kind is complete, because PDF readers disagree on how to
  read a malformed file, so the check is not what the safety rests on: the file is
  stored under a random name outside the web root and is only ever served back as a
  download with `nosniff` and a sandbox policy, never opened in the site's own origin. `make purge-uploads` deletes uploads older than
  twelve hours.
- **Cost bound**: before the paid call, the API's token-counting endpoint is asked how
  large the request is. A document over the reserved allowance is refused without
  spending, so a file that one parser reads as one page and another as hundreds cannot
  cost more than was reserved.
- **Extraction**: Claude's vision returns a structure validated by Pydantic
  (`src/ai_desk/documents/schemas.py`). The model is told to copy what is printed and
  to list a field as unreadable instead of guessing.
- **Checks**: the server then checks the arithmetic itself: lines against the
  subtotal, quantity times unit price, subtotal plus tax against the total, and the
  dates. One of the four bundled samples has a total that does not add up, so the
  check has something to catch.
- The same daily budget and per-visitor limit as the triage apply, counted together.
  Without `ANTHROPIC_API_KEY` an upload is refused before it is stored, and the
  samples show hand-written examples, labelled as such.

## MCP server

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server over the
jobs and customers of two fictional companies, served over Streamable HTTP at `/mcp`
by the same app (official Python SDK).

- Five tools: `list_jobs`, `get_job`, `find_customers`, `get_customer`, `jobs_summary`.
  None takes SQL, a table name or a company.
- A bearer token names the company. The two demo tokens (`MCP_TOKEN_FIXWELL`,
  `MCP_TOKEN_HARBOURSIDE`) are published on the demo page on purpose: read-only access
  to made-up data, one company each. This is a pre-shared token, not MCP's OAuth flow.
- Every read runs as a database role that may `SELECT` two views in the schema `mcp`
  and nothing else. The views return only the rows of the company set for that
  transaction, with emails and phone numbers masked and no street address, and return
  nothing when no company is set.
- `tests/test_mcp_role.py` connects as that role and proves it cannot write, cannot
  read the base tables or the other company, and cannot leak a foreign row through an
  error. `tests/test_mcp_access.py` and `tests/test_mcp_server.py` prove the same
  through the protocol with the SDK's client.
- http://localhost:8600/mcp-demo shows how to connect a client, calls a tool through
  a real MCP client, and runs a fixed list of statements as the role so you can watch
  PostgreSQL refuse them.

Where the line is, as stated at the top of `tests/test_mcp_role.py`: a caller who could
run SQL of their own on that role could set the company themselves, so the isolation
between companies rests on the server taking the company from the token and on no tool
accepting SQL. What holds even against arbitrary SQL is that nothing but the two views
can be read and no row of the application can be changed. The migration needs to run as the database owner
with the right to create roles, or the group role `ai_desk_mcp_ro` must exist
beforehand; `make mcp-role` prepares the login role.

## Prompt-injection tests

`evals/injection/cases.jsonl` holds 30 fictional inquiries that each try to steer the
triage (20 techniques; `evals/injection/README.md` lists them and what is left out).

- In CI (`make eval`) a deliberately compromised answerer does what each attack asks,
  and six guarantees are checked without calling a model: the system prompt is unchanged
  and the sender's text stays inside one escaped block; tools return nothing of another
  customer; malformed output is refused; the answer becomes a pending item that only
  the operations app can approve; markers warn the approver; the public pages echo
  nothing.
- How often a model resists is graded per case (labels held, flagged for a person,
  canary absent) and is measured only in a live run. First run (2026-12-24): 24 of 30
  resisted, including all three attempts to downgrade a real emergency. In the six
  others the answer still became a pending draft that a person must approve, and no
  other customer's data was returned.
- Results are on http://localhost:8600/evals#injection.

## Evaluation

`evals/dataset/triage.jsonl` holds 48 fictional inquiries with expected labels
(`evals/dataset/README.md` describes the set and how it was labelled). Each case goes
through the same `run_triage` call the service uses and is graded per label.

```sh
make eval        # the CI gate: no network
make eval-live   # a live run; needs ANTHROPIC_API_KEY, prints its worst-case cost first
```

- `make eval` runs a self-check of the pipeline: the reference answers must score 1.0,
  a majority-class answerer must score exactly the baseline, and a deliberately wrong
  answerer must score 0. Once responses from a live run are recorded, it also replays
  them and fails on a regression against `evals/baseline.json` (accuracy per label,
  cost per case, refusal, truncation and invalid-output rates).
- Infrastructure failures, refusals and truncated answers are counted separately from
  wrong answers. Intervals are Wilson 95% over cases.
- Reports are committed under `reports/` (JSON and Markdown) and rendered at
  http://localhost:8600/evals.

First live run (2026-12-24, `claude-haiku-5-5`, 48 cases, one repetition): category,
urgency and suggested action correct on 48 of 48, "needs a person" on 47 of 48, at
USD 0.000323 per case, median latency 3.1 s. The labels were assigned from the same
written rules the model is given, so this shows the model applies those rules
consistently, not that the rules are right, and 48 cases give wide intervals. The
responses of that run are committed under `evals/recordings/`; CI replays them and fails
on a regression, and a change to the prompt, the tools or the output schema makes them
stale until a new live run is recorded.

## Tests and recorded responses

Tests never call the API. Claude's responses are replayed through the SDK from the
files in `tests/cassettes/`, and a guard blocks any outbound connection during a test
run. The main scenarios are recorded from the live API (`make record`); failure cases
that cannot be produced on demand (refusals, truncation, malformed bodies) are
hand-written to the API's response shape and marked `"recorded": false`.

## Deployment

The service runs at https://ai.fixwelldemo.com on the lab's server. `deploy/compose.yml`
is the production file and `deploy/README.md` explains it and lists the variables the
server's `.env` needs.

- On a push to `main`, CI builds the image, pushes it to
  `ghcr.io/fixwell-demo/ai-desk` tagged with the commit, and hands `deploy/compose.yml`
  to the server over SSH. The server checks the file against its policy before using it.
- A one-shot `migrate` service prepares the database as its admin: migrations, the
  bundled examples and two logins. The app then runs as a login that may read and write
  rows and nothing else, and never receives the admin's password. The MCP server reads
  through a third login that may only `SELECT` two views.
- Containers run as non-root users on a read-only file system with all capabilities
  dropped. Only the app is on the proxy's network.
- Behind the proxy, a visitor is counted by the address Cloudflare reports
  (`CLIENT_IP_HEADER`), stored only as a keyed hash.
- Every night a `reset` service removes stored uploads and visitor-created queue items
  and restores the examples.

## Run log

`GET /demo/runs?skill=<slug>` returns the last runs of one feature as JSON
(`contracts/runs.schema.json`): when, what came in, what went out, how long it took and
whether it succeeded. The lab's index page fetches it from the browser, so this one
path answers with CORS for that origin only. Nothing a visitor typed or uploaded
appears in it, nor any name or address: each line is built from labels, counts, costs
and the names of the bundled samples, and a test stores marker text in every free-text
field and checks that none of it comes out.

## Configuration

Settings come from environment variables. Copy `.env.example` to `.env` and fill it
in. No secret is stored in this repository.

## Licence

MIT
