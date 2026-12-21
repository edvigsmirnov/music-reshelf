# Music ReShelf

Local web app for editing YouTube Music playlists: FastAPI backend over ytmusicapi, vanilla JS front end with no build
step. Features, edit safety rules and file layout are in [README.md](README.md). Python module `music_reshelf`,
distribution and command `music-reshelf`. Git repository on `main`, remote `origin` is
`github.com/edvigsmirnov/music-reshelf`; the local folder is named `ytmo`. MIT license.

## Run and install

- The `music-reshelf` command is a pipx install of the release from PyPI, so it runs released code, not this folder.
  To run the source, start `~/.local/share/pipx/venvs/music-reshelf/bin/python -m music_reshelf` with
  `PYTHONPATH=<repository>` (`.claude/launch.json` does);
  front-end changes then show on a browser reload, Python changes need a restart.
- The user's own instance runs on port 8765 against their real account, with data in `~/.music-reshelf`
  (`browser.json` credentials, `cache.db`). Never send edit requests to it and never touch `browser.json`. Read-only
  API calls are fine for diagnosis: GET the page, take the token from `window.RESHELF = { token: "..." }`, send it as
  the `X-Reshelf-Token` header. Jobs and their logs live only in that process's memory (`GET /api/jobs`); `oplog` in
  `cache.db` records only finished operations.
- A start without `--home` or `MUSIC_RESHELF_HOME` renames an old `~/.ytmo` to `~/.music-reshelf`
  (`move_legacy_home` in `config.py`); the front end moves `ytmo.*` localStorage keys to `reshelf.*`.
- Demo mode (`music-reshelf --demo`) runs against `music_reshelf/fake.py`, an in-memory library; its cache is
  `demo.db` in the data directory. `.claude/launch.json` is git-ignored (machine paths); locally it defines
  `music-reshelf-demo`: source code, port 8766, data directory in a session scratchpad. Use it with `preview_start` to
  verify changes like a user. When another session holds 8766, `preview_start` rewrites `--port` to a free port.
- A start on a port where Music ReShelf already answers opens the browser there and exits (`port_holder` in
  `__main__.py`). The server runs as `create_server` in `server.py`; `POST /api/quit` (the app's Quit) cancels
  running jobs, waits up to 10 s for them, then stops it.
- `shortcut.py` writes the app-menu entry (`--add-shortcut`, `POST /api/shortcut`): Linux into
  `$XDG_DATA_HOME/applications`, macOS into `~/Applications`, Windows through PowerShell (untested on this machine).
  Any check that makes one sets `XDG_DATA_HOME` to a scratch folder (the `music-reshelf-demo` preview config does),
  never the user's real app menu; a launch check also sets `BROWSER=/bin/true` and a scratch `--home` and `--port`.
- `updates.py` asks PyPI for the latest release once a day (`<home>/update-check.json`) in a thread `create_server`
  starts when `Config.check_updates` is set; only the command sets it (off in demo mode and with
  `--no-update-check`), so tests never reach the network. Tests pass their own `UpdateCheck` to `create_app`. To
  see the notice in the demo app, call `showUpdate({version: "99.0", command: "pipx upgrade music-reshelf"})` in
  the page after opening the ⋯ menu: opening it refetches `/api/status`, which hides an injected notice.
- `launcher.py` handles a start from the PyApp installer: `PYAPP` holds the launcher's path (built with
  `PYAPP_PASS_LOCATION=1`; "1" or empty means no launcher). Under it the log always goes to the file, the helper
  is copied to `<home>/helper`, the first start adds the app-menu entry (`<home>/launcher-setup.json`), a start
  from another launcher file or install folder rewrites it only while it exists, the menu entry runs the
  launcher and `upgrade_command` is `"<launcher>" self update`. Tests set `PYAPP` to a scratch file.
- Confirm questions are the app's own dialog (`askConfirm` in `app.js`, over any open dialog); in the browser pane
  answer them by clicking `#confirm-bg [data-answer=yes]` or `[data-answer=no]`.
- Job cards (`#dock`) and toasts (`#toasts`) move into the open panel's footer, so they never cover its ＋ buttons,
  and back to `body` while the panel is closed or a dialog shows (`placeNotices` in `app.js`). A new way of showing
  or hiding a dialog calls `placeNotices`, as `openModal`, `closeModal` and `askConfirm` do. While a job runs, the
  page asks before it is left, which blocks a headless browser's next navigation: probes wait for jobs to end.

## Release

- The version lives only in `music_reshelf/__init__.py` (`__version__`; `pyproject.toml` reads it). The PyPI name
  is `music-reshelf`.
- A published GitHub Release `v<version>` runs `.github/workflows/release.yml`: tag check against `__version__`,
  `test.yml` with `skip-macos` (pytest on Linux and Windows with Python 3.10 and 3.14, then
  `tools/smoke_start.py` against the installed wheel), build, upload to PyPI by trusted publishing, helper zip and
  installers attached to the release. macOS runners queue for minutes to hours, so macOS gets tested only by
  `test.yml` on pushes to `main` and pull requests (pytest on Python 3.14, wheel start) and, in a release, by the
  aarch64 installer's smoke step. Tag pushes start no `Tests` run. PyPI's trusted publisher entry names owner `edvigsmirnov`, repository `music-reshelf`, workflow
  `release.yml` and environment `pypi`; renaming the workflow file or the environment breaks publishing until that
  entry changes. The first upload needs that entry created as a pending publisher on pypi.org by the user.
- Installers: `tools/build_launcher.py` builds a PyApp launcher with the wheel embedded (PyApp source pinned by
  version and SHA-256); the release workflow and local checks both use it, `cargo` takes about a minute here. The
  Linux one is built on `ubuntu-22.04`, since the launcher needs the build machine's glibc version. Run a local
  build with scratch `XDG_DATA_HOME` and `XDG_CACHE_HOME` (PyApp installs Python and the app under them),
  `BROWSER=/bin/true`, scratch `--home` and `--port`; `tools/smoke_start.py --launcher --command <file>` checks
  it in demo mode.
- Local packaging check: `uv build --out-dir <scratch>`, `uvx twine check --strict <scratch>/*`, then
  `UV_TOOL_DIR=<scratch> UV_TOOL_BIN_DIR=<scratch>/bin uv tool install <wheel>` and
  `PATH=<scratch>/bin:$PATH python3 -I tools/smoke_start.py --version <version>`. `uvx --from actionlint-py
  --with shellcheck-py actionlint .github/workflows/*.yml` lints the workflows.

## Tests

- pytest is not in the pipx venv. Use a separate venv: `python3 -m venv <dir> && <dir>/bin/pip install -e ".[dev]"`,
  then `<dir>/bin/python -m pytest -q -p no:cacheprovider tests` (about 6 s).
- Tests run against `FakeBackend(seed=3)`. Its catalog and library come from one seeded `random.Random`: adding or
  removing an `rng` call in `fake.py` changes every fixture playlist and can break unrelated tests.
- The front end has no tests; verify it in the demo app.
- README screenshots (`docs/images/playlist.png`, `discography.png`, `sign-in.png`) come from
  `tools/readme_screenshots.mjs` (usage in its header) against the demo app and a signed-out app with a scratch
  `HOME`, in the Chromium snap with a profile under `~/snap/chromium/common/`.
  The browser pane saves screenshots only scaled down. Keep the PNGs lossless: 256-colour quantizing greys out
  the green ✓ marks. README images use absolute raw.githubusercontent.com URLs, so they show on GitHub and PyPI
  only after a push.

## Code facts and pitfalls

- Every edit goes through `Library` in `service.py`: fresh read, snapshot, paced writes, read back and verify. New
  operations follow the same pattern and run as jobs on the single worker in `jobs.py`.
- `Library` holds three sets of YouTube connections, built in `State.connect` (`server.py`), sized in `Config`:
  `backend`, the one edit connection, so writes apply in order; `interactive` (3), for reads the user waits for
  (search, artist, album, opening a playlist); `background` (4), for release-year lookups (`lookup_albums`, served by
  `POST /api/albums/lookup`). One `YTMBackend` runs one request at a time (its lock in `_call`), so a slow read
  holds only its own connection. Background lookups: 4 connections read about 5 times as many albums per second as
  1; 8 added little. Every request times out after 10 s (`request_timeout_s`); `_call` retries reads, and a write
  that was sent fails instead, since a repeat could apply it twice.
- Parallel reads of one playlist can end out of order: `_fresh` keeps a read only when it started after the cached
  copy's read (`_cached_read_number`), else returns the cached copy. Reads are ordered by a counter, not a clock:
  Windows' monotonic clock moves in steps of about 15.6 ms, so reads in one step would tie.
- A job's first read reuses the previous job's verify read of the same playlist when that job ended `done` and the
  read is under `verified_read_reuse_seconds` (1 s, monotonic clock) old (`_start_read`): each queued edit after the
  first costs one full read instead of two. Any read on the edit connection drops the kept read.
- The page shows an edit before its job runs: `S.edits` in `app.js` (`startEdit`, `withEdits`, `editMark`) lays
  each sent edit over every server copy of the playlist, in order, until the first read that starts after its job
  ended; a failed job's reload thus puts the table back. Moved and added rows show faded (`pending`) meanwhile.
- YouTube reads after an edit can show an older order for several seconds and are not monotonic (a later read can
  be older than an earlier one); `_read_back` in `service.py` polls for the expected order. Moves go 25 per
  `browse/edit_playlist` request; a move with no successor goes to the end. `tools/move_experiment.py` checks
  these on a throwaway private playlist of the real account (only with the user's OK; `--dry-run` is offline).
- `store.py` creates tables with `CREATE TABLE IF NOT EXISTS`, which never changes an existing table. A column added
  to an existing table also goes into `ADDED_COLUMNS`, which adds it to older `cache.db` files on start; rows saved
  before have it as NULL.
- Browsing reads come from the SQLite cache. `openPlaylist` in `app.js` shows the cached copy, then refetches with
  `?refresh=true` when it is older than 15 seconds; the page also refetches when its tab becomes visible again. A
  playlist changed in YouTube Music only shows after such a refetch.
- Playlist entries from ytmusicapi carry `albumId` but no year. Release-year sort looks each album up with
  `get_album` once and caches year, release type and track order in the `albums` table, and the whole album in its
  `data` column. `GET /api/albums/{id}` and `GET /api/artists/{id}` serve the cache unless `?refresh=true`.
- An artist's id from `search(filter="artists")` differs from the `channelId` that `get_artist` returns; both work.
  `get_artist` shelves show at most 10 releases; a shelf with `params` needs `get_artist_albums` for the full list,
  and items of the albums shelf carry no `type`.
- Track dicts sent to the front end carry `songKey` (`song_key` in `planning.py`): equal for versions of one song.
- All responses are sent with `Cache-Control: no-store`, so the browser never serves stale static files.
- Liked Music (`LM`) and `SE` are read-only (`READONLY_IDS` in `backend.py`); owned playlists whose entries lack
  `setVideoId` are treated as read-only too.
- Browser sign-in (`signin.py`) needs only the music.youtube.com Cookie header and `x-goog-authuser`; ytmusicapi
  recomputes `SAPISIDHASH` per request. Cookies come from `yt_dlp.cookies` (its private `_firefox_browser_dirs` and
  `_get_chromium_based_browser_settings` give browser folders); tests fake `signin._read_store` and
  `signin._browser_dirs`, and must never let `YTMusic` reach the network (`whoami` falls back to
  `get_library_playlists` when `get_account_info` fails; an empty library means signed out). On Linux yt-dlp gets
  the Chrome cookie key through `secretstorage`; without it, it decrypts with an empty key and yields empty or stray
  values without an error, which `signin._is_cookie_value` drops. Never run a browser cookie read against the user's own
  browser without their OK, and only into a scratch `--home`. `.claude/launch.json` also defines
  `music-reshelf-signin`: real mode, port 8767, scratch data directory, for the sign-in screen.
- `music_reshelf/helper/` is the Chrome and Edge helper (Manifest V3, no build step), shipped in the wheel and
  loaded unpacked; it is in no browser store. `/api/status` gives its folder (`helper`) for the sign-in tip. App
  pages on localhost reach it through `externally_connectable` by id (`HELPER_IDS` in `app.js`; the manifest `key`
  fixes the id, so never remove it); it hands the music.youtube.com Cookie header over only after Allow in its own
  window, and the page posts it to `/api/auth/cookie`. `tools/build_extension.py` zips it for GitHub releases.
  Test it in the Chromium snap (`/snap/bin/chromium --headless=new --load-extension=...` with a
  scratch `--user-data-dir`), never in the user's Chrome: the snap cannot read hidden folders (use
  `~/snap/chromium/common/`), ignores signals from outside (close it with DevTools `Browser.close`), and may serve
  DevTools on `[::1]` only.
- The ytmusicapi version in the pipx venv is what the real backend uses; a "Unexpected response layout" error means
  YouTube changed something and ytmusicapi needs an update.
