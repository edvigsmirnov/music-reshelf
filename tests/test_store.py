import json
import sqlite3
from dataclasses import replace

from music_reshelf.backend import Album, Artist, Playlist, Release, Track
from music_reshelf.store import Store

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


def test_set_like_status_changes_video_in_every_cached_playlist_and_nothing_else(tmp_path):
    store = Store(tmp_path / "cache.db")
    shared = Track(videoId="v1", title="One", setVideoId="S1", likeStatus="INDIFFERENT")
    other = Track(videoId="v2", title="Two", setVideoId="S2", likeStatus="INDIFFERENT")
    store.save_playlist(Playlist(id="PL1", title="A", owned=True, tracks=[shared, other]))
    store.save_playlist(Playlist(id="PL2", title="B", owned=True, tracks=[replace(shared, setVideoId="S3")]))

    store.set_like_status(["v1"], "LIKE")

    assert [t.likeStatus for t in store.cached_playlist("PL1").tracks] == ["LIKE", "INDIFFERENT"]
    assert [t.likeStatus for t in store.cached_playlist("PL2").tracks] == ["LIKE"]


def test_artist_round_trips_with_fetch_time(tmp_path):
    store = Store(tmp_path / "cache.db")
    artist = Artist(browseId="UC1", name="A", thumb="t",
                    releases=[Release(browseId="MP1", title="Rec", releaseType="EP", year="1999")])

    fetched_at = store.save_artist(artist)

    assert store.cached_artist("UC1") == (artist, fetched_at)
    assert store.cached_artist("UC2") is None


def test_history_offers_inverse_rating_for_rating_change_and_nothing_for_old_rows_without_snapshots(tmp_path):
    store = Store(tmp_path / "cache.db")
    add_id = store.log("add", "Added 2", "done", {"target": "PL1", "videoIds": ["v1", "v2"]})
    like_id = store.log("rate", "Liked 2", "done", {"videoIds": ["v1", "v2"], "rating": "LIKE"})

    undo = {e["id"]: e["undo"] for e in store.history()}

    assert undo == {add_id: None, like_id: {"type": "rate", "rating": "INDIFFERENT", "videoIds": ["v1", "v2"]}}


def test_snapshot_names_operation_that_took_it_and_none_when_no_operation_names_it(tmp_path):
    store = Store(tmp_path / "cache.db")
    pl = Playlist(id="PL1", title="A", owned=True, tracks=[Track(videoId="v1", title="One", setVideoId="S1")])
    taken = store.snapshot(pl, "before removing 1")
    loose = store.snapshot(pl, "before sort by year")
    op_id = store.log("remove", "Removed 1", "done", {"snapshots": [{"playlist": "PL1", "snapshot": taken}]})

    op_of = {s["id"]: s["opId"] for s in store.snapshots("PL1")}

    assert op_of == {taken: op_id, loose: None}


def test_history_names_playlists_changed_and_none_for_rating_change(tmp_path):
    store = Store(tmp_path / "cache.db")
    move_id = store.log("move", "Moved 1", "done", {"snapshots": [{"playlist": "PL1", "snapshot": 1},
                                                                  {"playlist": "PL2", "snapshot": 2}]})
    like_id = store.log("rate", "Liked 1", "done", {"videoIds": ["v1"], "rating": "LIKE"})

    playlists = {e["id"]: e["playlists"] for e in store.history()}

    assert playlists == {move_id: ["PL1", "PL2"], like_id: []}
