# Deployment guide (for later)

Step 14 only **prepares** deployment. Nothing is deployed, and no cloud account exists yet.
This guide is the checklist for the day we deploy.

```
Browser ──► Vercel (web/, Next.js) ──► API host (api/Dockerfile, FastAPI) ──► Supabase cloud
                     │                                                    (Postgres + pgvector,
                     └───────────── Supabase Auth (login) ◄───────────────  Auth, Storage)
```

Order: **1. Supabase → 2. API → 3. Vercel → 4. post-deploy checks.** Each later step needs the
URLs/keys of the earlier one.

---

## 1. Supabase cloud project

1. Create a project at supabase.com. Region: **Northeast Asia (Seoul)**, close to the users.
   Save the database password in a password manager (you need it for `db push`).
2. Link this repo and apply **all** migrations (the same files CI applies to a fresh local DB):
   ```bash
   supabase login                         # opens the browser once
   supabase link --project-ref <project-ref>
   supabase db push --dry-run             # shows which migrations would run
   supabase db push
   ```
   Never edit the cloud schema by hand in the dashboard: every change is a new file in
   `supabase/migrations/`, tested locally with `supabase db reset` first.
3. **Auth settings** (Dashboard → Authentication):
   - Email confirmation: **ON** ("Confirm email"). Locally it is off (`supabase/config.jsonc`).
     The signup form already handles "check your email" (`web/components/signup-form.tsx`).
     **This is required for employee keys**: a key is bound to the worker's email, but without
     confirmation anyone who gets hold of the key (and knows that email and the company name) could
     sign up with an address they don't own. With confirmation ON the account only becomes usable
     after a click in a mail sent to that address, so the key ALSO proves the worker controls it.
     (The key is marked used at sign-up, before confirmation: an unconfirmed sign-up by someone
     else burns the key, and the admin issues a new one with "New key".)
   - Password rules: minimum length **8**, required characters **letters and digits**
     (the same rule as `supabase/config.jsonc` and the signup form's pattern).
   - URL configuration: Site URL = `https://<your-domain>`; Redirect URLs = `https://<your-domain>/**`.
   - SMTP: the built-in Supabase mailer is rate-limited and for testing only. Use Resend SMTP
     (or another provider) for confirmation mails.
   - Rate limits: keep the defaults or lower them (sign-ups per hour).
4. **Storage**: the `documents` bucket and its policies are created by the migrations. Check in
   Dashboard → Storage that it exists and is **private** (not public).
5. **Keys** (Dashboard → Project Settings → API keys):

   | Key | Where it goes | Secret? |
   |---|---|---|
   | Project URL `https://<ref>.supabase.co` | API `SUPABASE_URL`, web `NEXT_PUBLIC_SUPABASE_URL` | no |
   | Publishable key `sb_publishable_...` | API `SUPABASE_PUBLISHABLE_KEY`, web `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | no (public by design; RLS protects the data) |
   | Database connection string (Connect → **Session pooler**, port 5432) | API `DATABASE_URL` | **yes** (contains the password) |
   | Secret key / service role | **nowhere**: this app never needs it | **yes** |

   Use the session pooler (IPv4) for `DATABASE_URL`: the direct connection is IPv6-only and most
   hosts can't reach it. Add `?sslmode=require`.

---

## 2. Backend (FastAPI in Docker)

### What the API needs (measured in Step 14)

| | Value | How it was measured |
|---|---|---|
| Image size | 1.12 GB on disk, **~314 MB compressed** (linux/arm64) | `docker image ls`, `docker save \| gzip` |
| RSS right after startup | **~690 MB** (VmRSS 706 MB, docker stats 661 MiB) | `/proc/1/status` in the container |
| Peak during the E2E run (upload + parsing) | **~1,050 MiB** | `docker stats` every second |

Where the startup memory goes: Python + SDKs + LangGraph + PyMuPDF ≈ 190 MB; the **Kiwi model
(cong) ≈ 265 MB**, plus ≈ 215 MB when Kiwi rebuilds its model with our user dictionary. The
parser runs in child processes during uploads (`PARSE_MAX_WORKERS=2`, each up to
`PARSE_MEMORY_MB`), which causes the peak.

**So the API does not fit a 512 MB free instance**: it gets OOM-killed at startup. It needs **1 GB**
with `PARSE_MAX_WORKERS=1` and `PARSE_MEMORY_MB=384`.

### Options (free-tier terms checked 2026-12-09; they change often, so check again before deploying)

| | Render (free) | Koyeb (free) | Hugging Face Spaces (Docker) | **Fly.io** |
|---|---|---|---|---|
| RAM / CPU | 512 MB / 0.1 CPU | 512 MB / 0.1 vCPU, 1 per org | 16 GB / 2 vCPU | 1 GB shared-cpu-1x: **$6.70/month** if always on |
| Fits this API (~0.7-1 GB)? | **No** | **No** | Yes | **Yes** |
| Cost | free (750 h/month) | free | Docker Spaces now need a **paid PRO plan** | Free plan: **$5 usage/month** once a card is added; auto-stop keeps an idle API under it |
| Sleep | after 15 min idle, ~1 min cold start | scale to zero after 1 h idle | sleeps when unused (free hardware) | auto-stop/auto-start per machine (you choose) |
| Docker | builds from a Dockerfile | yes (paid plans; unclear for free) | yes (port 7860, runs as uid 1000) | yes (builds the Dockerfile remotely) |
| Region near Korea | Singapore | Frankfurt / Washington only | n/a | **Tokyo (nrt)** |

**Recommendation: Fly.io**, 1 GB machine in Tokyo, `auto_stop_machines = "stop"` and
`min_machines_running = 0`.
- It is the only option here that runs this image as-is: 1 GB RAM, Docker, a region close to Korea.
- With auto-stop, a portfolio demo with little traffic stays within the monthly $5 usage credit.
  It needs a card on file, and an always-on machine would cost about $6.70/month.
- Cold start after auto-stop is seconds, not a minute: the machine boots and the API loads Kiwi.
  Measure it after the first deploy. Render's free tier needs about a minute.
- It deploys with `flyctl deploy` from CI (see `.github/workflows/deploy.yml`).

To use a **free 512 MB host** (Render) instead, the API must first get smaller. The candidates
are a smaller Kiwi setup (most of the memory is the user-dictionary rebuild) and
`PARSE_MAX_WORKERS=1`. That is a code change with its own measurement, not part of Step 14.

### Fly.io setup (when we deploy)

```bash
cd api
fly launch --no-deploy --name ai-workspace-api --region nrt   # creates fly.toml from the Dockerfile
```

Edit `api/fly.toml` to contain at least:

```toml
app = "ai-workspace-api"
primary_region = "nrt"

[http_service]
  internal_port = 8000
  force_https = true
  auto_stop_machines = "stop"
  auto_start_machines = true
  min_machines_running = 0
  [[http_service.checks]]
    path = "/health"
    interval = "30s"
    timeout = "5s"

[[vm]]
  memory = "1gb"
  cpu_kind = "shared"
  cpus = 1
```

Set the runtime secrets (never in fly.toml, never in the image):

```bash
fly secrets set DATABASE_URL='postgresql://...' GEMINI_API_KEY='...' GROQ_API_KEY='...' \
  RESEND_API_KEY='...' LANGFUSE_SECRET_KEY='...' METRICS_TOKEN='...'
```

The public settings can go in `[env]` in fly.toml (see the list below).

### Production environment variables (API)

From `api/.env.example`. **Secret** = only in the host's secret store, never in git, logs or the image.

| Variable | Production value | Secret? |
|---|---|---|
| `ENVIRONMENT` | `production` (the image default; enables the startup safety checks) | no |
| `LLM_MODE` | `real` (the image default; `fake` is refused in production) | no |
| `CORS_ORIGINS` | `["https://<your-domain>"]` (exact https origins, never `*`) | no |
| `ALLOWED_HOSTS` | `["ai-workspace-api.fly.dev","api.<your-domain>"]` | no |
| `APP_URL` | `https://<your-domain>` (the employee sign-up link `/signup?type=employee`; it never contains a key) | no |
| `SUPABASE_URL` | `https://<ref>.supabase.co` | no |
| `SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_...` | no (public) |
| `DATABASE_URL` | session pooler URL + `?sslmode=require` | **yes** |
| `GEMINI_API_KEY` | required (embeddings) | **yes** |
| `GROQ_API_KEY` | recommended (fallback + Prompt Guard) | **yes** |
| `OPENROUTER_API_KEY` | optional | **yes** |
| `GEMINI_MODEL`, `GROQ_MODEL`, `OPENROUTER_MODEL`, `GEMINI_EMBEDDING_MODEL`, `EMBEDDING_DIM` | as in `.env.example` | no |
| `EMAIL_PROVIDER` | `resend` (`mailpit` is refused in production) | no |
| `EMAIL_FROM` | an address on your verified Resend domain | no |
| `RESEND_API_KEY` | required with `resend` | **yes** |
| `LANGFUSE_PUBLIC_KEY` | optional (tracing off without it) | no (but keep private) |
| `LANGFUSE_SECRET_KEY` | optional | **yes** |
| `LANGFUSE_BASE_URL` | e.g. `https://cloud.langfuse.com` | no |
| `METRICS_TOKEN` | a long random string (protects `GET /metrics`) | **yes** |
| `PARSE_MAX_WORKERS`, `PARSE_MEMORY_MB` | `1`, `384` on a 1 GB machine | no |
| `DEBUG` | unset / `false` (refused in production) | no |
| Rate limits, chunking, search, quotas | keep the defaults | no |

The API **refuses to start** if a production setting is unsafe (http URLs, local database, `*` in
CORS / hosts, DEBUG, Mailpit, fake LLM mode, missing keys). Read the startup log if a deploy fails.

---

## 3. Frontend on Vercel

Vercel builds `web/` directly. `web/Dockerfile` is only for other hosts and for local image tests.

1. Import the GitHub repo in Vercel. **Root Directory: `web`**. Framework: Next.js (auto).
   Node.js version: 22 (from `engines` in package.json).
2. Environment variables (Production). All are **public** (the `NEXT_PUBLIC_` prefix means they
   are sent to the browser). Never put a secret here:

   | Variable | Value |
   |---|---|
   | `NEXT_PUBLIC_API_URL` | `https://ai-workspace-api.fly.dev` (or `https://api.<your-domain>`) |
   | `NEXT_PUBLIC_SUPABASE_URL` | `https://<ref>.supabase.co` |
   | `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_...` |
   | `NEXT_PUBLIC_APP_ENV` | `production` (turns on HSTS + `upgrade-insecure-requests`) |

   They are baked in at **build time** (also into the CSP header), so redeploy after changing one.
3. Domains: add `<your-domain>` and let Vercel issue the certificate. Then put the final URL into
   Supabase (Site URL / Redirect URLs), the API (`CORS_ORIGINS`, `APP_URL`) and the API host
   (`ALLOWED_HOSTS` if you use a custom API domain).
4. **Security headers check** after the first deploy:
   ```bash
   curl -sI https://<your-domain>/login | grep -iE "content-security-policy|strict-transport|x-frame|x-content-type|referrer-policy|permissions-policy"
   ```
   Expect all six. The CSP `connect-src` must list the API and Supabase origins (and nothing else),
   and `upgrade-insecure-requests` must be present. Then check https://securityheaders.com.

---

## 4. Post-deploy checklist

- [ ] `GET https://<api>/health` → 200 `{"status":"ok"}`
- [ ] `GET https://<api>/ready` → 200 with `database`, `storage` and `llm` all `"ok"`
- [ ] `/docs`, `/redoc`, `/openapi.json` and `/dev/llm/*` → 404 (turned off in production)
- [ ] `GET /metrics` without `X-Metrics-Token` → rejected; with the token → Prometheus text
- [ ] **CORS**: from the browser console on `https://<your-domain>` a call to the API works; from any
      other origin, the preflight gets no `Access-Control-Allow-Origin`
- [ ] **CSP**: no CSP errors in the browser console on login, chat, a PDF preview and the dashboard
- [ ] **Smoke test** by hand (the E2E journey): sign up (confirmation mail arrives) → upload the
      취업규칙 DOCX → "Ready / fully indexed" → ask "연차는 며칠이에요?" → answer with a citation →
      click it → the document opens at the chunk → an unanswerable question → "찾을 수 없습니다"
- [ ] Employee key → a second account ("Join as an employee") joins the same organization, team and
      role after confirming its email; a wrong email or a revoked key shows the generic error
- [ ] **Langfuse** (if configured): the smoke-test question appears as a trace with its spans
- [ ] **Quota**: admin dashboard → model usage shows the calls; no model near its daily limit;
      `llm_calls` rows are being written
- [ ] Logs: no `ERROR` lines and no secrets or document text in the logs
- [ ] The API wakes from auto-stop on the first request (open the site after 10 minutes idle)

## 5. Continuous deployment (later)

`.github/workflows/deploy.yml` is a template and **disabled**. It runs only by hand
(`workflow_dispatch`), and every job is skipped unless the repository variable `DEPLOY_ENABLED`
is `true`. When enabled, it works like this:
1. Checks that CI passed on the exact commit.
2. Runs `supabase db push`.
3. Runs `flyctl deploy` for the API.
4. Runs `vercel deploy` for the web app.
5. Checks `/health` and `/ready`.

The secrets it needs are listed at the top of the file. Add a `production` environment with
required reviewers to get a manual "approve deploy" button.

Turn it on only after the first manual deploy works, so the pipeline only automates steps
already verified by hand.
