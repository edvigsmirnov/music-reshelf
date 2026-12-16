import http.client
import io
import json
import threading
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

from music_reshelf import __main__ as entry
from music_reshelf import server as server_module
from music_reshelf.config import Config
from music_reshelf.server import create_app, create_server
from music_reshelf.updates import PYPI_URL, UpdateCheck, fetch_latest_version, upgrade_command

DAY = 24 * 3600
NOW = 1_800_000_000.0


def write_state(path, checked_at, latest):
    path.write_text(json.dumps({"checked_at": checked_at, "latest": latest}), encoding="utf-8")


def answers(version):
    calls = []

    def fetch():
        calls.append(version)
        return version

    fetch.calls = calls
    return fetch


def fails_with(error):
    def fetch():
        raise error

    return fetch


def pypi_answer(body: bytes):
    """A fake urlopen that answers with `body` and records the requested URL."""
    asked = []

    def urlopen(request, timeout):
        asked.append(request.full_url)
        return io.BytesIO(body)

    urlopen.asked = asked
    return urlopen


def test_fetch_latest_version_reads_info_version_from_pypi(monkeypatch):
    urlopen = pypi_answer(json.dumps({"info": {"version": "1.4.2"}}).encode())
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    assert fetch_latest_version() == "1.4.2"
    assert urlopen.asked == [PYPI_URL]


@pytest.mark.parametrize("body", [b'{"info": {}}', b'["1.0"]', b"<html>not json</html>"],
                         ids=["no-version", "not-an-object", "not-json"])
def test_fetch_latest_version_with_odd_answer_raises_value_error(monkeypatch, body):
    monkeypatch.setattr(urllib.request, "urlopen", pypi_answer(body))

    with pytest.raises(ValueError):
        fetch_latest_version()


def test_fetch_latest_version_with_cut_off_answer_raises_os_error(monkeypatch):
    def urlopen(request, timeout):
        raise http.client.IncompleteRead(b'{"info": {"vers', 985)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(OSError, match="broken answer from PyPI"):
        fetch_latest_version()


def test_fetch_latest_version_when_project_missing_raises_os_error(monkeypatch):
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(OSError):
        fetch_latest_version()


@pytest.mark.parametrize("latest, current, expected", [
    ("1.0.0", "0.9.0", "1.0.0"),
    ("0.10.0", "0.9.0", "0.10.0"),
    ("1.0.0", "1.0.0", None),
    ("0.8.0", "0.9.0", None),
    ("1.0.0rc1", "1.0.0", None),
    ("not-a-version", "0.9.0", None),
], ids=["newer", "newer-by-number-not-text", "same", "older", "pre-release-of-current", "unparsable"])
def test_check_if_due_keeps_latest_and_names_it_only_when_newer(tmp_path, latest, current, expected):
    check = UpdateCheck(tmp_path / "update-check.json", current=current, fetch=answers(latest), now=lambda: NOW)

    check.check_if_due()

    assert check.newer_version() == expected


@pytest.mark.parametrize("error", [
    urllib.error.HTTPError(PYPI_URL, 404, "Not Found", {}, None),
    urllib.error.URLError("no network"),
    ValueError("no version in the PyPI answer"),
], ids=["404", "network-error", "odd-answer"])
def test_failed_check_keeps_release_known_before(tmp_path, error):
    state = tmp_path / "update-check.json"
    write_state(state, NOW - 2 * DAY, "1.1.0")
    check = UpdateCheck(state, current="1.0.0", fetch=fails_with(error), now=lambda: NOW)

    check.check_if_due()

    assert check.newer_version() == "1.1.0"


def test_failed_check_waits_a_day_before_asking_again(tmp_path):
    state = tmp_path / "update-check.json"
    offline = fails_with(urllib.error.URLError("offline"))
    UpdateCheck(state, current="1.0.0", fetch=offline, now=lambda: NOW).check_if_due()
    fetch = answers("2.0.0")

    UpdateCheck(state, current="1.0.0", fetch=fetch, now=lambda: NOW + DAY - 1).check_if_due()

    assert fetch.calls == []


@pytest.mark.parametrize("seconds_since_check, asks", [(DAY - 1, False), (DAY, True)],
                         ids=["checked-today", "a-day-ago"])
def test_check_if_due_asks_pypi_once_a_day(tmp_path, seconds_since_check, asks):
    state = tmp_path / "update-check.json"
    write_state(state, NOW - seconds_since_check, "1.0.0")
    fetch = answers("2.0.0")
    check = UpdateCheck(state, current="1.0.0", fetch=fetch, now=lambda: NOW)

    check.check_if_due()

    assert fetch.calls == (["2.0.0"] if asks else [])
    assert check.newer_version() == ("2.0.0" if asks else None)


@pytest.mark.parametrize("content", ["{broken", '["1.0"]', '{"checked_at": "today", "latest": 2}'],
                         ids=["not-json", "not-an-object", "wrong-types"])
def test_check_if_due_with_damaged_state_file_asks_again(tmp_path, content):
    state = tmp_path / "update-check.json"
    state.write_text(content, encoding="utf-8")
    check = UpdateCheck(state, current="1.0.0", fetch=answers("1.2.0"), now=lambda: NOW)

    check.check_if_due()

    assert check.newer_version() == "1.2.0"


def test_check_if_due_when_state_cannot_be_saved_keeps_running(tmp_path):
    check = UpdateCheck(tmp_path / "missing-folder" / "update-check.json", current="1.0.0",
                        fetch=answers("1.2.0"), now=lambda: NOW)

    check.check_if_due()

    assert check.newer_version() is None


@pytest.mark.parametrize("prefix, command", [
    ("/home/u/.local/share/pipx/venvs/music-reshelf", "pipx upgrade music-reshelf"),
    (r"C:\Users\u\pipx\venvs\music-reshelf", "pipx upgrade music-reshelf"),
    ("/home/u/.local/share/uv/tools/music-reshelf", "uv tool upgrade music-reshelf"),
    (r"C:\Users\u\AppData\Roaming\uv\tools\music-reshelf", "uv tool upgrade music-reshelf"),
    ("/usr", "pip install --upgrade music-reshelf"),
], ids=["pipx", "pipx-windows", "uv", "uv-windows", "other"])
def test_upgrade_command_matches_install_kind(prefix, command):
    assert upgrade_command(prefix) == command


def status_of(app):
    client = TestClient(app)
    return client.get("/api/status", headers={"X-Reshelf-Token": app.state.reshelf.token}).json()


def test_status_names_newer_release_and_upgrade_command(tmp_path):
    state = tmp_path / "update-check.json"
    write_state(state, NOW, "99.0")
    check = UpdateCheck(state, fetch=fails_with(AssertionError("no fetch in this test")), now=lambda: NOW)

    status = status_of(create_app(Config(home=tmp_path / "home", demo=True), update_check=check))

    assert status["update"] == {"version": "99.0", "command": upgrade_command()}


def test_status_without_newer_release_has_no_update(tmp_path):
    state = tmp_path / "update-check.json"
    write_state(state, NOW, "0.0.1")
    check = UpdateCheck(state, current="1.0.0", now=lambda: NOW)

    status = status_of(create_app(Config(home=tmp_path / "home", demo=True), update_check=check))

    assert status["update"] is None


def test_status_without_update_checks_ignores_saved_newer_release(tmp_path):
    cfg = Config(home=tmp_path, demo=True)
    write_state(cfg.update_file, NOW, "99.0")

    status = status_of(create_app(cfg))

    assert status["update"] is None


@pytest.mark.parametrize("check_updates", [True, False])
def test_status_reports_whether_update_checks_run(tmp_path, check_updates):
    status = status_of(create_app(Config(home=tmp_path, demo=True, check_updates=check_updates)))

    assert status["updateCheck"] is check_updates


def test_server_with_update_checks_asks_pypi_in_background(tmp_path, monkeypatch):
    asked = threading.Event()

    def urlopen(request, timeout):
        asked.url = request.full_url
        asked.set()
        raise urllib.error.URLError("offline in tests")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    create_server(Config(home=tmp_path, demo=True, port=0, check_updates=True))

    assert asked.wait(5), "the server never asked PyPI"
    assert asked.url == PYPI_URL


@pytest.mark.parametrize("flags, checks", [
    ([], True),
    (["--no-update-check"], False),
    (["--demo"], False),
], ids=["default", "no-update-check", "demo"])
def test_command_turns_update_checks_on_unless_demo_or_flag(tmp_path, monkeypatch, flags, checks):
    started = []

    class NoServer:
        def run(self):
            pass

    def fake_create_server(cfg):
        started.append(cfg)
        return NoServer()

    monkeypatch.setattr(server_module, "create_server", fake_create_server)
    monkeypatch.setattr(entry, "port_holder", lambda host, port: "none")

    entry.main(["--no-browser", "--home", str(tmp_path), *flags])

    assert len(started) == 1, "main did not start a server"
    assert started[0].check_updates is checks
