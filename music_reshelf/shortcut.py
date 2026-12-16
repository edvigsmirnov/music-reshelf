"""App-menu entry that starts Music ReShelf without a terminal.

It goes into the Linux app menu, macOS Applications or the Windows Start Menu."""

from __future__ import annotations

import os
import plistlib
import shlex
import struct
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import HOME_NAME, Config
from .launcher import launcher_path

APP_NAME = "Music ReShelf"
ICONS = Path(__file__).parent / "static" / "icons"
PNG_ICON = ICONS / "music-reshelf-glyph-256.png"
ICO_ICON = ICONS / "favicon.ico"


def start_arguments(cfg: Config) -> list[str]:
    """Command-line arguments that start the app as `cfg` describes, logging to a file since no terminal shows it.

    Demo mode is never carried over; data folder and port only when they differ from the defaults. The data folder
    is compared with the one a start without MUSIC_RESHELF_HOME uses, since the entry starts without that variable.
    """
    arguments = ["--log-to-file"]
    if cfg.home != Path.home() / HOME_NAME:
        arguments += ["--home", str(cfg.home)]
    if cfg.port != Config.port:
        arguments += ["--port", str(cfg.port)]
    return arguments


def start_command(arguments: list[str]) -> list[str]:
    """The installer launcher with `arguments` when started from one (its install folder changes with updates);
    else this install's Python running `-m music_reshelf`, on Windows the console-less pythonw."""
    launcher = launcher_path()
    if launcher is not None:
        return [str(launcher), *arguments]
    python = Path(sys.executable)
    if sys.platform == "win32" and python.with_name("pythonw.exe").exists():
        python = python.with_name("pythonw.exe")
    return [str(python), "-m", "music_reshelf", *arguments]


def add_shortcut(arguments: list[str]) -> Path:
    """Create or replace the app-menu entry for this system; returns its path.

    The entry runs `start_command(arguments)`. Raises OSError when the entry cannot be written, and
    subprocess.CalledProcessError when PowerShell fails on Windows.
    """
    command = start_command(arguments)
    if sys.platform == "darwin":
        return _write_macos_app(Path.home() / "Applications", command)
    if sys.platform == "win32":
        return _write_windows_link(command)
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return _write_desktop_entry(Path(data_home) / "applications", command)


def _desktop_exec_word(word: str) -> str:
    """One word of a desktop entry `Exec` key, quoted by the Desktop Entry Specification's rules."""
    word = word.replace("%", "%%")
    if not any(c in word for c in " \t\n\"'\\><~|&;$*?#()`"):
        return word
    escaped = "".join("\\" + c if c in "\"`$\\" else c for c in word)
    return f'"{escaped}"'


def _write_desktop_entry(folder: Path, command: list[str]) -> Path:
    exec_line = " ".join(_desktop_exec_word(w) for w in command)
    # Backslashes in a string value are escapes too, so the quoted Exec escapes are doubled.
    exec_line = exec_line.replace("\\", "\\\\")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "music-reshelf.desktop"
    path.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=Edit your YouTube Music playlists\n"
        f"Exec={exec_line}\n"
        f"Icon={PNG_ICON}\n"
        "Terminal=false\n"
        "Categories=AudioVideo;Audio;\n",
        encoding="utf-8")
    path.chmod(0o755)
    return path


def _icns(png: bytes) -> bytes:
    """An .icns file holding `png` as its 256x256 image (type ic08)."""
    entry = b"ic08" + struct.pack(">I", 8 + len(png)) + png
    return b"icns" + struct.pack(">I", 8 + len(entry)) + entry


def _write_macos_app(folder: Path, command: list[str]) -> Path:
    app = folder / f"{APP_NAME}.app"
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(exist_ok=True)
    plist = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": "io.github.edvigsmirnov.music-reshelf",
        "CFBundleExecutable": "music-reshelf",
        "CFBundleIconFile": "music-reshelf.icns",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": __version__,
        "LSUIElement": True,  # the browser tab is the window; no Dock icon for the server
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
    script = contents / "MacOS" / "music-reshelf"
    script.write_text(f"#!/bin/sh\nexec {shlex.join(command)}\n", encoding="utf-8")
    script.chmod(0o755)
    (contents / "Resources" / "music-reshelf.icns").write_bytes(_icns(PNG_ICON.read_bytes()))
    return app


# Values come in through the environment, so no path needs PowerShell quoting.
_POWERSHELL_LINK = (
    "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:RESHELF_LINK); "
    "$link.TargetPath = $env:RESHELF_TARGET; $link.Arguments = $env:RESHELF_ARGUMENTS; "
    "$link.IconLocation = $env:RESHELF_ICON; $link.Description = 'Edit your YouTube Music playlists'; "
    "$link.Save()"
)


def _write_windows_link(command: list[str]) -> Path:
    programs = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    programs.mkdir(parents=True, exist_ok=True)
    link = programs / f"{APP_NAME}.lnk"
    env = os.environ | {"RESHELF_LINK": str(link), "RESHELF_TARGET": command[0],
                        "RESHELF_ARGUMENTS": subprocess.list2cmdline(command[1:]), "RESHELF_ICON": str(ICO_ICON)}
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _POWERSHELL_LINK],
                   env=env, check=True, capture_output=True)
    return link
