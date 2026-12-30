import os
from dotenv import load_dotenv

load_dotenv()


def _parse_origins(raw: str) -> list[str]:
    return [s.strip() for s in (raw or "").split(",") if s.strip()]


class Settings:
    def __init__(self) -> None:
        self.port: int = int(os.getenv("PORT", "3000"))
        self.env: str = os.getenv("NODE_ENV", os.getenv("APP_ENV", "development"))
        self.supabase_url: str = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
        self.supabase_service_key: str = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
        self.allowed_origins: list[str] = _parse_origins(
            os.getenv("ALLOWED_ORIGINS", "http://localhost:5173")
        )
        self.cache_flush_secret: str = os.getenv("CACHE_FLUSH_SECRET", "").strip()
        self.admin_trigger_key: str = os.getenv("ADMIN_TRIGGER_KEY", "").strip()
        self.gas_webapp_url: str = os.getenv("GAS_WEBAPP_URL", "").strip()
        self.gas_trigger_secret: str = os.getenv("GAS_TRIGGER_SECRET", "").strip()
        self.cache_ttl_seconds: int = int(os.getenv("CACHE_TTL_SECONDS", "21600"))
        self.cache_max_entries: int = int(os.getenv("CACHE_MAX_ENTRIES", "300"))
        self.run_check_interval_sec: float = (
            float(os.getenv("RUN_CHECK_INTERVAL_MS", "300000")) / 1000.0
        )

    def assert_required(self) -> None:
        missing = []
        if not self.supabase_url:
            missing.append("SUPABASE_URL")
        if not self.supabase_service_key:
            missing.append("SUPABASE_SERVICE_KEY")
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")


settings = Settings()
