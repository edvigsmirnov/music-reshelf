"""At most once a day, ask PyPI for the latest Music ReShelf release and remember it in the data folder."""

from __future__ import annotations

import http.client
import json
import logging
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable

from . import __version__
from .launcher import launcher_path

log = logging.getLogger("music_reshelf.updates")

PYPI_URL = "https://pypi.org/pypi/music-reshelf/json"
CHECK_INTERVAL_SECONDS = 24 * 3600
RECHECK_SECONDS = 3600  # how often a long-running app looks whether the daily check is due


def fetch_latest_version() -> str:
    """The latest release on PyPI. Raises OSError for network and HTTP errors, ValueError for an odd answer."""
    request = urllib.request.Request(PYPI_URL, headers={"User-Agent": f"music-reshelf/{__version__}",
                                                        "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            answer = json.load(resp)
    except http.client.HTTPException as e:  # a cut-off or broken answer, which is not an OSError
        raise OSError(f"broken answer from PyPI: {e!r}") from e
    try:
        return str(answer["info"]["version"])
    except (KeyError, TypeError) as e:
        raise ValueError(f"no version in the PyPI answer: {e!r}") from e


def release_numbers(version: str) -> tuple[int, ...] | None:
    """The release part of a version as numbers ("1.2.0rc1" gives (1, 2, 0)), or None when it has none."""
    match = re.match(r"(\d+(?:\.\d+)*)", version)
    return tuple(int(n) for n in match.group(1).split(".")) if match else None


def upgrade_command(prefix: str = sys.prefix) -> str:
    """The command that upgrades this install: the installer launcher's own update when started from one, else
    the tool that owns the Python environment `prefix`."""
    launcher = launcher_path()
    if launcher is not None:
        return f'"{launcher}" self update'
    path = prefix.replace("\\", "/")
    if "/pipx/venvs/" in path:
        return "pipx upgrade music-reshelf"
    if "/uv/tools/" in path:
        return "uv tool upgrade music-reshelf"
    return "pip install --upgrade music-reshelf"


class UpdateCheck:
    """The newest known release, kept in `state_file` as {"checked_at": seconds, "latest": version}."""

    def __init__(self, state_file: Path, current: str = __version__,
                 fetch: Callable[[], str] = fetch_latest_version, now: Callable[[], float] = time.time) -> None:
        self.state_file = state_file
        self.current = current
        self.fetch = fetch
        self.now = now

    def newer_version(self) -> str | None:
        """The latest known release when it is newer than the running one, else None."""
        latest = self._read().get("latest")
        if not isinstance(latest, str):
            return None
        latest_numbers, current_numbers = release_numbers(latest), release_numbers(self.current)
        if latest_numbers is None or current_numbers is None:
            return None
        return latest if latest_numbers > current_numbers else None

    def check_if_due(self) -> None:
        """Ask PyPI unless that was done in the last day; a failed ask keeps the release known before."""
        state = self._read()
        checked_at = state.get("checked_at")
        if isinstance(checked_at, (int, float)) and self.now() - checked_at < CHECK_INTERVAL_SECONDS:
            return
        latest = state.get("latest")
        try:
            latest = self.fetch()
        except (OSError, ValueError) as e:
            log.info("Update check on PyPI failed: %s", e)
        try:
            self.state_file.write_text(json.dumps({"checked_at": self.now(), "latest": latest}), encoding="utf-8")
        except OSError as e:
            log.warning("Could not save the update check in %s: %s", self.state_file, e)

    def keep_checking(self) -> None:
        """Check when due, then look again every hour; never returns, so run it in a daemon thread."""
        while True:
            self.check_if_due()
            time.sleep(RECHECK_SECONDS)

    def _read(self) -> dict:
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return state if isinstance(state, dict) else {}
