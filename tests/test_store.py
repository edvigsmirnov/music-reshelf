import json
import sqlite3

from ytmo.backend import Album, Artist, Release, Track
from ytmo.store import Store

# The albums table as databases created before full album caching have it.
OLD_ALBUMS_TABLE = """
CREATE TABLE albums (
    id TEXT PRIMARY KEY,
    year TEXT NOT NULL,
    release_type TEXT NOT NULL,
    video_ids TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
"""


def make_album(browse_id):
    tracks = [Track(videoId="v1", title="One", artists="A", album="Rec", albumId=browse_id, duration=200),
              Track(videoId="v2", title="Two", artists="A", album="Rec", albumId=browse_id, duration=210)]
    return Album(browseId=browse_id, title="Rec", artists="A", year="1999", thumb="t", tracks=tracks,
                 releaseType="EP")


def test_old_albums_table_gains_track_data_and_keeps_its_rows(tmp_path):
    path = tmp_path / "cache.db"
    db = sqlite3.connect(path)
    db.executescript(OLD_ALBUMS_TABLE)
    db.execute("INSERT INTO albums VALUES('MPold','2001','Album',?,1.0)", (json.dumps(["x1", "x2"]),))
    db.commit()
    db.close()

    store = Store(path)

    assert store.cached_albums(["MPold"]) == {"MPold": {"year": "2001", "releaseType": "Album",
                                                        "videoIds": ["x1", "x2"]}}
    assert store.cached_album("MPold") is None
    store.save_album(make_album("MPnew"))
    assert store.cached_album("MPnew") == make_album("MPnew")


def test_reopening_migrated_database_keeps_saved_albums(tmp_path):
    path = tmp_path / "cache.db"
    Store(path).save_album(make_album("MP1"))

    assert Store(path).cached_album("MP1") == make_album("MP1")


def test_artist_round_trips_with_fetch_time(tmp_path):
    store = Store(tmp_path / "cache.db")
    artist = Artist(browseId="UC1", name="A", thumb="t",
                    releases=[Release(browseId="MP1", title="Rec", releaseType="EP", year="1999")])

    fetched_at = store.save_artist(artist)

    assert store.cached_artist("UC1") == (artist, fetched_at)
    assert store.cached_artist("UC2") is None
