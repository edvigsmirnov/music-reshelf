"""Sign-in from a browser's cookie store, with the store itself (yt-dlp's reader and the browser folders) faked."""

import hashlib
import http.cookiejar
import json

import pytest
from ytmusicapi import YTMusic
from ytmusicapi.auth.types import AuthType

from music_reshelf import signin
from music_reshelf.backend import AuthError

FAR_FUTURE = 4_000_000_000


def cookie(name, value, domain=".youtube.com", expires=FAR_FUTURE):
    return http.cookiejar.Cookie(
        version=0, name=name, value=value, port=None, port_specified=False, domain=domain,
        domain_specified=True, domain_initial_dot=domain.startswith("."), path="/", path_specified=True,
        secure=True, expires=expires, discard=False, comment=None, comment_url=None, rest={})


SIGNED_IN = [cookie("SID", "sid1"), cookie("__Secure-3PAPISID", "papisid1"), cookie("HSID", "hsid1")]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    # YTMusic() fetches a visitor id over the network when using browser auth
    monkeypatch.setattr("ytmusicapi.ytmusic.get_visitor_id", lambda *_: {"X-Goog-Visitor-Id": "test"})


def fake_store(monkeypatch, cookies=(), error=None, messages=()):
    """Make the cookie reader return `cookies` (or raise `error`) after logging `messages`.

    Returns the list of profiles the reader is asked for, filled as it is called.
    """
    profiles_read = []

    def read(browser, profile, logger):
        profiles_read.append(profile)
        for m in messages:
            logger.info(m)
        if error is not None:
            raise error
        return list(cookies)
    monkeypatch.setattr(signin, "_read_store", read)
    return profiles_read


def test_youtube_cookie_keeps_unexpired_cookies_sent_to_music_youtube(monkeypatch):
    fake_store(monkeypatch, [
        cookie("SID", "sid1"),
        cookie("__Secure-3PAPISID", "papisid1"),
        cookie("PREF", "music-pref", domain="music.youtube.com"),
        cookie("NID", "google-only", domain=".google.com"),
        cookie("OLD", "expired", expires=1),
    ])

    assert signin.youtube_cookie("firefox") == "PREF=music-pref; SID=sid1; __Secure-3PAPISID=papisid1"


def test_youtube_cookie_prefers_host_cookie_over_domain_cookie_of_same_name(monkeypatch):
    fake_store(monkeypatch, [*SIGNED_IN, cookie("PREF", "domain-pref"),
                             cookie("PREF", "host-pref", domain="music.youtube.com")])

    assert "PREF=host-pref" in signin.youtube_cookie("firefox").split("; ")
    assert "PREF=domain-pref" not in signin.youtube_cookie("firefox").split("; ")


def test_sign_in_from_browser_writes_browser_auth_for_chosen_account(monkeypatch, tmp_path):
    fake_store(monkeypatch, SIGNED_IN)
    auth = tmp_path / "browser.json"

    signin.sign_in_from_browser(auth, "chrome", "Profile 1", authuser=1)

    data = {k.lower(): v for k, v in json.loads(auth.read_text()).items()}
    assert data["cookie"] == "SID=sid1; __Secure-3PAPISID=papisid1; HSID=hsid1"
    assert data["x-goog-authuser"] == "1"
    assert YTMusic(str(auth)).auth_type == AuthType.BROWSER


def test_headers_from_cookie_builds_sapisidhash_from_cookie(monkeypatch):
    monkeypatch.setattr("ytmusicapi.helpers.time.time", lambda: 1_700_000_000)
    expected_hash = hashlib.sha1(b"1700000000 papisid1 https://music.youtube.com").hexdigest()

    headers = signin.headers_from_cookie("SID=sid1; __Secure-3PAPISID=papisid1", authuser=2)

    assert headers.split("\n") == [
        "cookie: SID=sid1; __Secure-3PAPISID=papisid1",
        "x-goog-authuser: 2",
        "origin: https://music.youtube.com",
        f"authorization: SAPISIDHASH 1700000000_{expected_hash}",
    ]


def test_youtube_cookie_without_session_says_not_signed_in(monkeypatch):
    fake_store(monkeypatch, [cookie("PREF", "x"), cookie("VISITOR_INFO1_LIVE", "y")])

    with pytest.raises(AuthError, match="Firefox is not signed in to YouTube"):
        signin.youtube_cookie("firefox")


@pytest.mark.parametrize(("platform", "hint"), [
    ("win32", "Sign in with Firefox"),
    ("darwin", "Allow the Keychain prompt"),
    ("linux", "Unlock your keyring"),
])
def test_undecryptable_chromium_cookies_name_platform_way_forward(monkeypatch, platform, hint):
    monkeypatch.setattr(signin.sys, "platform", platform)
    fake_store(monkeypatch, [cookie("PREF", "x")],
               messages=["Extracted 1 cookies from chrome (40 could not be decrypted)"])

    with pytest.raises(AuthError, match="could not be decrypted") as err:
        signin.youtube_cookie("chrome")
    assert hint in str(err.value)


@pytest.mark.parametrize("garbage", ["", "\x07́", "ab;cd"])
def test_wrongly_decrypted_session_cookie_is_decrypt_error(monkeypatch, garbage):
    monkeypatch.setattr(signin.sys, "platform", "linux")
    fake_store(monkeypatch, [cookie("SID", ""), cookie("__Secure-3PAPISID", garbage), cookie("PREF", "x")],
               messages=[("failed to decrypt cookie (AES-CBC) because UTF-8 decoding failed. "
                          "Possibly the key is wrong?")])

    with pytest.raises(AuthError, match="Chrome's YouTube cookies could not be decrypted. Unlock your keyring"):
        signin.youtube_cookie("chrome")


def test_youtube_cookie_leaves_out_cookies_with_invalid_values(monkeypatch):
    fake_store(monkeypatch, [*SIGNED_IN, cookie("SIDCC", ""), cookie("PREF", "fé")])

    assert signin.youtube_cookie("firefox") == "SID=sid1; __Secure-3PAPISID=papisid1; HSID=hsid1"


def test_missing_cookie_store_is_auth_error_naming_browser(monkeypatch):
    fake_store(monkeypatch, error=FileNotFoundError("could not find chrome cookies database"))

    with pytest.raises(AuthError, match="No Chrome cookies found for this profile"):
        signin.youtube_cookie("chrome", "Default")


def test_reader_failure_is_auth_error_with_cause(monkeypatch):
    monkeypatch.setattr(signin.sys, "platform", "linux")
    fake_store(monkeypatch, error=RuntimeError("secretstorage: keyring is locked"))

    with pytest.raises(AuthError, match=r"Could not read Edge's cookies \(secretstorage: keyring is locked\)"):
        signin.youtube_cookie("edge")


def test_unknown_browser_is_rejected():
    with pytest.raises(AuthError, match="Unknown browser: netscape"):
        signin.youtube_cookie("netscape")


def test_negative_account_number_is_rejected(monkeypatch, tmp_path):
    fake_store(monkeypatch, SIGNED_IN)
    auth = tmp_path / "browser.json"

    with pytest.raises(AuthError, match="0 or more"):
        signin.sign_in_from_browser(auth, "firefox", authuser=-1)
    assert not auth.exists()


@pytest.fixture()
def browser_folders(monkeypatch, tmp_path):
    """Firefox with one profile, Chrome with two named profiles (one folder missing), Opera; no Edge."""
    firefox = tmp_path / "firefox"
    (firefox / "ab12.default-release").mkdir(parents=True)
    (firefox / "ab12.default-release" / "cookies.sqlite").write_bytes(b"")
    (firefox / "cd34.empty").mkdir()  # no cookies.sqlite: not offered
    chrome = tmp_path / "chrome"
    (chrome / "Default").mkdir(parents=True)
    (chrome / "Profile 1").mkdir()
    (chrome / "Local State").write_text(json.dumps({"profile": {"info_cache": {
        "Default": {"name": "Work"}, "Profile 1": {"name": "Music"}, "Profile 9": {"name": "Deleted"}}}}))
    (tmp_path / "opera").mkdir()
    dirs = {"firefox": [firefox], "chrome": [chrome], "opera": [tmp_path / "opera"],
            "edge": [tmp_path / "edge"], "brave": [], "chromium": [], "vivaldi": []}
    monkeypatch.setattr(signin, "_browser_dirs", lambda browser: dirs.get(browser, []))
    return {"firefox": firefox, "chrome": chrome}


def test_list_browsers_offers_installed_browsers_with_their_profiles(monkeypatch, browser_folders):
    monkeypatch.setattr(signin.sys, "platform", "linux")

    assert signin.list_browsers() == [
        {"id": "firefox", "label": "Firefox", "note": "",
         "profiles": [{"id": str(browser_folders["firefox"] / "ab12.default-release"), "name": "default-release"}]},
        {"id": "chrome", "label": "Chrome", "note": "",
         "profiles": [{"id": "Default", "name": "Work"}, {"id": "Profile 1", "name": "Music"}]},
        {"id": "opera", "label": "Opera", "note": "", "profiles": []},
    ]


def test_list_browsers_warns_about_chrome_on_windows(monkeypatch, browser_folders):
    monkeypatch.setattr(signin.sys, "platform", "win32")

    notes = {b["id"]: b["note"] for b in signin.list_browsers()}

    assert notes["firefox"] == ""
    assert notes["chrome"] == "Chrome on Windows does not let other programs read its cookies; this may fail."


def test_list_browsers_offers_safari_only_on_macos(monkeypatch, browser_folders):
    monkeypatch.setattr(signin.sys, "platform", "darwin")

    assert [b["id"] for b in signin.list_browsers()] == ["firefox", "chrome", "opera", "safari"]


@pytest.fixture()
def snap_chromium(monkeypatch, tmp_path):
    """A Linux home whose only browser is the Chromium snap, with one profile named "Me"."""
    monkeypatch.setattr(signin.sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))   # Path.home() on Windows reads this, not HOME
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    root = tmp_path / "snap/chromium/common/chromium"
    (root / "Default").mkdir(parents=True)
    (root / "Local State").write_text(json.dumps({"profile": {"info_cache": {"Default": {"name": "Me"}}}}))
    return root


def test_list_browsers_finds_chromium_snap_profiles(snap_chromium):
    assert signin.list_browsers() == [
        {"id": "chromium", "label": "Chromium", "note": "", "profiles": [{"id": "Default", "name": "Me"}]}]


@pytest.mark.parametrize(("profile", "expected_folder"), [("Default", "Default"), (None, "")])
def test_youtube_cookie_reads_chromium_snap_profile_by_path(monkeypatch, snap_chromium, profile, expected_folder):
    profiles_read = fake_store(monkeypatch, SIGNED_IN)

    signin.youtube_cookie("chromium", profile)

    # an empty folder name leaves the path at the snap's profile root
    assert profiles_read == [str(snap_chromium / expected_folder)]


def test_youtube_cookie_passes_profile_name_when_chromium_is_not_a_snap(monkeypatch, snap_chromium, tmp_path):
    (tmp_path / ".config/chromium/Default").mkdir(parents=True)
    profiles_read = fake_store(monkeypatch, SIGNED_IN)

    signin.youtube_cookie("chromium", "Default")

    assert profiles_read == ["Default"]
