"""Thin, defensive wrapper around ytmusicapi.

Responsibilities:
  * normalise ytmusicapi's loosely-typed dicts into plain Track / PlaylistInfo records
  * pace requests and retry transient failures with backoff
  * turn "soft" failures (a response without STATUS_SUCCEEDED) into exceptions
  * serialise all calls (ytmusicapi's requests session is not meant for concurrent use)

The rest of the app talks only to the `Backend` protocol, so the fake backend used
for demo mode and tests is a drop-in replacement.
"""

from __future__ import annotations

import logging
import queue
import re
import random
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Callable, Protocol, TypeVar

log = logging.getLogger("music_reshelf.backend")

T = TypeVar("T")

# Playlists that exist in every library but can't be edited through playlist edits.
READONLY_IDS = {"LM", "SE"}  # Liked Music, Episodes for later


class BackendError(Exception):
    """A request failed (after retries) or YouTube Music rejected it."""


class AuthError(BackendError):
    """Credentials missing, invalid, or expired."""


@dataclass
class Track:
    videoId: str
    title: str
    artists: str = ""                                          # the names in artistNames, joined with ", "
    artistNames: list[str] = field(default_factory=list)
    artistIds: list[str] = field(default_factory=list)         # one per name in artistNames; "" when it has none
    album: str = ""
    albumId: str = ""
    duration: int = 0            # seconds
    available: bool = True
    explicit: bool = False
    videoType: str = ""          # MUSIC_VIDEO_TYPE_ATV (album track), _OMV (official video), _UGC ...
    thumb: str = ""
    setVideoId: str = ""         # unique per playlist entry; empty for read-only playlists
    likeStatus: str = ""         # LIKE, DISLIKE or INDIFFERENT; empty when unknown (search results, older cache rows)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Track":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class PlaylistInfo:
    id: str
    title: str
    count: int | None = None
    thumb: str = ""


@dataclass
class Playlist:
    id: str
    title: str
    owned: bool
    tracks: list[Track]
    description: str = ""
    privacy: str = ""
    thumb: str = ""


@dataclass
class Album:
    browseId: str
    title: str
    artists: str
    year: str
    thumb: str
    tracks: list[Track]
    releaseType: str = ""        # "Album", "EP", "Single", ... as YouTube Music labels it
    artistNames: list[str] = field(default_factory=list)
    artistIds: list[str] = field(default_factory=list)         # one per name in artistNames; "" when it has none

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Album":
        return cls(**{**d, "tracks": [Track.from_dict(t) for t in d.get("tracks") or []]})


@dataclass
class Release:
    """One entry of an artist's discography, without its tracks."""
    browseId: str
    title: str
    releaseType: str             # "Album", "EP" or "Single"
    year: str
    thumb: str = ""


@dataclass
class Artist:
    browseId: str
    name: str
    thumb: str
    releases: list[Release]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Artist":
        return cls(**{**d, "releases": [Release(**r) for r in d.get("releases") or []]})


class Backend(Protocol):
    def whoami(self) -> str: ...
    def list_playlists(self) -> list[PlaylistInfo]: ...
    def get_playlist(self, playlist_id: str) -> Playlist: ...
    def create_playlist(self, title: str, description: str = "", privacy: str = "PRIVATE") -> str: ...
    def add(self, playlist_id: str, video_ids: list[str], allow_duplicates: bool = False) -> list[tuple[str, str]]: ...
    def remove(self, playlist_id: str, items: list[tuple[str, str]]) -> None: ...
    # Applies the moves in order in one request; a move with no successor goes to the end.
    def move(self, playlist_id: str, moves: list[tuple[str, str | None]]) -> None: ...
    move_batch: int          # most moves to send in one `move` call
    read_lag_seconds: float  # how long a read can still show the order from before an edit
    def search(self, query: str, kind: str) -> list[dict[str, Any]]: ...
    def get_album(self, browse_id: str) -> Album: ...
    def get_artist(self, channel_id: str) -> Artist: ...
    def rate(self, video_id: str, rating: str) -> None: ...


def _thumb(item: dict[str, Any]) -> str:
    thumbs = item.get("thumbnails") or []
    if not thumbs:
        return ""
    # pick the smallest that is still >= 60px wide, else the last one
    for t in thumbs:
        if (t.get("width") or 0) >= 60:
            return t.get("url", "")
    return thumbs[-1].get("url", "")


def _artists(item: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The item's artist names and their ids, pairwise; an artist without a name is left out."""
    arts = [a for a in item.get("artists") or [] if a and a.get("name")]
    return [a["name"] for a in arts], [a.get("id") or "" for a in arts]


def track_from_ytm(item: dict[str, Any]) -> Track | None:
    vid = item.get("videoId")
    if not vid:
        return None  # e.g. deleted entries with no id: nothing we can act on
    names, ids = _artists(item)
    album = item.get("album") or {}
    dur = item.get("duration_seconds")
    if dur is None and item.get("duration"):
        dur = _parse_duration(item["duration"])
    return Track(
        videoId=vid,
        title=item.get("title") or "",
        artists=", ".join(names),
        artistNames=names,
        artistIds=ids,
        album=(album.get("name") if isinstance(album, dict) else str(album)) or "",
        albumId=(album.get("id") if isinstance(album, dict) else "") or "",
        duration=int(dur or 0),
        available=bool(item.get("isAvailable", True)),
        explicit=bool(item.get("isExplicit", False)),
        videoType=item.get("videoType") or "",
        thumb=_thumb(item),
        setVideoId=item.get("setVideoId") or "",
        likeStatus=item.get("likeStatus") or "",
    )


def _parse_duration(s: str) -> int:
    try:
        parts = [int(p) for p in str(s).split(":")]
    except ValueError:
        return 0
    total = 0
    for p in parts:
        total = total * 60 + p
    return total


class BackendPool:
    """Connections for one kind of work. Each caller borrows a free connection for its call, so up to as many
    calls as connections run side by side, and a slow call holds up only its own connection."""

    def __init__(self, connections: list[Any]) -> None:
        if not connections:
            raise ValueError("a pool needs at least one connection")
        self.size = len(connections)
        self._free: queue.Queue[Any] = queue.Queue()
        for connection in connections:
            self._free.put(connection)

    @contextmanager
    def borrow(self) -> Iterator[Any]:
        """A free connection for the `with` block; waits while all of them are in use."""
        connection = self._free.get()
        try:
            yield connection
        finally:
            self._free.put(connection)


class _Pacer:
    def __init__(self) -> None:
        self._last = 0.0

    def wait(self, interval: float) -> None:
        delta = time.monotonic() - self._last
        if delta < interval:
            time.sleep(interval - delta)
        self._last = time.monotonic()


def _request_was_sent(error: Exception) -> bool:
    """False only for errors raised before a connection to the server existed, when nothing was sent."""
    import requests
    from urllib3.exceptions import NewConnectionError

    if isinstance(error, requests.exceptions.ConnectTimeout):
        return False
    if isinstance(error, requests.exceptions.ConnectionError) and error.args:
        return not isinstance(getattr(error.args[0], "reason", None), NewConnectionError)
    return True


class YTMBackend:
    def __init__(self, auth_file: Path, *, write_interval: float = 0.35, read_interval: float = 0.05,
                 retries: int = 4, add_batch: int = 50, remove_batch: int = 50, move_batch: int = 25,
                 read_lag_seconds: float = 8.0, timeout_seconds: float = 10.0) -> None:
        from ytmusicapi import YTMusic  # imported lazily so demo mode works without auth

        if not auth_file.exists():
            raise AuthError("Not signed in yet")
        import requests

        # A request that hangs fails after the timeout and frees this connection; _call retries it unless it was a
        # write that was sent.
        session = requests.Session()
        session.request = partial(session.request, timeout=timeout_seconds)  # type: ignore[method-assign]
        try:
            self.yt = YTMusic(str(auth_file), requests_session=session)
        except requests.exceptions.RequestException as e:  # offline / proxy / DNS: not a credentials problem
            raise BackendError(
                f"Can't reach YouTube Music ({type(e).__name__}). Check your connection and reload.") from e
        except Exception as e:  # malformed json, wrong header set, ...
            raise AuthError(f"Could not load credentials: {e}") from e
        self._lock = threading.RLock()
        self._pacer = _Pacer()
        self.write_interval = write_interval
        self.read_interval = read_interval
        self.retries = retries
        self.move_batch = move_batch
        self.read_lag_seconds = read_lag_seconds
        self.add_batch = add_batch
        self.remove_batch = remove_batch

    # -- plumbing

    def _call(self, fn: Callable[..., T], *args: Any, write: bool = False, **kwargs: Any) -> T:
        import requests
        from ytmusicapi.exceptions import YTMusicServerError, YTMusicUserError

        last: Exception | None = None
        for attempt in range(1, self.retries + 1):
            with self._lock:
                self._pacer.wait(self.write_interval if write else self.read_interval)
                try:
                    return fn(*args, **kwargs)
                except YTMusicUserError as e:  # our mistake / bad input: retrying won't help
                    raise BackendError(str(e)) from e
                except YTMusicServerError as e:
                    msg = str(e)
                    if "401" in msg or "403" in msg or "Unauthorized" in msg:
                        raise AuthError("YouTube Music rejected the credentials - sign in again") from e
                    if "400" in msg or "404" in msg:
                        raise BackendError(msg) from e
                    last = e
                except Exception as e:  # network errors, JSON hiccups, KeyErrors from layout changes
                    if isinstance(e, KeyError | TypeError | IndexError) and (attempt >= 2 or write):
                        raise BackendError(
                            f"Unexpected response layout ({type(e).__name__}: {e}). "
                            "ytmusicapi may need an update: pip install -U ytmusicapi"
                        ) from e
                    if write and _request_was_sent(e):  # a repeat could apply the edit twice
                        raise BackendError(
                            "The connection broke during an edit, so YouTube Music may have applied it. "
                            "Reload the playlist to check before trying again."
                        ) from e
                    last = e
            delay = min(20.0, 0.8 * 2 ** (attempt - 1)) + random.uniform(0, 0.4)
            log.warning("%s failed (attempt %d/%d): %s; retrying in %.1fs",
                        getattr(fn, "__name__", "call"), attempt, self.retries, last, delay)
            time.sleep(delay)
        if isinstance(last, requests.exceptions.RequestException):  # its text names pools, URLs and keys
            raise BackendError(f"Can't reach YouTube Music ({type(last).__name__}). "
                               "Check your connection and try again.") from last
        raise BackendError(f"Request failed after {self.retries} attempts: {last}")

    @staticmethod
    def _ok(resp: Any) -> bool:
        if isinstance(resp, str):
            return "SUCCEEDED" in resp
        if isinstance(resp, dict):
            return "SUCCEEDED" in str(resp.get("status", ""))
        return False

    # -- reads

    def whoami(self) -> str:
        try:
            info = self._call(self.yt.get_account_info)
            return info.get("accountName") or info.get("channelHandle") or "signed in"
        except AuthError:
            raise
        except BackendError:
            # Some accounts and brand accounts fail here. A signed-in library always holds Liked Music, while
            # credentials YouTube treats as signed out get an empty library instead of an error.
            if self._call(self.yt.get_library_playlists, limit=1):
                return "signed in"
            raise AuthError("YouTube Music sees no signed-in account in these credentials - sign in again") from None

    def list_playlists(self) -> list[PlaylistInfo]:
        raw = self._call(self.yt.get_library_playlists, limit=None)
        out: list[PlaylistInfo] = []
        seen: set[str] = set()
        for p in raw:
            pid = p.get("playlistId")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            count = p.get("count")
            try:
                count = int(str(count).replace(",", "").split()[0]) if count is not None else None
            except (ValueError, IndexError):
                count = None
            out.append(PlaylistInfo(id=pid, title=p.get("title") or pid, count=count, thumb=_thumb(p)))
        if "LM" not in seen:
            out.insert(0, PlaylistInfo(id="LM", title="Liked Music"))
        return out

    def get_playlist(self, playlist_id: str) -> Playlist:
        raw = self._call(self.yt.get_playlist, playlist_id, limit=None)
        tracks = [t for t in (track_from_ytm(i) for i in raw.get("tracks") or []) if t]
        owned = bool(raw.get("owned")) and playlist_id not in READONLY_IDS
        if owned and tracks and not all(t.setVideoId for t in tracks):
            # should not happen for owned playlists; refuse to edit rather than guess
            log.warning("playlist %s is owned but some entries lack setVideoId; treating as read-only", playlist_id)
            owned = False
        return Playlist(
            id=playlist_id,
            title=raw.get("title") or playlist_id,
            owned=owned,
            tracks=tracks,
            description=raw.get("description") or "",
            privacy=raw.get("privacy") or "",
            thumb=_thumb(raw),
        )

    def search(self, query: str, kind: str) -> list[dict[str, Any]]:
        if kind not in {"songs", "albums", "videos", "artists"}:
            raise BackendError(f"unsupported search kind {kind}")
        raw = self._call(self.yt.search, query, filter=kind, limit=40)
        out: list[dict[str, Any]] = []
        for r in raw:
            if kind == "artists":
                if r.get("browseId"):
                    out.append({"type": "artist", "browseId": r["browseId"], "name": r.get("artist") or "",
                                "thumb": _thumb(r)})
            elif kind == "albums":
                if not r.get("browseId"):
                    continue
                names, ids = _artists(r)
                out.append({"type": "album", "browseId": r["browseId"], "title": r.get("title") or "",
                            "artists": ", ".join(names), "artistNames": names, "artistIds": ids, "year": str(r.get("year") or ""), "thumb": _thumb(r),
                            "albumType": r.get("type") or ""})
            else:
                t = track_from_ytm(r)
                if t:
                    out.append({"type": "track", **t.to_dict()})
        return out

    def get_album(self, browse_id: str) -> Album:
        raw = self._call(self.yt.get_album, browse_id)
        names, ids = _artists(raw)
        tracks = []
        for item in raw.get("tracks") or []:
            t = track_from_ytm(item)
            if t:
                if not t.album:
                    t.album = raw.get("title") or ""
                    t.albumId = browse_id
                tracks.append(t)
        return Album(browseId=browse_id, title=raw.get("title") or "", artists=", ".join(names),
                     year=str(raw.get("year") or ""), thumb=_thumb(raw), tracks=tracks,
                     releaseType=raw.get("type") or "", artistNames=names, artistIds=ids)

    def get_artist(self, channel_id: str) -> Artist:
        """The artist's whole discography: every album, EP and single, in YouTube Music's order."""
        raw = self._call(self.yt.get_artist, channel_id)
        releases: list[Release] = []
        seen: set[str] = set()
        # Items of the "albums" section carry no type; the "singles" section mixes EPs and singles.
        for section, default_type in (("albums", "Album"), ("singles", "Single")):
            shelf = raw.get(section) or {}
            items = shelf.get("results") or []
            if shelf.get("browseId") and shelf.get("params"):  # the shelf shows only part of the list
                items = self._call(self.yt.get_artist_albums, shelf["browseId"], shelf["params"], limit=None)
            for item in items:
                bid = item.get("browseId")
                if not bid or bid in seen:
                    continue
                seen.add(bid)
                releases.append(Release(browseId=bid, title=item.get("title") or "",
                                        releaseType=item.get("type") or default_type,
                                        year=str(item.get("year") or ""), thumb=_thumb(item)))
        return Artist(browseId=channel_id, name=raw.get("name") or "", thumb=_thumb(raw), releases=releases)

    # -- writes

    def create_playlist(self, title: str, description: str = "", privacy: str = "PRIVATE") -> str:
        resp = self._call(self.yt.create_playlist, title, description, privacy_status=privacy, write=True)
        if isinstance(resp, str) and resp and "STATUS" not in resp:
            return resp
        raise BackendError(f"Could not create playlist: {resp}")

    def add(self, playlist_id: str, video_ids: list[str], allow_duplicates: bool = False) -> list[tuple[str, str]]:
        """Add videos (in order). Returns [(videoId, new setVideoId)] for added entries.

        Callers are expected to have removed videos already present in the playlist when
        allow_duplicates is False - YouTube rejects the *whole* batch otherwise.
        """
        added: list[tuple[str, str]] = []
        for i in range(0, len(video_ids), self.add_batch):
            chunk = video_ids[i:i + self.add_batch]
            resp = self._call(self.yt.add_playlist_items, playlist_id, chunk,
                              duplicates=allow_duplicates, write=True)
            if not self._ok(resp):
                raise BackendError(
                    f"YouTube Music rejected adding {len(chunk)} item(s) "
                    f"(after {len(added)} succeeded). Response: {str(resp)[:300]}"
                )
            for r in (resp.get("playlistEditResults") or []) if isinstance(resp, dict) else []:
                if r and r.get("videoId") and r.get("setVideoId"):
                    added.append((r["videoId"], r["setVideoId"]))
        return added

    def remove(self, playlist_id: str, items: list[tuple[str, str]]) -> None:
        for i in range(0, len(items), self.remove_batch):
            chunk = items[i:i + self.remove_batch]
            payload = [{"videoId": v, "setVideoId": s} for v, s in chunk]
            resp = self._call(self.yt.remove_playlist_items, playlist_id, payload, write=True)
            if not self._ok(resp):
                raise BackendError(f"YouTube Music rejected removing {len(chunk)} item(s): {str(resp)[:300]}")

    def move(self, playlist_id: str, moves: list[tuple[str, str | None]]) -> None:
        # One request for all moves: ytmusicapi's edit_playlist takes a single moveItem, but the endpoint
        # applies a list of move actions in order (checked with tools/move_experiment.py).
        actions = []
        for set_video_id, successor in moves:
            action = {"action": "ACTION_MOVE_VIDEO_BEFORE", "setVideoId": set_video_id}
            if successor is not None:
                action["movedSetVideoIdSuccessor"] = successor
            actions.append(action)
        body = {"playlistId": playlist_id.removeprefix("VL"), "actions": actions}
        resp = self._call(self.yt._send_request, "browse/edit_playlist", body, write=True)
        if not self._ok(resp):
            raise BackendError(f"Move rejected: {str(resp)[:300]}")

    def rate(self, video_id: str, rating: str) -> None:
        """Sets the thumbs-up state of a video: LIKE, DISLIKE or INDIFFERENT (removes the rating).
        The response is not checked; callers verify by reading Liked Music back."""
        self._call(self.yt.rate_song, video_id, rating, write=True)


def _uncmd(text: str) -> str:
    """Undo Windows cmd escaping from Chrome's "Copy as cURL (cmd)"."""
    text = re.sub(r"\^\s*\r?\n", " ", text)           # ^ line continuations
    text = text.replace('\\^"', '\\"').replace('^"', '"')
    return re.sub(r"\^(.)", r"\1", text)               # ^% ^& ^^ ...


_CURL_ARG = re.compile(
    r"""(?:^|\s)(-H|--header|-b|--cookie)\s+(?:\$?'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""")


def headers_from_curl(text: str) -> str:
    """Turn a "Copy as cURL" command (bash or cmd flavour) into raw "name: value" header lines.

    Only -H/--header and -b/--cookie arguments are read; the URL and request body are ignored.
    With "Copy all as cURL", the first command carrying an authorization header is used.
    """
    text = text.strip()
    if "^\"" in text or re.search(r"\^\s*\r?\n", text):
        text = _uncmd(text)
    commands = re.split(r"(?:^|\n)\s*(?=curl\s)", text)
    commands = [c for c in commands if c.strip().startswith("curl")] or [text]
    chosen = next((c for c in commands if "sapisidhash" in c.lower()), commands[0])
    lines: list[str] = []
    for flag, single, double in _CURL_ARG.findall(chosen):
        value = single if single is not None and single != "" else double
        value = value.replace("\\'", "'").replace('\\"', '"')
        if flag in ("-b", "--cookie"):
            lines.append(f"cookie: {value}")
        elif ":" in value:
            lines.append(value)
    return "\n".join(lines)


def setup_browser_auth(auth_file: Path, headers_raw: str) -> None:
    """Create browser.json from request headers copied out of the browser's dev tools.
    Accepts raw request headers or a "Copy as cURL" command."""
    import os

    from ytmusicapi import setup

    if headers_raw.lstrip().lower().startswith("curl"):
        headers_raw = headers_from_curl(headers_raw)
    low = headers_raw.lower()
    if "cookie" not in low:
        raise AuthError("The pasted headers contain no Cookie header - copy the request headers of a "
                        "POST request to music.youtube.com (see the instructions).")
    if "sapisidhash" not in low:
        # without it ytmusicapi mistakes the file for an OAuth token file
        raise AuthError("The pasted headers have no 'authorization: SAPISIDHASH …' line. Copy them from a "
                        "POST request to /youtubei/v1/browse (not a GET or page request) while signed in.")
    auth_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = auth_file.with_suffix(".tmp")
    try:
        setup(filepath=str(tmp), headers_raw=headers_raw)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        raise AuthError(f"Could not parse headers: {e}") from e
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(auth_file)
