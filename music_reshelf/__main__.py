"""Entry point: `music-reshelf` or `python -m music_reshelf`."""

from __future__ import annotations

import argparse
import http.client
import logging
import logging.handlers
import os
import socket
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

from . import __version__
from .config import HOME_ENV, Config, default_home, move_legacy_home
from .launcher import copy_helper, launcher_path, set_up_menu_entry

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
log = logging.getLogger("music_reshelf")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="music-reshelf",
                                 description="Music ReShelf: local playlist editor for YouTube Music")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--home", type=Path, default=None,
                    help="data directory (default ~/.music-reshelf or $MUSIC_RESHELF_HOME)")
    ap.add_argument("--demo", action="store_true", help="run against a fake in-memory library")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--write-interval", type=float, default=None,
                    help="seconds between write requests (default 0.35)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--log-to-file", action="store_true",
                    help="also write the log to music-reshelf.log in the data directory (app-menu starts do)")
    ap.add_argument("--add-shortcut", action="store_true",
                    help="add Music ReShelf to the app menu (Start Menu, Applications) and exit")
    ap.add_argument("--no-update-check", action="store_true",
                    help="never ask pypi.org whether a newer version is out (done once a day otherwise)")
    ap.add_argument("--version", action="version", version=f"music-reshelf {__version__}")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format=LOG_FORMAT, datefmt="%H:%M:%S")
    for noisy in ("uvicorn.access", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.home is None and not os.environ.get(HOME_ENV):
        move_legacy_home(Path.home())
    cfg = Config(home=(args.home or default_home()).expanduser().absolute(), port=args.port, demo=args.demo,
                 check_updates=not (args.demo or args.no_update_check))
    if args.write_interval is not None:
        cfg.write_interval_s = max(0.0, args.write_interval)
    launcher = launcher_path()
    if args.log_to_file or launcher is not None:  # the launcher runs the app without a console on Windows
        add_log_file(cfg.home / "music-reshelf.log")

    if args.add_shortcut:
        from .shortcut import add_shortcut, start_arguments

        print(f"Added to the app menu: {add_shortcut(start_arguments(cfg))}")
        return

    url = f"http://{cfg.host}:{cfg.port}/"
    holder = port_holder(cfg.host, cfg.port)
    if holder == "music-reshelf":
        log.info("Music ReShelf already runs at %s", url)
        if not args.no_browser:
            webbrowser.open(url)
        return
    if holder == "other":
        sys.exit(f"Port {cfg.port} is used by another program. Start Music ReShelf on a free one with --port.")

    if launcher is not None:
        set_up_launcher_start(cfg, launcher)

    from .server import create_server

    server = create_server(cfg)
    log.info("Music ReShelf %s - %sopen %s  (data: %s)", __version__, "DEMO MODE - " if cfg.demo else "", url, cfg.home)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    server.run()


def set_up_launcher_start(cfg: Config, launcher: Path) -> None:
    """Refresh the helper copy in the data folder; outside demo mode also keep the app-menu entry."""
    from .shortcut import add_shortcut, start_arguments

    cfg.ensure()
    try:
        copy_helper(cfg.home)
    except OSError as e:
        log.warning("Could not copy the browser helper into %s: %s", cfg.home, e)
    if not cfg.demo:
        set_up_menu_entry(cfg.home, launcher, lambda: add_shortcut(start_arguments(cfg)))


def add_log_file(path: Path) -> None:
    """Send the log also to `path`, kept under about 2 MB in two files; for starts that show no terminal."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt="%Y-%m-%d %H:%M:%S"))
    logging.getLogger().addHandler(handler)


def port_holder(host: str, port: int) -> str:
    """Who listens on `host`:`port`: "music-reshelf", "other" (any other program), or "none"."""
    try:
        socket.create_connection((host, port), timeout=1).close()
    except OSError:
        return "none"
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with no_proxy.open(f"http://{host}:{port}/", timeout=3) as resp:
            page = resp.read(65536).decode("utf-8", "replace")
    except (OSError, ValueError, http.client.HTTPException):  # the last: an answer that is not HTTP
        return "other"
    return "music-reshelf" if "window.RESHELF" in page else "other"


if __name__ == "__main__":
    main()
