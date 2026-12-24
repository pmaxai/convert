"""All settings come from environment variables; see .env.example."""

import os
from dataclasses import dataclass, field
from pathlib import Path

MB = 1024 * 1024


def _int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    value = int(raw) if raw else default
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _keys() -> dict[str, str]:
    """API_KEYS="name:secret,other:secret" -> {name: secret}."""
    keys = {}
    for entry in filter(None, (e.strip() for e in os.environ.get("API_KEYS", "").split(","))):
        name, sep, secret = entry.partition(":")
        if not sep or not name:
            raise ValueError("API_KEYS entries must look like name:secret")
        if len(secret) < 24:
            raise ValueError(f"The API key for {name!r} must have at least 24 characters")
        if name in keys:
            raise ValueError(f"API_KEYS contains {name!r} twice")
        keys[name] = secret
    return keys


@dataclass(frozen=True)
class Settings:
    redis_url: str = field(
        default_factory=lambda: os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    )
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "/data")))
    static_dir: Path = field(default_factory=lambda: Path(os.environ.get("STATIC_DIR", "/app/static")))
    api_keys: dict[str, str] = field(default_factory=_keys, repr=False)

    max_file_mb: int = field(default_factory=lambda: _int("MAX_FILE_MB", 200))
    max_job_mb: int = field(default_factory=lambda: _int("MAX_JOB_MB", 500))
    max_files: int = field(default_factory=lambda: _int("MAX_FILES", 20))
    max_output_mb: int = field(default_factory=lambda: _int("MAX_OUTPUT_MB", 1000))
    max_storage_mb: int = field(default_factory=lambda: _int("MAX_STORAGE_MB", 8000))
    max_megapixels: int = field(default_factory=lambda: _int("MAX_MEGAPIXELS", 80))
    max_pdf_pages: int = field(default_factory=lambda: _int("MAX_PDF_PAGES", 500))
    max_video_height: int = field(default_factory=lambda: _int("MAX_VIDEO_HEIGHT", 1080, 144))

    worker_slots: int = field(default_factory=lambda: _int("WORKER_SLOTS", 2))
    heavy_slots: int = field(default_factory=lambda: _int("HEAVY_SLOTS", 1))
    job_timeout: int = field(default_factory=lambda: _int("JOB_TIMEOUT_SECONDS", 600))
    result_ttl: int = field(default_factory=lambda: _int("RESULT_TTL_SECONDS", 600))
    upload_timeout: int = field(default_factory=lambda: _int("UPLOAD_TIMEOUT_SECONDS", 1800))

    max_queue: int = field(default_factory=lambda: _int("MAX_QUEUED_JOBS", 50))
    ip_jobs_per_hour: int = field(default_factory=lambda: _int("IP_JOBS_PER_HOUR", 60))
    ip_active_jobs: int = field(default_factory=lambda: _int("IP_ACTIVE_JOBS", 3))
    key_jobs_per_hour: int = field(default_factory=lambda: _int("KEY_JOBS_PER_HOUR", 600))
    key_active_jobs: int = field(default_factory=lambda: _int("KEY_ACTIVE_JOBS", 10))

    def __post_init__(self):
        if self.heavy_slots > self.worker_slots:
            raise ValueError("HEAVY_SLOTS cannot be larger than WORKER_SLOTS")

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"


settings = Settings()
