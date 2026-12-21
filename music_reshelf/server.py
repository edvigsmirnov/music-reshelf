"""FastAPI app. Binds to localhost only.

Local-only does not mean safe from the browser: any website you visit can send
requests to http://127.0.0.1:8765. So every /api call must carry a per-run random
token (injected into the served page, unreadable cross-origin; the custom header
also forces a CORS preflight that we never approve), and the Host header must be
localhost (blocks DNS-rebinding).
"""

from __future__ import annotations

import logging
import secrets
import subprocess
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, signin
from .backend import AuthError, BackendError, BackendPool, YTMBackend, setup_browser_auth
from .config import Config
from .jobs import JobManager
from .launcher import helper_folder
from .service import Library, OpError
from .store import Store
from .updates import UpdateCheck, upgrade_command

if TYPE_CHECKING:
    import uvicorn

log = logging.getLogger("music_reshelf.server")
STATIC = Path(__file__).parent / "static"


class State:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.token = secrets.token_urlsafe(24)
        self.jobs = JobManager()
        self.store = Store(cfg.db_file, cfg.snapshots_per_playlist)
        self.lib: Library | None = None
        self.account = ""
        self.auth_error = ""
        self.stop_server: Callable[[], None] | None = None  # set by create_server
        self.update_check: UpdateCheck | None = None  # set by create_app
        self.connect()

    def connect(self) -> None:
        cfg = self.cfg
        try:
            if cfg.demo:
                from .fake import FakeBackend
                backend: Any = FakeBackend(latency=0.03)
                interactive = BackendPool([backend] * cfg.interactive_connections)
                background = BackendPool([backend] * cfg.background_connections)
            else:
                def connection() -> YTMBackend:
                    return YTMBackend(cfg.auth_file, write_interval=cfg.write_interval_s,
                                      read_interval=cfg.read_interval_s, retries=cfg.retries,
                                      add_batch=cfg.add_batch, remove_batch=cfg.remove_batch,
                                      move_batch=cfg.move_batch, read_lag_seconds=cfg.read_lag_s,
                                      timeout_seconds=cfg.request_timeout_s)
                backend = connection()
                interactive = BackendPool([connection() for _ in range(cfg.interactive_connections)])
                background = BackendPool([connection() for _ in range(cfg.background_connections)])
            self.account = backend.whoami()
            self.lib = Library(backend, self.store, self.jobs, cfg, interactive=interactive, background=background)
            self.auth_error = ""
        except (AuthError, BackendError) as e:
            self.lib = None
            self.auth_error = str(e)


def create_app(cfg: Config, update_check: UpdateCheck | None = None) -> FastAPI:
    """The Music ReShelf app. `/api/status` names a newer release from `update_check`; when None and
    `cfg.check_updates` is set, one kept in `cfg.update_file` is used (`create_server` runs its daily check)."""
    cfg.ensure()
    st = State(cfg)
    if update_check is None and cfg.check_updates:
        update_check = UpdateCheck(cfg.update_file)
    st.update_check = update_check
    app = FastAPI(title="Music ReShelf", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.reshelf = st
    allowed_hosts = {f"127.0.0.1:{cfg.port}", f"localhost:{cfg.port}", "127.0.0.1", "localhost", "testserver"}

    @app.middleware("http")
    async def guard(request: Request, call_next):  # type: ignore[no-untyped-def]
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"error": "bad host"}, status_code=403)
        if request.url.path.startswith("/api/") and request.url.path != "/api/backups/download":
            if not secrets.compare_digest(request.headers.get("x-reshelf-token", ""), st.token):
                return JSONResponse({"error": "bad token"}, status_code=403)
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.exception_handler(OpError)
    async def op_err(_: Request, e: OpError) -> JSONResponse:
        return JSONResponse({"error": str(e)}, status_code=400)

    @app.exception_handler(AuthError)
    async def auth_err(request: Request, e: AuthError) -> JSONResponse:
        if not request.url.path.startswith("/api/auth"):  # a failed sign-in attempt keeps the stored sign-in state
            st.auth_error = str(e)
        signed_out = isinstance(e, signin.SignedOutError)
        return JSONResponse({"error": str(e), "auth": True, "signedOut": signed_out}, status_code=401)

    @app.exception_handler(BackendError)
    async def be_err(_: Request, e: BackendError) -> JSONResponse:
        return JSONResponse({"error": str(e)}, status_code=502)

    def lib() -> Library:
        if st.lib is None:
            raise HTTPException(401, st.auth_error or "Not signed in")
        return st.lib

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = html.replace("__RESHELF_TOKEN__", st.token).replace("__RESHELF_VERSION__", __version__)
        return HTMLResponse(html, headers={
            "Content-Security-Policy": "default-src 'self'; img-src 'self' https: data:; "
                                       "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                       "connect-src 'self'; frame-ancestors 'none'"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        if st.lib is None and (cfg.demo or cfg.auth_file.exists()):
            st.connect()  # e.g. we were offline at startup
        newer = st.update_check.newer_version() if st.update_check else None
        return {"authed": st.lib is not None, "account": st.account, "error": st.auth_error,
                "demo": cfg.demo, "version": __version__, "home": str(cfg.home), "helper": str(helper_folder(cfg.home)),
                "update": {"version": newer, "command": upgrade_command()} if newer else None,
                "updateCheck": st.update_check is not None}

    def replace_credentials(write: Callable[[], None]) -> dict[str, Any]:
        """Run `write` (which rewrites browser.json) and connect with the result. When that fails, the previous
        credentials are put back and reconnected, so a failed account switch keeps the working sign-in; with none
        before, the rejected file is removed."""
        if cfg.demo:
            raise OpError("Demo mode - no sign-in needed")
        previous = cfg.auth_file.read_bytes() if cfg.auth_file.exists() else None
        try:
            write()
            st.connect()
            if st.lib is None:
                raise AuthError(st.auth_error or "Sign-in failed")
        except AuthError as e:
            if previous is not None:
                cfg.auth_file.write_bytes(previous)
                st.connect()
            else:
                cfg.auth_file.unlink(missing_ok=True)
                st.auth_error = ""  # shown to the caller below; signed out again, as before
            raise
        return status()

    @app.post("/api/auth")
    def auth(headers_raw: str = Body(..., embed=True)) -> dict[str, Any]:
        return replace_credentials(lambda: setup_browser_auth(cfg.auth_file, headers_raw))

    @app.get("/api/auth/browsers")
    def auth_browsers() -> list[dict[str, Any]]:
        return signin.list_browsers()

    @app.post("/api/auth/browser")
    def auth_browser(browser: str = Body(...), profile: str | None = Body(None),
                     authuser: int = Body(0)) -> dict[str, Any]:
        return replace_credentials(
            lambda: signin.sign_in_from_browser(cfg.auth_file, browser, profile, authuser))

    @app.post("/api/auth/cookie")
    def auth_cookie(cookie: str = Body(...), authuser: int = Body(0)) -> dict[str, Any]:
        return replace_credentials(lambda: signin.sign_in_with_cookie(cfg.auth_file, cookie, authuser))

    @app.get("/api/playlists")
    def playlists(refresh: bool = False) -> list[dict[str, Any]]:
        return lib().playlists(refresh)

    @app.get("/api/playlists/{pid}")
    def playlist(pid: str, refresh: bool = False) -> dict[str, Any]:
        return lib().playlist(pid, refresh)

    @app.post("/api/playlists")
    def create(title: str = Body(...), description: str = Body(""), privacy: str = Body("PRIVATE")) -> dict:
        if privacy not in ("PRIVATE", "UNLISTED", "PUBLIC"):
            raise OpError("bad privacy value")
        return {"id": lib().create_playlist(title, description, privacy)}

    @app.get("/api/search")
    def search(q: str, kind: str = "songs") -> list[dict[str, Any]]:
        if not q.strip():
            return []
        return lib().search(q.strip(), kind)

    @app.get("/api/albums/{browse_id}")
    def album(browse_id: str, refresh: bool = False) -> dict[str, Any]:
        return lib().album(browse_id, refresh)

    @app.post("/api/albums/lookup")
    def albums_lookup(ids: list[str] = Body(..., embed=True)) -> dict[str, Any]:
        return lib().lookup_albums(ids)

    @app.get("/api/artists/{channel_id}")
    def artist(channel_id: str, refresh: bool = False) -> dict[str, Any]:
        return lib().artist(channel_id, refresh)

    @app.get("/api/find")
    def find(q: str) -> dict[str, Any]:
        return lib().find_in_cache(q)

    def _job(j: Any) -> dict[str, Any]:
        return j.public()

    @app.post("/api/ops/add")
    def op_add(target: str = Body(...), videoIds: list[str] = Body(...), position: dict = Body(None),
               allowDuplicates: bool = Body(False), label: str = Body("")) -> dict:
        return _job(lib().add_tracks(target, videoIds, position, allowDuplicates, label))

    @app.post("/api/ops/copy")
    def op_copy(source: str = Body(...), refs: list[str] = Body(...), target: str = Body(...),
                position: dict = Body(None), allowDuplicates: bool = Body(False)) -> dict:
        return _job(lib().copy_entries(source, refs, target, position, allowDuplicates))

    @app.post("/api/ops/move")
    def op_move(source: str = Body(...), setVideoIds: list[str] = Body(...), target: str = Body(...),
                position: dict = Body(None), allowDuplicates: bool = Body(False)) -> dict:
        return _job(lib().move_entries(source, setVideoIds, target, position, allowDuplicates))

    @app.post("/api/ops/remove")
    def op_remove(items: dict[str, list[str]] = Body(..., embed=True), label: str = Body("")) -> dict:
        items = {k: v for k, v in items.items() if v}
        if not items:
            raise OpError("Nothing selected")
        return _job(lib().remove_entries(items, label))

    @app.post("/api/ops/rate")
    def op_rate(videoIds: list[str] = Body(...), rating: str = Body(...)) -> dict:
        return _job(lib().rate_tracks(videoIds, rating))

    @app.post("/api/ops/sort")
    def op_sort(playlist: str = Body(...), key: str = Body(...), descending: bool = Body(False)) -> dict:
        if key not in ("title", "artist", "album", "duration", "year", "reverse", "shuffle"):
            raise OpError("unknown sort key")
        return _job(lib().sort_playlist(playlist, key, descending))

    @app.post("/api/dupes/scan")
    def dupes(playlists: list[str] | None = Body(None), scope: str = Body("within"),
              fuzzy: bool = Body(True), refresh: bool = Body(False)) -> dict:
        return _job(lib().scan_duplicates(playlists, scope, fuzzy, 0 if refresh else 3600))

    @app.post("/api/backup")
    def backup() -> dict:
        return _job(lib().backup())

    @app.get("/api/backups/download")
    def backup_download(name: str, token: str) -> FileResponse:
        if not secrets.compare_digest(token, st.token):
            raise HTTPException(403)
        path = (cfg.backup_dir / name).resolve()
        if path.parent != cfg.backup_dir.resolve() or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, filename=name, media_type="application/json")

    @app.get("/api/snapshots")
    def snapshots(playlist: str | None = None) -> list[dict[str, Any]]:
        return st.store.snapshots(playlist)

    @app.post("/api/snapshots/{sid}/restore")
    def restore(sid: int) -> dict:
        try:
            return _job(lib().restore_snapshot(sid))
        except KeyError:
            raise HTTPException(404, "snapshot not found") from None

    @app.get("/api/jobs")
    def jobs() -> list[dict[str, Any]]:
        return [j.public() for j in st.jobs.all()]

    @app.get("/api/jobs/{jid}")
    def job(jid: int) -> dict[str, Any]:
        j = st.jobs.get(jid)
        if not j:
            raise HTTPException(404)
        return j.public() | {"result": j.result if j.status == "done" else None}

    @app.post("/api/jobs/{jid}/cancel")
    def cancel(jid: int) -> dict[str, bool]:
        return {"ok": st.jobs.cancel(jid)}

    @app.post("/api/shortcut")
    def add_app_shortcut() -> dict[str, str]:
        from .shortcut import add_shortcut, start_arguments

        try:
            return {"path": str(add_shortcut(start_arguments(cfg)))}
        except (OSError, subprocess.CalledProcessError) as e:
            raise OpError(f"Could not add Music ReShelf to the app menu: {e}") from e

    @app.post("/api/quit")
    def quit_app() -> dict[str, Any]:
        if st.stop_server is None:
            raise HTTPException(409, "This app does not run as a server and cannot quit")
        cancelled = st.jobs.cancel_active(wait_seconds=10)
        st.stop_server()  # the server finishes this response, then exits
        return {"ok": True, "cancelled": cancelled}

    @app.get("/api/history")
    def history() -> list[dict[str, Any]]:
        return st.store.history()

    @app.post("/api/history/{op_id}/undo")
    def undo(op_id: int) -> dict:
        try:
            return _job(lib().undo_op(op_id))
        except KeyError:
            raise HTTPException(404, "operation not found") from None

    return app


def create_server(cfg: Config) -> uvicorn.Server:
    """The app in a `uvicorn.Server` on `cfg.host`:`cfg.port`; `POST /api/quit` makes its `run()` return. With
    `cfg.check_updates`, a daemon thread asks PyPI for a newer release once a day."""
    import uvicorn

    app = create_app(cfg)
    # log_config=None: uvicorn logs through the app's handlers (and log file) and never asks a missing console for
    # colours, which fails under Windows pythonw.
    server = uvicorn.Server(uvicorn.Config(app, host=cfg.host, port=cfg.port, log_level="warning", log_config=None))
    st: State = app.state.reshelf
    st.stop_server = lambda: setattr(server, "should_exit", True)
    if st.update_check is not None:
        threading.Thread(target=st.update_check.keep_checking, name="update-check", daemon=True).start()
    return server
