import time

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
