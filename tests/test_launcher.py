import json
import logging
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from music_reshelf import __main__ as entry
from music_reshelf import launcher
from music_reshelf import server as server_module
from music_reshelf import shortcut
from music_reshelf.config import Config
from music_reshelf.launcher import PACKAGE_HELPER, SETUP_FILE_NAME
from music_reshelf.server import create_app
from music_reshelf.updates import upgrade_command


@pytest.fixture()
def launcher_file(tmp_path, monkeypatch):
    """A file standing in for the PyApp launcher, named in PYAPP as PyApp does with PYAPP_PASS_LOCATION."""
    path = tmp_path / "launcher" / "music-reshelf-linux-x86_64"
    path.parent.mkdir()
    path.write_bytes(b"launcher")
    monkeypatch.setenv("PYAPP", str(path))
    return path


@pytest.fixture()
def root_log_handlers_restored():
    """Removes and closes log handlers that `main` adds to the root logger."""
    root = logging.getLogger()
    before = list(root.handlers)
    yield
    for handler in [h for h in root.handlers if h not in before]:
        handler.close()
        root.removeHandler(handler)


@pytest.fixture()
def started(monkeypatch, root_log_handlers_restored):
    """`main` with the server and port probe faked; returns the menu entries `add_shortcut` was asked for."""
    menu_entries = []

    class NoServer:
        def run(self):
            pass

    def fake_add_shortcut(arguments):
        menu_entries.append(arguments)
        return Path("/fake/applications/music-reshelf.desktop")

    monkeypatch.setattr(server_module, "create_server", lambda cfg: NoServer())
    monkeypatch.setattr(entry, "port_holder", lambda host, port: "none")
    monkeypatch.setattr(shortcut, "add_shortcut", fake_add_shortcut)
    return menu_entries


# ------------------------------------------------------------------ launcher_path

def test_launcher_path_when_unset_is_none(monkeypatch):
    monkeypatch.delenv("PYAPP", raising=False)

    assert launcher.launcher_path() is None


def test_launcher_path_when_empty_is_none(monkeypatch):
    monkeypatch.setenv("PYAPP", "")

    assert launcher.launcher_path() is None


def test_launcher_path_for_launcher_built_without_location_is_none(tmp_path, monkeypatch):
    (tmp_path / "1").write_text("a file named like PyApp's plain marker value", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYAPP", "1")

    assert launcher.launcher_path() is None


def test_launcher_path_names_launcher_file(launcher_file):
    assert launcher.launcher_path() == launcher_file


def test_launcher_path_for_missing_file_is_none(tmp_path, monkeypatch):
    monkeypatch.setenv("PYAPP", str(tmp_path / "gone"))

    assert launcher.launcher_path() is None


# ------------------------------------------------------------------ helper folder and setup

def test_helper_folder_without_launcher_is_package_helper(tmp_path, monkeypatch):
    monkeypatch.delenv("PYAPP", raising=False)

    assert launcher.helper_folder(tmp_path) == PACKAGE_HELPER


def test_helper_folder_under_launcher_is_in_data_folder(tmp_path, launcher_file):
    assert launcher.helper_folder(tmp_path / "data") == tmp_path / "data" / "helper"


def test_copy_helper_replaces_older_copy(tmp_path):
    old = tmp_path / "data" / "helper" / "manifest.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"version": "0.0.1"}', encoding="utf-8")

    target = launcher.copy_helper(tmp_path / "data")

    assert target == tmp_path / "data" / "helper"
    assert old.read_bytes() == (PACKAGE_HELPER / "manifest.json").read_bytes()
    assert (target / "icons" / "icon-128.png").read_bytes() == (PACKAGE_HELPER / "icons" / "icon-128.png").read_bytes()


class MenuEntryWriter:
    """Stands in for `add_shortcut`: writes the entry file and counts the writes."""

    def __init__(self, path: Path):
        self.path = path
        self.writes = 0

    def __call__(self) -> Path:
        self.writes += 1
        self.path.write_text(f"entry {self.writes}", encoding="utf-8")
        return self.path


def recorded_setup(home: Path) -> dict:
    setup_file = home / SETUP_FILE_NAME
    assert setup_file.is_file(), f"no {SETUP_FILE_NAME} in {home}"
    return json.loads(setup_file.read_text(encoding="utf-8"))


def test_set_up_menu_entry_on_first_start_adds_and_records_it(tmp_path):
    write = MenuEntryWriter(tmp_path / "entry.desktop")

    entry = launcher.set_up_menu_entry(tmp_path, Path("/apps/music-reshelf-0.1.0"), write)

    assert (entry, write.writes) == (tmp_path / "entry.desktop", 1)
    assert recorded_setup(tmp_path) == {"menu_entry": str(tmp_path / "entry.desktop"),
                                        "launcher": "/apps/music-reshelf-0.1.0",
                                        "app_folder": str(launcher.APP_FOLDER)}


def test_set_up_menu_entry_from_same_launcher_writes_nothing(tmp_path):
    write = MenuEntryWriter(tmp_path / "entry.desktop")
    launcher.set_up_menu_entry(tmp_path, Path("/apps/music-reshelf-0.1.0"), write)

    entry = launcher.set_up_menu_entry(tmp_path, Path("/apps/music-reshelf-0.1.0"), write)

    assert (entry, write.writes) == (None, 1)


@pytest.mark.parametrize("new_launcher, new_app_folder", [
    ("/apps/music-reshelf-0.2.0", None),
    ("/apps/music-reshelf-0.1.0", "/pyapp/music-reshelf/0.2.0/site-packages/music_reshelf"),
], ids=["other-launcher-file", "other-install-folder"])
def test_set_up_menu_entry_after_launcher_change_rewrites_kept_entry(tmp_path, monkeypatch, new_launcher,
                                                                     new_app_folder):
    write = MenuEntryWriter(tmp_path / "entry.desktop")
    launcher.set_up_menu_entry(tmp_path, Path("/apps/music-reshelf-0.1.0"), write)
    if new_app_folder:
        monkeypatch.setattr(launcher, "APP_FOLDER", Path(new_app_folder))

    entry = launcher.set_up_menu_entry(tmp_path, Path(new_launcher), write)

    assert (entry, write.writes) == (tmp_path / "entry.desktop", 2)
    assert recorded_setup(tmp_path) == {"menu_entry": str(tmp_path / "entry.desktop"),
                                        "launcher": new_launcher,
                                        "app_folder": str(launcher.APP_FOLDER)}


def test_set_up_menu_entry_after_user_removed_it_keeps_it_removed(tmp_path):
    write = MenuEntryWriter(tmp_path / "entry.desktop")
    launcher.set_up_menu_entry(tmp_path, Path("/apps/music-reshelf-0.1.0"), write)
    (tmp_path / "entry.desktop").unlink()

    entry = launcher.set_up_menu_entry(tmp_path, Path("/apps/music-reshelf-0.2.0"), write)

    assert (entry, write.writes) == (None, 1)
    assert not (tmp_path / "entry.desktop").exists()


def test_set_up_menu_entry_with_unreadable_record_writes_nothing(tmp_path):
    (tmp_path / SETUP_FILE_NAME).write_text("{not json", encoding="utf-8")
    write = MenuEntryWriter(tmp_path / "entry.desktop")

    entry = launcher.set_up_menu_entry(tmp_path, Path("/apps/music-reshelf-0.1.0"), write)

    assert (entry, write.writes) == (None, 0)


@pytest.mark.parametrize("error", [OSError("read-only"), subprocess.CalledProcessError(1, ["powershell"])],
                         ids=["os-error", "powershell-failed"])
def test_set_up_menu_entry_after_failure_tries_again_next_start(tmp_path, error):
    def failing():
        raise error

    assert launcher.set_up_menu_entry(tmp_path, Path("/apps/l"), failing) is None
    assert launcher.set_up_menu_entry(tmp_path, Path("/apps/l"), MenuEntryWriter(tmp_path / "e.lnk")) == (
        tmp_path / "e.lnk")


# ------------------------------------------------------------------ launcher-aware commands

def test_start_command_under_launcher_runs_launcher(launcher_file):
    assert shortcut.start_command(["--log-to-file"]) == [str(launcher_file), "--log-to-file"]


def test_upgrade_command_under_launcher_is_self_update(launcher_file):
    assert upgrade_command("/home/u/.local/share/pipx/venvs/music-reshelf") == f'"{launcher_file}" self update'


def test_status_under_launcher_names_helper_copy(tmp_path, launcher_file):
    app = create_app(Config(home=tmp_path / "data", demo=True))

    status = TestClient(app).get("/api/status", headers={"X-Reshelf-Token": app.state.reshelf.token}).json()

    assert status["helper"] == str(tmp_path / "data" / "helper")


# ------------------------------------------------------------------ main

def test_first_launcher_start_adds_menu_entry_and_copies_helper(tmp_path, launcher_file, started):
    entry.main(["--no-browser", "--no-update-check", "--home", str(tmp_path / "data")])

    assert started == [["--log-to-file", "--home", str(tmp_path / "data")]]
    assert (tmp_path / "data" / "helper" / "manifest.json").read_bytes() == (
        PACKAGE_HELPER / "manifest.json").read_bytes()


def test_later_launcher_start_adds_no_menu_entry(tmp_path, launcher_file, started):
    entry.main(["--no-browser", "--no-update-check", "--home", str(tmp_path / "data")])

    entry.main(["--no-browser", "--no-update-check", "--home", str(tmp_path / "data")])

    assert len(started) == 1


def test_demo_launcher_start_adds_no_menu_entry(tmp_path, launcher_file, started):
    entry.main(["--demo", "--no-browser", "--home", str(tmp_path / "data")])

    assert started == []
    assert (tmp_path / "data" / "helper" / "manifest.json").is_file()


def test_launcher_start_logs_to_file(tmp_path, launcher_file, started, caplog):
    caplog.set_level(logging.INFO)  # pytest's own root handler makes main's basicConfig keep the WARNING level

    entry.main(["--no-browser", "--no-update-check", "--home", str(tmp_path / "data")])

    assert "Added the Music ReShelf app-menu entry" in (tmp_path / "data" / "music-reshelf.log").read_text(
        encoding="utf-8")


def test_start_without_launcher_adds_no_menu_entry(tmp_path, monkeypatch, started):
    monkeypatch.delenv("PYAPP", raising=False)

    entry.main(["--no-browser", "--no-update-check", "--home", str(tmp_path / "data")])

    assert started == []
    assert not (tmp_path / "data" / "helper").exists()
