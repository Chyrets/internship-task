from typing import Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///db.sqlite3"
    redis_url: str = "redis://localhost:6379/0"
    postgres_host: str | None = None
    postgres_db: str = "internship_task"
    postgres_user: str = "postgres"
    postgres_password: str = "postgres"

    @model_validator(mode="after")
    def set_postgres_url(self) -> Self:
        if self.postgres_host and "database_url" not in self.model_fields_set:
            self.database_url = URL.create(
                "postgresql+asyncpg",
                host=self.postgres_host,
                database=self.postgres_db,
                username=self.postgres_user,
                password=self.postgres_password,
            ).render_as_string(hide_password=False)
        return self


settings = Settings()
