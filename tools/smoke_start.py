"""Start an installed Music ReShelf in demo mode, check that it serves the app, then stop it through Quit.

Usage: python tools/smoke_start.py [--command music-reshelf] [--version X.Y.Z] [--launcher]

Runs the command (found on PATH, or a path) with `--demo --no-browser --no-update-check` on a free port and a
throwaway data folder. Passes when `--version` and `/api/status` name the expected version (when given), the page
and `/api/status` answer in demo mode, and `POST /api/quit` ends the process with exit code 0.

With `--launcher` the command is the PyApp installer launcher: it starts the app in the background and exits, and
on Windows the app has no console for `--version` output. Then the launcher must exit with code 0, the version
is read from `/api/status` only, and the app has stopped when its port no longer answers.

Standard library only, so it runs on any Python that can start the installed command.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

START_TIMEOUT_SECONDS = 120  # a launcher's first start downloads Python and installs the app first
STOP_TIMEOUT_SECONDS = 20


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fail(message: str) -> None:
    raise SystemExit(f"smoke test failed: {message}")


def request(url: str, token: str = "", method: str = "GET") -> tuple[int, str]:
    req = urllib.request.Request(url, method=method, headers={"X-Reshelf-Token": token} if token else {})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


def wait_for_page(base: str, proc: subprocess.Popen, launcher: bool) -> str:
    """The page HTML once the server answers; fails when the app process ends or the timeout passes first.

    A launcher process may end with code 0 before the app answers, since the app runs on in the background.
    """
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None and not (launcher and code == 0):
            fail(f"the app exited with code {code} before it answered")
        try:
            status, html = request(base)
            if status == 200:
                return html
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(0.25)
    fail(f"no answer on {base} within {START_TIMEOUT_SECONDS} s")
    raise AssertionError("unreachable")


def wait_for_stop(base: str) -> None:
    """Returns once nothing answers on `base`; fails when the timeout passes first."""
    deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            request(base)
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            return
        time.sleep(0.25)
    fail(f"the app still answers on {base} {STOP_TIMEOUT_SECONDS} s after Quit")


def quit_if_running(base: str, token: str) -> None:
    """Asks the app on `base` to quit; an app that no longer answers is left alone."""
    try:
        request(base + "api/quit", token, method="POST")
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--command", default="music-reshelf", help="the installed command (default: music-reshelf)")
    parser.add_argument("--version", default="", help="the version the command must report")
    parser.add_argument("--launcher", action="store_true", help="the command is the PyApp installer launcher")
    args = parser.parse_args()

    command = shutil.which(args.command)
    if command is None:
        fail(f"{args.command} is not on PATH")

    if not args.launcher:
        reported = subprocess.run([command, "--version"], capture_output=True, text=True, timeout=60, check=True)
        print(reported.stdout.strip())
        if args.version and reported.stdout.split()[-1:] != [args.version]:
            fail(f"--version printed {reported.stdout.strip()!r}, expected {args.version}")

    port = free_port()
    base = f"http://127.0.0.1:{port}/"
    # The app may still hold its log file in the folder for a moment after Quit, which Windows cannot delete.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        proc = subprocess.Popen([command, "--demo", "--no-browser", "--no-update-check",
                                 "--port", str(port), "--home", home])
        token = ""
        try:
            html = wait_for_page(base, proc, args.launcher)
            match = re.search(r'token: "([^"]+)"', html)
            if "Music ReShelf" not in html or match is None:
                fail("the page is not the Music ReShelf app")
            token = match.group(1)

            status = json.loads(request(base + "api/status", token)[1])
            if status.get("demo") is not True or status.get("authed") is not True:
                fail(f"/api/status is not a signed-in demo: {status}")
            if args.version and status.get("version") != args.version:
                fail(f"/api/status names version {status.get('version')}, expected {args.version}")
            playlists = json.loads(request(base + "api/playlists", token)[1])
            if not playlists:
                fail("the demo library has no playlists")
            print(f"serves version {status.get('version')} with {len(playlists)} demo playlists")

            request(base + "api/quit", token, method="POST")
            code = proc.wait(timeout=STOP_TIMEOUT_SECONDS)
            if code != 0:
                fail(f"the {'launcher' if args.launcher else 'app'} exited with code {code}")
            if args.launcher:
                wait_for_stop(base)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if args.launcher and token:  # after a failed check the app still runs, apart from the launcher
                quit_if_running(base, token)
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
