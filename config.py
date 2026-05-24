from pathlib import Path
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    database_url: str = f"sqlite:///{(BASE_DIR / 'noskipai.db').as_posix()}"
    jwt_secret: str = "change-this-in-production-please"
    jwt_algorithm: str = "HS256"
    jwt_expire_days: int = 7
    internal_api_token: str = "change-this-too"
    allowed_origins: str = "http://localhost:3000,http://localhost:5173"
    default_timezone: str = "Asia/Tashkent"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    elevenlabs_api_key: str | None = None
    elevenlabs_voice_id: str = "EXAVITQu4vr4xnSDxMaL"
    telegram_bot_token: str | None = None
    telegram_webhook_secret: str | None = None
    backend_url: str = "http://localhost:8000"
    run_embedded_telegram_worker: bool = True
    demo_auto_approve_family_connections: bool = True
    demo_doctor_sees_all_patients: bool = True

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    @property
    def allowed_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @model_validator(mode="after")
    def normalize_paths(self):
        if self.database_url.startswith("sqlite:///./"):
            relative_path = self.database_url.replace("sqlite:///./", "", 1)
            self.database_url = f"sqlite:///{(BASE_DIR / relative_path).as_posix()}"
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
