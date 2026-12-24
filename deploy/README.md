# Deployment

`compose.yml` is what runs at <https://ai.fixwelldemo.com> on the Fixwell server. It follows
[the contract of the server](https://github.com/fixwell-demo/infra/blob/main/docs/deploying-a-project.md),
which refuses a file that does not. For local development use `compose.yml` at the root of the
repository instead.

| Service | What it is |
|---|---|
| `ai-desk` | The app. Traefik reaches it on the shared network `edge`. |
| `migrate` | Prepares the database at each deploy, then exits. |
| `db` | PostgreSQL, on the project's own network only. |
| `reset` | The nightly reset. Runs only when asked. |

## How a deploy happens

A push to `main` runs CI. When the checks pass, the image is pushed to
`ghcr.io/fixwell-demo/ai-desk:<commit SHA>` and `compose.yml` is sent to the server over SSH.
The server checks it, fills in the variables from its `.env`, pulls the images and waits for
the health checks. If they do not turn healthy, it puts the previous version back.

Before the app starts, `migrate` applies the migrations, seeds the examples and prepares the two
database logins (`docker/migrate.sh`), all as the database admin. The app starts only when it
has succeeded, and only ever holds a login that may read and change rows: the admin's password
reaches `db`, `migrate` and `reset`, never `ai-desk`. A step that fails, the MCP login
included, fails the deploy.

`migrate` prints what failed (for a required variable without a value, its name) while it runs.
That output is gone after the rollback, which removes the failed containers: the job log and the
server's journal only say that `migrate` did not complete, or that the app did not turn healthy.

## Before the first deploy

1. Give the four required variables a value in `/opt/fixwell/ai-desk/.env`:
   `POSTGRES_PASSWORD`, `APP_DB_PASSWORD`, `MCP_DB_PASSWORD`, `IP_HASH_SECRET`
   (see [the table](#variables-on-the-server)).
2. Check that all four have one, without printing them. The answer is `4`:

   ```sh
   sudo grep -cE '^(POSTGRES_PASSWORD|APP_DB_PASSWORD|MCP_DB_PASSWORD|IP_HASH_SECRET)=.+' /opt/fixwell/ai-desk/.env
   ```
3. After the first push of the image, set the package `ai-desk` to **public** (package settings,
   "Change visibility"). The server pulls without credentials, so the deploy fails until then.
4. Run the deploy job again: on the run of the last push to `main`, "Re-run failed jobs", or
   `gh run rerun <run id> --failed`.

## Rollback

The server's rollback puts the previous image and `compose.yml` back. It does not undo what the
failed version did to the database: the schema stays at the newer revision, as does any data
written under it. `migrate` of the older image sees a revision it does not know, says so, and
leaves the schema alone, provided every table and column the image expects is there. If one is
not, it fails and names it. The older code then has to work with the newer schema, so migrations
must be additive to be rolled back safely (new tables, and new columns that are optional or have
a default); drop or rename only once no version that could be rolled back to still uses the old
shape. The other steps of `migrate` still run, and one that cannot work with the newer schema
fails it.

## Variables on the server

`/opt/fixwell/ai-desk/.env`, owned by root, mode 600. A change takes effect at the next deploy.

| Variable | | What it is |
|---|---|---|
| `POSTGRES_PASSWORD` | required | Password of the database admin, `ai_desk_admin`. `openssl rand -hex 32`. Used when the database is first created: to change it later, change it in PostgreSQL too. |
| `APP_DB_PASSWORD` | required | Password of `ai_desk_app`, the login of the running app. `openssl rand -hex 32` |
| `MCP_DB_PASSWORD` | required | Password of `ai_desk_mcp`, the read-only login of the MCP server. `openssl rand -hex 32` |
| `IP_HASH_SECRET` | required | Keys the hash stored instead of a visitor's address. `openssl rand -hex 32` |
| `ANTHROPIC_API_KEY` | optional | A Claude API key of this project, with a monthly limit set in the Console. Empty: stored examples only, and uploads are not accepted. |
| `ANTHROPIC_MODEL` | optional | Empty: `claude-haiku-5-5`. Only a model in the pricing table is accepted. |
| `DAILY_BUDGET_USD` | optional | Empty: 0.25 |
| `LIVE_RUNS_PER_HOUR` | optional | Per visitor. Empty: 5 |
| `REQUESTS_PER_MINUTE` | optional | Per visitor. Empty: 30 |
| `HMAC_SECRET_AUTOMATION` | optional | Shared with the automation project. At least 32 characters: `openssl rand -hex 32`. Empty: its requests are refused. |
| `HMAC_SECRET_OPS_APP` | optional | Shared with the operations app. As above, and different from the other one. |
| `MCP_TOKEN_FIXWELL` | optional | Demo credential of one company on the MCP server. At least 24 characters: `openssl rand -hex 24`. It is shown on `/mcp-demo` on purpose. Without either token there is no MCP server. |
| `MCP_TOKEN_HARBOURSIDE` | optional | The other company's. As above, and different. |

The three database passwords go into URLs, so they may hold only letters, digits and `- _ . ~`
(hex from `openssl` does).

## Nightly reset

At 03:00 UTC the server runs the `reset` service. It deletes the uploaded files (one written in
the last ten minutes may still be being stored, and waits for the next night), removes the
approval items that are not examples, puts the examples and both fictional companies back, and
deletes runs older than 30 days. Newer runs stay, because the daily budget and the
per-visitor limit are counted from them. A pending run less than a day old is left alone.

## By hand

On the server, as root:

```sh
cd /opt/fixwell/ai-desk
export IMAGE_TAG="$(cat .image-tag)"

# The nightly reset
docker compose --profile reset run --rm -T reset

# Delete uploads older than 12 hours (--older-than-hours changes that)
docker compose exec ai-desk python -m ai_desk.documents purge
```
