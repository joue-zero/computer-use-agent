from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Computer Use Orchestrator"

    # Required — must be set via DATABASE_URL env var.
    # (The orchestrator container receives this from docker-compose; local runs
    # should export it before starting uvicorn.)
    database_url: str = ""

    anthropic_api_key: str = ""

    # Docker control plane access (from inside the orchestrator container).
    # Uses TCP because the orchestrator always runs inside Docker on Linux.
    docker_base_url: str = "tcp://host.docker.internal:2375"

    # The image that provides one isolated VM per session.
    session_runtime_image: str = "computeruse-session-runtime:latest"

    # Network the session containers join — must match the postgres service network.
    docker_network: str = "computeruse_default"

    # Internal ports exposed by session runtime containers.
    runtime_api_port: int = 8000
    runtime_vnc_port: int = 5900
    runtime_novnc_port: int = 6080

    # --- Resource limits per session container ---
    # Hard CPU cap (fractional cores, e.g. 2.0 = 2 vCPUs).
    container_cpu_limit: float = 2.0
    # Memory cap. Docker accepts strings like "2g", "512m".
    container_memory_limit: str = "4g"

    # --- Session lifecycle / termination policy ---
    # Sessions older than this are automatically stopped and removed.
    session_max_age_hours: float = 2
    # How often the background cleanup task runs (seconds).
    cleanup_interval_seconds: int = 60

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


@lru_cache
def get_settings() -> Settings:
    return Settings()
