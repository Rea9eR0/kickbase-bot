"""Settings, read from the environment or a local .env file (never committed)."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    email: str
    password: str
    league_id: str | None
    data_dir: Path
    request_delay: float

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kickbase.db"

    @property
    def token_path(self) -> Path:
        return self.data_dir / ".token.json"

    def require_league(self) -> str:
        if not self.league_id:
            raise ConfigError(
                "KICKBASE_LEAGUE_ID is not set. Run `kickbase-bot leagues` and put the id in .env."
            )
        return self.league_id


def load_settings(env_file: Path | None = None) -> Settings:
    load_dotenv(env_file or PROJECT_ROOT / ".env")
    email = os.environ.get("KICKBASE_EMAIL", "").strip()
    password = os.environ.get("KICKBASE_PASSWORD", "")
    if not email or not password:
        raise ConfigError(
            "KICKBASE_EMAIL and KICKBASE_PASSWORD must be set. Copy .env.example to .env and fill it in."
        )
    data_dir = Path(os.environ.get("KICKBASE_DATA_DIR") or PROJECT_ROOT / "data").expanduser()
    if not data_dir.is_absolute():
        data_dir = PROJECT_ROOT / data_dir
    return Settings(
        email=email,
        password=password,
        league_id=os.environ.get("KICKBASE_LEAGUE_ID", "").strip() or None,
        data_dir=data_dir,
        request_delay=float(os.environ.get("KICKBASE_REQUEST_DELAY", "1.0")),
    )
