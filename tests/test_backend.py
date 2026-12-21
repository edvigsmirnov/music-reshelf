"""The real YTMBackend, with ytmusicapi's network layer replaced by canned responses
shaped like the ones ytmusicapi 1.12 returns."""

import json
import sys
import threading

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError
from ytmusicapi.exceptions import YTMusicServerError

from music_reshelf.backend import (AuthError, BackendError, BackendPool, YTMBackend, setup_browser_auth,
                                   track_from_ytm)

HEADERS = """accept: */*
accept-language: en-US,en;q=0.9
authorization: SAPISIDHASH 1700000000_abcdef0123456789
content-type: application/json
cookie: SID=abc; __Secure-3PAPISID=xyz123; HSID=foo
origin: https://music.youtube.com
user-agent: Mozilla/5.0
x-goog-authuser: 0
"""


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    # YTMusic() fetches a visitor id over the network when using browser auth
    monkeypatch.setattr("ytmusicapi.ytmusic.get_visitor_id", lambda *_: {"X-Goog-Visitor-Id": "test"})


@pytest.fixture()
def backend(tmp_path):
    auth = tmp_path / "browser.json"
    setup_browser_auth(auth, HEADERS)
    b = YTMBackend(auth, write_interval=0, read_interval=0, retries=3, add_batch=2)
    return b


def test_setup_browser_auth_writes_private_file(tmp_path):
    auth = tmp_path / "browser.json"
    setup_browser_auth(auth, HEADERS)
    data = json.loads(auth.read_text())
    assert "cookie" in {k.lower() for k in data}
    with pytest.raises(AuthError, match="Cookie"):
        setup_browser_auth(auth, "accept: */*\n")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files have no POSIX permission bits")
def test_setup_browser_auth_makes_file_readable_by_owner_only(tmp_path):
    auth = tmp_path / "browser.json"

    setup_browser_auth(auth, HEADERS)

    assert oct(auth.stat().st_mode)[-3:] == "600"
    with pytest.raises(AuthError, match="SAPISIDHASH"):
        setup_browser_auth(auth, HEADERS.replace("authorization: SAPISIDHASH 1700000000_abcdef0123456789\n", ""))


def test_missing_auth_file(tmp_path):
    with pytest.raises(AuthError):
        YTMBackend(tmp_path / "nope.json")


def signed_out_account_info():
    # the account menu YouTube sends to signed-out credentials has no account header
    raise KeyError("Unable to find 'header' using path ['actions', 0, 'openPopupAction']")


def test_whoami_without_account_info_is_signed_in_when_library_has_playlists(backend, monkeypatch):
    monkeypatch.setattr("music_reshelf.backend.time.sleep", lambda s: None)
    monkeypatch.setattr(backend.yt, "get_account_info", signed_out_account_info)
    monkeypatch.setattr(backend.yt, "get_library_playlists", lambda limit=25: [{"playlistId": "LM"}])

    assert backend.whoami() == "signed in"


def test_whoami_with_signed_out_credentials_is_auth_error(backend, monkeypatch):
    monkeypatch.setattr("music_reshelf.backend.time.sleep", lambda s: None)
    monkeypatch.setattr(backend.yt, "get_account_info", signed_out_account_info)
    monkeypatch.setattr(backend.yt, "get_library_playlists", lambda limit=25: [])

    with pytest.raises(AuthError, match="no signed-in account"):
        backend.whoami()


def test_track_normalisation():
    t = track_from_ytm({
        "videoId": "v1", "title": "Teardrop", "artists": [{"name": "Massive Attack", "id": "UC1"}],
        "album": {"name": "Mezzanine", "id": "MPRE1"}, "duration": "5:30", "isAvailable": False,
        "videoType": "MUSIC_VIDEO_TYPE_ATV", "setVideoId": "S1",
        "thumbnails": [{"url": "small", "width": 30}, {"url": "ok", "width": 60}, {"url": "big", "width": 544}],
    })
    assert (t.title, t.artists, t.album, t.duration, t.available, t.setVideoId, t.thumb) == \
           ("Teardrop", "Massive Attack", "Mezzanine", 330, False, "S1", "ok")
    assert track_from_ytm({"title": "deleted"}) is None
    assert track_from_ytm({"videoId": "v", "title": "x", "album": None, "artists": None}).album == ""


def test_track_pairs_each_artist_name_with_its_id_and_skips_nameless_artists():
    t = track_from_ytm({"videoId": "v", "title": "x", "artists": [
        {"name": "Kedr Livanskiy", "id": "UCk"}, {"name": "Flaty", "id": None}, {"id": "UCnameless"}]})

    assert (t.artists, t.artistNames, t.artistIds) == (
        "Kedr Livanskiy, Flaty", ["Kedr Livanskiy", "Flaty"], ["UCk", ""])


@pytest.mark.parametrize("item, status", [({"likeStatus": "LIKE"}, "LIKE"),
                                          ({"likeStatus": "INDIFFERENT"}, "INDIFFERENT"),
                                          ({}, ""), ({"likeStatus": None}, "")])
def test_track_like_status_is_read_from_entry_and_empty_when_missing(item, status):
    assert track_from_ytm({"videoId": "v", "title": "x", **item}).likeStatus == status


@pytest.mark.parametrize("rating, endpoint", [("LIKE", "like/like"), ("INDIFFERENT", "like/removelike")])
def test_rate_sends_video_to_like_endpoint_of_rating(backend, monkeypatch, rating, endpoint):
    sent = []
    monkeypatch.setattr(backend.yt, "_send_request", lambda ep, body, *a, **k: sent.append((ep, body)) or {})
    backend.rate("v1", rating)
    assert sent == [(endpoint, {"target": {"videoId": "v1"}})]


def test_rate_with_unknown_rating_is_an_error(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "_send_request", lambda *a, **k: {})
    with pytest.raises(BackendError, match="Invalid rating"):
        backend.rate("v1", "LOVE")


def test_get_playlist_owned_flags(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "get_playlist", lambda pid, limit=None: {
        "title": "Mine", "owned": True,
        "tracks": [{"videoId": "a", "title": "A", "setVideoId": "S1"},
                   {"videoId": "b", "title": "B", "setVideoId": "S2"}]})
    pl = backend.get_playlist("PL1")
    assert pl.owned and [t.setVideoId for t in pl.tracks] == ["S1", "S2"]
    assert not backend.get_playlist("LM").owned  # liked music is never edited


def test_owned_but_missing_set_ids_becomes_readonly(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "get_playlist", lambda pid, limit=None: {
        "title": "Odd", "owned": True, "tracks": [{"videoId": "a", "title": "A"}]})
    assert backend.get_playlist("PL1").owned is False


def test_add_batches_and_maps_set_ids(backend, monkeypatch):
    calls = []

    def add(pid, ids, duplicates=False):
        calls.append(list(ids))
        return {"status": "STATUS_SUCCEEDED",
                "playlistEditResults": [{"videoId": v, "setVideoId": "S" + v} for v in ids]}

    monkeypatch.setattr(backend.yt, "add_playlist_items", add)
    out = backend.add("PL1", ["a", "b", "c"])
    assert calls == [["a", "b"], ["c"]]
    assert out == [("a", "Sa"), ("b", "Sb"), ("c", "Sc")]


def test_add_rejection_is_an_error(backend, monkeypatch):
    # what YT Music returns when a duplicate is added with duplicates=False
    monkeypatch.setattr(backend.yt, "add_playlist_items",
                        lambda *a, **k: {"actions": [{"addToToastAction": {}}], "status": "STATUS_FAILED"})
    with pytest.raises(BackendError, match="rejected"):
        backend.add("PL1", ["a"])


def test_retry_on_server_error_then_success(backend, monkeypatch):
    n = {"i": 0}

    def flaky(pid, items):
        n["i"] += 1
        if n["i"] < 2:
            raise YTMusicServerError("Server returned HTTP 500: Internal Server Error.")
        return "STATUS_SUCCEEDED"

    monkeypatch.setattr(backend.yt, "remove_playlist_items", flaky)
    monkeypatch.setattr("music_reshelf.backend.time.sleep", lambda s: None)
    backend.remove("PL1", [("a", "S1")])
    assert n["i"] == 2


def test_write_is_not_repeated_when_connection_breaks_after_sending(backend, monkeypatch):
    playlist = []

    def add_then_drop_connection(pid, ids, duplicates=False):
        playlist.extend(ids)
        raise requests.exceptions.ConnectionError("Connection aborted: RemoteDisconnected")

    monkeypatch.setattr(backend.yt, "add_playlist_items", add_then_drop_connection)
    monkeypatch.setattr("music_reshelf.backend.time.sleep", lambda s: None)
    with pytest.raises(BackendError, match="may have applied it"):
        backend.add("PL1", ["a"], allow_duplicates=True)
    assert playlist == ["a"]


def test_write_is_retried_when_no_connection_was_made(backend, monkeypatch):
    n = {"i": 0}

    def refused_once(pid, items):
        n["i"] += 1
        if n["i"] < 2:
            refused = NewConnectionError(None, "Failed to establish a new connection: Connection refused")
            raise requests.exceptions.ConnectionError(MaxRetryError(None, "/browse/edit_playlist", refused))
        return "STATUS_SUCCEEDED"

    monkeypatch.setattr(backend.yt, "remove_playlist_items", refused_once)
    monkeypatch.setattr("music_reshelf.backend.time.sleep", lambda s: None)
    backend.remove("PL1", [("a", "S1")])
    assert n["i"] == 2


def test_auth_errors_are_not_retried(backend, monkeypatch):
    n = {"i": 0}

    def denied(*a, **k):
        n["i"] += 1
        raise YTMusicServerError("Server returned HTTP 401: Unauthorized.")

    monkeypatch.setattr(backend.yt, "_send_request", denied)
    with pytest.raises(AuthError):
        backend.move("PL1", [("S1", "S2")])
    assert n["i"] == 1


def test_unreachable_youtube_music_gives_plain_message(backend, monkeypatch):
    import requests

    def offline(*a, **k):
        raise requests.exceptions.ConnectionError(
            "HTTPSConnectionPool(host='music.youtube.com', port=443): Max retries exceeded with url: /browse?key=K")

    monkeypatch.setattr(backend.yt, "get_playlist", offline)
    monkeypatch.setattr("music_reshelf.backend.time.sleep", lambda s: None)
    with pytest.raises(BackendError) as raised:
        backend.get_playlist("PL1")
    assert str(raised.value) == "Can't reach YouTube Music (ConnectionError). Check your connection and try again."


def test_move_sends_every_move_in_order_in_one_request(backend, monkeypatch):
    requests = []

    def send(endpoint, body):
        requests.append((endpoint, body))
        return {"status": "STATUS_SUCCEEDED"}

    monkeypatch.setattr(backend.yt, "_send_request", send)
    backend.move("VLPL1", [("S5", None), ("S7", "S5"), ("S2", "S7")])

    assert requests == [("browse/edit_playlist", {"playlistId": "PL1", "actions": [
        {"action": "ACTION_MOVE_VIDEO_BEFORE", "setVideoId": "S5"},
        {"action": "ACTION_MOVE_VIDEO_BEFORE", "setVideoId": "S7", "movedSetVideoIdSuccessor": "S5"},
        {"action": "ACTION_MOVE_VIDEO_BEFORE", "setVideoId": "S2", "movedSetVideoIdSuccessor": "S7"},
    ]})]


def test_move_rejected_by_youtube_raises(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "_send_request", lambda endpoint, body: {"status": "STATUS_FAILED"})
    with pytest.raises(BackendError, match="Move rejected"):
        backend.move("PL1", [("S1", None)])


def test_library_list_dedup_and_counts(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "get_library_playlists", lambda limit=None: [
        {"playlistId": "LM", "title": "Liked Music"},
        {"playlistId": "PL1", "title": "Mine", "count": "1,234 songs"},
        {"playlistId": "PL1", "title": "Mine (dupe)"},
        {"title": "no id"},
    ])
    out = backend.list_playlists()
    assert [(p.id, p.count) for p in out] == [("LM", None), ("PL1", 1234)]


def test_artist_search_returns_name_and_channel_id(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "search", lambda q, filter=None, limit=None: [
        {"resultType": "artist", "artist": "Kedr Livanskiy", "browseId": "UCk",
         "thumbnails": [{"url": "t60", "width": 60}]},
        {"resultType": "artist", "artist": "No id"},
    ])
    assert backend.search("kedr", "artists") == [
        {"type": "artist", "browseId": "UCk", "name": "Kedr Livanskiy", "thumb": "t60"}]


def test_album_search_result_carries_artist_names_and_ids(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "search", lambda q, filter=None, limit=None: [
        {"resultType": "album", "title": "Ariadna", "browseId": "MPREb_a2", "type": "Album", "year": "2017",
         "artists": [{"name": "Kedr Livanskiy", "id": "UCk"}, {"name": "Flaty", "id": "UCf"}]}])

    [album] = backend.search("ariadna", "albums")

    assert (album["artists"], album["artistNames"], album["artistIds"]) == (
        "Kedr Livanskiy, Flaty", ["Kedr Livanskiy", "Flaty"], ["UCk", "UCf"])


def test_get_album_carries_album_artist_names_and_ids(backend, monkeypatch):
    monkeypatch.setattr(backend.yt, "get_album", lambda bid: {
        "title": "Ariadna", "type": "Album", "year": "2017", "artists": [{"name": "Kedr Livanskiy", "id": "UCk"}],
        "tracks": [{"videoId": "v1", "title": "Ariadna", "artists": [{"name": "Kedr Livanskiy", "id": "UCk"}]}]})

    album = backend.get_album("MPREb_a2")

    assert (album.artists, album.artistNames, album.artistIds) == ("Kedr Livanskiy", ["Kedr Livanskiy"], ["UCk"])
    assert [(t.artistNames, t.artistIds) for t in album.tracks] == [(["Kedr Livanskiy"], ["UCk"])]


def test_get_artist_reads_full_shelves_and_types_untyped_albums(backend, monkeypatch):
    # Shapes from ytmusicapi 1.12.4: a shelf with params shows only part of the list; album items have no type.
    monkeypatch.setattr(backend.yt, "get_artist", lambda cid: {
        "name": "Kedr Livanskiy", "thumbnails": [],
        "albums": {"browseId": "MPADalb", "results": [
            {"title": "Myrtus Myth", "browseId": "MPREb_a1", "year": "2025"},
            {"title": "Ariadna", "browseId": "MPREb_a2", "year": "2017"}]},
        "singles": {"browseId": "MPADsgl", "params": "P1", "results": [
            {"title": "Pretty Without You", "browseId": "MPREb_s1", "type": "EP", "year": "2026"}]},
    })
    full_reads = []

    def artist_albums(shelf_id, params, limit=100):
        full_reads.append((shelf_id, params, limit))
        return [{"title": "Pretty Without You", "browseId": "MPREb_s1", "type": "EP", "year": "2026"},
                {"title": "Oh No!", "browseId": "MPREb_s2", "type": "Single", "year": "2026"},
                {"title": "Myrtus Myth", "browseId": "MPREb_a1", "type": "Album", "year": "2025"}]

    monkeypatch.setattr(backend.yt, "get_artist_albums", artist_albums)
    artist = backend.get_artist("UCk")
    assert full_reads == [("MPADsgl", "P1", None)]
    assert (artist.browseId, artist.name) == ("UCk", "Kedr Livanskiy")
    assert [(r.browseId, r.title, r.releaseType, r.year) for r in artist.releases] == [
        ("MPREb_a1", "Myrtus Myth", "Album", "2025"),
        ("MPREb_a2", "Ariadna", "Album", "2017"),
        ("MPREb_s1", "Pretty Without You", "EP", "2026"),
        ("MPREb_s2", "Oh No!", "Single", "2026"),
    ]


def test_offline_at_startup_is_not_an_auth_error(tmp_path, monkeypatch):
    import requests
    auth = tmp_path / "browser.json"
    setup_browser_auth(auth, HEADERS)

    def offline(*_):
        raise requests.exceptions.ConnectionError("no route")

    monkeypatch.setattr("ytmusicapi.ytmusic.get_visitor_id", offline)
    with pytest.raises(BackendError) as ei:
        YTMBackend(auth)
    assert not isinstance(ei.value, AuthError) and "reach" in str(ei.value)


# --- "Copy as cURL" input -------------------------------------------------------

CURL_BASH = r"""curl 'https://music.youtube.com/youtubei/v1/browse?prettyPrint=false' \
  -H 'accept: */*' \
  -H 'authorization: SAPISIDHASH 1700000000_abc SAPISID1PHASH 1700000000_def' \
  -H 'content-type: application/json' \
  -b 'SID=abc; __Secure-3PAPISID=xyz123; HSID=foo' \
  -H 'origin: https://music.youtube.com' \
  -H 'x-goog-authuser: 0' \
  --data-raw $'{"context":{"client":{"hl":"en","q":"it\'s \\"quoted\\""}}}'"""

CURL_CMD = r"""curl ^"https://music.youtube.com/youtubei/v1/browse?prettyPrint=false^" ^
  -H ^"accept: */*^" ^
  -H ^"authorization: SAPISIDHASH 1700000000_abc^" ^
  -b ^"SID=abc; __Secure-3PAPISID=xyz123; PREF=f6=40000000^&tz=Europe.Berlin^" ^
  -H ^"x-goog-authuser: 0^" ^
  --data-raw ^"^{^\^"context^\^":1^}^\""""


@pytest.mark.parametrize("curl, cookie", [
    (CURL_BASH, "SID=abc; __Secure-3PAPISID=xyz123; HSID=foo"),
    (CURL_CMD, "SID=abc; __Secure-3PAPISID=xyz123; PREF=f6=40000000&tz=Europe.Berlin"),
])
def test_headers_from_curl(curl, cookie):
    from music_reshelf.backend import headers_from_curl
    raw = headers_from_curl(curl)
    hdr = dict(line.split(": ", 1) for line in raw.splitlines())
    assert hdr["authorization"].startswith("SAPISIDHASH 1700000000_abc")
    assert hdr["cookie"] == cookie
    assert hdr["x-goog-authuser"] == "0"


def test_setup_from_curl(tmp_path):
    auth = tmp_path / "browser.json"
    setup_browser_auth(auth, CURL_BASH)
    data = {k.lower(): v for k, v in json.loads(auth.read_text()).items()}
    assert data["authorization"].startswith("SAPISIDHASH") and "xyz123" in data["cookie"]
    YTMBackend(auth)  # loads as browser auth, not mistaken for OAuth


def test_copy_all_as_curl_picks_authorized_command():
    from music_reshelf.backend import headers_from_curl
    many = "curl 'https://music.youtube.com/sw.js' -H 'accept: */*' ;\n" + CURL_BASH
    assert "SAPISIDHASH" in headers_from_curl(many)


def test_every_request_carries_the_connection_timeout(tmp_path, monkeypatch):
    sent_timeouts = []

    def refuse(session, method, url, **kwargs):
        sent_timeouts.append(kwargs.get("timeout"))
        raise requests.exceptions.ConnectionError("offline in tests")

    monkeypatch.setattr(requests.Session, "request", refuse)
    auth = tmp_path / "browser.json"
    setup_browser_auth(auth, HEADERS)
    backend = YTMBackend(auth, read_interval=0, retries=1, timeout_seconds=7.5)

    with pytest.raises(BackendError):
        backend.get_album("MPREb_x")

    assert sent_timeouts == [7.5]


def test_pool_lends_each_connection_to_one_caller_at_a_time():
    pool = BackendPool(["first", "second"])
    third_borrowed = threading.Event()
    lent = []

    def borrow_third():
        with pool.borrow() as connection:
            lent.append(connection)
            third_borrowed.set()

    with pool.borrow() as a, pool.borrow() as b:
        # A daemon thread, so a pool that never gives the connection back fails this test instead of hanging pytest.
        waiter = threading.Thread(target=borrow_third, daemon=True)
        waiter.start()
        assert {a, b} == {"first", "second"}
        assert not third_borrowed.wait(0.2), "a third caller got a connection while both were lent"
    assert third_borrowed.wait(5)
    waiter.join(5)
    assert lent[0] in {"first", "second"}
