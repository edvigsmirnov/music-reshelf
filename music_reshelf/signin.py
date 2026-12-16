"""Sign-in from the cookie store of a browser installed on this computer.

ytmusicapi's browser auth needs only the Cookie header that music.youtube.com receives and the account index
(`x-goog-authuser`); it recomputes the SAPISIDHASH authorization on every request. This module reads that cookie
with yt-dlp's cookie reader, which knows each browser's store and its encryption on Linux, macOS and Windows.
Only cookies sent to music.youtube.com are kept; nothing else from the browser is read or stored.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

from .backend import AuthError, setup_browser_auth

log = logging.getLogger("music_reshelf.signin")

ORIGIN = "https://music.youtube.com"
YOUTUBE_DOMAINS = {"youtube.com", ".youtube.com", "music.youtube.com", ".music.youtube.com"}
SAPISID_COOKIE = "__Secure-3PAPISID"
MAX_COOKIE_LENGTH = 32_768  # browsers send at most a few kilobytes to one site

CHROMIUM_BROWSERS = ("chrome", "edge", "brave", "chromium", "vivaldi", "opera")
LABELS = {"firefox": "Firefox", "chrome": "Chrome", "edge": "Edge", "brave": "Brave", "chromium": "Chromium",
          "vivaldi": "Vivaldi", "opera": "Opera", "safari": "Safari"}
# Chrome 127+ on Windows encrypts cookies so that only Chrome itself can decrypt them (App-Bound Encryption).
LOCKED_ON_WINDOWS = {"chrome", "edge"}


class SignedOutError(AuthError):
    """The browser holds no YouTube sign-in; signing in to YouTube Music in that browser fixes it."""


def _browser_order() -> list[str]:
    order = ["firefox", *CHROMIUM_BROWSERS]
    if sys.platform == "darwin":
        order.append("safari")
    return order


def _browser_dirs(browser: str) -> list[Path]:
    """Folders where this browser keeps its profiles on this OS (they may not exist)."""
    from yt_dlp import cookies as ytc

    if browser == "firefox":
        return [Path(p) for p in ytc._firefox_browser_dirs()]
    if browser in CHROMIUM_BROWSERS:
        dirs = [Path(ytc._get_chromium_based_browser_settings(browser)["browser_dir"])]
        if browser == "chromium" and sys.platform == "linux":
            # the snap package keeps its profiles here, and yt-dlp does not look here
            dirs.append(Path.home() / "snap/chromium/common/chromium")
        return dirs
    return []


def _profile_for_reader(browser: str, profile: str | None) -> str | None:
    """`profile` as yt-dlp's cookie reader takes it.

    A Chromium-based browser whose profiles are not in the folder yt-dlp knows gets the profile folder (or, for
    no profile, the folder that holds the profiles) as a path; anything else comes back unchanged.
    """
    if browser not in CHROMIUM_BROWSERS or (profile and Path(profile).is_absolute()):
        return profile
    dirs = _browser_dirs(browser)
    found = [d for d in dirs if d.is_dir()]
    if not found or found[0] == dirs[0]:
        return profile
    return str(found[0] / profile) if profile else str(found[0])


def _firefox_profiles(roots: list[Path]) -> list[dict[str, str]]:
    profiles = []
    for root in roots:
        for db in sorted(root.glob("*/cookies.sqlite")) + sorted(root.glob("Profiles/*/cookies.sqlite")):
            folder = db.parent
            # Firefox names profile folders "<random>.<profile name>"
            name = folder.name.split(".", 1)[-1]
            profiles.append({"id": str(folder), "name": name})
    return profiles


def _chromium_profiles(browser_dir: Path) -> list[dict[str, str]]:
    try:
        cache = json.loads((browser_dir / "Local State").read_text(encoding="utf-8"))["profile"]["info_cache"]
    except (OSError, ValueError, KeyError, TypeError):
        cache = {}
    profiles = [{"id": folder, "name": str(info.get("name") or folder)}
                for folder, info in sorted(cache.items()) if (browser_dir / folder).is_dir()]
    if not profiles and (browser_dir / "Default").is_dir():
        profiles = [{"id": "Default", "name": "Default"}]
    return profiles


def list_browsers() -> list[dict[str, Any]]:
    """Browsers found on this computer, in the order the sign-in screen offers them.

    Each entry is `{id, label, profiles: [{id, name}], note}`. `profiles` is empty when the browser has a single
    store (Opera, Safari); pass the profile `id` back to `sign_in_from_browser`. `note` is a warning to show
    before the user picks the browser, or "".
    """
    found = []
    for browser in _browser_order():
        dirs = [d for d in _browser_dirs(browser) if d.is_dir()]
        if browser == "firefox":
            profiles = _firefox_profiles(dirs)
            if not profiles:
                continue
        elif browser == "safari":
            profiles = []
        else:
            if not dirs:
                continue
            profiles = [] if browser == "opera" else _chromium_profiles(dirs[0])
        note = ""
        if sys.platform == "win32" and browser in LOCKED_ON_WINDOWS:
            note = f"{LABELS[browser]} on Windows does not let other programs read its cookies; this may fail."
        found.append({"id": browser, "label": LABELS[browser], "profiles": profiles, "note": note})
    return found


class _Collector:
    """Logger for yt-dlp's cookie reader that keeps its messages instead of printing them."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, message: str, *_: Any, **__: Any) -> None:
        log.debug("yt-dlp: %s", message)

    def info(self, message: str, *_: Any, **__: Any) -> None:
        self.messages.append(message)
        log.debug("yt-dlp: %s", message)

    def warning(self, message: str, *_: Any, **__: Any) -> None:
        self.messages.append(message)
        log.info("yt-dlp: %s", message)

    def error(self, message: str, *_: Any, **__: Any) -> None:
        self.messages.append(message)
        log.info("yt-dlp: %s", message)

    def decrypt_failed(self) -> bool:
        return any("decrypt" in m.lower() for m in self.messages)


def _read_store(browser: str, profile: str | None, logger: _Collector) -> Any:
    """Every cookie of one browser profile, as an iterable of `http.cookiejar.Cookie`."""
    from yt_dlp.cookies import extract_cookies_from_browser

    return extract_cookies_from_browser(browser, profile, logger)


def _hint(browser: str) -> str:
    fallback = "or use \"Other ways to sign in\"."
    if browser in CHROMIUM_BROWSERS:
        if sys.platform == "win32":
            return f"{LABELS.get(browser, browser)} on Windows locks its cookies against other programs. " \
                   f"Sign in with Firefox, {fallback}"
        if sys.platform == "darwin":
            return f"Allow the Keychain prompt (\"{LABELS.get(browser, browser)} Safe Storage\") " \
                   f"and try again, {fallback}"
        return f"Unlock your keyring (GNOME Keyring or KWallet) and try again, {fallback}"
    return f"Try another browser, {fallback}"


def _is_cookie_value(value: str | None) -> bool:
    """Whether `value` can be a real cookie value (RFC 6265 cookie-octets, not empty).

    yt-dlp decrypts Chromium cookies with a wrong key without noticing when the decrypted bytes happen to be valid
    UTF-8; those values come out empty or as stray characters and must not be sent.
    """
    return bool(value) and all("!" <= ch <= "~" and ch not in '",;\\' for ch in value)


def youtube_cookie(browser: str, profile: str | None = None) -> str:
    """The Cookie header music.youtube.com receives from this browser profile.

    Raises AuthError naming the cause and a way forward when the store cannot be read or holds no signed-in
    YouTube session.
    """
    label = LABELS.get(browser)
    if label is None:
        raise AuthError(f"Unknown browser: {browser}")
    logger = _Collector()
    try:
        jar = _read_store(browser, _profile_for_reader(browser, profile), logger)
    except FileNotFoundError:
        raise SignedOutError(f"No {label} cookies found{' for this profile' if profile else ''}. "
                        f"Open YouTube Music in {label} once, then try again.") from None
    except Exception as e:  # keyring locked, DPAPI failure, database copy refused, layout change in yt-dlp
        raise AuthError(f"Could not read {label}'s cookies ({e}). {_hint(browser)}") from e

    cookies = [c for c in jar if c.domain in YOUTUBE_DOMAINS and not c.is_expired() and _is_cookie_value(c.value)]
    cookies.sort(key=lambda c: len(c.domain), reverse=True)  # host cookies before domain cookies, as browsers send
    by_name: dict[str, str] = {}
    for c in cookies:
        by_name.setdefault(c.name, c.value)
    if SAPISID_COOKIE not in by_name:
        if logger.decrypt_failed():
            raise AuthError(f"{label}'s YouTube cookies could not be decrypted. {_hint(browser)}")
        raise SignedOutError(f"{label}{' (this profile)' if profile else ''} is not signed in to YouTube. "
                        f"Open YouTube Music in {label}, sign in, then try again.")
    return "; ".join(f"{name}={value}" for name, value in by_name.items())


def headers_from_cookie(cookie: str, authuser: int = 0) -> str:
    """Raw request headers for ytmusicapi browser auth, built from a music.youtube.com Cookie header.

    `authuser` is the account index in a browser signed in to several Google accounts (0 is the first).
    """
    from ytmusicapi.helpers import get_authorization, sapisid_from_cookie

    try:
        sapisid = sapisid_from_cookie(cookie)
    except KeyError:
        raise SignedOutError(f"The cookie has no {SAPISID_COOKIE} value - sign in to YouTube Music first.") from None
    return "\n".join([
        f"cookie: {cookie}",
        f"x-goog-authuser: {authuser}",
        f"origin: {ORIGIN}",
        f"authorization: {get_authorization(sapisid + ' ' + ORIGIN)}",
    ])


def sign_in_from_browser(auth_file: Path, browser: str, profile: str | None = None, authuser: int = 0) -> None:
    """Write `auth_file` (browser.json) from the YouTube session of an installed browser."""
    sign_in_with_cookie(auth_file, youtube_cookie(browser, profile), authuser)


def sign_in_with_cookie(auth_file: Path, cookie: str, authuser: int = 0) -> None:
    """Write `auth_file` (browser.json) from a music.youtube.com Cookie header, such as the helper extension sends.

    Raises AuthError when the header is malformed (every `name=value` pair must hold cookie characters only, which
    also keeps line breaks out of the stored headers) or has no YouTube session.
    """
    if authuser < 0:
        raise AuthError("The account number must be 0 or more")
    pairs = [p.strip() for p in cookie.split(";") if p.strip()]
    if not pairs or len(cookie) > MAX_COOKIE_LENGTH or not all(_is_cookie_pair(p) for p in pairs):
        raise AuthError("The YouTube cookie is malformed - sign in again")
    setup_browser_auth(auth_file, headers_from_cookie("; ".join(pairs), authuser))


def _is_cookie_pair(pair: str) -> bool:
    name, sep, value = pair.partition("=")
    return bool(sep) and _is_cookie_value(name) and "=" not in name and _is_cookie_value(value)
