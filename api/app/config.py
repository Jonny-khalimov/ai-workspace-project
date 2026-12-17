import re
from functools import lru_cache
from typing import Annotated, Any, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# A list setting written as "a, b, c" in .env. `NoDecode` stops pydantic-settings
# from trying to parse the value as JSON, so our validator below sees the raw string.
type CommaList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    """App settings, loaded from environment variables or the `.env` file."""

    # hide_input_in_errors: a startup error would otherwise print a piece of the values (keys!) into the log.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True)

    app_name: str = "ai-workspace-api"
    environment: str = "local"
    cors_origins: list[str] = ["http://localhost:3000"]

    # Supabase (local stack by default)
    supabase_url: str = "http://127.0.0.1:54321"
    # Public key (safe to expose). Sent as `apikey` to Supabase Storage (the user's token
    # carries the identity) and used by integration tests to sign up users.
    supabase_publishable_key: str = ""
    database_url: str = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
    # Connections per pool. Production uses Supabase's SESSION pooler, which keeps one server
    # connection per client connection, with a pool size of 15 on the free plan (shared with
    # `supabase db push` and the dashboard). Main pool + checkpointer pool must stay well below it.
    db_pool_max_size: int = 10
    checkpoint_pool_max_size: int = 5
    # Supabase puts "authenticated" in the `aud` claim of logged-in users' tokens.
    jwt_audience: str = "authenticated"

    # --- Documents (Step 4) ---
    documents_bucket: str = "documents"
    max_upload_mb: int = 20

    # --- Chunking (Step 5). Characters, not tokens: Korean chars-per-token differs by model. ---
    chunk_target_chars: int = 600
    chunk_max_chars: int = 1000
    chunk_min_chars: int = 150
    chunk_overlap_sentences: int = 1
    # false = one 제N조 per chunk (precise citations); true = merge tiny neighbouring articles.
    chunk_merge_small_articles: bool = False

    # --- LLM mode (Step 14) ---
    # real = Gemini / Groq / OpenRouter with the keys below. fake = the deterministic offline
    # FakeProvider for every task (CI, E2E tests, offline development; needs no keys).
    # Refused when ENVIRONMENT=production.
    llm_mode: Literal["real", "fake"] = "real"

    # --- LLM providers. A provider is enabled only when its key is set. ---
    # SecretStr hides the value in repr/logs: printing settings shows '**********'.
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Comma-separated model IDs. Order = priority (first is tried first).
    gemini_model: CommaList = []
    groq_model: CommaList = []
    openrouter_model: CommaList = []
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768

    # Fail fast and fall back: we have several models, so waiting on a slow one is worse.
    llm_timeout_s: float = 30.0  # per model call (generate / json / embed batch)
    llm_stream_first_token_timeout_s: float = 15.0  # stream: give up on a model with no first token
    llm_request_deadline_s: float = 60.0  # total time budget for one gateway request
    llm_max_attempts: int = 2  # per model: 1 try + 1 short retry (429/5xx only, never timeouts)

    # --- Search (Step 7) ---
    # Reciprocal Rank Fusion: score = sum(weight / (rrf_k + rank)) over the keyword and vector lists.
    search_keyword_weight: float = 1.0
    search_vector_weight: float = 1.0
    search_rrf_k: int = 60
    search_candidates_per_retriever: int = 20  # top N from keyword AND from vector search
    search_rerank_candidates: int = 15  # fused candidates sent to the reranker
    search_max_chunks_per_doc: int = 3  # diversity: soft cap per document in the final list
    # Added to the RRF score of chunks under the exact 제N조 the query names. Bigger than any
    # possible RRF score (2 lists: 2/61 ≈ 0.033), so the named article always comes first.
    search_article_boost: float = 0.05
    search_relevance_threshold: float = 4.0  # best rerank score (0-10) below this = "not in the documents"
    # Rewriting is skipped (to save quota) when there is no chat history AND the query either
    # names an article (제N조) or is at least this many characters long (already specific).
    search_specific_query_chars: int = 40
    search_rewrite_timeout_s: float = 8.0
    search_rerank_timeout_s: float = 20.0
    search_rerank_snippet_chars: int = 300  # per candidate: heading path + start of content
    search_cache_size: int = 512  # LRU entries for rewrites and for query embeddings
    search_rate_limit_per_minute: int = 20  # POST /search, per user

    # --- Answers + chat (Step 8) ---
    answer_top_k: int = 5  # numbered sources given to the answer model
    answer_max_tokens: int = 1024  # max answer length (also reserved in the token budget)
    answer_temperature: float = 0.2
    # The prompt + max answer tokens must fit the SMALLEST model in the "answer" chain
    # (Groq: 8K tokens per minute). Our token estimate is rough, so use only 80% of it.
    answer_budget_ratio: float = 0.8
    answer_min_source_chars: int = 300  # sources are shortened down to this before any is dropped
    chat_history_turns: int = 4  # last N question+answer pairs sent with a new question
    chat_history_message_chars: int = 600  # each history message is cut to this length
    chat_rate_limit_per_minute: int = 10  # POST /chat, per user
    related_sources_count: int = 3  # "not found" answers show this many closest passages
    # After the first answer of a new conversation, ask the "fast" model chain for a short
    # title (one small LLM call). false = the trimmed first question is the title.
    chat_auto_title: bool = False

    # --- Documents UI + teams (Step 9) ---
    signed_url_ttl_s: int = 300  # Storage signed URLs (PDF preview, download) expire after 5 minutes
    documents_page_size_max: int = 100
    app_url: str = "http://localhost:3000"  # frontend base URL, used to build the employee sign-up link

    # --- Employee keys (Feature 1: worker sign-up) ---
    worker_key_ttl_days: int = 7  # the database refuses more than 7
    worker_key_check_rate_limit_per_minute: int = 10  # public pre-check, per client IP
    worker_key_prefix_rate_limit_per_hour: int = 20  # pre-checks per key prefix (all IPs together)

    invite_lookup_rate_limit_per_minute: int = 20  # public: company name of an invite link, per client IP

    # --- Activity notifications for admins ---
    auth_report_rate_limit_per_minute: int = 10  # public: "login/sign-up failed" reports, per client IP
    logout_report_rate_limit_per_minute: int = 10  # per user
    # Failed sign-ups/logins stored per organization and hour: a stranger who knows a member's
    # email or an invite link can't flood the admins' list.
    activity_failures_per_org_per_hour: int = 60
    failed_signup_emails_per_hour: int = 3  # optional admin email (off by default), per organization
    activity_retention_days: int = 90

    # --- Agent (Step 10) ---
    agent_max_steps: int = 6  # model decisions per run (each may call tools); then a friendly stop
    agent_deadline_s: float = 120.0  # working time per run segment (waiting for approval does not count)
    agent_temperature: float = 0.2
    agent_max_tokens: int = 2048  # per agent model turn
    agent_tool_result_chars: int = 6000  # a tool result is cut to this before the model sees it
    agent_history_turns: int = 3  # earlier question+answer pairs given to the agent
    agent_action_ttl_minutes: int = 30  # a pending email/calendar approval expires after this
    agent_max_recipients: int = 5
    router_llm_timeout_s: float = 6.0  # "unclear" messages: the fast model decides, else "qa"
    # Map-reduce summaries: chunks are grouped into map batches of at most this many tokens
    # (fits Groq's 8K tokens-per-minute with room for the output).
    summary_batch_tokens: int = 2500
    summary_max_chunks: int = 80  # bigger documents are summarized section by section (and say so)
    summary_max_tokens: int = 1200  # output per map / reduce call

    # --- Email (Step 10) ---
    # "mailpit": SMTP to the local Supabase Mailpit (nothing leaves the machine; UI on :54324).
    # "resend": the Resend HTTP API (needs RESEND_API_KEY and a verified EMAIL_FROM domain).
    # "smtp": a real mail server over TLS with a login (production: Gmail + App Password).
    # "demo": nothing is sent; the approved email is only shown in the app (production default
    # of the Docker image, so a public demo can never mail real people by accident).
    email_provider: Literal["mailpit", "smtp", "resend", "demo"] = "mailpit"
    email_from: str = "AI Workspace <noreply@ai-workspace.local>"
    smtp_host: str = "127.0.0.1"
    smtp_port: int = 54325  # supabase/config.jsonc: local_smtp.smtp_port
    smtp_username: str = ""  # EMAIL_PROVIDER=smtp only
    smtp_password: SecretStr | None = None  # Gmail: an App Password, never the account password
    mailpit_url: str = "http://127.0.0.1:54324"
    resend_api_key: SecretStr | None = None

    # --- Security (Step 11) ---
    debug: bool = False  # DEBUG log level; refused in production
    # Host header must be one of these (TrustedHostMiddleware). "testserver" = FastAPI's TestClient.
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "::1", "testserver"]
    # Which X-Forwarded-For entry is the real client IP, counted from the RIGHT (per-IP rate limits).
    # 0 = no proxy: use the TCP peer address. Behind ONE trusted proxy that appends the client IP
    # (Cloud Run's Google front end) use 1. Never the leftmost entry: the client writes that one.
    forwarded_ip_hops: int = 0
    max_request_body_kb: int = 256  # JSON bodies; uploads have their own limit (max_upload_mb)
    max_files_per_upload: int = 1
    # Rate limits (Postgres-backed, shared by all processes). Per user unless noted.
    chat_rate_limit_per_day: int = 200
    agent_runs_per_day: int = 30
    upload_rate_limit_per_hour: int = 30
    worker_key_create_rate_limit_per_hour: int = 20  # new keys per admin
    privacy_rate_limit_per_hour: int = 5  # account / organization deletion, retention runs
    # Input limits
    chat_message_max_chars: int = 2000
    search_history_max_messages: int = 20
    conversations_page_size_max: int = 100
    messages_page_size_max: int = 500
    # Prompt-injection guard: Llama Prompt Guard 2 on Groq (a classifier, never a chat model).
    groq_guard_model: CommaList = ["meta-llama/llama-prompt-guard-2-86m"]
    injection_guard_enabled: bool = True
    injection_threshold: float = 0.5  # score (0-1) at or above this = flagged
    injection_window_tokens: int = 400  # the model reads at most 512 tokens; leave a margin
    injection_scan_concurrency: int = 2
    injection_scan_max_wait_s: float = 65.0  # wait this long for the guard's per-minute limit
    # --- Meetings (Feature 3) ---
    meetings_bucket: str = "meetings"
    meeting_max_upload_mb: int = 50  # Supabase free plan: at most 50 MB per file
    meeting_job_url_days: int = 7  # how long an interrupted job can still fetch its recording
    meeting_max_minutes: int = 120  # = one model's free speech-to-text budget for a whole day
    meeting_audio_retention_days: int = 30  # then the audio is deleted; transcript and minutes stay
    # Speech-to-text on Groq (free tier); order = priority. Audio goes there in pieces.
    groq_stt_model: CommaList = ["whisper-large-v3", "whisper-large-v3-turbo"]
    # 600 s INCLUDING the overlap: exactly three pieces fit into Groq's 1,800 audio seconds per hour.
    stt_chunk_s: float = 600.0
    stt_overlap_s: float = 2.0
    stt_timeout_s: float = 120.0
    diarization_window_s: float = 3600.0  # audio per "who speaks?" call
    minutes_budget_ratio: float = 0.8  # share of the smallest "minutes" model limit one call may use
    ffmpeg_path: str = "ffmpeg"  # a program on the PATH, or a full path
    ffmpeg_timeout_s: float = 300.0
    meeting_worker_poll_s: float = 15.0  # how often the worker looks for due or interrupted jobs
    meeting_job_max_attempts: int = 3  # failures in a row; waiting for a free-tier limit is not a failure
    # File safety (all checked inside the isolated parser process)
    zip_max_uncompressed_mb: int = 200
    zip_max_entries: int = 3000
    zip_max_ratio: int = 100  # uncompressed / compressed; zip bombs reach 1000x and more
    pdf_max_pages: int = 500
    parse_timeout_s: float = 60.0
    parse_memory_mb: int = 1536
    parse_max_workers: int = 2  # parser processes at the same time
    # Privacy: delete conversations older than N days when an admin runs retention (None = off).
    conversation_retention_days: int | None = None

    # --- Korean analyzer (Kiwi) ---
    # Kiwi's multi-word dictionary (e.g. proper-noun phrases). Off saves ~150 MB of memory; our
    # search terms were identical without it (pinned by tests/retrieval/test_korean.py).
    kiwi_load_multi_dict: bool = False

    # --- Monitoring (Step 13) ---
    # llm_calls rows are queued in memory and written in batches: every N rows or T seconds.
    llm_usage_batch_size: int = 50
    llm_usage_flush_interval_s: float = 2.0
    # Daily quota counters (PostgreSQL) are re-read at most this often per model.
    llm_quota_cache_s: float = 3.0
    llm_calls_retention_days: int = 90  # POST /admin/retention/run deletes older llm_calls rows
    # GET /metrics (Prometheus): open with ENVIRONMENT=local, else only with this X-Metrics-Token header.
    metrics_token: SecretStr | None = None
    # Dashboard banners: a model at >= this share of its daily quota; an error rate above this in the last hour.
    dashboard_quota_warning_ratio: float = 0.9
    dashboard_error_rate_threshold: float = 0.2
    dashboard_error_rate_min_calls: int = 10  # fewer calls in the last hour = no error-rate banner
    dashboard_max_range_days: int = 90

    # --- Document translation (Feature 2) ---
    translation_budget_ratio: float = 0.8  # share of the smallest "translate" model limit one call may use
    translation_max_items_per_batch: int = 40
    translation_max_output_tokens: int = 3000  # reply tokens per call (long replies risk the call timeout)
    translation_daily_limit: int = 10  # NEW translations per user per day (cached ones don't count)
    translation_max_calls: int = 150  # refuse a document that would need more calls than this

    # --- Lease checker (Feature 4): the only public page that uses the LLM quota ---
    data_go_kr_service_key: SecretStr | None = None  # real sale prices (국토교통부 실거래가)
    juso_confm_key: SecretStr | None = None  # address search (juso.go.kr)
    turnstile_secret_key: SecretStr | None = None  # without it the real API refuses every analysis
    lease_analyses_per_day_ip: int = 3
    lease_analyses_per_day_user: int = 10  # logged-in users
    lease_analyses_per_day_total: int = 60  # everybody together: protects the free LLM quota
    lease_questions_per_day_ip: int = 20
    lease_questions_per_day_user: int = 40
    lease_questions_per_day_total: int = 200
    lease_checks_per_session: int = 10  # re-checks after editing a field
    lease_exports_per_hour_ip: int = 20
    lease_attempts_per_minute_ip: int = 10  # submits, also the ones that Turnstile refuses
    lease_max_contract_pages: int = 6
    lease_max_registry_pages: int = 10
    lease_max_image_mb: int = 4
    lease_max_total_mb: int = 14  # Gemini takes 20 MB per request, and base64 adds a third
    lease_max_image_megapixels: int = 25
    lease_session_hours: int = 3  # how long a report can be edited, asked about and downloaded
    lease_caution_ratio: float = 0.70  # 전세가율, and (채권최고액 + 보증금) / 매매가
    lease_high_ratio: float = 0.80
    lease_registry_max_age_days: int = 30
    lease_market_months: int = 12
    lease_market_cache_hours: int = 24

    # --- Career assistant (Feature 5): the public page /career and the HR tool /workspace/hiring ---
    # One analysis = 7 to 9 LLM calls of the shared free quota (500 per day and model).
    career_analyses_per_day_ip: int = 3
    career_analyses_per_day_user: int = 10  # logged-in users
    career_analyses_per_day_total: int = 40  # everybody together
    career_questions_per_day_ip: int = 20
    career_questions_per_day_user: int = 40
    career_questions_per_day_total: int = 200
    career_exports_per_hour_ip: int = 20
    career_attempts_per_minute_ip: int = 10  # submits, also the ones that Turnstile refuses
    career_session_hours: int = 3  # how long a report can be asked about and downloaded
    career_max_file_mb: int = 8
    career_max_total_mb: int = 18
    career_max_posting_images: int = 4
    career_max_text_chars: int = 12_000  # a pasted posting or 자기소개서
    # The match score: shares of the total. A part that the posting does not ask for is left out.
    career_weight_required: float = Field(default=0.55, ge=0, le=1)
    career_weight_preferred: float = Field(default=0.20, ge=0, le=1)
    career_weight_experience: float = Field(default=0.15, ge=0, le=1)
    career_weight_education: float = Field(default=0.10, ge=0, le=1)
    career_listed_only_score: float = Field(default=0.6, ge=0, le=1)  # a skill that is only in the list of skills
    # Portfolio review
    github_token: SecretStr | None = None  # optional: 5000 instead of 60 GitHub requests per hour
    portfolio_max_links: int = 5
    portfolio_max_repos: int = 3
    portfolio_max_sites: int = 2
    portfolio_max_site_pages: int = 3
    portfolio_max_pdf_pages: int = 8
    portfolio_fetch_timeout_s: float = 8.0
    portfolio_fetch_max_kb: int = 500
    # HR tool
    hiring_max_resumes_per_upload: int = 10
    hiring_uploads_per_hour: int = 100  # resumes per user
    hiring_worker_poll_s: float = 3.0
    hiring_job_max_attempts: int = 3
    hiring_job_stale_s: int = 600
    # Days after an opening is closed until its applicants are deleted. 채용절차법 시행령 제4조: the period in
    # which applicants may ask for their documents must be between 14 and 180 days.
    hiring_retention_days: int = Field(default=180, ge=14, le=180)

    # --- Semantic answer cache (Step 8) ---
    semantic_cache_enabled: bool = True
    semantic_cache_threshold: float = 0.95  # cosine similarity of the standalone-query embeddings
    semantic_cache_ttl_days: float = 7.0

    # --- Langfuse tracing (optional; no keys = no-op) ---
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str | None = Field(
        default=None, validation_alias=AliasChoices("LANGFUSE_HOST", "LANGFUSE_BASE_URL")
    )

    @field_validator("gemini_model", "groq_model", "openrouter_model", "groq_guard_model", "groq_stt_model",
                     mode="before")
    @classmethod
    def split_comma_list(cls, value: Any) -> Any:
        """Accept "a, b,c" (and still accept a real list)."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator(
        "gemini_api_key", "groq_api_key", "openrouter_api_key",
        "langfuse_public_key", "langfuse_secret_key", "resend_api_key", "smtp_password", "metrics_token",
        "data_go_kr_service_key", "juso_confm_key", "turnstile_secret_key", "github_token",
        mode="before",
    )
    @classmethod
    def empty_key_is_none(cls, value: Any) -> Any:
        """`GROQ_API_KEY=` (empty) means "not configured"."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("conversation_retention_days", mode="before")
    @classmethod
    def empty_is_off(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def production_checks(self) -> "Settings":
        """ENVIRONMENT=production: refuse to start with missing secrets or unsafe options.
        Failing at startup is much better than finding out from an incident."""
        if not self.is_production:
            return self
        problems = production_problems(self)
        if problems:
            raise ValueError("Unsafe production configuration:\n- " + "\n- ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def jwt_issuer(self) -> str:
        return f"{self.supabase_url}/auth/v1"

    @property
    def jwks_url(self) -> str:
        """Public keys Supabase Auth uses to sign tokens (asymmetric, ES256)."""
        return f"{self.supabase_url}/auth/v1/.well-known/jwks.json"


# Cloudflare's public testing secrets (1x… always passes, 2x… always fails, 3x… "already spent").
# https://developers.cloudflare.com/turnstile/troubleshooting/testing/ Real secrets start with 0x.
_TURNSTILE_TESTING_SECRET = re.compile(r"\s*[1-9]x0{10}")


def production_problems(s: Settings) -> list[str]:
    problems: list[str] = []
    if s.llm_mode == "fake":
        problems.append("LLM_MODE=fake is for CI and tests only (answers would be fake)")
    if not s.supabase_publishable_key:
        problems.append("SUPABASE_PUBLISHABLE_KEY is missing")
    if "postgres:postgres@" in s.database_url or "127.0.0.1" in s.database_url or "localhost" in s.database_url:
        problems.append("DATABASE_URL still points at the local development database")
    if not s.supabase_url.startswith("https://"):
        problems.append("SUPABASE_URL must use https")
    if not s.app_url.startswith("https://"):
        problems.append("APP_URL must use https")
    if not s.gemini_api_key:
        problems.append("GEMINI_API_KEY is missing (embeddings need it)")
    if "*" in s.cors_origins:
        problems.append("CORS_ORIGINS must not contain '*'")
    if any(not o.startswith("https://") for o in s.cors_origins):
        problems.append("every CORS origin must use https")
    if "*" in s.allowed_hosts or not s.allowed_hosts:
        problems.append("ALLOWED_HOSTS must list the real host names (no '*')")
    if s.debug:
        problems.append("DEBUG must be false")
    if ":6543" in s.database_url:
        problems.append("DATABASE_URL uses the transaction pooler (port 6543); use the session pooler (5432)")
    if "sslmode=require" not in s.database_url and "sslmode=verify-full" not in s.database_url:
        problems.append("DATABASE_URL must end with ?sslmode=require (encrypted connection)")
    if s.turnstile_secret_key and _TURNSTILE_TESTING_SECRET.match(s.turnstile_secret_key.get_secret_value()):
        # It accepts every bot, and it is public: anybody could also sign a lease report with it.
        problems.append("TURNSTILE_SECRET_KEY is a Cloudflare testing key (local development only)")
    if s.email_provider == "mailpit":
        problems.append("EMAIL_PROVIDER=mailpit is for local development only")
    if s.email_provider == "resend" and not s.resend_api_key:
        problems.append("RESEND_API_KEY is missing")
    if s.email_provider == "smtp":
        if not s.smtp_username or not s.smtp_password:
            problems.append("EMAIL_PROVIDER=smtp needs SMTP_USERNAME and SMTP_PASSWORD")
        if s.smtp_host in ("127.0.0.1", "localhost"):
            problems.append("SMTP_HOST still points at the local machine")
    return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()
