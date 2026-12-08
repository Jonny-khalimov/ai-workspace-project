# AI Workspace

A portfolio platform with a shared AI core and three products:

1. **Document assistant**: RAG + agents over company documents (login required)
2. **Meeting assistant**: audio → Korean meeting minutes + action items (login required)
3. **Lease contract checker**: 전세/월세 contract risk analysis (public page)

## Stack

- `web/`: Next.js (App Router) + TypeScript + Tailwind
- `api/`: FastAPI (Python 3.12), managed with [uv](https://docs.astral.sh/uv/)

## Run locally

Requirements: Node 20+, uv, Docker, Supabase CLI.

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

**Frontend** (terminal 2):

```bash
cd web
cp .env.example .env.local   # first time only
npm install
npm run dev
```

Open http://localhost:3000. The page should show "API connected".

## Tests

```bash
cd api
uv run pytest                  # fast offline tests (default: skips live + integration)
uv run pytest -m integration   # needs `supabase start`
uv run pytest -m live          # real LLM calls; uses free-tier quota (search test also needs Supabase)
uv run pytest -m ""            # everything
```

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

Agent emails go to the local Mailpit inbox (http://127.0.0.1:54324) while `EMAIL_PROVIDER=mailpit`.
