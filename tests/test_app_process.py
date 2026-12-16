import http.server
import socket
import threading
import time

import httpx
import pytest

from music_reshelf import __main__ as entry
from music_reshelf.config import Config
from music_reshelf.jobs import JobManager
from music_reshelf.server import create_server


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def running(tmp_path):
    """A demo server on a free port, run as `music-reshelf` runs it; stopped after the test."""
    cfg = Config(home=tmp_path / "home", demo=True, port=free_port())
    server = create_server(cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        assert time.time() < deadline, "server did not start"
        time.sleep(0.01)
    yield cfg, server, thread
    server.should_exit = True
    thread.join(5)


@pytest.fixture()
def opened_urls(monkeypatch):
    urls = []
    monkeypatch.setattr(entry.webbrowser, "open", urls.append)
    return urls


def quit_request(cfg, token):
    return httpx.post(f"http://127.0.0.1:{cfg.port}/api/quit", headers={"X-Reshelf-Token": token}, timeout=15)


def test_quit_with_token_answers_then_stops_server(running):
    cfg, server, thread = running

    r = quit_request(cfg, server.config.app.state.reshelf.token)

    assert r.status_code == 200
    assert r.json() == {"ok": True, "cancelled": 0}
    thread.join(5)
    assert not thread.is_alive()


def test_quit_without_token_is_refused_and_server_keeps_running(running):
    cfg, _, thread = running

    r = quit_request(cfg, "wrong")

    assert r.status_code == 403
    assert httpx.get(f"http://127.0.0.1:{cfg.port}/", timeout=5).status_code == 200
    assert thread.is_alive()


def test_second_start_on_running_port_opens_running_instance(running, opened_urls, tmp_path):
    cfg, _, thread = running

    entry.main(["--demo", "--port", str(cfg.port), "--home", str(tmp_path / "second")])

    assert opened_urls == [f"http://127.0.0.1:{cfg.port}/"]
    assert thread.is_alive()


def test_start_on_port_held_by_other_program_exits_naming_port_option(opened_urls, tmp_path):
    other = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    port = other.server_address[1]
    try:
        with pytest.raises(SystemExit) as stop:
            entry.main(["--demo", "--port", str(port), "--home", str(tmp_path / "home")])
    finally:
        other.shutdown()
        other.server_close()

    assert str(stop.value) == f"Port {port} is used by another program. Start Music ReShelf on a free one with --port."
    assert opened_urls == []


def test_port_holder_of_closed_port_is_none():
    port = free_port()

    assert entry.port_holder("127.0.0.1", port) == "none"


def test_port_holder_of_program_answering_without_http_is_other():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        def greet_like_ssh():
            for _ in range(2):  # the open check, then the page request
                conn, _ = listener.accept()
                with conn:
                    conn.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")

        threading.Thread(target=greet_like_ssh, daemon=True).start()

        assert entry.port_holder("127.0.0.1", listener.getsockname()[1]) == "other"


def test_cancel_active_stops_running_and_queued_jobs():
    jobs = JobManager()
    started = threading.Event()

    def until_cancelled(job):
        started.set()
        while True:
            job.check()
            time.sleep(0.01)

    running = jobs.submit("test", "runs until cancelled", until_cancelled)
    queued = jobs.submit("test", "waits behind it", lambda job: "never runs")
    assert started.wait(5)

    cancelled = jobs.cancel_active(wait_seconds=5)

    assert cancelled == 2
    assert jobs.get(running.id).status == "cancelled"
    assert jobs.get(queued.id).status == "cancelled"
