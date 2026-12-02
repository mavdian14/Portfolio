# Deploying exception-desk

The service runs end to end with **no API key and no cloud account** — `docker compose up` and
you have the whole thing, triaging offline. This document is for the step beyond that: putting
it somewhere a stranger can open it.

**What is verified, and what is not.**

Verified by running it: the migration applies to and downgrades from an empty database; the eval
harness passes its own gate; the guardrails (401 / 429 / budget) are exercised by the test
suite; the API serves the whole loop against a real Postgres.

**Not verified: the Docker build.** There is no container runtime on the machine this was
written on, so `docker build` has never executed — `fly deploy` will be the first real test of
the image. Everything the Dockerfile copies has been checked to exist, and the eval command it
runs in the build is the same one that passes locally, but that is reasoning, not evidence.

**Verified since: a live provider.** `claude-sonnet-5-5` and `gpt-5.6-terra` have now both been
run end to end against all 55 golden cases, and the numbers are in the README. Doing so was worth
it for reasons beyond the score: it found that the extraction prompt was not passing the tool
results to the model at all, a bug that had survived since week 1 and that no amount of offline
testing could surface.

**Still not verified: the deployed environment.** Nobody has run `fly deploy` against this
repository. The image, the release command, the process groups and the managed Postgres are
reasoned about rather than exercised — so expect the first deploy to find something.

The commands below are the steps a deploy would take, in order, with the reasoning attached —
not a transcript of a deploy that happened.

---

## What you need before starting

| Thing | Why |
| --- | --- |
| A provider API key | `ANTHROPIC_API_KEY` (or `OPENAI_API_KEY`). Without one, leave `LLM_PROVIDER=mock` and skip to §5 — the deploy still works, it just triages offline. |
| `flyctl`, authenticated | `brew install flyctl && fly auth login` |
| ~10 minutes | Mostly waiting for machines to boot |

**Cost expectation.** A shared-cpu-1x machine with 512 MB is a few dollars a month, and a Fly
Postgres single-node instance is similar. The API key is the variable one — which is what
`DAILY_TOKEN_CAP` is for.

---

## 1 · Create the app and the database

```bash
cd ai-engineering/exception-desk

# `app` in fly.toml must be globally unique across Fly. Change it, or let flyctl pick one.
fly launch --no-deploy --copy-config

fly postgres create --name exception-desk-db --region yyz
fly postgres attach exception-desk-db --app <your-app-name>
```

`fly postgres attach` sets `DATABASE_URL` as a secret on the app. Nothing in this repo needs to
know the connection string.

**Why a managed Postgres rather than SQLite in a volume.** The queue is built on
`FOR UPDATE SKIP LOCKED` and the evidence columns are JSONB. Neither exists in SQLite, and
swapping the database to make deployment cheaper would mean rewriting the two parts of the
system that are actually interesting.

## 2 · Set the secrets

```bash
fly secrets set ANTHROPIC_API_KEY=sk-ant-...
```

That is the only secret the service needs. The demo API key is **not** an environment variable —
it is a row in the `api_keys` table, because a shared secret in an env var cannot be
rate-limited per caller. Mint it in §4.

## 3 · Deploy

```bash
fly deploy
```

Three things happen in order, and each is deliberate:

1. **The image builds.** The Dockerfile runs `python -m evals.run --fail-under 0.85` as a build
   step, so an image whose pipeline has regressed does not build. It runs against the mock
   provider — no key, no spend.
2. **`alembic upgrade head` runs** in a one-off machine, before the release takes traffic.
3. **The machines start.** `api` serves HTTP; `worker` has no inbound traffic and drains the
   queue.

Watch it come up:

```bash
fly logs
fly status
curl https://<your-app-name>.fly.dev/readyz
```

`/readyz` reports each dependency separately rather than a single boolean — a bare 503 tells
you nothing at 3am.

## 4 · Mint the demo key

The key is printed **once** and never stored in recoverable form; the database holds only its
sha256.

```bash
fly ssh console --app <your-app-name> -C "python -m scripts.mint_key --label 'portfolio demo'"
```

Copy the key out of the output. If you lose it, revoke it and mint another:

```bash
fly ssh console -C "python -m scripts.mint_key --list"
fly ssh console -C "python -m scripts.mint_key --revoke <id-prefix>"
```

Give the key to whoever is looking at the demo — a hiring manager, a reviewer. **It is meant to
be shared**; that is what the guardrails are for. Do not put a real provider key anywhere a
visitor can reach.

## 5 · Confirm the guardrails are live

```bash
APP=https://<your-app-name>.fly.dev

# No key -> 401
curl -i $APP/exceptions | head -1

# With the key -> the queue
curl -s -H "X-API-Key: $KEY" $APP/exceptions

# The budget, and what it is currently spending
curl -s -H "X-API-Key: $KEY" $APP/metrics/cost

# The last eval run, with its failures and the caveat attached
curl -s $APP/evals/latest | head -40
```

The UI is at the root — `https://<your-app-name>.fly.dev/`. It will ask for nothing; the page
sends `X-API-Key` only if you paste one into it, so a guarded deploy needs the key added to the
page's fetch headers (a one-line change in `ui/index.html`, deliberately not pre-wired).

**Set `DAILY_TOKEN_CAP` on the worker, not only on the API.** They are separate processes with
separate environments, and the provider call happens in the worker. A ceiling configured only on
the API refuses new work while the worker happily drains everything already queued — the budget
stops the queue growing without stopping the spend. `fly.toml` sets it in `[env]`, which applies
to every process group, so the default configuration is correct; it stops being correct the
moment someone reaches for `fly secrets set` on one group and forgets the other.

---

## If you would rather not deploy

Everything except the public URL is available locally, and this is the path the README's
screenshots and the GIF come from:

```bash
docker compose up --build          # api + db, migrations on api startup
docker compose --profile worker up # adds the worker
open http://localhost:8000/
```

That is the honest default. A clone-and-run demo that works with no account is worth more to a
reviewer than a URL that 502s because a free tier expired.

---

## Other platforms

The image is a plain `python:3.12-slim` with a `uvicorn` CMD, so it runs anywhere. The only
platform-specific things are the two-process split and the release command:

| Platform | Two processes | Migrations |
| --- | --- | --- |
| **Render** | one Web Service + one Background Worker, same image | `preDeployCommand: alembic upgrade head` |
| **Railway** | two services from one repo, different start commands | a one-off `railway run alembic upgrade head`, or a release step |
| **Fly.io** | `[processes]` in `fly.toml` (done above) | `[deploy] release_command` (done above) |
| **A plain VM** | `docker compose --profile worker up -d` | runs on api startup, as in `docker-compose.yml` |

Whichever you pick, the two rules that matter:

- **The worker is a separate process.** Running triage inside the API process puts a 5–30 s
  provider call on the request path and takes the API down with it when it crashes.
- **Migrations run once, before traffic.** From an app start command, every replica races to
  migrate on boot.

---

## What to do when the bill looks wrong

`GET /metrics/cost` breaks spend down by provider and model over a rolling window, and every
`llm_calls` row carries its own cost. To stop spending immediately:

```bash
fly secrets set DAILY_TOKEN_CAP=0     # 0 disables the check, so instead:
fly secrets set ENFORCE_API_KEY=true  # already on; now revoke the keys
fly ssh console -C "python -m scripts.mint_key --revoke <id-prefix>"
```

Or set `DAILY_TOKEN_CAP=1`, which is the "stop at the next call" setting and does not require
touching the keys.
