from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Reads the single project-root .env (see .env.example). Real environment variables win."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_url: str = "postgresql+psycopg://agri:agri_dev_pw@localhost:5432/agriconnect"
    google_oauth_client_id: str = ""
    allowed_origins: str = "http://localhost:8000,http://localhost:5173"
    cookie_secure: bool = False
    session_days: int = 7
    data_gov_in_api_key: str = ""
    nass_api_key: str = ""
    mars_api_key: str = ""
    # While the app runs, re-fetch each configured price source when its data is older than this many hours. 0 turns it off.
    price_refresh_hours: int = 6
    # data.gov.in resource id of the Agmarknet daily price dataset; confirm with `ingest probe`.
    agmarknet_resource_id: str = "9ef84268-d588-465a-a308-a864a43d0070"

    # Assistant (phase 1). Without a key the chat endpoints answer 503 "not configured".
    tavily_api_key: str = ""  # web search through MCP (mcp_client.py); optional
    # Optional tracing (https://langfuse.com). With both keys set, every assistant turn is recorded step by step.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"
    openai_api_key: str = ""
    assistant_model: str = "gpt-6.2-sol"        # composer: writes the answer
    assistant_fast_model: str = "gpt-5.4-mini"  # gatekeeper and tool agents: cheap, good at picking tools
    assistant_daily_limit: int = 60  # messages per user per day

    @field_validator("database_url")
    @classmethod
    def use_psycopg3_driver(cls, v: str) -> str:
        """Accept plain postgresql:// or postgres:// URLs; this project uses the psycopg (v3) driver."""
        for plain in ("postgresql://", "postgres://"):
            if v.startswith(plain):
                return "postgresql+psycopg://" + v[len(plain):]
        return v

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def assistant_configured(self) -> bool:
        v = self.openai_api_key.strip()
        return bool(v) and not v.startswith("your-")

    @property
    def google_configured(self) -> bool:
        v = self.google_oauth_client_id.strip()
        return bool(v) and not v.startswith("your-")


settings = Settings()
