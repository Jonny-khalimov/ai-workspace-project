# Deployment guide

```
Browser ──► Vercel (web/, Next.js, icn1 Seoul) ──► Cloud Run (api/, FastAPI, asia-northeast3 Seoul)
                    │                                        │
                    └──── Supabase Auth (login) ◄────────────┴──► Supabase Cloud (Seoul):
                                                                  Postgres + pgvector, Auth, Storage
```

Order: **1. Supabase → 2. Google Cloud (API) → 3. Vercel → 4. update URLs → 5. checks.** Each later
step needs the URLs/keys of the earlier one. Prices and free tiers below were checked on
2026-12-10 against the official pages. They change, so check again before relying on them.

---

## Why Cloud Run for the API (and not Fly.io any more)

Step 14 recommended Fly.io. The API needs **~0.55 GB at startup and up to ~1 GB while parsing**
(measured in Step 14, minus ~150 MB from `KIWI_LOAD_MULTI_DICT=false`). Cloud Run fits better:

| | Cloud Run | Fly.io (Step 14 choice) |
|---|---|---|
| Region | **Seoul (asia-northeast3)**, same city as Supabase: short DB round trips | Tokyo (nrt) |
| Memory | 2 GiB, enough headroom for the parser child | 1 GB, tight |
| Cost at portfolio traffic | **$0**: free tier 240,000 vCPU-s + 450,000 GiB-s per month (instance-based billing) ≈ 60 instance-hours of 1 vCPU / 2 GiB | $5 monthly credit with a card; an always-on machine would cost ~$6.70 |
| Scale to zero | yes (min instances 0) | yes (auto-stop) |
| Secrets | Secret Manager, mounted as env vars; a service account that can only read them | `fly secrets` |
| Cost guard | `--max-instances=1` + budget alert | machine count |
| Keyless CD | Workload Identity Federation from GitHub (no JSON key) | API token |

The costs: a **cold start** after idle (container start + Kiwi load, measured below), and with
instance-based billing an instance is billed for its whole life (at least 1 minute, idle up
to ~15 minutes after the last request before Cloud Run stops it).

**Why instance-based billing ("CPU always allocated")**: after `POST /documents` answers, parsing,
chunking, embedding and the injection scan keep running in the background. With request-based
billing Cloud Run throttles the CPU to almost zero once the response is sent, so documents would
hang in "Processing". Instance-based billing keeps the CPU for the instance's whole life.

---

## 1. Supabase Cloud (Seoul)

1. Project in **Northeast Asia (Seoul)**. Keep the database password in a password manager.
2. Link and apply **all** migrations (the same files CI applies to a fresh local DB):
   ```bash
   supabase link --project-ref <project-ref>
   supabase db push --dry-run      # lists the migrations that would run
   supabase db push
   ```
   Never edit the cloud schema by hand: every change is a new file in `supabase/migrations/`.
3. Verify (read-only): the `documents` and `meetings` buckets exist and are **private**; RLS is on for every
   public table; the functions and triggers exist (queries in section 5).
4. **Auth settings** (Dashboard → Authentication):
   - Email → "Confirm email" **ON** (locally off). Required for employee sign-up: the employee
     key is bound to an email, and confirmation proves the person controls that address.
   - Password: minimum **8**, required characters **letters and digits** (same as
     `supabase/config.jsonc` and the sign-up form).
   - URL configuration: Site URL = `https://<vercel-domain>`; Redirect URLs =
     `https://<vercel-domain>/**` and `http://localhost:3000/**` (local development).
   - **Email limits (important)**: the built-in mailer sends **2 emails per hour**, and only to
     addresses that are members of your Supabase organization's team. Fine for a smoke test with
     your own addresses; for real users add custom SMTP (e.g. Resend with a verified domain;
     then the default limit is 30/hour and adjustable).
5. **JWT signing**: our API verifies tokens with the project's public keys (JWKS, ES256/RS256)
   and never accepts HS256. Check that the project signs with an asymmetric key:
   ```bash
   curl -s https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json   # must list a key ("kty":"EC" or "RSA")
   ```
   If `keys` is empty, the project still uses the legacy shared secret: Dashboard → Project
   Settings → JWT Keys → create/rotate to an ES256 key. (Do not add HS256 to the API.)
6. **Keys** (Dashboard → Connect / Project Settings → API keys):

   | Value | Goes to | Secret? |
   |---|---|---|
   | Project URL `https://<ref>.supabase.co` | API env `SUPABASE_URL`, Vercel `NEXT_PUBLIC_SUPABASE_URL` | no |
   | Publishable key `sb_publishable_...` | API env `SUPABASE_PUBLISHABLE_KEY`, Vercel `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | no (RLS protects the data) |
   | Connect → **Session pooler** string + `?sslmode=require` | Secret Manager `DATABASE_URL` | **yes** |
   | Secret key / service role | **nowhere**: this app never needs it | **yes** |

### Database connection: session pooler

`postgresql://postgres.<ref>:<password>@aws-<n>-ap-northeast-2.pooler.supabase.com:5432/postgres?sslmode=require`
(copy the host from the Connect dialog; the `<n>` cannot be guessed).

- The direct connection (`db.<ref>.supabase.co`) is **IPv6-only** on the free plan; Cloud Run's
  egress is IPv4. The shared pooler (Supavisor) is IPv4.
- **Session mode (5432)**: each of our connections gets its own server connection for as long
  as it is open, like a direct connection. So everything works unchanged:
  - `user_connection()`: `set local role authenticated` + `set_config('request.jwt.claims', ..., true)`
    inside one transaction (transaction-scoped anyway).
  - LangGraph's checkpointer (`autocommit`, `prepare_threshold=0`, `search_path` in the startup
    options) and the usage writer (batched inserts on the main pool).
  - psycopg's automatic prepared statements (after 5 runs of the same query).
- **Transaction mode (6543)** would break things: the shared pooler doesn't support prepared
  statements there (psycopg would need `prepare_threshold=None` on every pool) and session-level
  options such as our checkpointer's `search_path` are lost between transactions. The API
  refuses to start with `:6543` in production.
- Limit: the pool size is **15 server connections per user** on the free plan (Nano/Micro), shared
  with `supabase db push` and the dashboard. Production uses `DB_POOL_MAX_SIZE=5` +
  `CHECKPOINT_POOL_MAX_SIZE=2` = 7 (also leaves room for a second instance during a rollout).

---

## 2. Google Cloud: API on Cloud Run

### 2.0 Two projects: Gemini free, deploy billed

**Keep the Gemini key's project WITHOUT billing (free tier). Deploy into a separate billed
project. The budget alert is on the billing account.**

| Project | Billing | What it holds |
|---|---|---|
| `gen-lang-client-…` (made by AI Studio) | **none** | only the Gemini API key |
| `ai-workspace-prod-kr` (number `513052725021`) | linked to the billing account | Cloud Run, Artifact Registry, Cloud Build, Secret Manager |

Why: the Gemini API is billed per project. Linking a billing account to the key's project can
move Gemini to paid pricing, and under Google's terms a project with active billing gets the paid
data terms. We want free-tier limits and $0, so the key's project has no billing at all
(`gcloud billing projects unlink <ai-studio-project>` returns it to the free tier). The free
tier's data terms apply, and /privacy says so: providers may use what is sent to improve their
services, and people may review it. Demo data only.

Cloud Run needs billing, so the deploy lives in its own project. A budget alert is set on the
**billing account** (Billing → Budgets & alerts). Its scope must be "All projects" or must list
`ai-workspace-prod-kr`. Budgets only alert; `--max-instances=1` is the actual cap.

The deploy project has **no parent organization** on purpose. New organizations get "secure by
default" policies, and Domain Restricted Sharing blocks the `allUsers` grant that a public Cloud
Run service (`--allow-unauthenticated`) needs.

```bash
gcloud projects create ai-workspace-prod-kr --name="AI Workspace Prod"   # ai-workspace-prod was taken
gcloud billing projects link ai-workspace-prod-kr --billing-account=<billing-account-id>
gcloud config set project ai-workspace-prod-kr
```

Fixed names used below: region `asia-northeast3`, Artifact Registry repo `ai-workspace`, service
`ai-workspace-api`, runtime service account `ai-workspace-api@ai-workspace-prod-kr.iam.gserviceaccount.com`.

```bash
PROJECT=ai-workspace-prod-kr
REGION=asia-northeast3
```

### 2.1 APIs, image repository, cleanup policy

```bash
gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
  cloudbuild.googleapis.com secretmanager.googleapis.com

gcloud artifacts repositories create ai-workspace --repository-format=docker \
  --location=$REGION --description="AI Workspace images"

# Keep only the 2 newest images (rollback target), delete the rest. deploy/ar-cleanup-policy.json
gcloud artifacts repositories set-cleanup-policies ai-workspace --location=$REGION \
  --policy=deploy/ar-cleanup-policy.json --dry-run      # then again with --no-dry-run
```

Cleanup runs about once a day. Two images of ~0.3 GB each ≈ 0.6 GB in the repository.

### 2.2 Secrets (Secret Manager)

Only real secrets go here; public settings are plain env vars (`deploy/cloudrun-env.yaml`).
That keeps us at ≤ 6 active secret versions (free tier: 6 versions + 10,000 accesses per month).

| Secret | Required? |
|---|---|
| `DATABASE_URL` | yes (session pooler + `?sslmode=require`) |
| `GEMINI_API_KEY` | yes |
| `GROQ_API_KEY` | recommended (fallback + Prompt Guard) |
| `METRICS_TOKEN` | yes (a long random string, protects `GET /metrics`) |
| `TURNSTILE_SECRET_KEY` | yes for `/lease` and `/career` (the REAL key, see 2.7; without it these two pages answer "not available") |
| `LANGFUSE_SECRET_KEY` | optional (also set `LANGFUSE_PUBLIC_KEY` as an env var) |
| `SMTP_PASSWORD` | optional (only with `EMAIL_PROVIDER=smtp`; a Gmail App Password) |
| `RESEND_API_KEY` | optional (only with `EMAIL_PROVIDER=resend`) |

Create the (empty) secrets, stored only in Seoul. Then paste each value into a hidden prompt, so it
never appears on screen, in the shell history or in a file:

```bash
for s in DATABASE_URL GEMINI_API_KEY GROQ_API_KEY METRICS_TOKEN; do
  gcloud secrets create $s --replication-policy=user-managed --locations=$REGION
done
read -rs V && printf '%s' "$V" | gcloud secrets versions add GEMINI_API_KEY --data-file=- ; unset V
# METRICS_TOKEN: generated straight into Secret Manager, never shown
openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add METRICS_TOKEN --data-file=-
```

### 2.3 Runtime service account (least privilege)

The service runs as its own account that can **only read these secrets**. No project roles.
(In this project the default compute account `513052725021-compute@…` got **Editor on the whole
project** automatically. Cloud Run would use it by default, so we never do.)

```bash
gcloud iam service-accounts create ai-workspace-api --display-name="AI Workspace API (Cloud Run runtime)"
for s in DATABASE_URL GEMINI_API_KEY GROQ_API_KEY METRICS_TOKEN; do
  gcloud secrets add-iam-policy-binding $s \
    --member=serviceAccount:ai-workspace-api@$PROJECT.iam.gserviceaccount.com \
    --role=roles/secretmanager.secretAccessor
done
```

### 2.4 Build the image (linux/amd64)

Cloud Run runs amd64; an Apple Silicon Mac builds arm64. So the image is built by **Cloud Build**
(amd64 machines) and pushed to Artifact Registry in Seoul (`api/cloudbuild.yaml`,
`api/.gcloudignore` keeps `.env` and tests out of the upload).

Builds run as their own account `ai-workspace-build`, not the default compute account. In new
projects that account gets **Editor** on the whole project; we removed that role. The build account
can only read the uploaded source, write logs and push to the one image repository. The source
bucket is in Seoul and deletes uploads after 7 days (`deploy/cloudbuild-bucket-lifecycle.json`).

```bash
BUILD_SA=ai-workspace-build@$PROJECT.iam.gserviceaccount.com
gcloud iam service-accounts create ai-workspace-build --display-name="AI Workspace image builds"
gcloud storage buckets create gs://${PROJECT}_cloudbuild --location=$REGION --uniform-bucket-level-access
gcloud storage buckets update gs://${PROJECT}_cloudbuild --lifecycle-file=deploy/cloudbuild-bucket-lifecycle.json
gcloud storage buckets add-iam-policy-binding gs://${PROJECT}_cloudbuild --member=serviceAccount:$BUILD_SA --role=roles/storage.objectViewer
gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$BUILD_SA --role=roles/logging.logWriter --condition=None
gcloud artifacts repositories add-iam-policy-binding ai-workspace --location=$REGION \
  --member=serviceAccount:$BUILD_SA --role=roles/artifactregistry.writer
gcloud projects remove-iam-policy-binding $PROJECT \
  --member=serviceAccount:<project-number>-compute@developer.gserviceaccount.com --role=roles/editor

# Each build (tag = commit + time, so an uncommitted working tree gets its own tag):
gcloud builds submit api --config api/cloudbuild.yaml \
  --service-account=projects/$PROJECT/serviceAccounts/$BUILD_SA \
  --substitutions=_TAG=$(git rev-parse --short HEAD)-$(date +%Y%m%d%H%M)
```

### 2.5 Deploy

Fill in `deploy/cloudrun-env.yaml` first (URLs, publishable key: no secrets in it). Before the
first deploy the Cloud Run URL is predictable: `https://ai-workspace-api-513052725021.asia-northeast3.run.app`.

```bash
TAG=$(git rev-parse --short HEAD)
gcloud run deploy ai-workspace-api \
  --image=$REGION-docker.pkg.dev/$PROJECT/ai-workspace/api:$TAG \
  --region=$REGION \
  --service-account=ai-workspace-api@$PROJECT.iam.gserviceaccount.com \
  --execution-environment=gen2 \
  --cpu=1 --memory=2Gi --no-cpu-throttling \
  --min-instances=0 --max-instances=1 --concurrency=20 --timeout=300 \
  --startup-probe=httpGet.path=/health,initialDelaySeconds=0,periodSeconds=3,timeoutSeconds=2,failureThreshold=40 \
  --env-vars-file=deploy/cloudrun-env.yaml \
  --set-secrets=DATABASE_URL=DATABASE_URL:latest,GEMINI_API_KEY=GEMINI_API_KEY:latest,GROQ_API_KEY=GROQ_API_KEY:latest,METRICS_TOKEN=METRICS_TOKEN:latest \
  --allow-unauthenticated
```

| Setting | Why |
|---|---|
| `--no-cpu-throttling` | instance-based billing: background document processing keeps its CPU |
| `--cpu=1 --memory=2Gi` | ~0.55 GB at startup + one parser child (≤ 1 GB) |
| `--min-instances=0` | scale to zero: $0 when nobody uses it (cost: cold starts) |
| `--max-instances=1` | cost cap; also the in-memory caches stay consistent |
| `--concurrency=20` | one uvicorn process; LLM calls are I/O-bound, SSE streams stay open |
| `--timeout=300` | an SSE answer / agent run can stream for minutes |
| `--startup-probe` on `/health` | traffic only after Kiwi and the pools are loaded (`/health` answers after startup). Up to 120 s |
| `--execution-environment=gen2` | full Linux: the parser's child processes, `RLIMIT_AS` and `/proc` memory checks |
| `--set-secrets` | secrets from Secret Manager as env vars, read by the runtime service account |
| `--allow-unauthenticated` | the API is public; the app itself checks the Supabase JWT on every private route |

The filled-in env file is `deploy/cloudrun-env.local.yaml` (git-ignored: it holds the live
project's URLs and publishable key; `deploy/cloudrun-env.yaml` stays the template).

The Docker image already sets `ENVIRONMENT=production`, `LLM_MODE=real` and `EMAIL_PROVIDER=demo`.

**Measured on the first deploy (2026-12-13, revision 00001):**

| | |
|---|---|
| Image (compressed, amd64) | 329 MB, Cloud Build ~2 min |
| Cold start: instance start → process running | 8.6 s (image pull + container start) |
| Application startup (Kiwi, pools, checkpointer setup) | 2.5 s |
| **Cold start total, instance start → ready** | **≈ 12 s** |
| Memory after startup | **491 MiB** (24 % of 2 GiB; Step 14 without `KIWI_LOAD_MULTI_DICT=false`: ~690 MB) |
| Spoofed `X-Forwarded-For` | ignored: 10 checks with 10 fake addresses → the 11th got 429 |

Live URLs: `https://ai-workspace-api-513052725021.asia-northeast3.run.app` and
`https://ai-workspace-api-g2gr6le6la-du.a.run.app` (both are in `ALLOWED_HOSTS`).
After the first deploy, put **both** URL forms into `ALLOWED_HOSTS`
(`gcloud run services describe ai-workspace-api --region=$REGION --format='value(status.urls)'`).

### 2.6 Email (Gmail SMTP)

Two systems send mail, each with its own settings but the same Gmail account and App Password:

| Who | What | Where it is configured |
|---|---|---|
| Supabase Auth | "confirm your email" | Dashboard → Authentication → Emails → SMTP Settings |
| Our API | employee keys, approved agent emails, optional failure alerts | Cloud Run env + Secret Manager |

```bash
gcloud secrets create SMTP_PASSWORD --replication-policy=user-managed --locations=$REGION
# paste the 16-letter App Password (hidden); the spaces Google shows are removed
read -rs V && printf '%s' "$V" | tr -d '[:space:]' | gcloud secrets versions add SMTP_PASSWORD --data-file=- ; unset V
gcloud secrets add-iam-policy-binding SMTP_PASSWORD \
  --member=serviceAccount:ai-workspace-api@$PROJECT.iam.gserviceaccount.com \
  --role=roles/secretmanager.secretAccessor
```

Then, **together with an image that knows `smtp`** (an older one refuses to start):

```bash
gcloud run services update ai-workspace-api --region=$REGION --image=<new image> \
  --update-env-vars="^|^EMAIL_PROVIDER=smtp|SMTP_HOST=smtp.gmail.com|SMTP_PORT=587|SMTP_USERNAME=<you>@gmail.com|EMAIL_FROM=AI Workspace <<you>@gmail.com>" \
  --update-secrets=SMTP_PASSWORD=SMTP_PASSWORD:latest
```

Gmail allows about 500 recipients a day, and the sender is always your Gmail address. The password
is only sent after TLS is up with a checked certificate; it is never logged, nor are mail bodies.

### 2.7 Turnstile keys (bot check of the public pages `/lease` and `/career`)

Two pairs of keys. A pair always belongs together: a real secret refuses the token of a testing
site key, and a testing secret refuses real tokens.

| | Site key (public), `NEXT_PUBLIC_TURNSTILE_SITE_KEY` | Secret key, `TURNSTILE_SECRET_KEY` |
|---|---|---|
| **Local development** | `web/.env.local`: `1x00000000000000000000AA` | `api/.env`: `1x0000000000000000000000000000000AA` |
| **Production** | Vercel, environment **Production**: the real key (`0x...`) | Secret Manager: the real key (`0x...`) |
| **CI and E2E tests** | empty (a stub, no network) | not needed (`LLM_MODE=fake`) |

The local keys are Cloudflare's official
[testing keys](https://developers.cloudflare.com/turnstile/troubleshooting/testing/) ("always passes").
They work on every domain, so the real widget (Cloudflare dashboard → Turnstile → Hostname Management)
lists only the production domain: no `localhost`.

With a testing secret every bot would pass, and because the same secret signs the lease reports,
anybody could forge one. So the API **refuses to start** with it when `ENVIRONMENT=production`.

```bash
gcloud secrets create TURNSTILE_SECRET_KEY --replication-policy=user-managed --locations=$REGION
read -rs V && printf '%s' "$V" | tr -d '[:space:]' | gcloud secrets versions add TURNSTILE_SECRET_KEY --data-file=- ; unset V
gcloud secrets add-iam-policy-binding TURNSTILE_SECRET_KEY \
  --member=serviceAccount:ai-workspace-api@$PROJECT.iam.gserviceaccount.com \
  --role=roles/secretmanager.secretAccessor
gcloud run services update ai-workspace-api --region=$REGION \
  --update-secrets=TURNSTILE_SECRET_KEY=TURNSTILE_SECRET_KEY:latest
```

The site key is baked into the page at build time: after changing it in Vercel, redeploy the web app.

### Production settings (what the API checks at startup)

The API **refuses to start** with an unsafe production config: http URLs, a local database,
the transaction pooler (6543), no `sslmode=require`, `*` in CORS or hosts, DEBUG, Mailpit, fake LLM
mode, a missing Gemini key, a Turnstile testing key, `resend` without a key. Read the Cloud Run log if a revision fails.

| | Production |
|---|---|
| `/docs`, `/redoc`, `/openapi.json` | off (404) |
| `/dev/*` | not mounted (only with `ENVIRONMENT=local`) |
| CORS | exactly the Vercel origin(s) |
| Host check | only the Cloud Run host names; `GET /health` is exempt so the platform's probe works with any Host header (it returns only "ok") |
| Client IP (per-IP rate limits) | `FORWARDED_IP_HOPS=1`: the LAST `X-Forwarded-For` entry, which Cloud Run's front end appends. The first entry is written by the client and could be faked |
| Email | `demo` sends nothing (approved emails are shown in the app; employee keys are shown to the admin instead of emailed). `smtp` = real mail through Gmail, see 2.6. `resend` once `RESEND_API_KEY` and a verified sender domain exist |
| Langfuse | optional; no keys = tracing off |

---

## 3. Vercel (web)

1. Add New → Project → import the GitHub repo. **Root Directory: `web`**, framework Next.js
   (auto), Node.js 22. Settings → Functions → region **icn1 (Seoul)**.
2. Environment variables, for **Production and Preview**. All are public (`NEXT_PUBLIC_` = sent to
   the browser); never put a secret here:

   | Variable | Value |
   |---|---|
   | `NEXT_PUBLIC_API_URL` | the Cloud Run URL |
   | `NEXT_PUBLIC_SUPABASE_URL` | `https://<ref>.supabase.co` |
   | `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_...` |
   | `NEXT_PUBLIC_TURNSTILE_SITE_KEY` | the real site key (`0x...`), environment Production only, see 2.7 |
   | `NEXT_PUBLIC_APP_ENV` | `production` (HSTS + `upgrade-insecure-requests`, and the build checks the two URLs) |

   They are baked in at **build time**, also into the CSP header (`connect-src` and `frame-src`
   name exactly the API and Supabase origins). A production build without https URLs fails on purpose.
3. After the first deploy: put the real Vercel domain into the API's `APP_URL` and `CORS_ORIGINS`
   (`deploy/cloudrun-env.yaml`, then `gcloud run services update ai-workspace-api --region=$REGION --env-vars-file=deploy/cloudrun-env.yaml`)
   and into Supabase's Site URL / Redirect URLs.
   Preview deployments have other domains: they load, but API calls are refused by CORS (on purpose).

---

## 4. Redeploy, roll back

- **Web**: Vercel deploys every push to `main` by itself. Roll back: Deployments → an older one →
  "Promote to Production".
- **API, by hand**: build (2.4) with the new commit as tag, then
  `gcloud run services update ai-workspace-api --region=$REGION --image=<new image>`.
  It keeps every other setting. Only changes to the env file need `--env-vars-file` again.
- **API roll back** (seconds, no build): send traffic to the previous revision:
  ```bash
  gcloud run revisions list --service=ai-workspace-api --region=$REGION
  gcloud run services update-traffic ai-workspace-api --region=$REGION --to-revisions=<previous-revision>=100
  ```
  The cleanup policy keeps the last 2 images, so the previous revision's image still exists.
  (Next deploy: `--to-latest` sends traffic to new revisions again.)
- **Database**: migrations are not rolled back automatically. Write a new migration that undoes
  the change, test it with `supabase db reset` locally, then `supabase db push`.
- **CD**: `.github/workflows/deploy.yml` does migrate → build amd64 → push → update the service →
  check `/health` + `/ready`. It is manual-only and off until `DEPLOY_ENABLED=true`. It needs a
  Workload Identity pool trusting this repository and a deployer service account
  (`roles/run.developer`, `roles/artifactregistry.writer` on the repo, `roles/iam.serviceAccountUser`
  on the runtime account). Variables and secrets are listed at the top of the file.

---

## 5. Post-deploy checks

```bash
API=https://ai-workspace-api-513052725021.asia-northeast3.run.app
curl -s $API/health ; curl -s $API/ready             # ready: database, storage, llm all "ok"
curl -s -o /dev/null -w "%{http_code}\n" $API/docs   # 404
curl -s -o /dev/null -w "%{http_code}\n" $API/metrics  # 401/403 without X-Metrics-Token
curl -sI https://<vercel-domain>/login | grep -iE "content-security-policy|strict-transport|x-frame|x-content-type|referrer-policy|permissions-policy"
```

Database, read-only (`supabase db` or the SQL editor):

```sql
select relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
 where n.nspname = 'public' and c.relkind = 'r' and not c.relrowsecurity;   -- expect no rows
select id, public from storage.buckets;                                       -- documents | false, meetings | false
```

Smoke test by hand: register a test company → add a member (the key arrives by email) → sign up as the employee through the invite link in a private
window (confirm the mail) → upload the 취업규칙 fixture → Ready → ask in Korean and in English →
citation opens the document → translate the document → admin dashboard shows the calls → delete
the test company (Teams → Danger zone) so production starts clean.

---

## 6. Keep-alive, cost and limits

- **Supabase pause**: free projects pause after ~1 week with too little database activity.
  `.github/workflows/keep-alive.yml` calls `/ready` (runs `select 1`) once a day. It needs the
  repository variable `API_PUBLIC_URL`. GitHub turns off scheduled workflows in a repository
  without activity for 60 days.
- **Expected monthly cost at portfolio traffic: $0.**
  - Cloud Run: each visit keeps the instance up to ~15 minutes. Free tier ≈ 60 instance-hours/month
    at 1 vCPU + 2 GiB; the daily keep-alive uses ~1-8 hours of that. Seoul is a Tier 2 region.
  - Secret Manager: ≤ 6 secret versions (free). Cloud Build: within its free build minutes.
  - Artifact Registry: the first 0.5 GB per month is free; two images (~0.6 GB) may cost a few cents.
  - Vercel Hobby and Supabase Free: $0.
  - Guards: `--max-instances=1` and the budget alert in Billing.
- **Meetings**: recordings are uploaded from the browser straight to Supabase Storage (signed upload
  URL), because Cloud Run refuses request bodies above 32 MB. Jobs are kept in the database: if the
  instance stops in the middle (scale to zero, new revision), the next instance continues with the
  first unfinished piece. With `--min-instances=0` that is when the next request wakes the service.
- **Known limits**: cold start after idle (see the measured time in the deploy report); 2 auth
  emails/hour with the built-in Supabase mailer, and only to team members (custom SMTP: see 2.6); Gemini/Groq free-tier daily quotas (the admin
  dashboard warns at 90 %); one instance = one parser at a time; Supabase Free: 500 MB database,
  1 GB storage.
