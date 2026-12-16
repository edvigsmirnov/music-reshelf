"""Paths and tunables. Everything lives in one data directory (default ~/.ytmo)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def default_home() -> Path:
    env = os.environ.get("YTMO_HOME")
    return Path(env).expanduser() if env else Path.home() / ".ytmo"


@dataclass
class Config:
    home: Path
    host: str = "127.0.0.1"
    port: int = 8765
    demo: bool = False

    # API pacing / batching. Conservative defaults: YouTube Music has no published
    # limits for its internal API, so we stay polite and predictable.
    write_interval_s: float = 0.35   # minimum gap between write requests
    read_interval_s: float = 0.05    # minimum gap between read requests
    add_batch: int = 50              # videos per add request
    remove_batch: int = 50           # items per remove request
    move_batch: int = 25             # moves per reorder request
    read_lag_s: float = 8.0          # how long reads may still show the order from before an edit
    retries: int = 4                 # attempts for transient failures
    snapshots_per_playlist: int = 40 # older snapshots are pruned

    @property
    def auth_file(self) -> Path:
        return self.home / "browser.json"

    @property
    def db_file(self) -> Path:
        return self.home / ("demo.db" if self.demo else "cache.db")

    @property
    def backup_dir(self) -> Path:
        return self.home / "backups"

    def ensure(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.home, 0o700)
        except OSError:
            pass
