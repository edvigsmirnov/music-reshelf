"""SQLite cache, snapshots and operation log.

The cache only makes browsing fast; it is never trusted for edits. Every edit
re-reads the playlist from YouTube Music first, snapshots it, edits, and re-reads.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .backend import Album, Artist, Playlist, PlaylistInfo, Track

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS playlists (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    count INTEGER,
    owned INTEGER,            -- NULL until the playlist was opened once
    thumb TEXT DEFAULT '',
    position INTEGER DEFAULT 0,
    fetched_at REAL           -- when tracks were last fetched
);
CREATE TABLE IF NOT EXISTS tracks (
    playlist_id TEXT NOT NULL,
    pos INTEGER NOT NULL,
    data TEXT NOT NULL,       -- Track as JSON
    PRIMARY KEY (playlist_id, pos)
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id TEXT NOT NULL,
    title TEXT,
    created_at REAL NOT NULL,
    reason TEXT,
    tracks TEXT NOT NULL      -- JSON list of Track dicts, in order
);
CREATE INDEX IF NOT EXISTS snapshots_pl ON snapshots(playlist_id, created_at);
CREATE TABLE IF NOT EXISTS oplog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT,
    status TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS albums (
    id TEXT PRIMARY KEY,
    year TEXT NOT NULL,
    release_type TEXT NOT NULL,
    video_ids TEXT NOT NULL,  -- JSON list of videoIds in album track order
    fetched_at REAL NOT NULL,
    data TEXT                 -- Album as JSON, tracks included; NULL in rows saved before this column existed
);
CREATE TABLE IF NOT EXISTS artists (
    id TEXT PRIMARY KEY,
    data TEXT NOT NULL,       -- Artist as JSON, releases included
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""

# Columns added to tables after their first release: (table, column, declaration).
# CREATE TABLE IF NOT EXISTS does not add them to existing databases.
ADDED_COLUMNS = [
    ("albums", "data", "TEXT"),
]


class Store:
    def __init__(self, path: Path, snapshots_per_playlist: int = 40) -> None:
        self.path = path
        self.keep = snapshots_per_playlist
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._add_missing_columns()

    def _add_missing_columns(self) -> None:
        for table, column, decl in ADDED_COLUMNS:
            existing = {r["name"] for r in self._q(f"PRAGMA table_info({table})")}
            if column not in existing:
                self._q(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _tx(self, fn) -> Any:
        with self._lock:
            self._db.execute("BEGIN")
            try:
                r = fn(self._db)
                self._db.execute("COMMIT")
                return r
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------ playlists

    def save_playlist_list(self, items: list[PlaylistInfo]) -> None:
        def tx(db: sqlite3.Connection) -> None:
            ids = [p.id for p in items]
            for pos, p in enumerate(items):
                db.execute(
                    "INSERT INTO playlists(id,title,count,thumb,position) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET title=excluded.title, thumb=excluded.thumb, "
                    "position=excluded.position, "
                    "count=CASE WHEN playlists.fetched_at IS NULL THEN excluded.count ELSE playlists.count END",
                    (p.id, p.title, p.count, p.thumb, pos),
                )
            if ids:
                marks = ",".join("?" * len(ids))
                gone = [r[0] for r in db.execute(f"SELECT id FROM playlists WHERE id NOT IN ({marks})", ids)]
                for g in gone:
                    db.execute("DELETE FROM playlists WHERE id=?", (g,))
                    db.execute("DELETE FROM tracks WHERE playlist_id=?", (g,))
            db.execute("INSERT OR REPLACE INTO meta VALUES('playlists_at', ?)", (str(time.time()),))
        self._tx(tx)

    def playlist_list(self) -> list[dict[str, Any]]:
        rows = self._q("SELECT id,title,count,owned,thumb,fetched_at FROM playlists ORDER BY position")
        return [dict(r) | {"owned": None if r["owned"] is None else bool(r["owned"])} for r in rows]

    def playlists_fetched_at(self) -> float | None:
        r = self._q("SELECT v FROM meta WHERE k='playlists_at'")
        return float(r[0][0]) if r else None

    def save_playlist(self, pl: Playlist) -> None:
        def tx(db: sqlite3.Connection) -> None:
            exists = db.execute("SELECT 1 FROM playlists WHERE id=?", (pl.id,)).fetchone()
            if exists:
                db.execute("UPDATE playlists SET title=?, count=?, owned=?, fetched_at=? WHERE id=?",
                           (pl.title, len(pl.tracks), int(pl.owned), time.time(), pl.id))
            else:
                db.execute("INSERT INTO playlists(id,title,count,owned,position,fetched_at) "
                           "VALUES(?,?,?,?,(SELECT COALESCE(MAX(position),0)+1 FROM playlists),?)",
                           (pl.id, pl.title, len(pl.tracks), int(pl.owned), time.time()))
            db.execute("DELETE FROM tracks WHERE playlist_id=?", (pl.id,))
            db.executemany("INSERT INTO tracks VALUES(?,?,?)",
                           [(pl.id, i, json.dumps(t.to_dict())) for i, t in enumerate(pl.tracks)])
        self._tx(tx)

    def cached_playlist(self, pid: str) -> Playlist | None:
        head = self._q("SELECT id,title,owned,fetched_at FROM playlists WHERE id=?", (pid,))
        if not head or head[0]["fetched_at"] is None:
            return None
        rows = self._q("SELECT data FROM tracks WHERE playlist_id=? ORDER BY pos", (pid,))
        return Playlist(id=pid, title=head[0]["title"], owned=bool(head[0]["owned"]),
                        tracks=[Track.from_dict(json.loads(r[0])) for r in rows])

    def fetched_at(self, pid: str) -> float | None:
        r = self._q("SELECT fetched_at FROM playlists WHERE id=?", (pid,))
        return r[0][0] if r else None

    def set_like_status(self, video_ids: list[str], status: str) -> None:
        """Sets `likeStatus` of the given videos in every cached playlist."""
        if not video_ids:
            return
        marks = ",".join("?" * len(video_ids))
        self._q(f"UPDATE tracks SET data=json_set(data, '$.likeStatus', ?) "
                f"WHERE json_extract(data, '$.videoId') IN ({marks})", (status, *video_ids))

    def forget_playlist(self, pid: str) -> None:
        self._tx(lambda db: (db.execute("DELETE FROM tracks WHERE playlist_id=?", (pid,)),
                             db.execute("UPDATE playlists SET fetched_at=NULL WHERE id=?", (pid,))))

    # ------------------------------------------------------------ albums

    def save_album(self, album: Album) -> None:
        self._q("INSERT OR REPLACE INTO albums(id,year,release_type,video_ids,fetched_at,data) VALUES(?,?,?,?,?,?)",
                (album.browseId, album.year, album.releaseType,
                 json.dumps([t.videoId for t in album.tracks]), time.time(), json.dumps(album.to_dict())))

    def cached_album(self, album_id: str) -> Album | None:
        """The album with its tracks, or None when it was never saved with its tracks."""
        r = self._q("SELECT data FROM albums WHERE id=? AND data IS NOT NULL", (album_id,))
        return Album.from_dict(json.loads(r[0][0])) if r else None

    def cached_albums(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        """Release year, release type and track order of the given albums that were looked up before."""
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self._q(f"SELECT id,year,release_type,video_ids FROM albums WHERE id IN ({marks})", tuple(ids))
        return {r["id"]: {"year": r["year"], "releaseType": r["release_type"],
                          "videoIds": json.loads(r["video_ids"])} for r in rows}

    # ------------------------------------------------------------ artists

    def save_artist(self, artist: Artist) -> float:
        """Caches the artist; returns the fetch time it was saved with."""
        fetched_at = time.time()
        self._q("INSERT OR REPLACE INTO artists(id,data,fetched_at) VALUES(?,?,?)",
                (artist.browseId, json.dumps(artist.to_dict()), fetched_at))
        return fetched_at

    def cached_artist(self, artist_id: str) -> tuple[Artist, float] | None:
        """The artist and when it was fetched, or None when it was never fetched."""
        r = self._q("SELECT data,fetched_at FROM artists WHERE id=?", (artist_id,))
        return (Artist.from_dict(json.loads(r[0]["data"])), r[0]["fetched_at"]) if r else None

    # ------------------------------------------------------------ snapshots

    def snapshot(self, pl: Playlist, reason: str) -> int:
        def tx(db: sqlite3.Connection) -> int:
            cur = db.execute("INSERT INTO snapshots(playlist_id,title,created_at,reason,tracks) VALUES(?,?,?,?,?)",
                             (pl.id, pl.title, time.time(), reason, json.dumps([t.to_dict() for t in pl.tracks])))
            db.execute(
                "DELETE FROM snapshots WHERE playlist_id=? AND id NOT IN "
                "(SELECT id FROM snapshots WHERE playlist_id=? ORDER BY id DESC LIMIT ?)",
                (pl.id, pl.id, self.keep))
            return int(cur.lastrowid)
        return self._tx(tx)

    def snapshots(self, pid: str | None = None) -> list[dict[str, Any]]:
        """Newest snapshots first, of one playlist when `pid` is given. `opId` is the logged operation that took
        the snapshot before its change, or None for a snapshot no logged operation names (a failed edit)."""
        sql = ("SELECT s.id,s.playlist_id,s.title,s.created_at,s.reason,json_array_length(s.tracks) AS n,"
               " taken.op_id AS opId FROM snapshots s LEFT JOIN"
               " (SELECT json_extract(j.value,'$.snapshot') AS snapshot_id, MIN(oplog.id) AS op_id"
               "  FROM oplog, json_each(oplog.detail,'$.snapshots') j GROUP BY snapshot_id) taken"
               " ON taken.snapshot_id = s.id "
               + ("WHERE s.playlist_id=? " if pid else "") + "ORDER BY s.id DESC LIMIT 300")
        return [dict(r) for r in self._q(sql, (pid,) if pid else ())]

    def get_snapshot(self, sid: int) -> tuple[str, list[Track]]:
        r = self._q("SELECT playlist_id,tracks FROM snapshots WHERE id=?", (sid,))
        if not r:
            raise KeyError(sid)
        return r[0][0], [Track.from_dict(d) for d in json.loads(r[0][1])]

    # ------------------------------------------------------------ oplog

    def log(self, kind: str, summary: str, status: str, detail: dict[str, Any] | None = None) -> int:
        """Records a finished operation and returns its id. `detail` keys read back by `history`:
        `snapshots` ([{"playlist", "snapshot"}] taken before the change), `videoIds` with `rating` (a rating
        change), `undoes` (id of the operation this one undid)."""
        def tx(db: sqlite3.Connection) -> int:
            cur = db.execute("INSERT INTO oplog(ts,kind,summary,status,detail) VALUES(?,?,?,?,?)",
                             (time.time(), kind, summary, status, json.dumps(detail or {})))
            return int(cur.lastrowid)
        return self._tx(tx)

    def history(self, limit: int = 200) -> list[dict[str, Any]]:
        """Newest operations first, each with `playlists`, `undo` and `undoneBy`.

        `playlists` lists the ids of the playlists it changed (empty for a rating change). `undo` is what reverses it, or None: {"type": "restore", "snapshots": [...]} when every snapshot it
        took is still kept, else {"type": "rate", "rating": inverse rating, "videoIds": [...]}.
        `undoneBy` is the id of the operation that undid it, or None."""
        rows = self._q("SELECT id,ts,kind,summary,status,detail FROM oplog ORDER BY id DESC LIMIT ?", (limit,))
        return self._with_undo(rows)

    def op(self, op_id: int) -> dict[str, Any]:
        """One operation as `history` gives it; KeyError when there is none."""
        rows = self._q("SELECT id,ts,kind,summary,status,detail FROM oplog WHERE id=?", (op_id,))
        if not rows:
            raise KeyError(op_id)
        return self._with_undo(rows)[0]

    def _with_undo(self, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        kept = {r["id"] for r in self._q("SELECT id FROM snapshots")}
        undone_by = {r["undoes"]: r["id"] for r in self._q(
            "SELECT id, json_extract(detail, '$.undoes') AS undoes FROM oplog WHERE undoes IS NOT NULL")}
        out = []
        for r in rows:
            entry = {k: r[k] for k in ("id", "ts", "kind", "summary", "status")}
            detail = json.loads(r["detail"] or "{}")
            playlists = [s["playlist"] for s in detail.get("snapshots") or []]
            out.append({**entry, "playlists": playlists, "undo": undo_of(detail, kept),
                        "undoneBy": undone_by.get(r["id"])})
        return out


def undo_of(detail: dict[str, Any], kept_snapshots: set[int]) -> dict[str, Any] | None:
    """What reverses an operation with this oplog `detail`, or None (see `Store.history`)."""
    snaps = detail.get("snapshots") or []
    if snaps:
        if all(s["snapshot"] in kept_snapshots for s in snaps):
            return {"type": "restore", "snapshots": snaps}
        return None
    if detail.get("videoIds") and detail.get("rating") in ("LIKE", "INDIFFERENT"):
        inverse = "INDIFFERENT" if detail["rating"] == "LIKE" else "LIKE"
        return {"type": "rate", "rating": inverse, "videoIds": detail["videoIds"]}
    return None
