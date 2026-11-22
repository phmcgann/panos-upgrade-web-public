"""Settings read from environment variables (see .env.example)."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    secret_key: str
    admin_username: str
    admin_password: str
    data_dir: Path
    panos_timeout: int
    job_timeout: int = 120
    max_concurrent_jobs: int = 4
    upgrade_timeout: int = 4 * 60 * 60
    # Time zone for dates and times in PDF reports, such as America/New_York
    report_timezone: str = "UTC"
    # Mark the login cookie Secure, so browsers only send it over HTTPS
    secure_cookies: bool = False
    # Where automatic backups go; empty means <data_dir>/backups
    backup_dir: Path | None = None
    # Hours between automatic backups; 0 turns them off
    backup_interval_hours: float = 24
    # How many backups to keep
    backup_keep: int = 14
    # Failed logins from one address before it has to wait, and for how long
    login_max_failures: int = 5
    login_lockout_seconds: int = 15 * 60

    @property
    def runs_dir(self) -> Path:
        """Working folders for upgrade jobs: pan-os-upgrade's reports and backups."""
        return self.data_dir / "runs"

    @property
    def backups_dir(self) -> Path:
        return self.backup_dir or self.data_dir / "backups"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.data_dir / 'panos-upgrade-web.db'}"


def _flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name, "").strip().lower()
    return default if not value else value in ("1", "true", "yes", "on")


def load_settings() -> Settings:
    secret_key = os.environ.get("APP_SECRET_KEY", "")
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    if len(secret_key) < 32 or secret_key == "change-me":
        raise RuntimeError(
            "APP_SECRET_KEY must be set to a random string of at least 32 characters."
        )
    if not admin_password or admin_password == "change-me":
        raise RuntimeError("ADMIN_PASSWORD must be set to something other than the default.")

    data_dir = Path(os.environ.get("DATA_DIR", "./data"))
    data_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        secret_key=secret_key,
        admin_username=os.environ.get("ADMIN_USERNAME", "admin"),
        admin_password=admin_password,
        data_dir=data_dir,
        panos_timeout=int(os.environ.get("PANOS_TIMEOUT", "20")),
        job_timeout=int(os.environ.get("PANOS_JOB_TIMEOUT", "120")),
        max_concurrent_jobs=int(os.environ.get("MAX_CONCURRENT_JOBS", "4")),
        upgrade_timeout=int(os.environ.get("UPGRADE_JOB_TIMEOUT", str(4 * 60 * 60))),
        report_timezone=os.environ.get("REPORT_TIMEZONE", "UTC"),
        secure_cookies=_flag("SECURE_COOKIES"),
        backup_dir=Path(os.environ["BACKUP_DIR"]) if os.environ.get("BACKUP_DIR") else None,
        backup_interval_hours=float(os.environ.get("BACKUP_INTERVAL_HOURS", "24")),
        backup_keep=int(os.environ.get("BACKUP_KEEP", "14")),
        login_max_failures=int(os.environ.get("LOGIN_MAX_FAILURES", "5")),
        login_lockout_seconds=int(os.environ.get("LOGIN_LOCKOUT_MINUTES", "15")) * 60,
    )
