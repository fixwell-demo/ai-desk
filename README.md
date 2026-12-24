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
| LLM evaluation suite: accuracy, cost per task, regression gate | pipeline built; first live run pending |
| Triage agent with tools and a human approval step | triage built, runs locally; approval queue planned |
| MCP server with a read-only, least-privilege database role | planned |
| Prompt-injection test set and its results | planned |
| Photos and PDFs extracted into validated JSON | planned |
| Voice receptionist in the browser with barge-in | planned |
| Per-visitor and daily spend caps with replay fallback | built, runs locally |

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
  http://localhost:8600/evals. The current report is the pipeline self-check: no model
  was called, and the page says so.

## Tests and recorded responses

Tests never call the API. Claude's responses are replayed through the SDK from the
files in `tests/cassettes/`, and a guard blocks any outbound connection during a test
run. The cassettes are currently hand-written to the API's response shape and marked
`"recorded": false`; `make record` replaces the main scenarios with real responses
once a key is configured.

## Configuration

Settings come from environment variables. Copy `.env.example` to `.env` and fill it
in. No secret is stored in this repository.

## Licence

MIT
