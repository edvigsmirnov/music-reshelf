import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from music_reshelf.config import Config
from music_reshelf.server import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(Config(home=tmp_path, demo=True))
    c = TestClient(app)
    c.token = app.state.reshelf.token
    return c


def api(c, method, url, **kw):
    return c.request(method, url, headers={"X-Reshelf-Token": c.token}, **kw)


def wait(c, job):
    for _ in range(500):
        j = api(c, "GET", f"/api/jobs/{job['id']}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.02)
    raise TimeoutError


def test_token_and_host_guards(client):
    assert client.get("/api/status").status_code == 403
    assert client.get("/api/status", headers={"X-Reshelf-Token": "nope"}).status_code == 403
    assert client.get("/api/status", headers={"X-Reshelf-Token": client.token, "Host": "evil.com"}).status_code == 403
    r = client.get("/")
    assert r.status_code == 200 and client.token in r.text
    assert api(client, "GET", "/api/status").json()["authed"] is True


def test_album_lookup_gives_years_of_found_albums_and_errors_of_the_rest(client):
    r = api(client, "POST", "/api/albums/lookup", json={"ids": ["MPREb_ep00", "MPREb_missing"]})
    ep = api(client, "GET", "/api/albums/MPREb_ep00").json()

    assert r.status_code == 200
    assert r.json() == {"years": {"MPREb_ep00": ep["year"]}, "failed": {"MPREb_missing": "404 album"}}


def test_browse_and_edit_flow(client):
    pls = api(client, "GET", "/api/playlists").json()
    owned = [p for p in pls if p["id"] != "LM" and "Someone" not in p["title"]]
    pid = owned[0]["id"]
    pl = api(client, "GET", f"/api/playlists/{pid}").json()
    assert pl["owned"] and pl["tracks"]
    first = pl["tracks"][0]["setVideoId"]
    last = pl["tracks"][-1]["setVideoId"]
    j = wait(client, api(client, "POST", "/api/ops/move", json={
        "source": pid, "setVideoIds": [last], "target": pid,
        "position": {"type": "before", "before": first}}).json())
    assert j["status"] == "done", j
    assert pid in j["touched"]
    pl2 = api(client, "GET", f"/api/playlists/{pid}").json()
    assert pl2["tracks"][0]["setVideoId"] == last

    res = api(client, "GET", "/api/search", params={"q": "radiohead", "kind": "albums"}).json()
    alb = api(client, "GET", f"/api/albums/{res[0]['browseId']}").json()
    j = wait(client, api(client, "POST", "/api/ops/add", json={
        "target": pid, "videoIds": [t["videoId"] for t in alb["tracks"]],
        "position": {"type": "top"}, "label": alb["title"]}).json())
    assert j["status"] == "done", j

    snaps = api(client, "GET", "/api/snapshots", params={"playlist": pid}).json()
    assert len(snaps) >= 2
    j = wait(client, api(client, "POST", f"/api/snapshots/{snaps[-1]['id']}/restore").json())
    assert j["status"] == "done", j


def test_artist_discography_flow(client):
    artists = api(client, "GET", "/api/search", params={"q": "portishead", "kind": "artists"}).json()
    assert [a["name"] for a in artists] == ["Portishead"]

    artist = api(client, "GET", f"/api/artists/{artists[0]['browseId']}").json()
    ep = next(r for r in artist["releases"] if r["releaseType"] == "EP")
    album = api(client, "GET", f"/api/albums/{ep['browseId']}").json()

    assert ep["title"] == "Dummy Sessions"
    assert (album["title"], album["releaseType"], len(album["tracks"])) == ("Dummy Sessions", "EP", 4)
    assert all(t["songKey"].startswith("portishead|") for t in album["tracks"])


def test_unlike_through_api_marks_track_and_reports_liked_music_touched(client):
    liked = api(client, "GET", "/api/playlists/LM").json()["tracks"]
    assert liked and liked[0]["likeStatus"] == "LIKE"
    vid = liked[0]["videoId"]

    j = wait(client, api(client, "POST", "/api/ops/rate", json={"videoIds": [vid], "rating": "INDIFFERENT"}).json())

    assert j["status"] == "done", j
    assert "LM" in j["touched"]
    assert vid not in [t["videoId"] for t in api(client, "GET", "/api/playlists/LM").json()["tracks"]]


def test_find_endpoint_returns_songs_of_opened_playlist_and_unloaded_count(client):
    listed = api(client, "GET", "/api/playlists").json()
    liked = api(client, "GET", "/api/playlists/LM").json()["tracks"]
    assert liked, "demo Liked Music is empty"
    title = liked[0]["title"]

    result = api(client, "GET", "/api/find", params={"q": title}).json()

    assert result["unloaded"] == len(listed) - 1
    song = next(s for s in result["songs"] if s["songKey"] == liked[0]["songKey"])
    assert {"playlist": "LM", "pos": 0, "videoId": liked[0]["videoId"]}.items() <= song["places"][0].items()


def test_dupes_and_backup(client):
    j = wait(client, api(client, "POST", "/api/dupes/scan", json={"scope": "within"}).json())
    assert j["status"] == "done" and j["result"]["groups"]
    j = wait(client, api(client, "POST", "/api/backup").json())
    assert j["status"] == "done"
    name = j["result"]["file"]
    assert client.get("/api/backups/download", params={"name": name, "token": "x"}).status_code == 403
    r = client.get("/api/backups/download", params={"name": name, "token": client.token})
    assert r.status_code == 200 and r.json()["playlists"]
    r = client.get("/api/backups/download", params={"name": "../cache.db", "token": client.token})
    assert r.status_code == 404


def test_errors_are_readable(client):
    r = api(client, "POST", "/api/ops/sort", json={"playlist": "LM", "key": "bogus"})
    assert r.status_code == 400 and "unknown sort key" in r.json()["error"]
    j = wait(client, api(client, "POST", "/api/ops/sort", json={"playlist": "LM", "key": "title"}).json())
    assert j["status"] == "failed" and "not editable" in j["error"]


def test_undo_endpoint_reverses_remove_and_history_names_the_undo(client):
    pls = api(client, "GET", "/api/playlists").json()
    pid = next(p["id"] for p in pls if p["id"] != "LM" and "Someone" not in p["title"])
    before = [t["videoId"] for t in api(client, "GET", f"/api/playlists/{pid}").json()["tracks"]]
    first = api(client, "GET", f"/api/playlists/{pid}").json()["tracks"][0]["setVideoId"]
    j = wait(client, api(client, "POST", "/api/ops/remove", json={"items": {pid: [first]}}).json())
    assert j["status"] == "done" and j["snapshots"][0]["playlist"] == pid, j

    u = wait(client, api(client, "POST", f"/api/history/{j['opId']}/undo").json())

    assert u["status"] == "done", u
    after = [t["videoId"] for t in api(client, "GET", f"/api/playlists/{pid}").json()["tracks"]]
    assert after == before
    entry = next(e for e in api(client, "GET", "/api/history").json() if e["id"] == j["opId"])
    assert entry["undoneBy"] == u["opId"]
    assert api(client, "POST", f"/api/history/{j['opId']}/undo").status_code == 400


def test_undo_endpoint_answers_404_for_unknown_operation(client):
    assert api(client, "POST", "/api/history/987654/undo").status_code == 404


SIGNED_IN_COOKIES = [("SID", "sid1"), ("__Secure-3PAPISID", "papisid1")]


@pytest.fixture()
def signed_out(tmp_path, monkeypatch):
    """A real (non-demo) app with no credentials. YouTube is faked: the account name follows the account index,
    and accounts listed in `unauthorized` answer 401."""
    import http.cookiejar

    from ytmusicapi import YTMusic
    from ytmusicapi.exceptions import YTMusicServerError

    from music_reshelf import signin

    unauthorized: set[str] = set()

    def account_info(yt):
        index = yt._auth_headers["x-goog-authuser"]
        if index in unauthorized:
            raise YTMusicServerError("Server returned HTTP 401: Unauthorized.")
        return {"accountName": f"Account {index}"}

    def library_playlists(yt, limit=25):  # whoami's fallback when account info fails
        account_info(yt)
        return []

    def no_network(*_, **__):
        raise AssertionError("test tried to reach YouTube")

    def read_store(browser, profile, logger):
        return [http.cookiejar.Cookie(0, name, value, None, False, ".youtube.com", True, True, "/", True, True,
                                      4_000_000_000, False, None, None, {}) for name, value in SIGNED_IN_COOKIES]

    monkeypatch.setattr("ytmusicapi.ytmusic.get_visitor_id", lambda *_: {"X-Goog-Visitor-Id": "test"})
    monkeypatch.setattr(YTMusic, "_send_request", no_network)
    monkeypatch.setattr(YTMusic, "get_account_info", account_info)
    monkeypatch.setattr(YTMusic, "get_library_playlists", library_playlists)
    monkeypatch.setattr(signin, "_read_store", read_store)
    app = create_app(Config(home=tmp_path))
    c = TestClient(app)
    c.token = app.state.reshelf.token
    c.unauthorized = unauthorized
    return c


def test_status_names_helper_folder_with_id_fixing_manifest(signed_out):
    status = api(signed_out, "GET", "/api/status").json()

    manifest = json.loads((Path(status["helper"]) / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "Music ReShelf helper"
    assert manifest["key"].startswith("MIIBIjAN")


def test_sign_in_from_browser_connects_and_reports_account(signed_out):
    assert api(signed_out, "GET", "/api/status").json()["authed"] is False

    r = api(signed_out, "POST", "/api/auth/browser", json={"browser": "firefox", "profile": None, "authuser": 0})

    assert r.status_code == 200
    assert (r.json()["authed"], r.json()["account"]) == (True, "Account 0")
    assert api(signed_out, "GET", "/api/status").json()["account"] == "Account 0"


def test_switching_to_another_account_index_reports_that_account(signed_out):
    api(signed_out, "POST", "/api/auth/browser", json={"browser": "firefox"})

    r = api(signed_out, "POST", "/api/auth/browser", json={"browser": "firefox", "authuser": 1})

    assert r.json()["account"] == "Account 1"


def test_failed_account_switch_keeps_previous_sign_in(signed_out):
    api(signed_out, "POST", "/api/auth/browser", json={"browser": "firefox", "authuser": 0})
    signed_out.unauthorized.add("2")

    r = api(signed_out, "POST", "/api/auth/browser", json={"browser": "firefox", "authuser": 2})

    assert r.status_code == 401
    assert "rejected the credentials" in r.json()["error"]
    status = api(signed_out, "GET", "/api/status").json()
    assert (status["authed"], status["account"]) == (True, "Account 0")


def test_rejected_first_sign_in_leaves_no_credentials(signed_out, tmp_path):
    signed_out.unauthorized.add("0")

    r = api(signed_out, "POST", "/api/auth/browser", json={"browser": "firefox"})

    assert (r.status_code, r.json()["error"]) == (401, "YouTube Music rejected the credentials - sign in again")
    assert not (tmp_path / "browser.json").exists()
    status = api(signed_out, "GET", "/api/status").json()
    assert (status["authed"], status["error"]) == (False, "")


def test_browser_sign_in_error_names_cause_and_stays_signed_out(signed_out):
    r = api(signed_out, "POST", "/api/auth/browser", json={"browser": "netscape"})

    assert r.status_code == 401
    assert r.json()["error"] == "Unknown browser: netscape"
    assert api(signed_out, "GET", "/api/status").json()["authed"] is False


def test_browser_list_endpoint_returns_installed_browsers(signed_out, monkeypatch):
    from music_reshelf import signin
    found = [{"id": "firefox", "label": "Firefox", "profiles": [], "note": ""}]
    monkeypatch.setattr(signin, "list_browsers", lambda: found)

    assert api(signed_out, "GET", "/api/auth/browsers").json() == found


@pytest.mark.parametrize("url", ["/api/auth/browser", "/api/auth/cookie"])
def test_sign_in_is_refused_in_demo_mode(client, url):
    r = api(client, "POST", url, json={"browser": "firefox", "cookie": "SID=sid1; __Secure-3PAPISID=papisid1"})

    assert (r.status_code, r.json()["error"]) == (400, "Demo mode - no sign-in needed")


def test_cookie_sign_in_connects_chosen_account_and_stores_cookie(signed_out, tmp_path):
    r = api(signed_out, "POST", "/api/auth/cookie",
            json={"cookie": "SID=sid1; __Secure-3PAPISID=papisid1", "authuser": 1})

    assert (r.status_code, r.json()["authed"], r.json()["account"]) == (200, True, "Account 1")
    stored = {k.lower(): v for k, v in json.loads((tmp_path / "browser.json").read_text()).items()}
    assert stored["cookie"] == "SID=sid1; __Secure-3PAPISID=papisid1"


@pytest.mark.parametrize(("cookie", "error"), [
    ("SID=sid1; __Secure-3PAPISID=papisid1\nx-goog-authuser: 5", "The YouTube cookie is malformed - sign in again"),
    ("SID=sid1; __Secure-3PAPISID=", "The YouTube cookie is malformed - sign in again"),
    ("SID", "The YouTube cookie is malformed - sign in again"),
    ("", "The YouTube cookie is malformed - sign in again"),
    ("SID=sid1; HSID=hsid1", "The cookie has no __Secure-3PAPISID value - sign in to YouTube Music first."),
])
def test_cookie_sign_in_rejects_malformed_or_signed_out_cookie(signed_out, tmp_path, cookie, error):
    r = api(signed_out, "POST", "/api/auth/cookie", json={"cookie": cookie})

    assert (r.status_code, r.json()["error"]) == (401, error)
    assert not (tmp_path / "browser.json").exists()
    assert api(signed_out, "GET", "/api/status").json()["authed"] is False


def read_store_without_session(browser, profile, logger):
    import http.cookiejar
    return [http.cookiejar.Cookie(0, "PREF", "x", None, False, ".youtube.com", True, True, "/", True, True,
                                  4_000_000_000, False, None, None, {})]


def read_store_missing(browser, profile, logger):
    raise FileNotFoundError("could not find firefox cookies database")


def read_store_locked(browser, profile, logger):
    raise RuntimeError("secretstorage: keyring is locked")


@pytest.mark.parametrize(("read_store", "url", "body", "expected"), [
    (read_store_without_session, "/api/auth/browser", {"browser": "firefox"},
     (True, "Firefox is not signed in to YouTube. Open YouTube Music in Firefox, sign in, then try again.")),
    (read_store_missing, "/api/auth/browser", {"browser": "firefox"},
     (True, "No Firefox cookies found. Open YouTube Music in Firefox once, then try again.")),
    (None, "/api/auth/cookie", {"cookie": "SID=sid1; HSID=hsid1"},
     (True, "The cookie has no __Secure-3PAPISID value - sign in to YouTube Music first.")),
    (read_store_locked, "/api/auth/browser", {"browser": "firefox"},
     (False, "Could not read Firefox's cookies (secretstorage: keyring is locked). Try another browser, "
             "or use \"Other ways to sign in\".")),
    (None, "/api/auth/browser", {"browser": "netscape"}, (False, "Unknown browser: netscape")),
    (None, "/api/auth/cookie", {"cookie": "SID"}, (False, "The YouTube cookie is malformed - sign in again")),
])
def test_sign_in_error_marks_only_a_browser_without_youtube_sign_in_as_signed_out(
        signed_out, monkeypatch, read_store, url, body, expected):
    from music_reshelf import signin
    if read_store is not None:
        monkeypatch.setattr(signin, "_read_store", read_store)

    r = api(signed_out, "POST", url, json=body)

    assert r.status_code == 401
    assert (r.json()["signedOut"], r.json()["error"]) == expected


def test_cookie_sign_in_needs_page_token(signed_out):
    r = signed_out.post("/api/auth/cookie", json={"cookie": "SID=sid1; __Secure-3PAPISID=papisid1"})

    assert (r.status_code, r.json()["error"]) == (403, "bad token")
