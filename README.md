# Fixwell AI desk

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
| LLM evaluation suite: accuracy, cost per task, regression gate | planned |
| Triage agent with tools and a human approval step | planned |
| MCP server with a read-only, least-privilege database role | planned |
| Prompt-injection test set and its results | planned |
| Photos and PDFs extracted into validated JSON | planned |
| Voice receptionist in the browser with barge-in | planned |
| Per-visitor and daily spend caps with replay fallback | planned |

`showcase.yml` lists each feature with its live address, how to try it, and where
its source and tests are.

## Running it locally

Coming with the first slice: one command to start it and one to run all tests.

## Configuration

Settings come from environment variables. Copy `.env.example` to `.env` and fill it
in. No secret is stored in this repository.

## Licence

MIT
