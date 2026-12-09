# AI Workspace: Project Context

## What this project is
A portfolio project for Senior Full-Stack + AI Engineer roles in South Korea.
One platform with a shared AI core and three products:
1. Document assistant (RAG + agents): company workspace, login required
2. Meeting assistant (audio → Korean meeting minutes + action items): company workspace
3. Lease contract checker (전세/월세 계약서 risk analysis): separate PUBLIC page, no login

Architecture: shared backend, two front doors.
- `/workspace/*` → company workspace (documents + meetings), requires login
- `/lease` → public lease checker, rate-limited

## Stack
- Frontend: Next.js (App Router) + TypeScript + Tailwind + shadcn/ui, in `web/`
- Backend: FastAPI (Python 3.12), managed with `uv`, in `api/`
- Database (later): Supabase (PostgreSQL + pgvector + Auth + Storage)
- LLMs (later): Gemini (main) + Groq (fallback), FREE tiers only, behind our own LLM gateway
- Korean NLP (later): kiwipiepy
- Monitoring (later): Langfuse

## Folder structure
- `web/`: Next.js app
- `api/app/`: FastAPI entry point, config
- `api/core/`: SHARED AI CORE (llm, ingestion, retrieval, agents, observability)
- `api/apps/`: product modules (documents, meetings, lease)
- `api/tests/`: pytest tests
- `supabase/migrations/`: SQL migrations (later)
- `demo-data/`: sample files (later)

## Rules
- Work LOCALLY only. Do not deploy anything and do not create cloud accounts.
- Never commit secrets. `.env` and `.env.local` must be in `.gitignore`. Always provide `.env.example`.
- Ask me before installing anything globally on my machine.
- Keep code clean, typed (TypeScript strict, Python type hints) and simple. No over-engineering.
- Every backend feature gets at least one pytest test.
- Do not add features or libraries I did not ask for in the current step.
- After finishing a step: run the tests, show me how to run the app, and explain the
  key files and decisions in simple English, because I need to explain this code in job interviews.
- Do not make git commits unless I ask.
