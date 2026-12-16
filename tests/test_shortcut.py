import plistlib
import re
import shlex
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from music_reshelf import __main__ as entry
from music_reshelf import shortcut
from music_reshelf.config import Config, default_home
from music_reshelf.server import create_app


@pytest.fixture(autouse=True)
def scratch_home(tmp_path, monkeypatch):
    """Every menu entry of these tests goes under tmp_path, never into the real app menu."""
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "user"))  # Path.home() on Windows
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "user" / "data"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "user" / "appdata"))
    monkeypatch.delenv("MUSIC_RESHELF_HOME", raising=False)
    return tmp_path / "user"


@pytest.fixture()
def linux(monkeypatch):
    monkeypatch.setattr(shortcut.sys, "platform", "linux")


def desktop_keys(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "[Desktop Entry]", f"not a desktop entry: {lines[:1]}"
    return dict(line.split("=", 1) for line in lines[1:])


def exec_words(path):
    """The command words of the entry's `Exec` key, decoded by the Desktop Entry Specification's rules."""
    value = re.sub(r"\\(.)", r"\1", desktop_keys(path)["Exec"])  # string-value escapes
    words = []
    for quoted, plain in re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', value):
        word = re.sub(r"\\(.)", r"\1", quoted) if quoted else plain
        words.append(word.replace("%%", "%"))
    return words


@pytest.mark.parametrize(("cfg_kwargs", "expected"), [
    ({}, ["--log-to-file"]),
    ({"port": 8770}, ["--log-to-file", "--port", "8770"]),
    ({"demo": True}, ["--log-to-file"]),
])
def test_start_arguments_carry_only_non_default_settings(cfg_kwargs, expected):
    cfg = Config(home=default_home(), **cfg_kwargs)

    assert shortcut.start_arguments(cfg) == expected


def test_start_arguments_carry_other_data_folder(tmp_path):
    cfg = Config(home=tmp_path / "data")

    assert shortcut.start_arguments(cfg) == ["--log-to-file", "--home", str(tmp_path / "data")]


def test_start_arguments_carry_data_folder_set_by_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSIC_RESHELF_HOME", str(tmp_path / "env-data"))
    cfg = Config(home=default_home())

    assert shortcut.start_arguments(cfg) == ["--log-to-file", "--home", str(tmp_path / "env-data")]


def test_linux_entry_in_xdg_applications_starts_app_without_terminal(linux, scratch_home):
    path = shortcut.add_shortcut(["--log-to-file"])

    assert path == scratch_home / "data" / "applications" / "music-reshelf.desktop"
    keys = desktop_keys(path)
    assert keys["Name"] == "Music ReShelf"
    assert exec_words(path) == [sys.executable, "-m", "music_reshelf", "--log-to-file"]
    assert keys["Terminal"] == "false"
    assert keys["Icon"] == str(shortcut.PNG_ICON)


def test_linux_entry_quotes_paths_with_reserved_characters(linux, scratch_home):
    path = shortcut.add_shortcut(["--home", '/home/me/my $data/a "b" 100%'])

    arguments = desktop_keys(path)["Exec"].split(" -m music_reshelf ", 1)[1]
    assert arguments == '--home "/home/me/my \\\\$data/a \\\\"b\\\\" 100%%"'


@pytest.fixture()
def macos(monkeypatch):
    monkeypatch.setattr(shortcut.sys, "platform", "darwin")


def test_macos_app_runs_start_command_with_icon(macos, scratch_home):
    app = shortcut.add_shortcut(["--log-to-file"])

    assert app == scratch_home / "Applications" / "Music ReShelf.app"
    plist = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert plist["CFBundleName"] == "Music ReShelf"
    assert plist["CFBundleExecutable"] == "music-reshelf"
    script = app / "Contents" / "MacOS" / "music-reshelf"
    shebang, exec_line = script.read_text(encoding="utf-8").splitlines()
    assert (shebang, exec_line.split(" ", 1)[0]) == ("#!/bin/sh", "exec")
    assert shlex.split(exec_line.split(" ", 1)[1]) == [str(Path(sys.executable)), "-m", "music_reshelf",
                                                        "--log-to-file"]
    icns = (app / "Contents" / "Resources" / plist["CFBundleIconFile"]).read_bytes()
    png = shortcut.PNG_ICON.read_bytes()
    assert icns == b"icns" + struct.pack(">I", 16 + len(png)) + b"ic08" + struct.pack(">I", 8 + len(png)) + png


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files have no executable bit")
def test_macos_app_script_is_executable(macos):
    app = shortcut.add_shortcut(["--log-to-file"])

    assert oct((app / "Contents" / "MacOS" / "music-reshelf").stat().st_mode)[-3:] == "755"


@pytest.mark.parametrize(("interpreters", "target"), [
    (["python.exe", "pythonw.exe"], "pythonw.exe"),
    (["python.exe"], "python.exe"),
], ids=["console-less-pythonw-beside", "python-alone"])
def test_windows_link_made_by_powershell_in_start_menu(monkeypatch, scratch_home, tmp_path, interpreters, target):
    python_folder = tmp_path / "python"
    python_folder.mkdir()
    for name in interpreters:
        (python_folder / name).write_bytes(b"")
    monkeypatch.setattr(shortcut.sys, "executable", str(python_folder / "python.exe"))
    monkeypatch.setattr(shortcut.sys, "platform", "win32")
    calls = []
    monkeypatch.setattr(shortcut.subprocess, "run", lambda command, **kw: calls.append((command, kw["env"])))

    link = shortcut.add_shortcut(["--home", "C:\\My Data"])

    programs = scratch_home / "appdata" / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    assert link == programs / "Music ReShelf.lnk"
    assert len(calls) == 1, f"expected one PowerShell run, got {calls}"
    command, env = calls[0]
    assert command[0] == "powershell"
    assert env["RESHELF_LINK"] == str(link)
    assert env["RESHELF_TARGET"] == str(python_folder / target)
    assert env["RESHELF_ARGUMENTS"] == '-m music_reshelf --home "C:\\My Data"'
    assert env["RESHELF_ICON"] == str(shortcut.ICO_ICON)


def test_add_shortcut_option_makes_entry_and_exits_without_server(linux, scratch_home, tmp_path, capsys,
                                                                   monkeypatch):
    monkeypatch.setattr(entry, "port_holder", lambda host, port: pytest.fail("must not look at the port"))

    entry.main(["--add-shortcut", "--home", str(tmp_path / "data")])

    path = scratch_home / "data" / "applications" / "music-reshelf.desktop"
    assert capsys.readouterr().out == f"Added to the app menu: {path}\n"
    assert exec_words(path)[-3:] == ["--log-to-file", "--home", str(tmp_path / "data")]


def test_add_shortcut_option_writes_relative_data_folder_as_absolute(linux, scratch_home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    entry.main(["--add-shortcut", "--home", "rel-data"])

    path = scratch_home / "data" / "applications" / "music-reshelf.desktop"
    assert exec_words(path)[-3:] == ["--log-to-file", "--home", str(tmp_path / "rel-data")]


def test_shortcut_endpoint_makes_entry_and_names_it(linux, scratch_home, tmp_path):
    app = create_app(Config(home=tmp_path / "data", demo=True))
    client = TestClient(app)

    r = client.post("/api/shortcut", headers={"X-Reshelf-Token": app.state.reshelf.token})

    path = scratch_home / "data" / "applications" / "music-reshelf.desktop"
    assert r.status_code == 200
    assert r.json() == {"path": str(path)}
    assert desktop_keys(path)["Name"] == "Music ReShelf"


def test_shortcut_endpoint_reports_write_failure(linux, scratch_home, tmp_path):
    (scratch_home / "data").mkdir(parents=True)
    (scratch_home / "data" / "applications").write_text("a file where the folder should be")
    app = create_app(Config(home=tmp_path / "data", demo=True))
    client = TestClient(app)

    r = client.post("/api/shortcut", headers={"X-Reshelf-Token": app.state.reshelf.token})

    assert r.status_code == 400
    assert r.json()["error"].startswith("Could not add Music ReShelf to the app menu: ")


def test_windows_powershell_failure_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(shortcut.sys, "platform", "win32")

    def fail(command, **kw):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(shortcut.subprocess, "run", fail)
    app = create_app(Config(home=tmp_path / "data", demo=True))
    client = TestClient(app)

    r = client.post("/api/shortcut", headers={"X-Reshelf-Token": app.state.reshelf.token})

    assert r.status_code == 400
    assert r.json()["error"].startswith("Could not add Music ReShelf to the app menu: ")


def test_log_to_file_writes_log_records_into_data_folder(tmp_path):
    log_file = tmp_path / "data" / "music-reshelf.log"
    root = entry.logging.getLogger()
    before = list(root.handlers)
    try:
        entry.add_log_file(log_file)
        entry.logging.getLogger("music_reshelf.test").warning("written to the file")
    finally:
        for handler in root.handlers[len(before):]:
            handler.close()
            root.removeHandler(handler)

    assert log_file.read_text(encoding="utf-8").rstrip().endswith("music_reshelf.test: written to the file")
