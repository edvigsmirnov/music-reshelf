import random

import pytest

from music_reshelf.planning import (apply_moves, insert_block, norm_title, plan_moves, reconcile_target, release_year,
                           song_key, sorted_ids, year_sorted_ids)


@pytest.mark.parametrize("n", [0, 1, 2, 3, 5, 10, 50, 300])
def test_plan_moves_random_permutations(n):
    rng = random.Random(n)
    for _ in range(60):
        cur = [f"s{i}" for i in range(n)]
        tgt = cur[:]
        rng.shuffle(tgt)
        rng.shuffle(cur)
        moves = plan_moves(cur, tgt)
        assert apply_moves(cur, moves) == tgt
        # only a first move may go to the end, and only for the item that ends last
        ends_last = tgt[-1] if tgt else None
        assert [m for m in moves if m[1] is None] in ([], [(ends_last, None)])
        assert all(succ in tgt for _, succ in moves[1:])
        assert len(moves) <= max(0, n - 1)


def test_plan_moves_is_minimal_for_single_displacement():
    cur = list("abcdefgh")
    tgt = list("abcdgefh")  # g moved two slots up
    assert plan_moves(cur, tgt) == [("g", "e")]
    assert plan_moves(cur, cur) == []


def test_plan_moves_one_item_to_the_bottom_is_one_move_to_the_end():
    cur = [f"s{i}" for i in range(93)]
    tgt = cur[1:] + cur[:1]
    assert plan_moves(cur, tgt) == [("s0", None)]


def test_plan_moves_block_to_the_end_moves_its_last_item_to_the_end_then_the_rest_before_it():
    cur = list("abcdefg")
    tgt = list("adefgbc")
    assert plan_moves(cur, tgt) == [("c", None), ("b", "c")]


def test_apply_moves_without_successor_appends():
    assert apply_moves(list("abc"), [("a", None), ("b", "a")]) == list("cba")


def test_plan_moves_rejects_mismatch():
    with pytest.raises(ValueError):
        plan_moves(["a", "b"], ["a", "c"])
    with pytest.raises(ValueError):
        plan_moves(["a", "a"], ["a", "a"])


def test_reconcile_target_handles_external_changes():
    current = ["a", "b", "c", "x"]           # x was added on the phone, d was removed
    desired = ["c", "d", "a", "b"]
    assert reconcile_target(current, desired) == ["c", "a", "b", "x"]


def test_insert_block():
    order = list("abcdef")
    assert insert_block(order, ["x", "y"], "c") == list("abxycdef")
    assert insert_block(order, ["x"], None) == list("abcdefx")
    assert insert_block(order, ["x"], None, top=True) == list("xabcdef")
    assert insert_block(order, ["e", "b"], "a") == list("ebacdf")  # existing ids are moved
    assert insert_block(order, ["x"], "zzz") == list("abcdefx")    # unknown anchor -> end


@pytest.mark.parametrize("a,b", [
    ("Karma Police", "Karma Police (Official Video)"),
    ("Karma Police", "Karma Police - Remastered 2011"),
    ("Karma Police", "KARMA POLICE [HD]"),
    ("Get Lucky", "Get Lucky (feat. Pharrell Williams)"),
    ("Get Lucky", "Get Lucky ft. Pharrell"),
    ("Without Me", "Without Me (with Halsey)"),
    ("Pyat Minut", "Pyat' Minut"),
    ("Jóga", "Joga (Official Music Video)"),
])
def test_norm_title_same(a, b):
    assert norm_title(a) == norm_title(b)


@pytest.mark.parametrize("a,b", [
    ("Creep", "Creep (Live)"),
    ("Creep", "Creep (Acoustic)"),
    ("One More Time", "One More Time (Remix)"),
    ("Childhood", "Child"),
    ("Stay", "Stay With Me"),
    ("Dancing", "Dancing with Myself"),
])
def test_norm_title_different(a, b):
    assert norm_title(a) != norm_title(b)


def test_song_key_artist_variants():
    assert song_key("Du hast", "Rammstein - Topic") == song_key("Du Hast (Official Video)", "Rammstein")
    assert song_key("Get Lucky", "Daft Punk, Pharrell Williams") == song_key("Get Lucky", "Daft Punk")


def test_sorted_ids_natural_and_stable():
    tr = [
        {"setVideoId": "1", "title": "Track 10", "artists": "B", "album": "x", "duration": 3},
        {"setVideoId": "2", "title": "track 2", "artists": "a", "album": "y", "duration": 1},
        {"setVideoId": "3", "title": "Ärger", "artists": "b", "album": "x", "duration": 2},
    ]
    assert sorted_ids(tr, "title") == ["3", "2", "1"]  # accents folded, natural numbers
    assert sorted_ids(tr, "artist") == ["2", "3", "1"]  # same artist b/B -> album -> title
    assert sorted_ids(tr, "duration", descending=True) == ["1", "3", "2"]
    assert sorted_ids(tr, "reverse") == ["3", "2", "1"]


def _entry(set_id: str, video_id: str, album: str, album_id: str) -> dict:
    return {"setVideoId": set_id, "videoId": video_id, "album": album, "albumId": album_id}


DISCOGRAPHY = {
    "A2001": {"year": "2001", "releaseType": "Album", "videoIds": ["a1", "a2", "a3"]},
    "S2001": {"year": "2001", "releaseType": "Single", "videoIds": ["s1"]},
    "E2001": {"year": "2001", "releaseType": "EP", "videoIds": ["e1"]},
    "A1998": {"year": "1998", "releaseType": "Album", "videoIds": ["b1", "b2"]},
}


def test_year_sort_orders_years_then_albums_eps_singles_then_album_track_order():
    tracks = [
        _entry("1", "s1", "Zebra", "S2001"),
        _entry("2", "a3", "Middle", "A2001"),
        _entry("3", "e1", "Apple", "E2001"),
        _entry("4", "b2", "Late", "A1998"),
        _entry("5", "a1", "Middle", "A2001"),
        _entry("6", "b1", "Late", "A1998"),
    ]
    assert year_sorted_ids(tracks, DISCOGRAPHY) == ["6", "4", "5", "2", "3", "1"]


def test_year_sort_descending_flips_years_but_keeps_type_and_track_order():
    tracks = [
        _entry("1", "b1", "Late", "A1998"),
        _entry("2", "s1", "Zebra", "S2001"),
        _entry("3", "a2", "Middle", "A2001"),
        _entry("4", "a1", "Middle", "A2001"),
    ]
    assert year_sorted_ids(tracks, DISCOGRAPHY, descending=True) == ["4", "3", "2", "1"]


def test_year_sort_puts_unknown_album_or_year_last_in_current_order():
    albums = DISCOGRAPHY | {"NOYEAR": {"year": "", "releaseType": "Album", "videoIds": ["n1"]}}
    tracks = [
        _entry("1", "v1", "", ""),
        _entry("2", "n1", "No year", "NOYEAR"),
        _entry("3", "a1", "Middle", "A2001"),
        _entry("4", "x1", "Not looked up", "MISSING"),
    ]
    assert year_sorted_ids(tracks, albums) == ["3", "1", "2", "4"]


def test_year_sort_puts_track_missing_from_album_list_after_album_tracks():
    tracks = [_entry("1", "other-version", "Middle", "A2001"), _entry("2", "a3", "Middle", "A2001")]
    assert year_sorted_ids(tracks, DISCOGRAPHY) == ["2", "1"]


@pytest.mark.parametrize("text, year", [("2001", 2001), ("Released 1998-05", 1998), ("", None), ("n/a", None)])
def test_release_year_reads_first_four_digit_year(text, year):
    assert release_year(text) == year
