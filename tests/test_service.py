import threading
import time
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import pytest

from music_reshelf import service
from music_reshelf.backend import AuthError, BackendError, BackendPool, Playlist, Track
from music_reshelf.config import Config
from music_reshelf.fake import FakeBackend
from music_reshelf.jobs import JobManager
from music_reshelf.planning import song_key
from music_reshelf.service import Library, OpError
from music_reshelf.store import Store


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


def new_playlist(fake, track_count):
    """An owned playlist made for one test, holding the first `track_count` catalog songs in catalog order."""
    video_ids = list(fake.catalog)[:track_count]
    assert len(video_ids) == track_count, f"the catalog has only {len(video_ids)} songs"
    pid = fake.create_playlist("Test playlist")
    fake.add(pid, video_ids)
    return pid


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
    pid = new_playlist(fake, 8)
    new = list(fake.catalog)[8:13]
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


def test_remove_from_two_playlists_names_both_in_message_and_history(env):
    lib, fake = env
    first, second = owned_ids(fake)[:2]
    items = {first: sets(fake, first)[:2], second: sets(fake, second)[:1]}
    titles = (fake.playlists[first]["title"], fake.playlists[second]["title"])

    j = run(lib, lib.remove_entries(items, label="Remove 3"))

    expected = f"Removed 3 from “{titles[0]}”, “{titles[1]}”"
    assert j.message == expected
    assert lib.store.op(j.op_id)["summary"] == expected


def test_remove_fails_when_tracks_stay_in_playlist(env, monkeypatch):
    lib, fake = env
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    title = fake.playlists[pid]["title"]
    monkeypatch.setattr(fake, "remove", lambda playlist_id, items: None)

    j = lib.jobs.wait(lib.remove_entries({pid: s[:2]}).id, timeout=30)

    assert (j.status, j.error) == ("failed", f"2 track(s) still in “{title}” after removal")
    assert sets(fake, pid) == s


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
    orig_move = fake.move
    state = {"n": 0}
    present = set(vids(fake, pid))
    intruder = next(v for v in fake.catalog if v not in present)

    def move_and_interfere(p, moves):
        orig_move(p, moves)
        state["n"] += 1
        if state["n"] == 1:
            fake.playlists[p]["entries"].insert(0, (intruder, "S-phone"))

    fake.move = move_and_interfere
    run(lib, lib.sort_playlist(pid, "title"))
    pl = fake.get_playlist(pid)
    titles = [t.title.casefold() for t in pl.tracks if t.setVideoId != "S-phone"]
    assert titles == sorted(titles)
    assert "S-phone" in sets(fake, pid)


def test_reposition_one_track_to_end_is_one_request_with_one_move(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    sent = []
    orig_move = fake.move
    fake.move = lambda p, moves: (sent.append(list(moves)), orig_move(p, moves))
    run(lib, lib.reposition(pid, [s[0]], {"type": "end"}))
    assert sent == [[(s[0], None)]]
    assert sets(fake, pid) == s[1:] + s[:1]


def test_reorder_sends_moves_in_batches_of_move_batch(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    assert len(s) >= 12, "fixture playlist too short"
    fake.move_batch = 5
    sent = []
    orig_move = fake.move
    fake.move = lambda p, moves: (sent.append(len(moves)), orig_move(p, moves))
    run(lib, lib.reposition(pid, s[:12], {"type": "end"}))
    assert sent == [5, 5, 2]
    assert sets(fake, pid) == s[12:] + s[:12]


def test_reorder_rereads_stale_order_instead_of_moving_again(env, monkeypatch):
    lib, fake = env
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    monkeypatch.setattr("music_reshelf.service.time.sleep", lambda seconds: None)
    fake.read_lag_seconds = 30
    stale = {"reads_left": 0, "playlist": None}
    orig_move, orig_get = fake.move, fake.get_playlist

    def move_then_read_stale(p, moves):
        stale["playlist"] = orig_get(p)
        stale["reads_left"] = 2
        orig_move(p, moves)

    def get_playlist(p):
        if p == pid and stale["reads_left"]:
            stale["reads_left"] -= 1
            return stale["playlist"]
        return orig_get(p)

    fake.move, fake.get_playlist = move_then_read_stale, get_playlist
    fake.calls.clear()
    run(lib, lib.reposition(pid, [s[0]], {"type": "end"}))
    assert fake.calls.count("move") == 1
    assert sets(fake, pid) == s[1:] + s[:1]


def serve_one_stale_read_after(fake, monkeypatch, write):
    """Makes the first read of a playlist after the backend method `write` show the playlist from before it,
    as YouTube reads do for a few seconds after an edit."""
    # Only the service skips its waits: a global no-op sleep turns the test's job wait into a busy loop.
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda seconds: None))
    fake.read_lag_seconds = 30
    stale = {}
    orig_write, orig_get = getattr(fake, write), fake.get_playlist

    def write_then_read_stale(pid, *args, **kwargs):
        stale[pid] = orig_get(pid)
        return orig_write(pid, *args, **kwargs)

    def get_playlist(pid):
        if pid in stale:
            return stale.pop(pid)
        return orig_get(pid)

    monkeypatch.setattr(fake, write, write_then_read_stale)
    monkeypatch.setattr(fake, "get_playlist", get_playlist)


def test_remove_succeeds_when_first_read_after_it_is_stale(env, monkeypatch):
    lib, fake = env
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    serve_one_stale_read_after(fake, monkeypatch, "remove")
    j = run(lib, lib.remove_entries({pid: [s[0]]}))
    assert j.result == {"removed": 1}
    assert sets(fake, pid) == s[1:]


def test_add_at_top_succeeds_when_first_read_after_it_is_stale(env, monkeypatch):
    lib, fake = env
    pid = owned_ids(fake)[0]
    present = set(vids(fake, pid))
    new = [v for v in fake.catalog if v not in present][:2]
    serve_one_stale_read_after(fake, monkeypatch, "add")
    j = run(lib, lib.add_tracks(pid, new, {"type": "top"}))
    assert j.result == {"added": 2, "skipped": 0}
    assert vids(fake, pid)[:2] == new


def test_move_removes_from_source_when_first_target_read_is_stale(env, monkeypatch):
    lib, fake = env
    src, dst = owned_ids(fake)[3], owned_ids(fake)[4]
    dst_present = set(vids(fake, dst))
    picks = [s for v, s in fake.entries(src) if v not in dst_present][:2]
    assert len(picks) == 2, "fixture source holds fewer than two tracks missing from the target"
    serve_one_stale_read_after(fake, monkeypatch, "add")
    j = run(lib, lib.move_entries(src, picks, dst, None))
    assert j.result == {"moved": 2, "skipped": 0, "failed": 0}
    assert set(sets(fake, src)) & set(picks) == set()


def freeze_service_clock(monkeypatch):
    """Stops the monotonic clock the service reads; returns a function that moves it on by the seconds given.
    Only for tests whose backend has no read lag, since `_read_back` waits for the clock to pass its deadline."""
    now = [time.monotonic()]
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=time.sleep, time=time.time))

    def advance(seconds):
        now[0] += seconds
    return advance


def test_reposition_right_after_one_of_the_same_playlist_starts_from_its_verify_read(env, monkeypatch):
    lib, fake = env
    advance = freeze_service_clock(monkeypatch)
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    run(lib, lib.reposition(pid, [s[0]], {"type": "end"}))
    advance(0.5)
    fake.calls.clear()

    run(lib, lib.reposition(pid, [s[1]], {"type": "end"}))

    assert fake.calls.count("get_playlist") == 1  # only the read back after the move
    assert sets(fake, pid) == s[2:] + [s[0], s[1]]


@pytest.mark.parametrize("second_index, seconds_after", [(1, 0.5), (0, 1.5)],
                         ids=["another playlist", "1.5 s later"])
def test_reposition_reads_again_after_an_edit_of_another_playlist_or_one_ended_over_1_s_before(
        env, monkeypatch, second_index, seconds_after):
    lib, fake = env
    advance = freeze_service_clock(monkeypatch)
    pid, second = owned_ids(fake)[0], owned_ids(fake)[second_index]
    run(lib, lib.reposition(pid, [sets(fake, pid)[0]], {"type": "end"}))
    advance(seconds_after)
    s = sets(fake, second)
    fake.calls.clear()

    run(lib, lib.reposition(second, [s[0]], {"type": "end"}))

    assert fake.calls.count("get_playlist") == 2
    assert sets(fake, second) == s[1:] + s[:1]


def test_reposition_reads_again_after_an_add_that_failed_in_its_moves(env, monkeypatch):
    lib, fake = env
    advance = freeze_service_clock(monkeypatch)
    pid = owned_ids(fake)[0]
    present = set(vids(fake, pid))
    new = [v for v in fake.catalog if v not in present][:1]
    move = fake.move

    def move_then_fail(playlist_id, moves):
        move(playlist_id, moves)
        raise BackendError("connection reset")

    monkeypatch.setattr(fake, "move", move_then_fail)
    failed = lib.jobs.wait(lib.add_tracks(pid, new, {"type": "top"}).id, timeout=30)
    assert (failed.status, failed.error) == ("failed", "connection reset")
    monkeypatch.setattr(fake, "move", move)
    s = sets(fake, pid)
    assert vids(fake, pid)[0] == new[0], "the failed move did not reach the playlist"
    advance(0.5)
    fake.calls.clear()

    run(lib, lib.reposition(pid, [s[0]], {"type": "end"}))

    assert fake.calls.count("get_playlist") == 2
    assert sets(fake, pid) == s[1:] + s[:1]


def test_reposition_reads_again_after_an_add_that_ended_without_its_tracks_showing(env, monkeypatch):
    lib, fake = env
    advance = freeze_service_clock(monkeypatch)
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    present = set(vids(fake, pid))
    new = [v for v in fake.catalog if v not in present][:1]
    add = fake.add
    monkeypatch.setattr(fake, "add", lambda playlist_id, video_ids, allow_duplicates=False: [])
    first = run(lib, lib.add_tracks(pid, new, None))
    assert any(line.startswith("WARNING: 1 item(s) did not appear") for line in first.log), first.log
    monkeypatch.setattr(fake, "add", add)
    advance(0.5)
    fake.calls.clear()

    run(lib, lib.reposition(pid, [s[0]], {"type": "end"}))

    assert fake.calls.count("get_playlist") == 2
    assert sets(fake, pid) == s[1:] + s[:1]


def test_reposition_reads_again_after_an_add_whose_moves_never_showed_in_its_read_backs(env, monkeypatch):
    lib, fake = env
    lib.verified_read_reuse_seconds = 3600.0  # this test is about which read is kept, not about its age
    pid = owned_ids(fake)[0]
    present = set(vids(fake, pid))
    new = [v for v in fake.catalog if v not in present][:1]
    stale = {"reads_left": 0, "playlist": None}
    move, get_playlist = fake.move, fake.get_playlist

    def move_then_serve_three_old_reads(playlist_id, moves):
        if stale["playlist"] is None:
            stale["playlist"], stale["reads_left"] = get_playlist(playlist_id), 3
        move(playlist_id, moves)

    def get_playlist_old_first(playlist_id):
        if playlist_id == pid and stale["reads_left"]:
            stale["reads_left"] -= 1
            return stale["playlist"]
        return get_playlist(playlist_id)

    monkeypatch.setattr(fake, "move", move_then_serve_three_old_reads)
    monkeypatch.setattr(fake, "get_playlist", get_playlist_old_first)
    run(lib, lib.add_tracks(pid, new, {"type": "top"}))
    assert stale["reads_left"] == 0, "the add did not read the playlist three times after its first move"
    s = sets(fake, pid)
    assert vids(fake, pid)[0] == new[0]
    fake.calls.clear()

    run(lib, lib.reposition(pid, [s[0]], {"type": "end"}))

    assert fake.calls.count("get_playlist") == 2
    assert sets(fake, pid) == s[1:] + s[:1]


def test_like_reads_liked_music_again_after_a_like_it_did_not_list(env, monkeypatch):
    lib, fake = env
    advance = freeze_service_clock(monkeypatch)
    pid = owned_ids(fake)[0]
    _, unliked = _split_by_liked(fake, pid)
    rate = fake.rate
    monkeypatch.setattr(fake, "rate", lambda video_id, rating: None)  # accepted, but Liked Music does not list it
    run(lib, lib.rate_tracks(unliked[:1], "LIKE"))
    monkeypatch.setattr(fake, "rate", rate)
    advance(0.5)
    fake.calls.clear()

    run(lib, lib.rate_tracks(unliked[1:2], "LIKE"))

    assert fake.calls.count("get_playlist") == 2
    assert _liked(fake)[0] == unliked[1]


def test_page_read_between_two_edits_leaves_the_verify_read_to_the_second(env, monkeypatch):
    lib, fake = env
    advance = freeze_service_clock(monkeypatch)
    pid = owned_ids(fake)[0]
    s = sets(fake, pid)
    run(lib, lib.reposition(pid, [s[0]], {"type": "end"}))
    lib.playlist(pid, refresh=True)
    advance(0.5)
    fake.calls.clear()

    run(lib, lib.reposition(pid, [s[1]], {"type": "end"}))

    assert fake.calls.count("get_playlist") == 1
    assert sets(fake, pid) == s[2:] + [s[0], s[1]]


def test_like_right_after_a_like_starts_from_its_liked_music_read(env, monkeypatch):
    lib, fake = env
    advance = freeze_service_clock(monkeypatch)
    pid = owned_ids(fake)[0]
    _, unliked = _split_by_liked(fake, pid)
    run(lib, lib.rate_tracks(unliked[:1], "LIKE"))
    advance(0.5)
    fake.calls.clear()

    second = run(lib, lib.rate_tracks(unliked[1:2], "LIKE"))

    assert second.result == {"rated": 1, "skipped": 0}
    assert fake.calls.count("get_playlist") == 1  # only the Liked Music read after the like
    assert _liked(fake)[:2] == [unliked[1], unliked[0]]


def test_cancel_mid_job_leaves_consistent_playlist(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    before = sorted(sets(fake, pid))
    fake.latency = 0.01
    job = lib.sort_playlist(pid, "shuffle")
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


def test_sort_by_year_notes_the_albums_that_failed_in_every_lookup_batch(env, monkeypatch):
    lib, fake = env
    pid = owned_ids(fake)[5]
    failing = _album_ids(fake, pid)[:2]
    assert len(failing) == 2, "fixture needs a playlist with two albums"
    look_up = fake.get_album

    def get_album(browse_id):
        if browse_id in failing:
            raise BackendError("404 album")
        return look_up(browse_id)

    monkeypatch.setattr(fake, "get_album", get_album)
    monkeypatch.setattr(service, "ALBUM_LOOKUP_BATCH", 1)

    job = run(lib, lib.sort_playlist(pid, "year"))

    assert "2 album(s) could not be looked up - their tracks go last" in job.log


def _album_ids(fake, pid):
    return list(dict.fromkeys(t.albumId for t in fake.get_playlist(pid).tracks if t.albumId))


def test_playlist_before_album_lookups_lists_uncached_albums_without_years_or_reads(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    album_ids = _album_ids(fake, pid)
    assert album_ids, "fixture needs tracks with albums"
    fake.calls.clear()
    view = lib.playlist(pid)
    assert "get_album" not in fake.calls
    assert view["uncachedAlbums"] == album_ids
    assert [t["year"] for t in view["tracks"]] == [None] * len(view["tracks"])
    assert [t["yearRank"] for t in view["tracks"]] == list(range(len(view["tracks"])))


def test_playlist_after_album_lookups_shows_album_years_and_none_for_albumless_tracks(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    for aid in _album_ids(fake, pid):
        lib.album(aid)
    view = lib.playlist(pid)
    assert view["uncachedAlbums"] == []
    expected = [int(fake.albums[t.albumId].year) if t.albumId else None for t in fake.get_playlist(pid).tracks]
    assert None in expected and len(set(expected)) > 2, "fixture needs albumless tracks and several years"
    assert [t["year"] for t in view["tracks"]] == expected


def test_playlist_counts_album_cached_without_year_as_looked_up(env):
    lib, fake = env
    pid = owned_ids(fake)[5]
    aid = _album_ids(fake, pid)[0]
    lib.store.save_album(replace(fake.albums[aid], year=""))
    view = lib.playlist(pid)
    assert aid not in view["uncachedAlbums"]
    assert [t["year"] for t in view["tracks"] if t["albumId"] == aid] == [None] * sum(
        t.albumId == aid for t in fake.get_playlist(pid).tracks)


@pytest.mark.parametrize("descending, rank", [(False, "yearRank"), (True, "yearRankDesc")])
def test_year_ranks_of_playlist_match_order_of_year_sort(env, descending, rank):
    lib, fake = env
    pid = owned_ids(fake)[5]
    for aid in _album_ids(fake, pid):
        lib.album(aid)
    preview = [t["setVideoId"] for t in sorted(lib.playlist(pid)["tracks"], key=lambda t: t[rank])]
    assert preview != sets(fake, pid), "fixture playlist must not already be in year order"
    run(lib, lib.sort_playlist(pid, "year", descending=descending))
    assert sets(fake, pid) == preview


def _liked(fake):
    return vids(fake, "LM")


def _split_by_liked(fake, pid):
    liked = set(_liked(fake))
    tracks = list(dict.fromkeys(vids(fake, pid)))
    yes, no = [v for v in tracks if v in liked], [v for v in tracks if v not in liked]
    assert len(yes) >= 2 and len(no) >= 3, "fixture playlist needs liked and unliked tracks"
    return yes, no


def test_like_puts_unliked_tracks_on_top_of_liked_music_and_marks_them_in_cached_playlists(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    _, unliked = _split_by_liked(fake, pid)
    picks = unliked[:3]
    lib.playlist(pid)  # cache it
    j = run(lib, lib.rate_tracks(picks, "LIKE"))
    assert j.result == {"rated": 3, "skipped": 0}
    assert _liked(fake)[:3] == list(reversed(picks))
    marks = {t["videoId"]: t["likeStatus"] for t in lib.playlist(pid)["tracks"]}
    assert [marks[v] for v in picks] == ["LIKE"] * 3


def test_like_skips_tracks_already_liked(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    liked, unliked = _split_by_liked(fake, pid)
    fake.calls.clear()
    j = run(lib, lib.rate_tracks([liked[0], unliked[0], liked[1]], "LIKE"))
    assert j.result == {"rated": 1, "skipped": 2}
    assert fake.calls.count("rate") == 1


def test_unlike_from_liked_music_removes_tracks_there(env):
    lib, fake = env
    picks = _liked(fake)[5:7]
    j = run(lib, lib.rate_tracks(picks, "INDIFFERENT"))
    assert j.result == {"rated": 2, "skipped": 0}
    assert not set(picks) & set(_liked(fake))
    assert not set(picks) & {t["videoId"] for t in lib.playlist("LM")["tracks"]}


def test_like_not_listed_in_liked_music_afterwards_finishes_with_warning(env, monkeypatch):
    lib, fake = env
    pid = owned_ids(fake)[0]
    _, unliked = _split_by_liked(fake, pid)
    monkeypatch.setattr(fake, "rate", lambda video_id, rating: None)  # accepted, but Liked Music does not list it
    j = run(lib, lib.rate_tracks(unliked[:2], "LIKE"))
    assert j.result == {"rated": 2, "skipped": 0}
    assert any(line.startswith("WARNING: 2 track(s) do not show in Liked Music") for line in j.log)


@pytest.mark.parametrize("video_ids, rating, message", [
    (["v000002"], "DISLIKE", "Rating must be LIKE or INDIFFERENT"),
    ([], "LIKE", "Nothing selected"),
])
def test_rate_with_bad_input_is_refused_before_any_request(env, video_ids, rating, message):
    lib, fake = env
    fake.calls.clear()
    with pytest.raises(OpError, match=message):
        lib.rate_tracks(video_ids, rating)
    assert fake.calls == []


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


def test_album_artist_ids_open_the_artists_named_beside_them(env):
    lib, _ = env

    ep = lib.album("MPREb_ep00")

    assert ep["artistNames"] == ["Radiohead"]
    assert [lib.artist(i)["name"] for i in ep["artistIds"]] == ep["artistNames"]
    interlude = ep["tracks"][-1]
    assert interlude["artistNames"] == ["Radiohead", "Daft Punk"]
    assert [lib.artist(i)["name"] for i in interlude["artistIds"]] == interlude["artistNames"]


def test_playlist_track_ids_open_their_artist_and_album(env):
    lib, fake = env
    tracks = lib.playlist(owned_ids(fake)[0])["tracks"]
    track = next(t for t in tracks if t["albumId"])

    assert [lib.artist(i)["name"] for i in track["artistIds"]] == track["artistNames"] == [track["artists"]]
    assert lib.album(track["albumId"])["title"] == track["album"]


@pytest.fixture()
def two_connections(tmp_path):
    """A Library whose edits go to `edits` and whose reads the user waits for go to `reads`: two fakes."""
    cfg = Config(home=tmp_path, demo=True)
    cfg.ensure()
    edits, reads = FakeBackend(seed=3), FakeBackend(seed=3)
    lib = Library(edits, Store(cfg.db_file), JobManager(), cfg, interactive=BackendPool([reads]))
    return lib, edits, reads


def test_reads_the_user_waits_for_use_the_interactive_connections(two_connections):
    lib, edits, reads = two_connections
    pid = owned_ids(reads)[0]

    lib.playlists(refresh=True)
    lib.playlist(pid, refresh=True)
    lib.search("radiohead", "songs")
    lib.album("MPREb_ep00")
    lib.artist("UCfake00")

    assert Counter(reads.calls) == Counter(["list_playlists", "get_playlist", "search", "get_album", "get_artist"])
    assert edits.calls == []


def test_edit_job_reads_and_writes_on_the_edit_connection(two_connections):
    lib, edits, reads = two_connections
    pid = owned_ids(edits)[0]

    job = lib.jobs.wait(lib.remove_entries({pid: sets(edits, pid)[:1]}).id, timeout=30)

    assert job.status == "done"
    assert {"get_playlist", "remove"} <= set(edits.calls)
    assert reads.calls == []


def test_lookup_albums_gives_each_year_and_caches_the_albums(env):
    lib, fake = env
    ids = ["MPREb_ep00", "MPREb_sg01", "MPREb_ep02"]

    first = lib.lookup_albums(ids)
    fake.calls.clear()
    second = lib.lookup_albums(ids)

    assert first == {"years": {i: fake.albums[i].year for i in ids}, "failed": {}}
    assert second == first
    assert fake.calls == []


def test_lookup_albums_reports_an_album_that_fails_and_still_gives_the_others(env):
    lib, fake = env

    result = lib.lookup_albums(["MPREb_ep00", "MPREb_missing"])

    assert result == {"years": {"MPREb_ep00": fake.albums["MPREb_ep00"].year},
                      "failed": {"MPREb_missing": "404 album"}}


def test_lookup_albums_raises_when_the_credentials_fail(env, monkeypatch):
    lib, fake = env

    def signed_out(browse_id):
        raise AuthError("signed out")

    monkeypatch.setattr(fake, "get_album", signed_out)

    with pytest.raises(AuthError, match="signed out"):
        lib.lookup_albums(["MPREb_ep00"])


def test_lookup_albums_runs_on_the_background_connections(tmp_path):
    cfg = Config(home=tmp_path, demo=True)
    cfg.ensure()
    edits, lookups = FakeBackend(seed=3), FakeBackend(seed=3)
    lib = Library(edits, Store(cfg.db_file), JobManager(), cfg, background=BackendPool([lookups, lookups]))

    lib.lookup_albums(["MPREb_ep00", "MPREb_ep01", "MPREb_ep02"])

    assert lookups.calls == ["get_album"] * 3
    assert edits.calls == []


class HeldRead:
    """A connection whose playlist read takes its result, then waits for `release` before returning it."""

    def __init__(self, fake):
        self.fake = fake
        self.read_taken = threading.Event()
        self.release = threading.Event()

    def get_playlist(self, pid):
        pl = self.fake.get_playlist(pid)
        self.read_taken.set()
        assert self.release.wait(10), "the test never released the read"
        return pl


def test_older_playlist_read_finishing_after_an_edit_keeps_the_edited_copy(tmp_path):
    cfg = Config(home=tmp_path, demo=True)
    cfg.ensure()
    fake = FakeBackend(seed=3)
    held = HeldRead(fake)
    lib = Library(fake, Store(cfg.db_file), JobManager(), cfg, interactive=BackendPool([held]))
    pid = owned_ids(fake)[0]
    before = sets(fake, pid)
    replies = []
    reader = threading.Thread(target=lambda: replies.append(lib.playlist(pid, refresh=True)))
    reader.start()
    try:
        assert held.read_taken.wait(10), "the read never started"
        job = lib.jobs.wait(lib.remove_entries({pid: before[:1]}).id, timeout=30)
    finally:
        held.release.set()
        reader.join(10)

    assert job.status == "done"
    assert [t["setVideoId"] for t in replies[0]["tracks"]] == before[1:]
    assert [t["setVideoId"] for t in lib.playlist(pid)["tracks"]] == before[1:]


def test_playlist_and_search_tracks_carry_song_key(env):
    lib, fake = env
    pid = owned_ids(fake)[0]

    tracks = lib.playlist(pid)["tracks"]
    hits = lib.search("radiohead", "songs")

    assert tracks and hits
    assert [t["songKey"] for t in tracks] == [song_key(t["title"], t["artists"]) for t in tracks]
    assert [t["songKey"] for t in hits] == [song_key(t["title"], t["artists"]) for t in hits]


def _remove_three(lib, fake, pid, other):
    return lib.remove_entries({pid: sets(fake, pid)[2:5]})


def _add_three_on_top(lib, fake, pid, other):
    present = set(vids(fake, pid))
    return lib.add_tracks(pid, [v for v in fake.catalog if v not in present][:3], {"type": "top"})


def _sort_by_title(lib, fake, pid, other):
    return lib.sort_playlist(pid, "title")


def _last_two_to_top(lib, fake, pid, other):
    return lib.reposition(pid, sets(fake, pid)[-2:], {"type": "top"})


def _move_two_to_other(lib, fake, pid, other):
    present = set(vids(fake, other))
    picks = [s for v, s in fake.entries(pid) if v not in present][:2]
    return lib.move_entries(pid, picks, other, None)


@pytest.mark.parametrize("edit", [_remove_three, _add_three_on_top, _sort_by_title, _last_two_to_top,
                                  _move_two_to_other])
def test_undo_puts_every_playlist_the_edit_changed_back(env, edit):
    lib, fake = env
    pid, other = owned_ids(fake)[:2]
    before = {pid: vids(fake, pid), other: vids(fake, other)}
    j = run(lib, edit(lib, fake, pid, other))
    assert {pid: vids(fake, pid), other: vids(fake, other)} != before

    run(lib, lib.undo_op(j.op_id))

    assert {pid: vids(fake, pid), other: vids(fake, other)} == before


def test_edit_job_records_its_first_snapshot_of_each_playlist_for_undo(env):
    lib, fake = env
    pid, other = owned_ids(fake)[:2]
    j = run(lib, _move_two_to_other(lib, fake, pid, other))

    assert [s["playlist"] for s in j.snapshots] == [other, pid]
    assert lib.store.op(j.op_id)["undo"] == {"type": "restore", "snapshots": j.snapshots}


def test_undo_of_like_unlikes_only_the_tracks_it_liked(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    liked, unliked = _split_by_liked(fake, pid)
    before = _liked(fake)
    j = run(lib, lib.rate_tracks([liked[0], unliked[0], unliked[1]], "LIKE"))

    u = run(lib, lib.undo_op(j.op_id))

    assert u.result == {"rated": 2}
    assert _liked(fake) == before


def test_undo_of_unlike_likes_the_tracks_again(env):
    lib, fake = env
    picks = _liked(fake)[5:7]
    j = run(lib, lib.rate_tracks(picks, "INDIFFERENT"))

    run(lib, lib.undo_op(j.op_id))

    assert set(_liked(fake)[:2]) == set(picks)


def test_undone_change_names_its_undo_and_refuses_a_second_undo(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    j = run(lib, lib.remove_entries({pid: sets(fake, pid)[:2]}))
    u = run(lib, lib.undo_op(j.op_id))

    assert lib.store.op(j.op_id)["undoneBy"] == u.op_id
    with pytest.raises(OpError, match="already undone"):
        lib.undo_op(j.op_id)


def test_undo_of_undo_brings_the_change_back(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    j = run(lib, lib.remove_entries({pid: sets(fake, pid)[:2]}))
    after_remove = vids(fake, pid)
    u = run(lib, lib.undo_op(j.op_id))

    run(lib, lib.undo_op(u.op_id))

    assert vids(fake, pid) == after_remove


def test_undo_refused_once_its_snapshot_is_no_longer_kept(tmp_path):
    cfg = Config(home=tmp_path, demo=True)
    cfg.ensure()
    fake = FakeBackend(seed=3)
    lib = Library(fake, Store(cfg.db_file, snapshots_per_playlist=1), JobManager(), cfg)
    pid = owned_ids(fake)[0]
    first = run(lib, lib.remove_entries({pid: sets(fake, pid)[:1]}))
    run(lib, lib.remove_entries({pid: sets(fake, pid)[:1]}))

    assert lib.store.op(first.op_id)["undo"] is None
    with pytest.raises(OpError, match="no longer kept"):
        lib.undo_op(first.op_id)


def test_undo_refused_for_change_without_undo_data(env):
    lib, _ = env
    lib.create_playlist("Fresh one")
    entry = lib.store.history()[0]
    assert entry["kind"] == "create", entry

    with pytest.raises(OpError, match="cannot be undone"):
        lib.undo_op(entry["id"])


def test_undo_of_unknown_operation_raises_key_error(env):
    lib, _ = env
    with pytest.raises(KeyError):
        lib.undo_op(987654)


def add_song(fake, vid, title, artists="Zorvex Band", album="Glimmerfall"):
    """Adds a track to the fake catalog whose words appear in no generated track."""
    fake.catalog[vid] = Track(videoId=vid, title=title, artists=artists, album=album)


def cache_playlist_with(lib, fake, pid, video_ids):
    """Sets the playlist's entries to `video_ids`, with set ids `<pid>-<position>`, and caches it."""
    fake.playlists[pid]["entries"] = [(v, f"{pid}-{i}") for i, v in enumerate(video_ids)]
    lib.playlist(pid, refresh=True)


def plain_vids(fake, count):
    """Catalog videos that the find tests' queries never match."""
    picked = [v for v, t in fake.catalog.items() if "quartz" not in t.title.casefold()][:count]
    assert len(picked) == count, "fake catalog too small"
    return picked


def test_find_lists_song_once_with_place_in_each_playlist(env):
    lib, fake = env
    p1, p2 = owned_ids(fake)[:2]
    add_song(fake, "vq1", "Quartzline Anthem")
    cache_playlist_with(lib, fake, p1, plain_vids(fake, 1) + ["vq1"])
    cache_playlist_with(lib, fake, p2, ["vq1"])

    result = lib.find_in_cache("quartzline")

    assert result["songs"] == [{
        "songKey": song_key("Quartzline Anthem", "Zorvex Band"), "title": "Quartzline Anthem",
        "artists": "Zorvex Band", "album": "Glimmerfall",
        "places": [
            {"playlist": p1, "playlistTitle": fake.playlists[p1]["title"], "pos": 1, "setVideoId": f"{p1}-1",
             "videoId": "vq1"},
            {"playlist": p2, "playlistTitle": fake.playlists[p2]["title"], "pos": 0, "setVideoId": f"{p2}-0",
             "videoId": "vq1"},
        ]}]


def test_find_groups_versions_of_one_song_under_first_match(env):
    lib, fake = env
    pid = owned_ids(fake)[0]
    add_song(fake, "vq1", "Quartzline Anthem")
    add_song(fake, "vq1-video", "Quartzline Anthem (Official Video)", album="")
    cache_playlist_with(lib, fake, pid, ["vq1", "vq1-video"])

    songs = lib.find_in_cache("quartzline")["songs"]

    assert [s["title"] for s in songs] == ["Quartzline Anthem"]
    assert [p["videoId"] for p in songs[0]["places"]] == ["vq1", "vq1-video"]


def test_find_counts_uncached_playlists_as_unloaded_and_skips_them(env):
    lib, fake = env
    p1, p2 = owned_ids(fake)[:2]
    add_song(fake, "vq1", "Quartzline Anthem")
    cache_playlist_with(lib, fake, p1, ["vq1"])
    fake.playlists[p2]["entries"] = [("vq1", "uncached-0")]
    listed = len(lib.playlists())

    result = lib.find_in_cache("quartzline")

    assert result["unloaded"] == listed - 1
    assert [p["playlist"] for s in result["songs"] for p in s["places"]] == [p1]


@pytest.mark.parametrize("query", ["quartzline", "ZORVEX", "glimmer"])
def test_find_matches_title_artist_or_album_ignoring_case(env, query):
    lib, fake = env
    pid = owned_ids(fake)[0]
    add_song(fake, "vq1", "Quartzline Anthem")
    cache_playlist_with(lib, fake, pid, plain_vids(fake, 2) + ["vq1"])

    songs = lib.find_in_cache(query)["songs"]

    assert [(s["title"], [p["pos"] for p in s["places"]]) for s in songs] == [("Quartzline Anthem", [2])]


@pytest.mark.parametrize("query", ["", "q", "  q  "])
def test_find_with_query_under_two_characters_returns_nothing(env, query):
    lib, fake = env
    pid = owned_ids(fake)[0]
    add_song(fake, "vq1", "Quartzline Anthem")
    cache_playlist_with(lib, fake, pid, ["vq1"])

    assert lib.find_in_cache(query) == {"songs": [], "unloaded": 0}


def test_find_limit_caps_songs_but_keeps_every_place_of_listed_songs(env):
    lib, fake = env
    p1, p2 = owned_ids(fake)[:2]
    add_song(fake, "vq-ballad", "Quartzline Ballad")
    add_song(fake, "vq-anthem", "Quartzline Anthem")
    cache_playlist_with(lib, fake, p1, ["vq-ballad", "vq-anthem"])
    cache_playlist_with(lib, fake, p2, ["vq-anthem", "vq-ballad"])

    songs = lib.find_in_cache("quartzline", limit=1)["songs"]

    assert [(s["title"], [(p["playlist"], p["pos"]) for p in s["places"]]) for s in songs] == [
        ("Quartzline Ballad", [(p1, 0), (p2, 1)])]
