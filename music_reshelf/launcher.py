"""Starts through the PyApp installer launcher: where the launcher is, where the browser helper lives, app-menu entry.

The release builds the launcher with `PYAPP_PASS_LOCATION`, so PyApp sets `PYAPP` to the launcher's path. PyApp
installs the app into a folder named after the launcher's version, so files that must outlive an update (the
unpacked helper, the app-menu entry's target) point into the data folder or at the launcher itself.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable

log = logging.getLogger("music_reshelf.launcher")

APP_FOLDER = Path(__file__).resolve().parent  # the installed package; the app-menu entry's icon is in it
PACKAGE_HELPER = APP_FOLDER / "helper"  # the browser helper extension shipped in the package
SETUP_FILE_NAME = "launcher-setup.json"


def launcher_path() -> Path | None:
    """The PyApp launcher this process was started from, or None for any other install."""
    value = os.environ.get("PYAPP", "")
    if value in ("", "1"):  # "1": a launcher built without PYAPP_PASS_LOCATION, whose path is unknown
        return None
    path = Path(value)
    return path if path.is_file() else None


def helper_folder(home: Path) -> Path:
    """The folder users load the helper from: a copy in the data folder under the launcher, else the package's."""
    return home / "helper" if launcher_path() else PACKAGE_HELPER


def copy_helper(home: Path) -> Path:
    """Copy the package's helper over `helper_folder(home)`, so an update reaches the folder the browser loads."""
    target = home / "helper"
    shutil.copytree(PACKAGE_HELPER, target, dirs_exist_ok=True)
    return target


def set_up_menu_entry(home: Path, launcher: Path, add_menu_entry: Callable[[], Path]) -> Path | None:
    """Keep the app-menu entry of launcher starts with data folder `home`; returns its path when written.

    The first start adds it. A later start from another launcher file or another install folder (a newer
    installer installs into a new one) rewrites an entry that still exists, so it runs the current launcher and
    shows the current icon; an entry the user removed stays removed. Otherwise nothing is written and the result
    is None. A failed write is logged and tried again on the next start.
    """
    setup_file = home / SETUP_FILE_NAME
    current = {"launcher": str(launcher), "app_folder": str(APP_FOLDER)}
    if setup_file.exists() and not kept_entry_is_outdated(setup_file, current):
        return None
    try:
        entry = add_menu_entry()
    except (OSError, subprocess.CalledProcessError) as e:
        log.warning("Could not add Music ReShelf to the app menu: %s", e)
        return None
    action = "Updated" if setup_file.exists() else "Added"
    setup_file.write_text(json.dumps({"menu_entry": str(entry), **current}), encoding="utf-8")
    log.info("%s the Music ReShelf app-menu entry: %s", action, entry)
    return entry


def kept_entry_is_outdated(setup_file: Path, current: dict[str, str]) -> bool:
    """Whether the entry recorded in `setup_file` still exists and was written for other `current` values."""
    try:
        recorded = json.loads(setup_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(recorded, dict) or not recorded.get("menu_entry"):
        return False
    is_kept = Path(recorded["menu_entry"]).exists()
    return is_kept and current != {key: recorded.get(key) for key in current}
