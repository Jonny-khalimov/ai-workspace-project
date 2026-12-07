from functools import lru_cache
from typing import Annotated, Any

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# A list setting written as "a, b, c" in .env. `NoDecode` stops pydantic-settings
# from trying to parse the value as JSON, so our validator below sees the raw string.
type CommaList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    """App settings, loaded from environment variables or the `.env` file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "ai-workspace-api"
    environment: str = "local"
    cors_origins: list[str] = ["http://localhost:3000"]

    # Supabase (local stack by default)
    supabase_url: str = "http://127.0.0.1:54321"
    # Public key (safe to expose). Sent as `apikey` to Supabase Storage (the user's token
    # carries the identity) and used by integration tests to sign up users.
    supabase_publishable_key: str = ""
    database_url: str = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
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

    # --- Langfuse tracing (optional; no keys = no-op) ---
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str | None = Field(
        default=None, validation_alias=AliasChoices("LANGFUSE_HOST", "LANGFUSE_BASE_URL")
    )

    @field_validator("gemini_model", "groq_model", "openrouter_model", mode="before")
    @classmethod
    def split_comma_list(cls, value: Any) -> Any:
        """Accept "a, b,c" (and still accept a real list)."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator(
        "gemini_api_key", "groq_api_key", "openrouter_api_key",
        "langfuse_public_key", "langfuse_secret_key",
        mode="before",
    )
    @classmethod
    def empty_key_is_none(cls, value: Any) -> Any:
        """`GROQ_API_KEY=` (empty) means "not configured"."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def jwt_issuer(self) -> str:
        return f"{self.supabase_url}/auth/v1"

    @property
    def jwks_url(self) -> str:
        """Public keys Supabase Auth uses to sign tokens (asymmetric, ES256)."""
        return f"{self.supabase_url}/auth/v1/.well-known/jwks.json"


@lru_cache
def get_settings() -> Settings:
    return Settings()
