"""In-memory stand-in for YouTube Music.

Used by `music-reshelf --demo` and by the test-suite. It mimics the behaviour the real app
depends on: per-entry setVideoIds, "move X before Y", batch rejection when a
duplicate is added with duplicates=False, read-only Liked Music, add-to-bottom.
"""

from __future__ import annotations

import itertools
import random
import threading
import time
from typing import Any

from .backend import Album, Artist, BackendError, Playlist, PlaylistInfo, Release, Track

_ARTISTS = [
    ("Radiohead", ["OK Computer", "In Rainbows", "Kid A"]),
    ("Daft Punk", ["Discovery", "Random Access Memories"]),
    ("Massive Attack", ["Mezzanine", "Blue Lines"]),
    ("Portishead", ["Dummy", "Third"]),
    ("Rammstein", ["Mutter", "Sehnsucht"]),
    ("Kino", ["Gruppa krovi", "Zvezda po imeni Solntse"]),
    ("Björk", ["Homogenic", "Post"]),
    ("Boards of Canada", ["Music Has the Right to Children", "Geogaddi"]),
    ("Nina Simone", ["Pastel Blues", "I Put a Spell on You"]),
    ("Aphex Twin", ["Selected Ambient Works 85-92", "Syro"]),
    ("Kraftwerk", ["Trans-Europe Express", "The Man-Machine"]),
    ("Sade", ["Diamond Life", "Love Deluxe"]),
]
_WORDS = ("night light river glass city heart signal echo winter paper ghost electric "
          "silver golden empty blue machine dream motion shadow north fire ocean").split()


class FakeBackend:
    def __init__(self, seed: int = 7, *, latency: float = 0.0, songs_per_album: int = 11,
                 populate: bool = True) -> None:
        self._rng = random.Random(seed)
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self.latency = latency
        self.move_batch = 25
        self.read_lag_seconds = 0.0  # reads here always show the latest order
        self.calls: list[str] = []
        self.catalog: dict[str, Track] = {}
        self.albums: dict[str, Album] = {}
        self.playlists: dict[str, dict[str, Any]] = {}  # id -> {title, owned, entries:[(vid,setId)]}
        self.order: list[str] = []
        self.artists: dict[str, str] = {}  # channel id -> artist name
        self.disliked: set[str] = set()     # liked videos are the entries of Liked Music ("LM")
        if populate:
            self._build_catalog(songs_per_album)
            self._build_library()
            self._build_artists()

    def _nid(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids):06d}"

    def _build_catalog(self, per_album: int) -> None:
        rng = self._rng
        for artist, albums in _ARTISTS:
            for album in albums:
                bid = self._nid("MPREb_")
                tracks = []
                for n in range(per_album):
                    title = " ".join(rng.sample(_WORDS, rng.choice([1, 2, 2, 3]))).title()
                    vid = self._nid("v")
                    t = Track(videoId=vid, title=title, artists=artist, album=album, albumId=bid,
                              duration=rng.randint(95, 420), videoType="MUSIC_VIDEO_TYPE_ATV")
                    self.catalog[vid] = t
                    tracks.append(t)
                    if rng.random() < 0.12:  # an official music video of the same song
                        ov = self._nid("v")
                        self.catalog[ov] = Track(
                            videoId=ov, title=f"{title} (Official Video)", artists=artist,
                            duration=t.duration + rng.randint(0, 25), videoType="MUSIC_VIDEO_TYPE_OMV")
                    if rng.random() < 0.05:  # a remaster that is "the same song"
                        rv = self._nid("v")
                        self.catalog[rv] = Track(
                            videoId=rv, title=f"{title} - Remastered 2011", artists=artist, album=f"{album} (Deluxe)",
                            duration=t.duration, videoType="MUSIC_VIDEO_TYPE_ATV")
                self.albums[bid] = Album(browseId=bid, title=album, artists=artist,
                                         year=str(rng.randint(1975, 2022)), thumb="", tracks=tracks,
                                         releaseType="Album")

    def _build_library(self) -> None:
        rng = self._rng
        vids = list(self.catalog)
        liked = rng.sample(vids, min(260, len(vids)))
        self.playlists["LM"] = {"title": "Liked Music", "owned": False,
                                "entries": [(v, "") for v in liked]}
        self.order.append("LM")
        names = ["Evening chill", "Workout", "Car - Autobahn", "Focus / coding", "Russian rock",
                 "Rainy day", "Best of 90s", "Party", "Discover later", "Electronic gems", "Sunday morning"]
        for name in names:
            pid = self._nid("PL")
            picks = rng.sample(vids, rng.randint(25, 140))
            if rng.random() < 0.6:  # accidental exact duplicates
                picks += rng.sample(picks, rng.randint(1, 4))
                rng.shuffle(picks)
            self.playlists[pid] = {"title": name, "owned": True,
                                   "entries": [(v, self._nid("S")) for v in picks]}
            self.order.append(pid)
        pid = self._nid("PL")
        self.playlists[pid] = {"title": "Someone else's mix", "owned": False,
                               "entries": [(v, "") for v in rng.sample(vids, 30)]}
        self.order.append(pid)

    def _build_artists(self) -> None:
        """Gives every artist a channel id, and an EP and a single holding other versions of album songs. The
        EP's interlude features the next artist, so some tracks have two artists.

        Runs after the library is built and uses neither the rng nor the id counter, so the
        seeded catalog and playlists stay the same."""
        ids = {artist: f"UCfake{n:02d}" for n, (artist, _) in enumerate(_ARTISTS)}
        self.artists = {cid: artist for artist, cid in ids.items()}
        for item in [*self.catalog.values(), *self.albums.values()]:
            item.artistNames, item.artistIds = [item.artists], [ids[item.artists]]
        for n, (artist, albums) in enumerate(_ARTISTS):
            first = next(a for a in self.albums.values() if a.artists == artist and a.title == albums[0])
            year = int(first.year)
            ep_titles = [t.title for t in first.tracks[:3]] + [f"{artist} Interlude"]
            ep = self._add_release(f"MPREb_ep{n:02d}", f"{albums[0]} Sessions", artist, ids[artist],
                                   str(year + 1), "EP", ep_titles)
            self._add_release(f"MPREb_sg{n:02d}", first.tracks[3].title, artist, ids[artist], str(year), "Single",
                              [first.tracks[3].title])
            guest = _ARTISTS[(n + 1) % len(_ARTISTS)][0]
            interlude = ep.tracks[-1]
            interlude.artistNames.append(guest)
            interlude.artistIds.append(ids[guest])
            interlude.artists = ", ".join(interlude.artistNames)

    def _add_release(self, bid: str, title: str, artist: str, artist_id: str, year: str, release_type: str,
                     track_titles: list[str]) -> Album:
        tracks = []
        for i, track_title in enumerate(track_titles, 1):
            vid = f"{bid}_v{i}"
            self.catalog[vid] = Track(videoId=vid, title=track_title, artists=artist, artistNames=[artist],
                                      artistIds=[artist_id], album=title, albumId=bid,
                                      duration=180 + 10 * i, videoType="MUSIC_VIDEO_TYPE_ATV")
            tracks.append(self.catalog[vid])
        self.albums[bid] = Album(browseId=bid, title=title, artists=artist, year=year, thumb="", tracks=tracks,
                                 releaseType=release_type, artistNames=[artist], artistIds=[artist_id])
        return self.albums[bid]

    def _tick(self, name: str) -> None:
        """Records the call and waits out its latency; called before taking the lock, so calls from several
        threads wait side by side, like requests on separate YouTube connections."""
        self.calls.append(name)
        if self.latency:
            time.sleep(self.latency)

    def _pl(self, pid: str) -> dict[str, Any]:
        if pid not in self.playlists:
            raise BackendError(f"404 playlist {pid} not found")
        return self.playlists[pid]

    def _owned(self, pid: str) -> dict[str, Any]:
        pl = self._pl(pid)
        if not pl["owned"]:
            raise BackendError("403 not allowed to edit this playlist")
        return pl

    def entries(self, pid: str) -> list[tuple[str, str]]:
        return list(self._pl(pid)["entries"])

    def whoami(self) -> str:
        return "Demo account"

    def list_playlists(self) -> list[PlaylistInfo]:
        self._tick("list_playlists")
        with self._lock:
            return [PlaylistInfo(id=p, title=self.playlists[p]["title"], count=len(self.playlists[p]["entries"]))
                    for p in self.order]

    def get_playlist(self, playlist_id: str) -> Playlist:
        self._tick("get_playlist")
        with self._lock:
            pl = self._pl(playlist_id)
            liked = {v for v, _ in self.playlists.get("LM", {}).get("entries", [])}
            tracks = []
            for vid, sid in pl["entries"]:
                t = Track.from_dict(self.catalog[vid].to_dict())
                t.setVideoId = sid
                t.likeStatus = "LIKE" if vid in liked else "DISLIKE" if vid in self.disliked else "INDIFFERENT"
                tracks.append(t)
            return Playlist(id=playlist_id, title=pl["title"], owned=pl["owned"], tracks=tracks)

    def create_playlist(self, title: str, description: str = "", privacy: str = "PRIVATE") -> str:
        self._tick("create_playlist")
        with self._lock:
            pid = self._nid("PL")
            self.playlists[pid] = {"title": title, "owned": True, "entries": []}
            self.order.insert(1, pid)
            return pid

    def add(self, playlist_id: str, video_ids: list[str], allow_duplicates: bool = False) -> list[tuple[str, str]]:
        self._tick("add")
        with self._lock:
            pl = self._owned(playlist_id)
            existing = {v for v, _ in pl["entries"]}
            if not allow_duplicates:
                if len(set(video_ids)) != len(video_ids) or existing & set(video_ids):
                    raise BackendError("YouTube Music rejected adding items: duplicate in playlist")
            for v in video_ids:
                if v not in self.catalog:
                    raise BackendError(f"400 unknown video {v}")
            added = [(v, self._nid("S")) for v in video_ids]
            pl["entries"].extend(added)
            return added

    def remove(self, playlist_id: str, items: list[tuple[str, str]]) -> None:
        self._tick("remove")
        with self._lock:
            pl = self._owned(playlist_id)
            drop = {s for _, s in items}
            pl["entries"] = [e for e in pl["entries"] if e[1] not in drop]

    def move(self, playlist_id: str, moves: list[tuple[str, str | None]]) -> None:
        """Applies the moves in order as one request; an unknown id rejects the whole request."""
        self._tick("move")
        with self._lock:
            pl = self._owned(playlist_id)
            ents = list(pl["entries"])
            for set_video_id, successor in moves:
                idx = next((i for i, e in enumerate(ents) if e[1] == set_video_id), None)
                if idx is None:
                    raise BackendError(f"400 unknown setVideoId {set_video_id}")
                item = ents.pop(idx)
                if successor is None:
                    ents.append(item)
                    continue
                j = next((i for i, e in enumerate(ents) if e[1] == successor), None)
                if j is None:
                    raise BackendError(f"400 unknown successor {successor}")
                ents.insert(j, item)
            pl["entries"] = ents

    def search(self, query: str, kind: str) -> list[dict[str, Any]]:
        self._tick("search")
        with self._lock:
            q = query.lower().strip()
            if kind == "artists":
                return [{"type": "artist", "browseId": cid, "name": name, "thumb": ""}
                        for cid, name in self.artists.items() if q in name.lower()]
            if kind == "albums":
                return [{"type": "album", "browseId": a.browseId, "title": a.title, "artists": a.artists,
                         "artistNames": a.artistNames, "artistIds": a.artistIds, "year": a.year, "thumb": "", "albumType": a.releaseType}
                        for a in self.albums.values()
                        if q in a.title.lower() or q in a.artists.lower()][:40]
            hits = [t for t in self.catalog.values()
                    if q in t.title.lower() or q in t.artists.lower() or q in t.album.lower()]
            return [{"type": "track", **t.to_dict()} for t in hits[:40]]

    def get_album(self, browse_id: str) -> Album:
        self._tick("get_album")
        with self._lock:
            if browse_id not in self.albums:
                raise BackendError("404 album")
            return self.albums[browse_id]

    def get_artist(self, channel_id: str) -> Artist:
        self._tick("get_artist")
        with self._lock:
            if channel_id not in self.artists:
                raise BackendError("404 artist")
            name = self.artists[channel_id]
            releases = [Release(browseId=a.browseId, title=a.title, releaseType=a.releaseType, year=a.year)
                        for a in self.albums.values() if a.artists == name]
            return Artist(browseId=channel_id, name=name, thumb="", releases=releases)

    def rate(self, video_id: str, rating: str) -> None:
        """Liking puts the video at the top of Liked Music, as YouTube Music does; any other rating takes it out."""
        self._tick("rate")
        with self._lock:
            if video_id not in self.catalog:
                raise BackendError(f"400 unknown video {video_id}")
            if rating not in ("LIKE", "DISLIKE", "INDIFFERENT"):
                raise BackendError(f"Invalid rating {rating}")
            liked = self._pl("LM")["entries"]
            liked[:] = [e for e in liked if e[0] != video_id]
            self.disliked.discard(video_id)
            if rating == "LIKE":
                liked.insert(0, (video_id, ""))
            elif rating == "DISLIKE":
                self.disliked.add(video_id)
