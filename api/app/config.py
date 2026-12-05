from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """App settings, loaded from environment variables or the `.env` file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    app_name: str = "ai-workspace-api"
    environment: str = "local"
    cors_origins: list[str] = ["http://localhost:3000"]

    # Supabase (local stack by default)
    supabase_url: str = "http://127.0.0.1:54321"
    # Public key (safe to expose). Used by integration tests to sign up users.
    supabase_publishable_key: str = ""
    database_url: str = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
    # Supabase puts "authenticated" in the `aud` claim of logged-in users' tokens.
    jwt_audience: str = "authenticated"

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
