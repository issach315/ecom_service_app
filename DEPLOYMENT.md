# Deploying to Railway (Production + Development)

A manual, click-through guide for deploying this API to [Railway](https://railway.com)
with two isolated environments — **production** and **development** — each with
its own MySQL database, environment variables, and (optionally) its own git
branch. Follow it top to bottom the first time; after that, day-to-day deploys
are just `git push`.

---

## Table of Contents

- [Concepts: Project, Environment, Service](#concepts-project-environment-service)
- [Prerequisites](#prerequisites)
- [What `railway.toml` does](#what-railwaytoml-does)
- [Step 1 — Push the repo to GitHub](#step-1--push-the-repo-to-github)
- [Step 2 — Create the Railway project](#step-2--create-the-railway-project)
- [Step 3 — Add a MySQL database (production)](#step-3--add-a-mysql-database-production)
- [Step 4 — Configure production variables](#step-4--configure-production-variables)
- [Step 5 — First deploy (production)](#step-5--first-deploy-production)
- [Step 6 — Create the `development` environment](#step-6--create-the-development-environment)
- [Step 7 — Add a MySQL database (development)](#step-7--add-a-mysql-database-development)
- [Step 8 — Configure development variables](#step-8--configure-development-variables)
- [Step 9 — Deploy development](#step-9--deploy-development)
- [Day-to-day workflow](#day-to-day-workflow)
- [Migrations in production](#migrations-in-production)
- [Rolling back a bad deploy](#rolling-back-a-bad-deploy)
- [Troubleshooting](#troubleshooting)

---

## Concepts: Project, Environment, Service

Railway's hierarchy, top to bottom:

```
Project ("product-management-api")
 ├── Environment: production
 │     ├── Service: api          (this FastAPI app)
 │     └── Service: MySQL        (production database)
 └── Environment: development
       ├── Service: api          (same code, different env vars)
       └── Service: MySQL        (separate, disposable database)
```

- **Project** — the top-level container. One project for this app is enough.
- **Environment** — an isolated set of services + variables inside a project.
  Two environments never share a database or a variable unless you explicitly
  reference one across them. This is what gives you prod/dev isolation
  without needing two separate Railway projects.
- **Service** — one deployable thing (your API container, or a database).
  Each service gets its own domain, logs, and deploy history.

This guide uses **one Railway project with two environments** — the
idiomatic Railway setup, and the one that keeps billing/usage in one place.

---

## Prerequisites

- A [Railway](https://railway.com) account (GitHub login is easiest).
- This repo pushed to a GitHub repository you own — Railway deploys from
  GitHub via a webhook, so it needs a repo to watch. (Railway also has a
  CLI-based deploy path with no GitHub repo required, but this guide follows
  the standard dashboard + GitHub flow.)
- Nothing installed locally is required for the deploy itself — `uv`,
  Python 3.13, etc. all run inside Railway's build container.

---

## What `railway.toml` does

This repo includes a `railway.toml` at the project root (already committed).
It tells Railway two things Nixpacks can't infer on its own:

1. **Build command** — `uv sync --frozen`, installing the exact versions
   pinned in `uv.lock` (mirrors what `uv sync` does locally per the README).
2. **Start command** — runs migrations, then starts the server:
   ```
   uv run alembic upgrade head && uv run uvicorn app.main:app --host 0.0.0.0 --port $PORT
   ```
   `$PORT` is injected by Railway at runtime and changes between deploys —
   never hardcode a port. `alembic upgrade head` is idempotent, so running it
   on every deploy (rather than as a separate manual step) is safe and means
   a new migration ships automatically the moment its code does.

Both the production and development environments use this same file — only
environment *variables* differ between them (configured in later steps).

---

## Step 1 — Push the repo to GitHub

```bash
git add -A
git commit -m "Add Railway deployment config"
git push origin main
```

(If you haven't created the GitHub repo yet: create an empty one on
GitHub, then `git remote add origin <url>` before pushing.)

---

## Step 2 — Create the Railway project

1. Go to [railway.com/new](https://railway.com/new) → **Deploy from GitHub repo**.
2. Authorize Railway's GitHub app if prompted, and select this repository.
3. Railway creates the project with one default environment named
   **production** and one service (the API) pointed at your default branch
   (e.g. `main`). It will attempt a build immediately — that first build will
   **fail or crash-loop**, because no `MYSQL_*` variables exist yet. That's
   expected; continue to the next step.
4. Rename the service if you like (Service → Settings → **Service Name**),
   e.g. `api`, so it's unambiguous once a database service sits next to it.

---

## Step 3 — Add a MySQL database (production)

1. Inside the **production** environment, click **+ New** → **Database** →
   **Add MySQL**.
2. Railway provisions a managed MySQL instance as its own service and
   populates its own variables (visible under that MySQL service's
   **Variables** tab) — typically `MYSQLHOST`, `MYSQLPORT`, `MYSQLUSER`,
   `MYSQLPASSWORD`, `MYSQLDATABASE`, and a combined `MYSQL_URL`. Note these
   are **not underscored the same way** as this app's own `MYSQL_HOST` /
   `MYSQL_PORT` / etc. (see `.env.example`) — you'll map one to the other in
   the next step. Open that Variables tab now and keep it visible; exact
   names can vary slightly by Railway's MySQL template version, and you'll
   want to confirm them rather than assume.
3. This database is reachable from other services **in the same project**
   over Railway's private network (the `MYSQLHOST` value will look like
   `mysql.railway.internal`) — no public exposure needed, and no extra
   configuration required for the API service to reach it.

---

## Step 4 — Configure production variables

Go to the **api** service (not the MySQL service) → **Variables** tab, and
add the following. For the four MySQL-related ones, use Railway's variable
**reference** syntax so they always track the database service's real
values instead of a stale copy — type `${{` in the value field and Railway's
autocomplete will list the MySQL service's variables to pick from.

| Variable | Value |
|---|---|
| `MYSQL_HOST` | `${{MySQL.MYSQLHOST}}` |
| `MYSQL_PORT` | `${{MySQL.MYSQLPORT}}` |
| `MYSQL_USER` | `${{MySQL.MYSQLUSER}}` |
| `MYSQL_PASSWORD` | `${{MySQL.MYSQLPASSWORD}}` |
| `MYSQL_DATABASE` | `${{MySQL.MYSQLDATABASE}}` |
| `DEBUG` | `false` |
| `DB_ECHO_SQL` | `false` |
| `DB_POOL_SIZE` | `5` |
| `DB_MAX_OVERFLOW` | `10` |
| `DB_POOL_RECYCLE_SECONDS` | `1800` |
| `CORS_ALLOWED_ORIGINS` | your real frontend origin(s), comma-separated, e.g. `https://yourapp.com` |

(`MySQL` above is whatever you named the database service in Step 3 — adjust
if you renamed it. `APP_NAME` / `APP_VERSION` are optional; they default
sensibly per `app/core/config.py`.)

Do **not** set `PORT` yourself — Railway injects it automatically and
`railway.toml`'s start command already reads it.

---

## Step 5 — First deploy (production)

1. Go to the **api** service → **Deployments** tab → trigger a redeploy (or
   just push a new commit — either causes Railway to rebuild now that
   variables are set).
2. Watch the build logs, then the deploy logs. You should see this app's own
   startup log line: `Starting Product Management API v0.1.0 (debug=False)`.
3. Under the **api** service → **Settings** → **Networking**, click
   **Generate Domain** to get a public `*.up.railway.app` URL (or attach a
   custom domain there instead).
4. Verify:
   ```bash
   curl https://<your-domain>.up.railway.app/health
   # {"status": "ok"}
   curl https://<your-domain>.up.railway.app/docs
   # Swagger UI HTML
   ```

Production is live. Next, set up an isolated development environment so you
never test against production data.

---

## Step 6 — Create the `development` environment

1. In the Railway project, open the environment switcher (top left, next to
   the project name) → **+ New Environment**.
2. Name it `development`. Railway offers to duplicate the production
   environment's services (structure only, not data) — accept this; it
   gives you an `api` service and a MySQL service already wired up in the
   new environment, which you'll repoint below.
3. In the **api** service (development environment) → **Settings** →
   **Source**, set the branch this environment deploys from to a
   non-production branch, e.g. `develop` (create it with
   `git checkout -b develop && git push -u origin develop` if it doesn't
   exist yet). This is what keeps prod and dev deploying independently —
   pushing to `main` never touches development, and vice versa.

---

## Step 7 — Add a MySQL database (development)

If Step 6's duplication already created a MySQL service in `development`,
you can reuse it. Otherwise: **+ New** → **Database** → **Add MySQL**,
exactly as in Step 3, but inside the `development` environment. Using a
**separate** database from production (not a shared one) is deliberate —
it means schema experiments, seed data (`scripts/seed_products.py`), and
`alembic downgrade` testing in dev can never corrupt or leak into
production data.

---

## Step 8 — Configure development variables

Same variable names as [Step 4](#step-4--configure-production-variables),
set on the **api** service inside the `development` environment, referencing
the `development` environment's own MySQL service:

| Variable | Value |
|---|---|
| `MYSQL_HOST` | `${{MySQL.MYSQLHOST}}` |
| `MYSQL_PORT` | `${{MySQL.MYSQLPORT}}` |
| `MYSQL_USER` | `${{MySQL.MYSQLUSER}}` |
| `MYSQL_PASSWORD` | `${{MySQL.MYSQLPASSWORD}}` |
| `MYSQL_DATABASE` | `${{MySQL.MYSQLDATABASE}}` |
| `DEBUG` | `true` |
| `DB_ECHO_SQL` | `true` (optional — verbose SQL logging is useful in dev, noisy in prod) |
| `DB_POOL_SIZE` | `5` |
| `DB_MAX_OVERFLOW` | `10` |
| `DB_POOL_RECYCLE_SECONDS` | `1800` |
| `CORS_ALLOWED_ORIGINS` | your local/dev frontend origin(s), e.g. `http://localhost:3000,http://localhost:5173` |

Railway environments do **not** share variables by default — even though
these are the same variable *names* as production, each environment's
values are independent. That's exactly the isolation you want.

---

## Step 9 — Deploy development

1. Push to the branch this environment watches (`develop`, from Step 6):
   ```bash
   git checkout develop
   git push origin develop
   ```
2. Watch the build/deploy logs the same way as Step 5.
3. Generate a domain for the development `api` service (Settings →
   Networking → Generate Domain) and verify `/health` and `/docs` as before.

You now have two fully independent stacks: `main` → production, `develop` →
development, each with its own database, its own env vars, and its own
public URL.

---

## Day-to-day workflow

- Work on `develop`, push, and Railway auto-deploys the `development`
  environment for you to test against.
- When ready to ship, merge `develop` → `main` and push — Railway
  auto-deploys `production`. No manual dashboard steps are needed for a
  routine deploy once the environments above exist; the GitHub webhook does
  it.
- Because `railway.toml`'s start command always runs
  `alembic upgrade head` before `uvicorn` starts, a new migration commit
  merged to `main` is applied automatically as part of that same deploy —
  there's no separate "run migrations in prod" step to remember.

---

## Migrations in production

`alembic upgrade head` runs automatically on every deploy (see
[What railway.toml does](#what-railwaytoml-does)). Two things worth knowing:

- **Autogenerated migrations still need review before merging to `main`** —
  the same caution the README gives for local dev applies doubly in
  production, since a bad migration now runs automatically against real
  data. Always review a migration's generated SQL locally
  (`uv run alembic upgrade head` against your dev database) before merging.
- If a migration fails on deploy, the start command fails, the deploy is
  marked failed, and Railway keeps the previous deployment serving traffic
  (Railway does not swap traffic to a deploy that never became healthy) —
  so a bad migration causes a failed deploy, not downtime. Fix forward with
  a new migration rather than trying to hand-edit state in the running
  container.

---

## Rolling back a bad deploy

Each service's **Deployments** tab keeps every previous build. Click any
earlier successful deployment → **Redeploy** to instantly roll back to it.
This rolls back the *application code*, not the database schema — if the
bad deploy included a destructive migration, you'll additionally need an
Alembic `downgrade` migration to revert the schema, since Railway rollback
has no awareness of Alembic state.

---

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| Deploy crash-loops immediately after Step 2 | Expected before Step 4 — no `MYSQL_*` variables exist yet. |
| `Can't connect to MySQL server` on startup | `MYSQL_HOST` isn't referencing the database service correctly, or you're pointing at the wrong environment's MySQL (check you used `${{MySQL.MYSQLHOST}}` referencing a service **in the same environment**). |
| `Access denied for user` | `MYSQL_USER` / `MYSQL_PASSWORD` reference is stale or points at the wrong MySQL service — re-check the exact variable names on the MySQL service's own Variables tab (Step 3, note 2). |
| App builds but `/health` never responds | Check the start command actually bound `--host 0.0.0.0` (not `127.0.0.1` — that's unreachable from outside the container) and `--port $PORT`, not a hardcoded port. Both are already correct in the committed `railway.toml`; only relevant if you've since edited it. |
| CORS errors in the browser against a deployed environment | `CORS_ALLOWED_ORIGINS` on that environment's `api` service doesn't include the exact origin (scheme + host + port) making the request. |
| Migration ran against the wrong database | Confirm which environment's MySQL service the `api` service's `MYSQL_*` variables reference — a copy/paste of a raw value (instead of a `${{...}}` reference) is the usual cause of an environment pointing at the wrong database. |
| Need to inspect the deployed database directly | Railway's MySQL service → **Data** tab has a built-in query browser, or use the `MYSQL_URL` shown on that service's Variables tab with any MySQL client via Railway's TCP proxy (Settings → Networking → **TCP Proxy** on the MySQL service, if not already enabled). |
