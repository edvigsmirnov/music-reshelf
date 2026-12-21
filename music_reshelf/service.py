"""The organizer: every user-facing operation lives here.

Safety rules followed by every edit:
  1. read the playlist fresh from YouTube Music (never edit based on the cache)
  2. snapshot it locally (restorable from the UI)
  3. edit in small, paced steps; cancellable between steps
  4. read it back and verify the result; a reorder that drifted re-plans, up to three passes in all
"""

from __future__ import annotations

import itertools
import json
import random
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .backend import AuthError, Backend, BackendError, BackendPool, Playlist, Track
from .config import Config
from .jobs import Job, JobManager
from .planning import (apply_moves, insert_block, plan_moves, reconcile_target, release_year, song_key,
                       sorted_ids, year_sort_order, year_sorted_ids)
from .store import Store

Position = dict[str, Any]  # {"type": "end" | "top" | "before", "before": setVideoId}
ALBUM_LOOKUP_BATCH = 16  # albums a sort job looks up per call of lookup_albums


class OpError(Exception):
    """Something the user should see as a plain message."""


def _ids(pl: Playlist) -> list[str]:
    return [t.setVideoId for t in pl.tracks]


def _track_dict(t: Track) -> dict[str, Any]:
    """A track as the front end gets it; `songKey` is equal for versions of the same song."""
    return {**t.to_dict(), "songKey": song_key(t.title, t.artists)}


def _ranks(order: list[int]) -> list[int]:
    """Position of each index in `order`, by index."""
    rank = [0] * len(order)
    for pos, i in enumerate(order):
        rank[i] = pos
    return rank


def _fmt_pos(pos: Position | None) -> str:
    if not pos or pos.get("type") == "end":
        return "at the end"
    if pos.get("type") == "top":
        return "at the top"
    return "at the chosen position"


class Library:
    """`backend` is the edit connection: jobs run on it one at a time, so edits apply in order. `interactive`
    serves the reads a user waits for and `background` the album lookups for release years, each on connections
    of their own; a pool left out shares `backend`."""

    # A job starts from the read that verified the previous job's edit of the same playlist, instead of reading it
    # again, when that job ended done and the read is less than this many seconds old; 0 turns the reuse off.
    verified_read_reuse_seconds = 1.0

    def __init__(self, backend: Backend, store: Store, jobs: JobManager, cfg: Config,
                 interactive: BackendPool | None = None, background: BackendPool | None = None) -> None:
        self.backend = backend
        self.interactive = interactive or BackendPool([backend])
        self.background = background or BackendPool([backend])
        self.store = store
        self.jobs = jobs
        self.cfg = cfg
        # Reads are numbered in the order they start; a counter, since two reads can start in one tick of a coarse
        # clock (about 15.6 ms on Windows). Per cached playlist, the number of the read it came from: a read that
        # started earlier, and finished after it on another connection, is older and must not replace it.
        self._read_numbers = itertools.count(1)
        self._cached_read_number: dict[str, int] = {}
        self._cache_lock = threading.Lock()
        # The last read on the edit connection that showed a job's edit, with that job and the `time.monotonic()`
        # it was kept at; worker thread only.
        self._verified: tuple[Job, Playlist, float] | None = None

    def playlists(self, refresh: bool = False) -> list[dict[str, Any]]:
        if refresh or self.store.playlists_fetched_at() is None:
            with self.interactive.borrow() as connection:
                self.store.save_playlist_list(connection.list_playlists())
        return self.store.playlist_list()

    def playlist(self, pid: str, refresh: bool = False) -> dict[str, Any]:
        pl = None if refresh else self.store.cached_playlist(pid)
        if pl is None:
            with self.interactive.borrow() as connection:
                pl = self._fresh(pid, connection)
        album_ids = list(dict.fromkeys(t.albumId for t in pl.tracks if t.albumId))
        albums = self.store.cached_albums(album_ids)
        plain = [t.to_dict() for t in pl.tracks]
        rank = _ranks(year_sort_order(plain, albums))
        rank_desc = _ranks(year_sort_order(plain, albums, descending=True))
        tracks = []
        for i, t in enumerate(pl.tracks):
            album = albums.get(t.albumId)
            tracks.append({**_track_dict(t), "year": release_year(album["year"]) if album else None,
                           "yearRank": rank[i], "yearRankDesc": rank_desc[i]})
        return {"id": pl.id, "title": pl.title, "owned": pl.owned,
                "fetched_at": self.store.fetched_at(pid), "tracks": tracks,
                "uncachedAlbums": [a for a in album_ids if a not in albums]}

    def _fresh(self, pid: str, connection: Backend | None = None) -> Playlist:
        """Reads `pid` on `connection` (default: the edit connection) and caches it. When a read that started
        later is cached already, this read is older: the cached copy stays and is returned instead."""
        if connection is None:
            # Every write is followed by a read here or fails its job, so only a failed job can leave a kept read
            # that predates one of its writes, and `_start_read` takes reads of done jobs only.
            self._verified = None
        with self._cache_lock:
            number = next(self._read_numbers)
        pl = (connection or self.backend).get_playlist(pid)
        with self._cache_lock:
            if number < self._cached_read_number.get(pid, 0):
                return self.store.cached_playlist(pid) or pl
            self._cached_read_number[pid] = number
            self.store.save_playlist(pl)
        return pl

    def _start_read(self, pid: str) -> Playlist:
        """A job's read of `pid` before its edit, on the edit connection: the read that verified the previous
        job's edit of `pid` when that job ended done and the read is less than `verified_read_reuse_seconds` old,
        else a fresh read. The age comes from the monotonic clock, so a change of the system time cannot make an
        old read count as recent."""
        kept, self._verified = self._verified, None
        if kept:
            job, pl, kept_at = kept
            if (pl.id == pid and job.status == "done"
                    and time.monotonic() - kept_at < self.verified_read_reuse_seconds):
                return pl
        return self._fresh(pid)

    def _keep_verified(self, job: Job, pl: Playlist) -> None:
        """Keeps `pl`, a read on the edit connection that shows the edit of `job`, for the next job."""
        self._verified = (job, pl, time.monotonic())

    def _fresh_owned(self, pid: str) -> Playlist:
        pl = self._start_read(pid)
        if not pl.owned:
            raise OpError(f"“{pl.title}” is not editable (not your playlist, or Liked Music).")
        return pl

    def _snapshot(self, job: Job, pl: Playlist, reason: str) -> None:
        """Snapshots `pl` before a change; the job's first snapshot of each playlist is what undoes it."""
        sid = self.store.snapshot(pl, reason)
        if pl.id not in {s["playlist"] for s in job.snapshots}:
            job.snapshots.append({"playlist": pl.id, "snapshot": sid})

    def _log(self, job: Job, kind: str, summary: str, detail: dict[str, Any] | None = None) -> None:
        """Logs the job's finished operation with the snapshots that undo it."""
        detail = {**(detail or {}), **({"snapshots": list(job.snapshots)} if job.snapshots else {})}
        job.op_id = self.store.log(kind, summary, "done", detail)

    def search(self, query: str, kind: str) -> list[dict[str, Any]]:
        with self.interactive.borrow() as connection:
            results = connection.search(query, kind)
        return [{**r, "songKey": song_key(r["title"], r["artists"])} if r["type"] == "track" else r
                for r in results]

    def album(self, browse_id: str, refresh: bool = False) -> dict[str, Any]:
        """Album with its tracks; served from the cache once looked up, since releases rarely change."""
        a = None if refresh else self.store.cached_album(browse_id)
        if a is None:
            with self.interactive.borrow() as connection:
                a = connection.get_album(browse_id)
            self.store.save_album(a)
        return {"browseId": a.browseId, "title": a.title, "artists": a.artists, "artistNames": a.artistNames,
                "artistIds": a.artistIds, "year": a.year,
                "releaseType": a.releaseType, "thumb": a.thumb, "tracks": [_track_dict(t) for t in a.tracks]}

    def artist(self, channel_id: str, refresh: bool = False) -> dict[str, Any]:
        """Artist with every release; served from the cache unless refresh is set. `fetched_at` lets the
        caller decide when the cached discography is too old."""
        cached = None if refresh else self.store.cached_artist(channel_id)
        if cached is None:
            with self.interactive.borrow() as connection:
                fresh = connection.get_artist(channel_id)
            cached = (fresh, self.store.save_artist(fresh))
        artist, fetched_at = cached
        return {**artist.to_dict(), "fetched_at": fetched_at}

    def find_in_cache(self, query: str, limit: int = 100) -> dict[str, Any]:
        """Songs in the cached playlists whose title, artists or album contain the query (2 characters or more).

        Returns {"songs": [...], "unloaded": number of listed playlists not cached yet, so not searched}. Versions
        of one song (same `songKey`) are one song with `songKey`, `title`, `artists`, `album` of its first match
        and `places`: [{"playlist", "playlistTitle", "pos", "setVideoId", "videoId"}], one per playlist entry. At
        most `limit` songs, in playlist list order."""
        q = query.casefold().strip()
        if len(q) < 2:
            return {"songs": [], "unloaded": 0}
        songs: dict[str, dict[str, Any]] = {}
        unloaded = 0
        for p in self.store.playlist_list():
            pl = self.store.cached_playlist(p["id"])
            if not pl:
                unloaded += 1
                continue
            for i, t in enumerate(pl.tracks):
                if q not in t.title.casefold() and q not in t.artists.casefold() and q not in t.album.casefold():
                    continue
                key = song_key(t.title, t.artists)
                if key not in songs:
                    if len(songs) >= limit:
                        continue
                    songs[key] = {"songKey": key, "title": t.title, "artists": t.artists, "album": t.album,
                                  "places": []}
                songs[key]["places"].append({"playlist": p["id"], "playlistTitle": p["title"], "pos": i,
                                             "setVideoId": t.setVideoId, "videoId": t.videoId})
        return {"songs": list(songs.values()), "unloaded": unloaded}

    def create_playlist(self, title: str, description: str = "", privacy: str = "PRIVATE") -> str:
        title = title.strip()
        if not title:
            raise OpError("Playlist needs a name")
        pid = self.backend.create_playlist(title, description, privacy)
        self.store.log("create", f"Created playlist “{title}”", "done", {"id": pid})
        try:
            self.playlists(refresh=True)
        except BackendError:
            pass  # list refresh can lag behind creation; not fatal
        return pid

    def _reorder(self, job: Job, pid: str, desired: Callable[[Playlist], list[str]],
                 pl: Playlist | None = None, max_passes: int = 3) -> Playlist:
        """Move entries until the playlist matches desired(playlist)."""
        for attempt in range(max_passes):
            if pl is None:
                pl = self._fresh(pid)
            cur = _ids(pl)
            want = reconcile_target(cur, desired(pl))
            moves = plan_moves(cur, want)
            if not moves:
                return pl
            if apply_moves(cur, moves) != want:  # internal consistency guard
                raise OpError("Internal error: reorder plan does not reach target; nothing was changed")
            if attempt:
                job.note(f"Pass {attempt + 1}: order drifted, {len(moves)} more move(s)")
            job.progress(total=job.total + len(moves), message=f"Reordering ({len(moves)} moves)")
            batch = self.backend.move_batch
            for start in range(0, len(moves), batch):
                chunk = moves[start:start + batch]
                self.backend.move(pid, chunk)
                job.progress(done=job.done + len(chunk))
            pl = self._read_back(job, pid, lambda p: _ids(p) == want)
        pl = self._fresh(pid)
        if _ids(pl) != reconcile_target(_ids(pl), desired(pl)):
            raise OpError("Order could not be verified after several passes - check the playlist; "
                          "a snapshot from before the change is available.")
        return pl

    def _read_back(self, job: Job, pid: str, shows_edit: Callable[[Playlist], bool]) -> Playlist:
        """Fresh read of `pid` after an edit of `job`. Reads can show the playlist from before the edit for a few
        seconds, so it reads again until `shows_edit(playlist)` holds or the backend's read lag has passed; then
        it returns the last read. A read that shows the edit is kept for the next job (`_start_read`)."""
        deadline = time.monotonic() + self.backend.read_lag_seconds
        while True:
            pl = self._fresh(pid)
            if shows_edit(pl):
                self._keep_verified(job, pl)
                return pl
            if time.monotonic() >= deadline:
                return pl
            time.sleep(1.0)

    def _add_at(self, job: Job, pid: str, video_ids: list[str], pos: Position | None,
                allow_dupes: bool, reason: str) -> tuple[list[str], list[str], Playlist]:
        """Add videos to `pid` and place them at `pos` (in the given order).
        Returns (new setVideoIds, skipped videoIds, final playlist)."""
        pl = self._fresh_owned(pid)
        present = {t.videoId for t in pl.tracks}
        if allow_dupes:
            to_add, skipped = list(video_ids), []
        else:
            uniq = list(dict.fromkeys(video_ids))
            to_add = [v for v in uniq if v not in present]
            skipped = [v for v in uniq if v in present]
        if skipped:
            job.note(f"{len(skipped)} already in “{pl.title}” - skipped")
        if not to_add:
            return [], skipped, pl

        self._snapshot(job, pl, reason)
        before_ids = set(_ids(pl))
        n_chunks = -(-len(to_add) // self.cfg.add_batch)
        job.progress(total=job.total + n_chunks, message=f"Adding {len(to_add)} to “{pl.title}”")
        added: list[str] = []
        for i in range(0, len(to_add), self.cfg.add_batch):
            chunk = to_add[i:i + self.cfg.add_batch]
            res = self.backend.add(pid, chunk, allow_duplicates=allow_dupes)
            added += [s for _, s in res]
            job.step()

        def shows_added(p: Playlist) -> bool:
            new_entries = set(_ids(p)) - before_ids
            return len(new_entries) >= len(to_add) and set(added) <= new_entries

        after = self._read_back(job, pid, shows_added)
        if len(added) != len(to_add) or not set(added) <= set(_ids(after)):
            # response didn't map every id - derive the new entries from the diff instead
            added = [s for s in _ids(after) if s not in before_ids]
            job.note("Add response incomplete; matched new entries by diff")
        missing = len(to_add) - len(added)
        if missing > 0:
            job.note(f"WARNING: {missing} item(s) did not appear in the playlist (unavailable?)")

        ptype = (pos or {}).get("type", "end")
        anchor = (pos or {}).get("before") if ptype == "before" else None
        if anchor and anchor not in set(_ids(after)):
            job.note("Drop position no longer exists (playlist changed elsewhere) - added at the end")
            anchor = None
        block = list(added)
        final = self._reorder(job, pid, lambda p: insert_block(_ids(p), block, anchor, top=ptype == "top"),
                              pl=after)
        return added, skipped, final

    def add_tracks(self, target: str, video_ids: list[str], pos: Position | None,
                   allow_dupes: bool = False, label: str = "") -> Job:
        if not video_ids:
            raise OpError("Nothing to add")

        def run(job: Job) -> dict[str, Any]:
            added, skipped, pl = self._add_at(job, target, video_ids, pos, allow_dupes, f"before adding {label}")
            job.touched.add(target)
            msg = f"Added {len(added)} to “{pl.title}” {_fmt_pos(pos)}" + (
                f", {len(skipped)} already there" if skipped else "")
            job.progress(message=msg)
            self._log(job, "add", msg, {"target": target, "videoIds": video_ids})
            return {"added": len(added), "skipped": len(skipped)}

        return self.jobs.submit("add", f"Add {label or f'{len(video_ids)} track(s)'}", run)

    def copy_entries(self, source: str, set_ids: list[str], target: str, pos: Position | None,
                     allow_dupes: bool = False) -> Job:
        """Copy entries of `source`, identified as `_resolve_video_ids` reads its refs."""
        def run(job: Job) -> dict[str, Any]:
            src = self._start_read(source)
            vids = self._resolve_video_ids(src, set_ids)
            added, skipped, pl = self._add_at(job, target, vids, pos, allow_dupes, f"before copy from “{src.title}”")
            job.touched.add(target)
            msg = f"Copied {len(added)} from “{src.title}” to “{pl.title}”" + (
                f" ({len(skipped)} already there)" if skipped else "")
            job.progress(message=msg)
            self._log(job, "copy", msg, {"source": source, "target": target})
            return {"added": len(added), "skipped": len(skipped)}

        return self.jobs.submit("copy", f"Copy {len(set_ids)} track(s)", run)

    def move_entries(self, source: str, set_ids: list[str], target: str, pos: Position | None,
                     allow_dupes: bool = False) -> Job:
        if source == target:
            return self.reposition(source, set_ids, pos)

        def run(job: Job) -> dict[str, Any]:
            src = self._fresh_owned(source)
            wanted = set(set_ids)
            items = [t for t in src.tracks if t.setVideoId in wanted]
            if len(items) != len(wanted):
                job.note(f"{len(wanted) - len(items)} selected item(s) no longer in the source - ignored")
            if not items:
                raise OpError("None of the selected tracks are in the source playlist any more")
            added, skipped, tgt = self._add_at(job, target, [t.videoId for t in items], pos, allow_dupes,
                                               f"before move from “{src.title}”")
            job.touched.update({source, target})
            # only remove what is now verifiably present in the target
            in_target = Counter(t.videoId for t in tgt.tracks)
            to_remove = [(t.videoId, t.setVideoId) for t in items if in_target[t.videoId] > 0]
            not_moved = len(items) - len(to_remove)
            if to_remove:
                src = self._fresh_owned(source)
                self._snapshot(job, src, f"before moving {len(to_remove)} out")
                job.progress(total=job.total + 1, message=f"Removing {len(to_remove)} from “{src.title}”")
                self.backend.remove(source, to_remove)
                job.step()
                removed_ids = {s for _, s in to_remove}
                after = self._read_back(job, source, lambda p: not removed_ids & set(_ids(p)))
                left = removed_ids & set(_ids(after))
                if left:
                    raise OpError(f"{len(left)} track(s) were copied but could not be removed from the source")
            msg = f"Moved {len(to_remove)} from “{src.title}” to “{tgt.title}”" + (
                f"; {not_moved} could not be added and stayed in the source" if not_moved else "")
            job.progress(message=msg)
            self._log(job, "move", msg, {"source": source, "target": target})
            return {"moved": len(to_remove), "skipped": len(skipped), "failed": not_moved}

        return self.jobs.submit("move", f"Move {len(set_ids)} track(s)", run)

    def reposition(self, pid: str, set_ids: list[str], pos: Position | None) -> Job:
        def run(job: Job) -> dict[str, Any]:
            pl = self._fresh_owned(pid)
            self._snapshot(job, pl, f"before repositioning {len(set_ids)}")
            ptype = (pos or {}).get("type", "end")
            anchor = (pos or {}).get("before") if ptype == "before" else None
            block = [s for s in _ids(pl) if s in set(set_ids)]  # keep their relative order
            if anchor in set(block):  # dropped onto itself: anchor = first non-moving item after it
                ids = _ids(pl)
                after = [s for s in ids[ids.index(anchor):] if s not in set(block)]
                anchor = after[0] if after else None
            self._reorder(job, pid, lambda p: insert_block(_ids(p), block, anchor, top=ptype == "top"), pl=pl)
            job.touched.add(pid)
            job.progress(message=f"Moved {len(block)} within “{pl.title}”")
            self._log(job, "reposition", job.message, {"playlist": pid})
            return {"moved": len(block)}

        return self.jobs.submit("reposition", f"Reorder {len(set_ids)} track(s)", run)

    def remove_entries(self, items: dict[str, list[str]], label: str = "") -> Job:
        def run(job: Job) -> dict[str, Any]:
            job.progress(total=len(items))
            removed = 0
            changed_titles: list[str] = []
            for pid, sids in items.items():
                pl = self._fresh_owned(pid)
                want = set(sids)
                pairs = [(t.videoId, t.setVideoId) for t in pl.tracks if t.setVideoId in want]
                if pairs:
                    self._snapshot(job, pl, f"before removing {len(pairs)}")
                    self.backend.remove(pid, pairs)
                    after = self._read_back(job, pid, lambda p: not want & set(_ids(p)))
                    left = want & set(_ids(after))
                    if left:
                        raise OpError(f"{len(left)} track(s) still in “{pl.title}” after removal")
                    removed += len(pairs)
                    changed_titles.append(f"“{pl.title}”")
                    job.note(f"Removed {len(pairs)} from “{pl.title}”")
                job.touched.add(pid)
                job.step()
            msg = f"Removed {removed} from {', '.join(changed_titles)}" if changed_titles else "Removed nothing"
            job.progress(message=msg)
            self._log(job, "remove", msg, {"items": items})
            return {"removed": removed}

        n = sum(len(v) for v in items.values())
        return self.jobs.submit("remove", label or f"Remove {n} track(s)", run)

    def rate_tracks(self, video_ids: list[str], rating: str) -> Job:
        """Likes (rating LIKE) or unlikes (INDIFFERENT) videos. Videos already at that state are skipped;
        the result is verified against Liked Music, which lists only music, so a liked non-music video
        shows up as a warning rather than a failure."""
        if rating not in ("LIKE", "INDIFFERENT"):
            raise OpError("Rating must be LIKE or INDIFFERENT")
        ids = list(dict.fromkeys(video_ids))
        if not ids:
            raise OpError("Nothing selected")
        verb = "Like" if rating == "LIKE" else "Unlike"

        def run(job: Job) -> dict[str, Any]:
            rated: list[str] = []
            try:
                skipped = self._rate(job, ids, rating, rated)
            finally:
                if rated:  # also after a cancel or failure, so what was rated can be undone
                    self._log(job, "rate", f"{verb}d {len(rated)} track(s)", {"videoIds": rated, "rating": rating})
            job.progress(message=f"{verb}d {len(rated)} track(s)" + (f", {skipped} already were" if skipped else ""))
            return {"rated": len(rated), "skipped": skipped}

        return self.jobs.submit("rate", f"{verb} {len(ids)} track(s)", run)

    def _rate(self, job: Job, ids: list[str], rating: str, rated: list[str]) -> int:
        """Rates the videos of `ids` not at `rating` yet, appending each one rated to `rated` as it goes,
        and checks Liked Music afterwards. Returns how many were skipped."""
        want_liked = rating == "LIKE"
        doing = "Liking" if want_liked else "Unliking"
        liked = {t.videoId for t in self._start_read("LM").tracks}
        todo = [v for v in ids if (v in liked) != want_liked]
        skipped = len(ids) - len(todo)
        if skipped:
            job.note(f"{skipped} already {'liked' if want_liked else 'not liked'} - skipped")
        job.progress(total=job.total + len(todo), message=f"{doing} {len(todo)} track(s)")
        first = len(rated)
        try:
            for v in todo:
                job.check()
                self.backend.rate(v, rating)
                rated.append(v)
                job.step()
        finally:
            self.store.set_like_status(rated[first:], rating)
            job.touched.add("LM")
        liked_music = self._fresh("LM")
        liked_after = {t.videoId for t in liked_music.tracks}
        off = [v for v in rated[first:] if (v in liked_after) != want_liked]
        if off:
            job.note(f"WARNING: {len(off)} track(s) do not show {'in' if want_liked else 'gone from'} "
                     "Liked Music yet (it lists only music, and can lag a little)")
        else:
            self._keep_verified(job, liked_music)
        return skipped

    def sort_playlist(self, pid: str, key: str, descending: bool = False) -> Job:
        def run(job: Job) -> dict[str, Any]:
            pl = self._fresh_owned(pid)
            self._snapshot(job, pl, f"before sort by {key}")
            if key == "shuffle":
                order = _ids(pl)
                random.shuffle(order)
                desired: Callable[[Playlist], list[str]] = lambda p: order  # noqa: E731
            elif key == "reverse":
                order = list(reversed(_ids(pl)))
                desired = lambda p: order  # noqa: E731 - reverse once, not on every pass
            elif key == "year":
                albums = self._album_years(job, pl)
                desired = lambda p: year_sorted_ids([t.to_dict() for t in p.tracks], albums, descending)  # noqa: E731
            else:
                desired = lambda p: sorted_ids([t.to_dict() for t in p.tracks], key, descending)  # noqa: E731
            self._reorder(job, pid, desired, pl=pl)
            job.touched.add(pid)
            job.progress(message=f"Sorted “{pl.title}” by {key}{' (desc)' if descending else ''}")
            self._log(job, "sort", job.message, {"playlist": pid})
            return {}

        return self.jobs.submit("sort", f"Sort by {key}", run)

    def _album_years(self, job: Job, pl: Playlist) -> dict[str, dict[str, Any]]:
        """Year and track order of every album in the playlist; albums not cached yet are looked up."""
        ids = list(dict.fromkeys(t.albumId for t in pl.tracks if t.albumId))
        albums = self.store.cached_albums(ids)
        missing = [a for a in ids if a not in albums]
        if not missing:
            return albums
        job.progress(total=job.total + len(missing), message=f"Looking up release years of {len(missing)} album(s)")
        failed = 0
        for start in range(0, len(missing), ALBUM_LOOKUP_BATCH):  # a cancel takes effect between batches
            batch = missing[start:start + ALBUM_LOOKUP_BATCH]
            failed += len(self.lookup_albums(batch)["failed"])
            for _ in batch:
                job.step()
        if failed:
            job.note(f"{failed} album(s) could not be looked up - their tracks go last")
        return self.store.cached_albums(ids)

    def lookup_albums(self, album_ids: list[str]) -> dict[str, Any]:
        """Looks up and caches the albums of `album_ids` not cached yet, side by side on the background
        connections, so edits and the reads a user waits for never queue behind them.

        Returns {"years": {albumId: year as YouTube Music gives it}, "failed": {albumId: error message}}, one entry
        per id. An AuthError is raised once every lookup has ended."""
        ids = list(dict.fromkeys(album_ids))
        cached = self.store.cached_albums(ids)
        years = {aid: cached[aid]["year"] for aid in ids if aid in cached}

        def look_up(album_id: str) -> str:
            with self.background.borrow() as connection:
                album = connection.get_album(album_id)
            self.store.save_album(album)
            return album.year

        with ThreadPoolExecutor(self.background.size) as pool:
            lookups = {aid: pool.submit(look_up, aid) for aid in ids if aid not in cached}
        failed: dict[str, str] = {}
        for aid, lookup in lookups.items():
            try:
                years[aid] = lookup.result()
            except AuthError:
                raise
            except BackendError as e:
                failed[aid] = str(e)
        return {"years": years, "failed": failed}

    def restore_snapshot(self, snap_id: int) -> Job:
        self.store.get_snapshot(snap_id)  # KeyError before a job starts when it is not kept

        def run(job: Job) -> dict[str, Any]:
            title, result = self._restore(job, snap_id)
            job.progress(message=f"Restored “{title}” to snapshot #{snap_id}")
            self._log(job, "restore", job.message, {"snapshot": snap_id})
            return result

        return self.jobs.submit("restore", f"Restore snapshot #{snap_id}", run)

    def undo_op(self, op_id: int) -> Job:
        """Reverses a logged operation as one job: restores the snapshots it took, or applies the inverse
        rating. The undo is logged too, so it can be undone in turn."""
        op = self.store.op(op_id)
        if op["undoneBy"] is not None:
            raise OpError("This change was already undone")
        undo = op["undo"]
        if undo is None:
            raise OpError("This change cannot be undone: it took no snapshot, or its snapshot is no longer kept")

        def run(job: Job) -> dict[str, Any]:
            if undo["type"] == "restore":
                for s in undo["snapshots"]:
                    self._restore(job, s["snapshot"])
                self._log(job, "undo", f"Undid: {op['summary']}", {"undoes": op_id})
                result = {"restored": len(undo["snapshots"])}
            else:
                rated: list[str] = []
                try:
                    self._rate(job, undo["videoIds"], undo["rating"], rated)
                finally:
                    if rated:
                        self._log(job, "undo", f"Undid: {op['summary']}",
                                  {"undoes": op_id, "videoIds": rated, "rating": undo["rating"]})
                result = {"rated": len(rated)}
            job.progress(message=f"Undid: {op['summary']}")
            return result

        return self.jobs.submit("undo", f"Undo: {op['summary']}", run)

    def _restore(self, job: Job, snap_id: int) -> tuple[str, dict[str, Any]]:
        """Puts a playlist back to a snapshot; returns its title and what changed."""
        pid, snap = self.store.get_snapshot(snap_id)
        pl = self._fresh_owned(pid)
        self._snapshot(job, pl, f"before restoring snapshot #{snap_id}")
        # 1. match snapshot entries to current ones: by setVideoId, then by videoId
        cur_by_set = {t.setVideoId: t for t in pl.tracks}
        used: set[str] = set()
        mapping: list[str | None] = []
        for t in snap:
            if t.setVideoId in cur_by_set and t.setVideoId not in used:
                used.add(t.setVideoId)
                mapping.append(t.setVideoId)
            else:
                mapping.append(None)
        spare: dict[str, list[str]] = defaultdict(list)
        for t in pl.tracks:
            if t.setVideoId not in used:
                spare[t.videoId].append(t.setVideoId)
        for i, t in enumerate(snap):
            if mapping[i] is None and spare.get(t.videoId):
                s = spare[t.videoId].pop(0)
                used.add(s)
                mapping[i] = s
        extras = [(t.videoId, t.setVideoId) for t in pl.tracks if t.setVideoId not in used]
        readd = [i for i, m in enumerate(mapping) if m is None and snap[i].available]
        lost = [snap[i] for i, m in enumerate(mapping) if m is None and not snap[i].available]
        if lost:
            job.note(f"{len(lost)} unavailable track(s) from the snapshot can't be re-added")
        job.progress(total=job.total + 2)
        # 2. remove entries that were not in the snapshot
        if extras:
            job.progress(message=f"Removing {len(extras)} added since the snapshot")
            self.backend.remove(pid, extras)
        job.step()
        # 3. re-add entries that disappeared
        if readd:
            vids = [snap[i].videoId for i in readd]
            job.progress(message=f"Re-adding {len(vids)}")
            need_dupes = len(set(vids)) != len(vids) or bool(
                set(vids) & {t.videoId for t in pl.tracks if t.setVideoId in used})
            new: list[tuple[str, str]] = []
            for i in range(0, len(vids), self.cfg.add_batch):
                new += self.backend.add(pid, vids[i:i + self.cfg.add_batch], allow_duplicates=need_dupes)
            if len(new) != len(vids):
                raise OpError("Re-adding returned an unexpected result; reorder skipped. "
                              "Contents are restored, order may differ.")
            for i, (_, s) in zip(readd, new):
                mapping[i] = s
        job.step()
        # 4. restore order
        order = [m for m in mapping if m]
        restored = self._read_back(job, pid, lambda p: set(_ids(p)) == set(order))
        self._reorder(job, pid, lambda p: order, pl=restored)
        job.touched.add(pid)
        return pl.title, {"removed": len(extras), "readded": len(readd), "lost": len(lost)}

    def scan_duplicates(self, pids: list[str] | None, scope: str = "within", fuzzy: bool = True,
                        max_age_s: float = 3600) -> Job:
        if scope not in ("within", "across"):
            raise OpError("scope must be 'within' or 'across'")

        def run(job: Job) -> dict[str, Any]:
            plist = self.playlists(refresh=True)
            chosen = [p for p in plist if (pids is None or p["id"] in pids)]
            job.progress(total=len(chosen), message="Loading playlists")
            occ: list[dict[str, Any]] = []
            for p in chosen:
                fa = self.store.fetched_at(p["id"])
                cached = self.store.cached_playlist(p["id"]) if fa and time.time() - fa < max_age_s else None
                pl = cached or self._fresh(p["id"])
                for i, t in enumerate(pl.tracks):
                    occ.append({"playlist": pl.id, "playlistTitle": pl.title, "owned": pl.owned, "pos": i,
                                **t.to_dict()})
                job.step(f"Loaded “{pl.title}”")
            groups = find_duplicate_groups(occ, scope, fuzzy)
            job.progress(message=f"{len(groups)} duplicate group(s) in {len(chosen)} playlist(s)")
            return {"groups": groups, "scanned": len(chosen), "tracks": len(occ), "scope": scope}

        return self.jobs.submit("dupes", "Find duplicates", run)

    def backup(self) -> Job:
        def run(job: Job) -> dict[str, Any]:
            plist = self.playlists(refresh=True)
            job.progress(total=len(plist), message="Backing up")
            data = {"created": time.strftime("%Y-%m-%dT%H:%M:%S"), "playlists": []}
            for p in plist:
                pl = self._fresh(p["id"])
                data["playlists"].append({"id": pl.id, "title": pl.title, "owned": pl.owned,
                                          "tracks": [t.to_dict() for t in pl.tracks]})
                job.step(f"Saved “{pl.title}”")
            name = time.strftime("music-reshelf-backup-%Y%m%d-%H%M%S.json")
            path = self.cfg.backup_dir / name
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            n = sum(len(p["tracks"]) for p in data["playlists"])
            job.progress(message=f"Backed up {len(plist)} playlists, {n} tracks")
            self.store.log("backup", job.message, "done", {"file": str(path)})
            return {"file": name, "path": str(path)}

        return self.jobs.submit("backup", "Backup all playlists", run)

    @staticmethod
    def _resolve_video_ids(src: Playlist, refs: list[str]) -> list[str]:
        """refs are setVideoIds, 'idx:N' for read-only playlists without setVideoIds, or 'vid:<videoId>'."""
        by_set = {t.setVideoId: t.videoId for t in src.tracks if t.setVideoId}
        out = []
        for r in refs:
            if r.startswith("idx:"):
                i = int(r[4:])
                if 0 <= i < len(src.tracks):
                    out.append(src.tracks[i].videoId)
            elif r in by_set:
                out.append(by_set[r])
            elif r.startswith("vid:"):
                out.append(r[4:])
        if not out:
            raise OpError("None of the selected tracks are in the source playlist any more")
        return out


def _keep_score(o: dict[str, Any]) -> tuple:
    """Higher is better to keep: available, not removable, album version, earlier."""
    return (o["available"], not o["owned"], o["videoType"] == "MUSIC_VIDEO_TYPE_ATV",
            -o["pos"])


def find_duplicate_groups(occ: list[dict[str, Any]], scope: str, fuzzy: bool) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    seen_exact: set[tuple] = set()

    def bucket(key_fn: Callable[[dict], Any]) -> dict[Any, list[dict]]:
        b: dict[Any, list[dict]] = defaultdict(list)
        for o in occ:
            k = key_fn(o)
            if k is not None:
                b[(o["playlist"], k) if scope == "within" else k].append(o)
        return b

    for k, items in bucket(lambda o: o["videoId"]).items():
        if len(items) > 1:
            items = sorted(items, key=lambda o: (o["playlistTitle"], o["pos"]))
            keep = max(range(len(items)), key=lambda i: _keep_score(items[i]))
            groups.append({"kind": "exact", "label": f'{items[0]["title"]} — {items[0]["artists"]}',
                           "items": items, "keep": keep})
            seen_exact.add(k)

    if fuzzy:
        for k, items in bucket(lambda o: song_key(o["title"], o["artists"]) if o["title"] else None).items():
            if len(items) < 2 or len({o["videoId"] for o in items}) < 2:
                continue  # single video id => already an exact group (or no dup at all)
            items = sorted(items, key=lambda o: (o["playlistTitle"], o["pos"]))
            keep = max(range(len(items)), key=lambda i: _keep_score(items[i]))
            groups.append({"kind": "similar", "label": f'{items[keep]["title"]} — {items[keep]["artists"]}',
                           "items": items, "keep": keep})

    groups.sort(key=lambda g: (g["kind"] != "exact", g["label"].casefold()))
    return groups
