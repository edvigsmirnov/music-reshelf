# Music ReShelf

Local web app for editing YouTube Music playlists: FastAPI backend over ytmusicapi, vanilla JS front end with no build
step. Features, edit safety rules and file layout are in [README.md](README.md). Python module `music_reshelf`,
distribution and command `music-reshelf`. Git repository on `main`, remote `origin` is
`github.com/edvigsmirnov/music-reshelf`; the local folder is named `ytmo`. MIT license.

## Run and install

- The `music-reshelf` command is a pipx editable install of this folder (`pipx install --force --editable .`). It runs
  from the source, so front-end changes show on a browser reload; Python changes need a restart of `music-reshelf`.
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
  verify changes like a user.
- Confirm questions are the app's own dialog (`askConfirm` in `app.js`, over any open dialog); in the browser pane
  answer them by clicking `#confirm-bg [data-answer=yes]` or `[data-answer=no]`.

## Tests

- pytest is not in the pipx venv. Use a separate venv: `python3 -m venv <dir> && <dir>/bin/pip install -e ".[dev]"`,
  then `<dir>/bin/python -m pytest -q -p no:cacheprovider tests` (about 6 s).
- Tests run against `FakeBackend(seed=3)`. Its catalog and library come from one seeded `random.Random`: adding or
  removing an `rng` call in `fake.py` changes every fixture playlist and can break unrelated tests.
- The front end has no tests; verify it in the demo app.

## Code facts and pitfalls

- Every edit goes through `Library` in `service.py`: fresh read, snapshot, paced writes, read back and verify. New
  operations follow the same pattern and run as jobs on the single worker in `jobs.py`.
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
