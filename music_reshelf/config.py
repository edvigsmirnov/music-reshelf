"""Paths and tunables. Everything lives in one data directory (default ~/.music-reshelf)."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("music_reshelf.config")

HOME_ENV = "MUSIC_RESHELF_HOME"
HOME_NAME = ".music-reshelf"
LEGACY_HOME_NAME = ".ytmo"  # data folder of the releases named ytmo


def default_home() -> Path:
    env = os.environ.get(HOME_ENV)
    return Path(env).expanduser() if env else Path.home() / HOME_NAME


def move_legacy_home(user_home: Path) -> str:
    """Rename `user_home/.ytmo` to `user_home/.music-reshelf`, keeping everything in it.

    Returns "moved"; "kept" when both folders exist (the new one stays in use, the old one is left untouched and
    named in a warning); or "none" when there is no old folder.
    """
    legacy = user_home / LEGACY_HOME_NAME
    home = user_home / HOME_NAME
    if not legacy.is_dir():
        return "none"
    if home.exists():
        log.warning("Using %s; the old data folder %s is left as it is", home, legacy)
        return "kept"
    legacy.rename(home)
    log.info("Moved the data folder %s to %s", legacy, home)
    return "moved"


@dataclass
class Config:
    home: Path
    host: str = "127.0.0.1"
    port: int = 8765
    demo: bool = False
    check_updates: bool = False  # daily PyPI version check; the command turns it on, tests leave it off

    # API pacing / batching. Conservative defaults: YouTube Music has no published
    # limits for its internal API, so we stay polite and predictable.
    write_interval_s: float = 0.35   # minimum gap between write requests
    read_interval_s: float = 0.05    # minimum gap between read requests
    add_batch: int = 50              # videos per add request
    remove_batch: int = 50           # items per remove request
    move_batch: int = 25             # moves per reorder request
    read_lag_s: float = 8.0          # how long reads may still show the order from before an edit
    retries: int = 4                 # attempts for transient failures
    request_timeout_s: float = 10.0  # a request that hangs longer fails; a read is retried, a sent write is not
    # Edits use one connection of their own, so they apply in order. Reads the user waits for (search, artist,
    # album, opening a playlist) share this many more, so a long playlist read never holds up a search or an edit.
    interactive_connections: int = 3
    # Album lookups for release years run on this many connections of their own, side by side. Measured: 4 read
    # about 5 times as many albums per second as 1; 8 added little more.
    background_connections: int = 4
    snapshots_per_playlist: int = 40 # older snapshots are pruned

    @property
    def auth_file(self) -> Path:
        return self.home / "browser.json"

    @property
    def db_file(self) -> Path:
        return self.home / ("demo.db" if self.demo else "cache.db")

    @property
    def update_file(self) -> Path:
        return self.home / "update-check.json"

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
