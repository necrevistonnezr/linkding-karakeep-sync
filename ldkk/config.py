"""Configuration: .env file + environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .util import SyncError, parse_bool

DEFAULT_ENV_FILE = ".env"


def load_env_file(path: str | os.PathLike[str] = DEFAULT_ENV_FILE) -> None:
    """Load KEY=VALUE lines into os.environ without overriding real env vars."""
    file = Path(path)
    if not file.is_file():
        return
    for raw in file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Config:
    linkding_url: str
    linkding_token: str
    karakeep_url: str
    karakeep_token: str
    state_db: str = "state.sqlite3"
    timeout: float = 60.0
    # Karakeep rejects uploads above MAX_ASSET_SIZE_MB (server default: 50).
    max_asset_mb: float = 50.0
    verify_tls: bool = True

    @property
    def karakeep_api(self) -> str:
        return f"{self.karakeep_url}/api/v1"


def _require(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        raise SyncError(
            f"{name} is not set. Copy .env.example to .env and fill it in, "
            f"or export {name} in your shell."
        )
    return value


def load_config(env_file: str | None = DEFAULT_ENV_FILE) -> Config:
    if env_file:
        load_env_file(env_file)
    return Config(
        linkding_url=_require("LINKDING_URL").rstrip("/"),
        linkding_token=_require("LINKDING_TOKEN"),
        karakeep_url=_require("KARAKEEP_URL").rstrip("/"),
        karakeep_token=_require("KARAKEEP_TOKEN"),
        state_db=os.environ.get("LDKK_STATE_DB", "state.sqlite3"),
        timeout=float(os.environ.get("LDKK_TIMEOUT", "60")),
        max_asset_mb=float(os.environ.get("LDKK_MAX_ASSET_MB", "50")),
        verify_tls=parse_bool(os.environ.get("LDKK_VERIFY_TLS"), default=True),
    )
