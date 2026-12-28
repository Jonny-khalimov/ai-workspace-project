# AI Workspace

[![CI](https://github.com/Jonny-khalimov/ai-workspace-project/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Jonny-khalimov/ai-workspace-project/actions/workflows/ci.yml)
[![Security](https://github.com/Jonny-khalimov/ai-workspace-project/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/Jonny-khalimov/ai-workspace-project/actions/workflows/security.yml)
[![CodeQL](https://github.com/Jonny-khalimov/ai-workspace-project/actions/workflows/security.yml/badge.svg?branch=main&event=schedule)](https://github.com/Jonny-khalimov/ai-workspace-project/security/code-scanning)

AI tools for work in Korea. The app reads long PDFs, meetings and contracts, answers in Korean or English, and shows where each answer came from.

**[Live demo](https://ai-workspace-amirshokh.vercel.app)** · **[Case study](https://jonny-amirshok-khalimov-website.vercel.app/#ai-workspace)** · **[Security notes](SECURITY.md)** · **[Deployment guide](DEPLOY.md)**

The [lease check](https://ai-workspace-amirshokh.vercel.app/lease) and [resume check](https://ai-workspace-amirshokh.vercel.app/career) work without an account.

![AI Workspace home page](docs/images/home.jpg)

| Answers with the exact article | A person approves before an email is sent |
|---|---|
| ![A cited answer in the document assistant](docs/images/answers.jpg) | ![The approval card for an email](docs/images/approval.jpg) |

## What it does

1. **Document assistant**: cited answers and agents over company documents (login required)
2. **Meeting assistant**: audio to Korean minutes and action items (login required)
3. **Lease contract checker**: 전세/월세 risk analysis (public page)
4. **Career assistant**: resume and portfolio check (public page), and a blind-mode hiring tool (company workspace)

## What is interesting in the code

- **Korean search**: text is split into morphemes with Kiwi, then keyword and vector results are combined and reranked ([`api/core/retrieval`](api/core/retrieval)).
- **Agents that ask first**: every action waits for a person, and email can only go to members of the same company ([`api/core/agents`](api/core/agents)).
- **One model gateway**: each AI task has backup models, and a fake mode runs the app without API keys ([`api/core/llm`](api/core/llm)).
- **Company data kept apart**: row-level access policies live in the database ([`supabase/migrations`](supabase/migrations)).
- **Security test**: 13 attacks, including hidden instructions, data theft by email and zip bombs. All 13 were stopped. [SECURITY.md](SECURITY.md) also lists what is still open.

## Stack

- `web/`: Next.js (App Router), TypeScript, Tailwind CSS
- `api/`: FastAPI (Python 3.12), LangGraph, managed with [uv](https://docs.astral.sh/uv/)
- Data: Supabase (PostgreSQL, pgvector, Auth, Storage)
- Models: Gemini and Groq
- Hosting: Vercel and Google Cloud Run

## Run locally

Requirements: Node 22 (`nvm use` reads `.nvmrc`), uv (Python 3.12 from `api/.python-version`), Docker, Supabase CLI.

**Database + auth** (local Supabase in Docker, from the repo root):

```bash
supabase start          # Studio: http://127.0.0.1:54323
supabase db reset       # optional: rebuild the DB from supabase/migrations
supabase stop           # when you are done
```

**Backend** (terminal 1):

```bash
cd api
cp .env.example .env   # first time only
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

Check it: http://localhost:8000/health

The lease checker (`/lease`, no login) needs `DATA_GO_KR_SERVICE_KEY`, `JUSO_CONFM_KEY` and
`TURNSTILE_SECRET_KEY` in `api/.env` and `NEXT_PUBLIC_TURNSTILE_SITE_KEY` in `web/.env.local`. To try it
without any key, start the API with `LLM_MODE=fake` and leave the site key empty. For Turnstile use
Cloudflare's testing keys locally (the exact lines are in both `.env.example` files; production: see
`DEPLOY.md` 2.7). Sample documents:
`cd api && uv run python -m tests.fixtures.make_lease` (fictional; written to `api/tests/fixtures/`).

The career assistant has two front doors: `/career` (public, no login; needs `TURNSTILE_SECRET_KEY` like the
lease page) and `/workspace/hiring` (admins, and members with the hiring permission from Team management).
`GITHUB_TOKEN` is optional. Fictional resumes and job postings:
`cd api && uv run python -m tests.fixtures.make_career`. Fairness pairs and quality check (offline; `--live`
uses real models): `cd api && uv run python -m evals.career_bias.run`.

The meeting assistant needs **ffmpeg** to read recordings (everything else works without it). Either
install it (macOS: `brew install ffmpeg`), or run the API from its Docker image, which contains it:
`docker compose --env-file web/.env.local up --build api` (add `LLM_MODE=real` in front for real models).

**Frontend** (terminal 2):

```bash
cd web
cp .env.example .env.local   # first time only
npm install
npm run dev
```

Open http://localhost:3000. The page should show "API connected".

## Running tests

The test pyramid: many fast **unit** tests, fewer **integration** tests (real database),
a handful of **E2E** tests (real browser). CI runs all of them on every pull request
(`.github/workflows/ci.yml`), without any secrets: the API uses **fake LLM mode** there.

**1. Offline (unit) tests**: no Supabase, no API keys, about 20 s:

```bash
cd api
uv run pytest                              # fast default: skips integration, live and slow tests
uv run pytest -m "not integration and not live" --cov --cov-report=term   # what CI runs (+ slow) with coverage
uv run coverage report --include='core/*' --fail-under=83                 # the CI gate for the shared AI core
```

**2. Integration tests**: real local Postgres/Auth/Storage, including the RLS audit:

```bash
supabase start
supabase db reset                          # fresh database from supabase/migrations (deletes local data!)
cd api && LLM_MODE=fake uv run pytest -m integration
```

**3. E2E tests (Playwright, Chromium)**: the real stack in fake LLM mode. Playwright starts the API
(`LLM_MODE=fake`) and a production build of the web app itself; ports 3000 and 8000 must be free.

```bash
supabase start
cd web
npm run e2e:install          # once: downloads Chromium into web/node_modules (project-local)
npm run e2e                  # builds the web app, starts API + web, runs web/e2e/*.spec.ts
npm run e2e:report           # open the HTML report; failed tests have a screenshot and a trace
```

To debug with the Playwright UI, start the stack yourself and let Playwright reuse it:
`./scripts/e2e-stack.sh` in one terminal, `cd web && E2E_REUSE_SERVERS=1 npm run e2e:ui` in another.

The meeting tests need ffmpeg (see above). Without it on your machine, run both servers from the
Docker images (fake LLM mode) and reuse them:
`docker compose --env-file web/.env.local up --build`, then `cd web && E2E_REUSE_SERVERS=1 npm run e2e`.

**4. Smoke eval (retrieval quality gate)**: 15 reviewed questions, fake LLM mode, no keys (~10 s):

```bash
supabase start
cd api && uv run python -m evals.run_eval --smoke --offline   # fails if hit@5 / MRR fall below configs/smoke_thresholds.yaml
```

Real models (uses free-tier quota): `uv run pytest -m live` and `uv run python -m evals.run_eval --smoke`.

**Fake LLM mode** (`LLM_MODE=fake` in `api/.env` or the environment): every LLM call is answered by
a deterministic offline provider (`api/core/llm/providers/fake.py`). Useful for offline development
too. The API refuses to start with it when `ENVIRONMENT=production`.

### Docker images

```bash
supabase start
docker compose --env-file web/.env.local up --build   # production images of API + web, fake LLM mode
docker compose down
```

See `docker-compose.yml` for details and [DEPLOY.md](DEPLOY.md) for the deployment guide.

### More evaluations

Quick search evaluation (needs Supabase, the 취업규칙 fixture uploaded, and LLM quota):

```bash
cd api
uv run python -m evals.run_search_quick
```

Quick agent evaluation (Step 10; needs Supabase, BOTH 취업규칙 and 취업규칙 v2 uploaded in one team,
and LLM quota). It never sends email: action tasks stop at the approval step.

```bash
cd api
uv run python -m evals.run_agent_quick
```

Agent emails and employee keys go to the local Mailpit inbox (http://127.0.0.1:54324) while `EMAIL_PROVIDER=mailpit`.
