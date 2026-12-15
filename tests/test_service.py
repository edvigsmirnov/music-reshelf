from collections import Counter

import pytest

from ytmo.backend import BackendError, Playlist, Track
from ytmo.config import Config
from ytmo.fake import FakeBackend
from ytmo.jobs import JobManager
from ytmo.planning import song_key
from ytmo.service import Library
from ytmo.store import Store


@pytest.fixture()
def env(tmp_path):
    cfg = Config(home=tmp_path, demo=True)
    cfg.ensure()
    fake = FakeBackend(seed=3)
    lib = Library(fake, Store(cfg.db_file), JobManager(), cfg)
    lib.playlists(refresh=True)
    return lib, fake


def owned_ids(fake):
    return [p for p in fake.order if fake.playlists[p]["owned"]]


def run(lib, job):
    j = lib.jobs.wait(job.id, timeout=30)
    assert j.status == "done", (j.status, j.error, j.log)
    return j


def vids(fake, pid):
    return [v for v, _ in fake.entries(pid)]


def sets(fake, pid):
    return [s for _, s in fake.entries(pid)]


def test_add_before_position_keeps_given_order(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    present = set(vids(fake, pid))
    new = [v for v in fake.catalog if v not in present][:5]
    anchor_idx = 3
    anchor = sets(fake, pid)[anchor_idx]
    run(lib, lib.add_tracks(pid, new, {"type": "before", "before": anchor}))
    v = vids(fake, pid)
    assert v[anchor_idx:anchor_idx + 5] == new
    assert sets(fake, pid)[anchor_idx + 5] == anchor


def test_add_top_and_skip_existing(env):
    lib, fake = env
    pid = owned_ids(fake)[1]
    existing = vids(fake, pid)[7]
    count_before = Counter(vids(fake, pid))[existing]
    present = set(vids(fake, pid))
    new = [v for v in fake.catalog if v not in present][:3]
    j = run(lib, lib.add_tracks(pid, [existing] + new, {"type": "top"}))
    assert j.result == {"added": 3, "skipped": 1}
    assert vids(fake, pid)[:3] == new
    assert Counter(vids(fake, pid))[existing] == count_before  # not added again


def test_add_album_to_playlist_with_allow_duplicates(env):
    lib, fake = env
    pid = owned_ids(fake)[2]
    album = next(iter(fake.albums.values()))
    ids = [t.videoId for t in album.tracks]
    before = len(fake.entries(pid))
    run(lib, lib.add_tracks(pid, ids, None, allow_dupes=True))
    assert vids(fake, pid)[-len(ids):] == ids
    assert len(fake.entries(pid)) == before + len(ids)


def test_move_between_playlists(env):
    lib, fake = env
    src, dst = owned_ids(fake)[3], owned_ids(fake)[4]
    dst_present = set(vids(fake, dst))
    picks = [(v, s) for v, s in fake.entries(src) if v not in dst_present][:4]
    anchor = sets(fake, dst)[0]
    j = run(lib, lib.move_entries(src, [s for _, s in picks], dst, {"type": "before", "before": anchor}))
    assert j.result["moved"] == 4
    assert vids(fake, dst)[:4] == [v for v, _ in picks]
    assert not ({s for _, s in picks} & set(sets(fake, src)))
    # a snapshot was taken for both playlists
    assert lib.store.snapshots(src) and lib.store.snapshots(dst)


def test_move_when_target_rejects_keeps_source_intact(env):
    lib, fake = env
    src, dst = owned_ids(fake)[3], owned_ids(fake)[4]
    before = fake.entries(src)
    orig_add = fake.add

    def failing_add(*a, **k):
        raise BackendError("simulated outage")

    fake.add = failing_add
    picks = sets(fake, src)[:3]
    j = lib.jobs.wait(lib.move_entries(src, picks, dst, None).id)
    fake.add = orig_add
    assert j.status == "failed"
    assert fake.entries(src) == before  # nothing removed because nothing was added


def test_reposition_within_playlist(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    moving = [s[10], s[2], s[15]]
    run(lib, lib.move_entries(pid, moving, pid, {"type": "before", "before": s[0]}))
    after = sets(fake, pid)
    assert after[:3] == [s[2], s[10], s[15]]  # relative order preserved
    assert sorted(after) == sorted(s)


def test_reposition_to_end(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    run(lib, lib.reposition(pid, [s[0], s[1]], {"type": "end"}))
    assert sets(fake, pid)[-2:] == [s[0], s[1]]


def test_sort_by_artist_and_verify_min_moves(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    run(lib, lib.sort_playlist(pid, "artist"))
    pl = fake.get_playlist(pid)
    keys = [(t.artists.casefold(), t.album.casefold(), t.title.casefold()) for t in pl.tracks]
    assert [k[0] for k in keys] == sorted(k[0] for k in keys)
    fake.calls.clear()
    run(lib, lib.sort_playlist(pid, "artist"))  # already sorted -> no moves
    assert "move" not in fake.calls


def test_remove_specific_duplicate_entry(env):
    lib, fake = env
    pid = next(p for p in owned_ids(fake) if len(set(vids(fake, p))) < len(vids(fake, p)))
    c = Counter(vids(fake, pid))
    dup_vid = next(v for v, n in c.items() if n > 1)
    entries = [s for v, s in fake.entries(pid) if v == dup_vid]
    run(lib, lib.remove_entries({pid: entries[1:]}))
    assert Counter(vids(fake, pid))[dup_vid] == 1
    assert entries[0] in sets(fake, pid)


def test_readonly_playlists_are_refused(env):
    lib, fake = env
    j = lib.jobs.wait(lib.sort_playlist("LM", "title").id)
    assert j.status == "failed" and "not editable" in j.error


def test_copy_from_liked_by_video_id(env):
    lib, fake = env
    dst = owned_ids(fake)[6]
    present = set(vids(fake, dst))
    liked = [v for v in vids(fake, "LM") if v not in present][:3]
    j = run(lib, lib.copy_entries("LM", [f"vid:{v}" for v in liked], dst, None))
    assert j.result["added"] == 3
    assert vids(fake, dst)[-3:] == liked


def test_snapshot_restore_roundtrip(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    original = fake.entries(pid)
    original_vids = [v for v, _ in original]
    lib.store.snapshot(fake.get_playlist(pid), "test")
    sid = lib.store.snapshots(pid)[0]["id"]
    # mess it up: remove some, add some, shuffle
    run(lib, lib.remove_entries({pid: [s for _, s in original[:5]]}))
    present = set(vids(fake, pid))
    run(lib, lib.add_tracks(pid, [v for v in fake.catalog if v not in present][:4], {"type": "top"}))
    run(lib, lib.sort_playlist(pid, "shuffle"))
    assert vids(fake, pid) != original_vids
    j = run(lib, lib.restore_snapshot(sid))
    assert vids(fake, pid) == original_vids
    assert j.result["removed"] == 4 and j.result["readded"] == 5


def test_reorder_recovers_from_concurrent_change(env):
    """Someone adds a song on the phone while a sort is running."""
    lib, fake = env
    pid = owned_ids(fake)[1]
    orig_move = fake.move_before
    state = {"n": 0}
    present = set(vids(fake, pid))
    intruder = next(v for v in fake.catalog if v not in present)

    def move_and_interfere(p, a, b):
        orig_move(p, a, b)
        state["n"] += 1
        if state["n"] == 3:
            fake.playlists[p]["entries"].insert(0, (intruder, "S-phone"))

    fake.move_before = move_and_interfere
    run(lib, lib.sort_playlist(pid, "title"))
    pl = fake.get_playlist(pid)
    titles = [t.title.casefold() for t in pl.tracks if t.setVideoId != "S-phone"]
    assert titles == sorted(titles)
    assert "S-phone" in sets(fake, pid)


def test_cancel_mid_job_leaves_consistent_playlist(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    before = sorted(sets(fake, pid))
    fake.latency = 0.01
    job = lib.sort_playlist(pid, "shuffle")
    import time
    while job.done < 3 and job.status in ("queued", "running"):
        time.sleep(0.005)
    lib.jobs.cancel(job.id)
    j = lib.jobs.wait(job.id)
    assert j.status in ("cancelled", "done")
    assert sorted(sets(fake, pid)) == before  # nothing lost, nothing duplicated


def test_duplicate_scan_within_and_across(env):
    lib, fake = env
    j = run(lib, lib.scan_duplicates(None, "within", fuzzy=True))
    groups = j.result["groups"]
    exact = [g for g in groups if g["kind"] == "exact"]
    assert exact, "fake library contains accidental duplicates"
    for g in exact:
        assert len({o["playlist"] for o in g["items"]}) == 1
        assert len({o["videoId"] for o in g["items"]}) == 1
    j2 = run(lib, lib.scan_duplicates(None, "across", fuzzy=True))
    assert len(j2.result["groups"]) >= len(groups) // 2
    assert any(len({o["playlist"] for o in g["items"]}) > 1 for g in j2.result["groups"])


def test_similar_versions_detected(tmp_path):
    cfg = Config(home=tmp_path, demo=True)
    cfg.ensure()
    fake = FakeBackend(populate=False)
    a = Track(videoId="a1", title="Teardrop", artists="Massive Attack", videoType="MUSIC_VIDEO_TYPE_ATV")
    b = Track(videoId="b1", title="Teardrop (Official Video)", artists="Massive Attack - Topic",
              videoType="MUSIC_VIDEO_TYPE_OMV")
    c = Track(videoId="c1", title="Teardrop (Live)", artists="Massive Attack")
    fake.catalog = {t.videoId: t for t in (a, b, c)}
    fake.playlists = {"P": {"title": "Mix", "owned": True, "entries": [("b1", "S1"), ("c1", "S2"), ("a1", "S3")]}}
    fake.order = ["P"]
    lib = Library(fake, Store(cfg.db_file), JobManager(), cfg)
    j = run(lib, lib.scan_duplicates(None, "within"))
    groups = j.result["groups"]
    assert len(groups) == 1 and groups[0]["kind"] == "similar"
    items = groups[0]["items"]
    assert {o["videoId"] for o in items} == {"a1", "b1"}  # live version not flagged
    assert items[groups[0]["keep"]]["videoId"] == "a1"    # album version preferred


def test_cache_is_not_trusted_for_edits(env):
    """Cache is stale (playlist changed elsewhere): edits must use fresh state."""
    lib, fake = env
    pid = owned_ids(fake)[0]
    lib.playlist(pid)  # cache it
    victim = fake.entries(pid)[0]
    fake.playlists[pid]["entries"].remove(victim)  # removed on phone
    s = sets(fake, pid)
    run(lib, lib.move_entries(pid, [victim[1], s[5]], pid, {"type": "top"}))
    assert sets(fake, pid)[0] == s[5]
    assert victim[1] not in sets(fake, pid)


def _discography_key(fake, track):
    album = fake.albums[track.albumId]
    return int(album.year), album.title.casefold(), [t.videoId for t in album.tracks].index(track.videoId)


def test_sort_by_year_orders_by_album_year_then_track_order_and_puts_albumless_tracks_last(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    before = fake.get_playlist(pid).tracks
    albumless = [t.setVideoId for t in before if t.albumId not in fake.albums]
    assert albumless and len(albumless) < len(before), "fixture needs tracks with and without a known album"
    run(lib, lib.sort_playlist(pid, "year"))
    after = fake.get_playlist(pid).tracks
    known = after[:len(after) - len(albumless)]
    assert [_discography_key(fake, t) for t in known] == sorted(_discography_key(fake, t) for t in known)
    assert [t.setVideoId for t in after[len(known):]] == albumless


def test_sort_by_year_looks_albums_up_once(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    album_count = len({t.albumId for t in fake.get_playlist(pid).tracks if t.albumId})
    fake.calls.clear()
    run(lib, lib.sort_playlist(pid, "year"))
    assert fake.calls.count("get_album") == album_count
    fake.calls.clear()
    run(lib, lib.sort_playlist(pid, "year"))
    assert fake.calls.count("get_album") == 0
    assert "move" not in fake.calls


def test_artist_lists_albums_eps_and_singles_with_years(env):
    lib, fake = env
    years = {a.title: a.year for a in fake.albums.values() if a.artists == "Radiohead"}
    ok_computer = next(a for a in fake.albums.values() if a.title == "OK Computer")
    year = int(ok_computer.year)

    artist = lib.artist("UCfake00")

    assert artist["name"] == "Radiohead"
    assert [(r["title"], r["releaseType"], r["year"]) for r in artist["releases"]] == [
        ("OK Computer", "Album", years["OK Computer"]),
        ("In Rainbows", "Album", years["In Rainbows"]),
        ("Kid A", "Album", years["Kid A"]),
        ("OK Computer Sessions", "EP", str(year + 1)),
        (ok_computer.tracks[3].title, "Single", str(year)),
    ]


def test_artist_is_read_once_until_refresh(env):
    lib, fake = env
    fake.calls.clear()
    first = lib.artist("UCfake01")
    second = lib.artist("UCfake01")
    assert fake.calls.count("get_artist") == 1
    assert second == first

    refreshed = lib.artist("UCfake01", refresh=True)

    assert fake.calls.count("get_artist") == 2
    assert refreshed["fetched_at"] >= first["fetched_at"]


def test_unknown_artist_is_an_error(env):
    lib, _ = env
    with pytest.raises(BackendError, match="404 artist"):
        lib.artist("UCnobody")


def test_artist_search_finds_fake_artist(env):
    lib, _ = env
    assert lib.search("massive", "artists") == [
        {"type": "artist", "browseId": "UCfake02", "name": "Massive Attack", "thumb": ""}]


def test_album_is_looked_up_once_until_refresh(env):
    lib, fake = env
    bid = next(iter(fake.albums))
    fake.calls.clear()
    first = lib.album(bid)
    second = lib.album(bid)
    assert fake.calls.count("get_album") == 1
    assert second == first
    assert [t["videoId"] for t in first["tracks"]] == [t.videoId for t in fake.albums[bid].tracks]

    lib.album(bid, refresh=True)

    assert fake.calls.count("get_album") == 2


def test_other_version_of_song_shares_song_key_but_not_video_id(env):
    lib, fake = env
    ok_computer = next(a for a in fake.albums.values() if a.title == "OK Computer")

    album = lib.album(ok_computer.browseId)
    ep = lib.album("MPREb_ep00")

    assert ep["releaseType"] == "EP"
    assert [t["songKey"] for t in ep["tracks"][:3]] == [t["songKey"] for t in album["tracks"][:3]]
    assert {t["videoId"] for t in ep["tracks"]}.isdisjoint(t["videoId"] for t in album["tracks"])
    assert ep["tracks"][3]["songKey"] not in {t["songKey"] for t in album["tracks"]}


def test_playlist_and_search_tracks_carry_song_key(env):
    lib, fake = env
    pid = owned_ids(fake)[0]

    tracks = lib.playlist(pid)["tracks"]
    hits = lib.search("radiohead", "songs")

    assert tracks and hits
    assert [t["songKey"] for t in tracks] == [song_key(t["title"], t["artists"]) for t in tracks]
    assert [t["songKey"] for t in hits] == [song_key(t["title"], t["artists"]) for t in hits]
