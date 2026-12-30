"""Settings, read from environment variables (or a .env file)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "TaxiFlow"
    region: str = "Västernorrland"

    # PostgreSQL in Docker and in production. SQLite works for a quick local start.
    database_url: str = "sqlite:///./taxiflow.db"

    # Used to sign login tokens. MUST be set to a long random value in production.
    secret_key: str = "change-me-in-production"   # see DEFAULT_SECRET below
    access_token_minutes: int = 8 * 60          # one working shift

    production: bool = False

    # Shown on receipts (invented demo company – change for real use)
    company_name: str = "TaxiFlow Demo AB"
    company_org_nr: str = "559000-0000"

    # Automatic dispatch when the database has no saved choice yet (traffic control can switch it)
    auto_dispatch: bool = True

    # Route distance/time for quotes: "estimate" (offline) or "osrm" (real roads)
    router: str = "estimate"
    osrm_url: str = "https://router.project-osrm.org"

    bcrypt_rounds: int = 12          # tests use fewer rounds to run faster


DEFAULT_SECRET = "change-me-in-production"


def check_production_settings(settings: "Settings") -> None:
    """Refuse to start in production with unsafe settings."""
    if settings.production and (settings.secret_key == DEFAULT_SECRET or len(settings.secret_key) < 32):
        raise RuntimeError("Set SECRET_KEY to a random value of at least 32 characters before running in production.")


@lru_cache
def get_settings() -> Settings:
    return Settings()
