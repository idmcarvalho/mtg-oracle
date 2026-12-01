import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    raw_data_dir: Path
    raw_keep_days: int
    user_agent: str


def load_settings() -> Settings:
    return Settings(
        database_url=os.environ.get(
            "DATABASE_URL", "postgresql://oracle:oracle@localhost:5432/oracle"
        ),
        raw_data_dir=Path(os.environ.get("RAW_DATA_DIR", "data/raw")),
        raw_keep_days=int(os.environ.get("RAW_KEEP_DAYS", "14")),
        user_agent=os.environ.get("USER_AGENT", "MTGOracle/0.1"),
    )
