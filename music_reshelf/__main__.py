"""Entry point: `music-reshelf` or `python -m music_reshelf`."""

from __future__ import annotations

import argparse
import logging
import os
import threading
import webbrowser
from pathlib import Path

from . import __version__
from .config import HOME_ENV, Config, default_home, move_legacy_home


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
    ap.add_argument("--version", action="version", version=f"music-reshelf {__version__}")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("uvicorn.access", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.home is None and not os.environ.get(HOME_ENV):
        move_legacy_home(Path.home())
    cfg = Config(home=(args.home or default_home()).expanduser(), port=args.port, demo=args.demo)
    if args.write_interval is not None:
        cfg.write_interval_s = max(0.0, args.write_interval)

    import uvicorn

    from .server import create_app

    app = create_app(cfg)
    url = f"http://127.0.0.1:{cfg.port}/"
    print(f"Music ReShelf {__version__} -{'DEMO MODE - ' if cfg.demo else ''}open {url}  (data: {cfg.home})")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="warning")


if __name__ == "__main__":
    main()
