"""All settings in one place.

Every value can be overridden with an environment variable of the same name in
UPPER_CASE (for example DATABASE_URL), or in a `.env` file next to this project.
Copy `.env.example` to `.env` to get started.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "local"  # local | test | production

    # --- PostgreSQL: the source of truth ---------------------------------
    database_url: str = "postgresql+asyncpg://facefind:facefind@localhost:5432/facefind"
    # Connection pool: each API process keeps up to pool_size + max_overflow
    # connections open. Keep the total for all processes below Postgres'
    # max_connections (100 by default).
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout_s: float = 5.0  # wait this long for a free connection, then fail
    db_statement_timeout_ms: int = 15_000  # Postgres cancels any query slower than this
    db_echo: bool = False  # True prints every SQL statement (handy while learning)

    # --- Qdrant: face vectors --------------------------------------------
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: SecretStr | None = None
    qdrant_collection: str = "faces"

    # --- Redis: cache and rate limits --------------------------------------
    redis_url: str = "redis://localhost:6379/0"

    # --- S3-compatible photo storage --------------------------------------
    s3_endpoint_url: str = "http://localhost:8333"  # how the backend reaches storage
    # How browsers reach storage. Differs from s3_endpoint_url when the backend
    # runs inside Docker; presigned URLs must use the address the browser can open.
    s3_public_endpoint_url: str = "http://localhost:8333"
    s3_bucket: str = "facefind-photos"
    s3_region: str = "us-east-1"
    s3_access_key: str = "facefind"
    s3_secret_key: SecretStr = SecretStr("facefind-local-secret")
    presigned_url_ttl_s: int = 15 * 60

    # --- Login (admins only) -----------------------------------------------
    jwt_secret_key: SecretStr = Field(min_length=32)
    access_token_ttl_s: int = 15 * 60
    refresh_token_ttl_s: int = 14 * 24 * 3600
    guest_token_ttl_s: int = 2 * 3600

    # --- Rate limits (requests per minute) -----------------------------------
    rate_limit_enabled: bool = True
    login_rate_limit: int = 10  # per IP address: slows down password guessing
    guest_session_rate_limit: int = 20  # per IP address: opening event links
    # Behind Cloudflare, the visitor's real IP is in the CF-Connecting-IP header.
    # Only trust it when Cloudflare really is in front, or anyone could fake it.
    trust_cloudflare_ip_header: bool = False

    # --- Idempotency -----------------------------------------------------------
    idempotency_key_ttl_s: int = 24 * 3600  # how long a saved answer is replayed

    # --- Browser access ------------------------------------------------------
    cors_origins: str = "http://localhost:5173"  # comma-separated list

    # --- Face model --------------------------------------------------------
    # "insightface" is the real model; "fake" is a tiny stand-in used by the tests.
    face_engine: Literal["insightface", "fake"] = "insightface"
    face_model_name: str = "buffalo_l"  # download it once with `make models`
    face_model_root: str = "~/.insightface"
    face_detection_size: int = 640  # the detector looks at photos at this size
    face_min_score: float = 0.5  # ignore detections the model is unsure about
    face_min_size_px: int = 24  # tiny faces give unreliable matches
    # Photos are shrunk to this longest side before detection: much faster and
    # uses far less memory, and faces stay big enough to match.
    max_image_side_px: int = 2048
    onnx_threads: int = 0  # CPU threads per model run; 0 lets ONNX Runtime decide

    # --- Worker ----------------------------------------------------------------
    worker_concurrency: int = 2  # photos processed at the same time by one worker
    photo_lease_s: int = 300  # a crashed worker's photo is retried after this long
    max_attempts: int = 3  # then the photo (or import) is marked failed
    worker_poll_interval_s: float = 30  # safety net in case a NOTIFY is missed
    maintenance_interval_s: float = 60  # how often cleanup jobs run
    abandoned_upload_after_h: int = 24  # uploads never finished are removed after this

    # --- Google Drive import ---------------------------------------------------
    # A Google Cloud API key with the Drive API enabled. Without it, Drive import
    # is switched off (the endpoint answers 503).
    google_api_key: SecretStr | None = None
    max_import_files: int = 5000

    # --- Face search ---------------------------------------------------------
    search_similarity_threshold: float = Field(default=0.35, ge=-1.0, le=1.0)
    search_max_results: int = 500  # photos returned for one selfie, at most
    search_cache_ttl_s: int = 600
    search_rate_limit: int = 10  # selfie searches per minute, per IP and per guest
    search_concurrency: int = 2  # selfies analysed at once by one API process
    max_selfie_bytes: int = 10 * 1024 * 1024
    max_upload_bytes: int = 25 * 1024 * 1024

    @field_validator("google_api_key", "qdrant_api_key", mode="before")
    @classmethod
    def empty_means_unset(cls, value: object) -> object:
        # `GOOGLE_API_KEY=` (nothing after the =) in .env means "not set".
        return value or None

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Read settings once and reuse them everywhere."""
    return Settings()  # type: ignore[call-arg]  # values come from the environment
