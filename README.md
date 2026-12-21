<p align="center">
  <img src="https://raw.githubusercontent.com/edvigsmirnov/music-reshelf/main/music_reshelf/static/icons/music-reshelf-glyph.svg" alt="Music ReShelf icon" width="96">
</p>

<h1 align="center">Music ReShelf</h1>

Music ReShelf is a local web app for editing YouTube Music playlists in bulk. Features:

- **Move, copy and remove in bulk**: select tracks with click, Shift-click and Ctrl-click, then use the toolbar or drag them onto a playlist in the sidebar (hold Ctrl or Alt while dropping to copy).
- **Insert at a chosen position**: search songs or albums in the right panel and drag them between two tracks, or use ＋ with "at the top", "before/after the selected track" or "at the end". Whole albums go in one drop.
- **Artist discographies**: the Artists tab opens an artist's albums, EPs and singles, filtered by type, sorted by year (newest or oldest first; within a year albums, then EPs, then singles), compact or with every release's tracks unfolded. Add or drag a whole release or single tracks. Discographies and albums are cached; ↻ reloads a discography, which also happens on its own after a day.
- **Open artists and albums from their names**: click an artist or album name in the playlist or in the panel to open that discography or release in the panel; ‹ goes back to what it showed before. Ctrl-, Cmd- and Shift-clicks on a name still select rows.
- **Compare a playlist with a discography**: tracks in the panel show ✓ when that exact track is in the open playlist and "other version" when another recording of the song is. Each release shows how many of its songs the playlist has and adds the missing ones in one click; "Add all missing" fills in the whole shown discography, one version per song, preferring album versions over EP and single ones. Counts update after every add.
- **Drag to reorder** within a playlist, or send the selection to the top or bottom.
- **Like and unlike in bulk**: select tracks in any playlist, Liked Music included, and like or unlike them. Liked tracks show ♥; liked ones go to the top of Liked Music and unliked ones leave it.
  Clicking a row's heart likes or unlikes that one track: the heart changes at once and stays faded, and Liked Music
  in the sidebar shows a spinner, until the change is read back.
- **Sort and save the order**: by artist, album, title, duration or release year, reverse, or shuffle. Release-year order suits discography playlists: years oldest or newest first; within a year albums, then EPs, then singles; each album in its own track order. YouTube Music gives only the year, not the full date. Album years are looked up once and cached. The playlist's Year column fills in on its own: albums not looked up yet are read in the background, several side by side on connections of their own, so searches and edits never wait for them. You can also click a column header to preview an order, then "Save this order to playlist".
- **Find duplicates**: inside each playlist or across playlists. Catches exact duplicates (same video) and the same song in a different version: album track vs. music video, "- Remastered 2011", "(feat. …)", "[HD]". "(Live)", "(Acoustic)" and "(Remix)" count as different songs. A keeper is suggested for each group (available, album version, earliest).
- **Find in library**: search box at the top; shows which playlists a song is in.
- **History and undo**: every change saves a snapshot of the playlist first. Undo, on the result message or in *History*, puts back the tracks and their order, including removed ones; a like or unlike is undone by the opposite rating.
- **Backup**: exports every playlist to JSON.

Screenshots from demo mode (`music-reshelf --demo`), which uses a made-up library:

<img src="https://raw.githubusercontent.com/edvigsmirnov/music-reshelf/main/docs/images/playlist.png" alt="A playlist with four selected tracks and the selection bar: move, copy, top, bottom, like, unlike, remove; the artist name under the pointer shows as a link">

<img src="https://raw.githubusercontent.com/edvigsmirnov/music-reshelf/main/docs/images/discography.png" alt="An artist's discography, opened from the artist's name, beside the open playlist: tracks marked as in the playlist or as another version, and Add all missing">

Everything runs on your computer. The server only listens on 127.0.0.1, and your credentials are stored in `~/.music-reshelf/browser.json`.

Music ReShelf is an independent project. It is not affiliated with, endorsed by or sponsored by Google or YouTube.

## Install

Two ways: the one-file installer, with nothing to set up first, or the `music-reshelf` command through uv or pipx.

### Installer (one file)

Download the file for your system from the [latest release](https://github.com/edvigsmirnov/music-reshelf/releases/latest):

| System | File |
|---|---|
| Windows 10 and 11 | `music-reshelf-<version>-windows-x86_64.exe` |
| macOS on Apple silicon (M1 and later) | `music-reshelf-<version>-macos-arm64.zip` |
| macOS on Intel | `music-reshelf-<version>-macos-x86_64.zip` |
| Linux (x86_64, glibc 2.34 or newer: Ubuntu 22.04, Debian 12, Fedora 35 and later) | `music-reshelf-<version>-linux-x86_64` |

Put the file in a folder where it can stay, such as Documents or Applications: the app-menu entry runs it from there. If you move it later, start it once from its new place and the entry follows.

The installer is not signed with a paid certificate, so Windows and macOS warn about it the first time:

- **Windows**: double-click the `.exe`. If the browser says the file is not commonly downloaded, choose to keep it. When **Windows protected your PC** appears, click **More info**, then **Run anyway**. On a PC your organization manages, or with Smart App Control on in Windows 11, **Run anyway** may be missing; install with uv (below) instead.
- **macOS**: double-click the zip to unpack it, then double-click the `music-reshelf-…` file. macOS refuses to open it. Open **System Settings**, click **Privacy & Security**, scroll down to **Security** and click **Open Anyway** (shown for about an hour after the try), enter your login password, and double-click the file again. A Terminal window shows the start; close it once Music ReShelf is open in your browser.
- **Linux**: make the file executable and start it once from a terminal:

  ```bash
  chmod +x ~/Downloads/music-reshelf-*-linux-x86_64
  ~/Downloads/music-reshelf-*-linux-x86_64
  ```

The first start takes a few seconds: it downloads Python, installs Music ReShelf into your user folder, adds it to the app menu (Windows Start Menu, `~/Applications` on macOS, the Linux app menu) and opens it in your browser at the [sign-in screen](#sign-in-once). From then on, start it from the app menu.

**Update**: when a newer version is out, the app's ⋯ menu shows it with the command to run. Quit Music ReShelf, run that command (`"<installer file>" self update`) in a terminal, then start Music ReShelf again. Downloading and starting a newer installer file works too; the app-menu entry then runs the new file.

**Uninstall**:

1. Quit Music ReShelf, then run `"<installer file>" self remove` in a terminal. This removes the installed app.
2. Delete the installer file and the app-menu entry: `Music ReShelf.lnk` in `%APPDATA%\Microsoft\Windows\Start Menu\Programs` on Windows, `~/Applications/Music ReShelf.app` on macOS, `~/.local/share/applications/music-reshelf.desktop` on Linux.
3. Delete the data directory `.music-reshelf` in your home folder (sign-in, cache, history).
4. The downloaded Python stays in the installer's own folders: `%LOCALAPPDATA%\pyapp` on Windows, `~/Library/Application Support/pyapp` and `~/Library/Caches/pyapp` on macOS, `~/.local/share/pyapp` and `~/.cache/pyapp` on Linux. Delete them too, unless another program built with [PyApp](https://ofek.dev/pyapp/) uses them.

### With uv or pipx

[uv](https://docs.astral.sh/uv/) installs Music ReShelf and also downloads Python when your computer has none. Install uv once:

```bash
# macOS and Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then open a new terminal and install Music ReShelf:

```bash
uv tool install music-reshelf
music-reshelf                    # opens http://127.0.0.1:8765
```

If the terminal says `music-reshelf` is not found, run `uv tool update-shell` and open a new terminal.

With Python 3.10 or newer already installed, [pipx](https://pipx.pypa.io/) works the same way: `pipx install music-reshelf`.

| | uv | pipx |
|---|---|---|
| Update | `uv tool upgrade music-reshelf` | `pipx upgrade music-reshelf` |
| Uninstall | `uv tool uninstall music-reshelf` | `pipx uninstall music-reshelf` |

The app checks once a day whether a newer version is out and then shows the update command in its ⋯ menu. Uninstalling keeps your data directory (`~/.music-reshelf`) and the app-menu entry, if you added one; delete them by hand when you no longer need them.

For development: clone the repository, `pip install -e ".[dev]"`, then `pytest`.

Try it without your account first: `music-reshelf --demo` (a fake in-memory library; nothing touches YouTube).

To start it like any other app, use **Add to app menu** in the app's ⋯ menu, or run `music-reshelf --add-shortcut` once. It adds Music ReShelf to the Linux app menu, `~/Applications` on macOS or the Windows Start Menu. Started from there, it runs without a terminal, opens a browser tab and writes its log to `music-reshelf.log` in the data directory.

Starting `music-reshelf` while it already runs on that port opens the browser on the running one. To stop it, use **Quit Music ReShelf** in the app's ⋯ menu (or on the sign-in screen), or press Ctrl+C in its terminal. Quit cancels a running change after its current step.

## Sign in (once)

Music ReShelf uses [ytmusicapi](https://github.com/sigma67/ytmusicapi)'s "browser" authentication: it reuses the YouTube Music session of a browser you are signed in to. The first start shows the sign-in screen:

<img src="https://raw.githubusercontent.com/edvigsmirnov/music-reshelf/main/docs/images/sign-in.png" alt="The sign-in screen: choose the browser, then connect" width="560">

1. Choose the browser you use for YouTube Music (and its profile, if it has several).
2. Click **Connect**. Music ReShelf reads that browser's YouTube cookies (with [yt-dlp](https://github.com/yt-dlp/yt-dlp)'s cookie reader) and shows the account it connected to; YouTube Music does not need to be open. When that browser is not signed in to YouTube, the screen says so and offers **Open YouTube Music**: sign in there, then click **Connect** again. Signed in to several Google accounts in that browser? Click **Use another account** until the right one shows.

Supported browsers: Firefox, Chrome, Edge, Brave, Chromium, Vivaldi, Opera, and Safari on macOS. Only the cookies sent to music.youtube.com are kept. Per system:

- **Windows**: Chrome and Edge encrypt their cookies so that no other program can read them. Use the browser helper (below), Firefox, or paste headers (below).
- **macOS**: for Chrome-based browsers, macOS asks for access to "<Browser> Safe Storage" in the Keychain. Allow it.
- **Linux**: Chrome-based browsers keep the cookie key in GNOME Keyring or KWallet, which must be unlocked (usually it is unlocked when you log in). Chromium installed as a snap is found too.

### Browser helper

The Music ReShelf helper is an extension for Chrome and Edge that hands your YouTube Music sign-in to the app, also where the browser keeps its cookies from other programs. With it installed, the sign-in screen shows **Use the Music ReShelf helper**: click it, check the address in the helper's window, and click **Allow**. Only pages on `localhost` can ask, and nothing is sent without your click. The helper reads only the youtube.com cookies, sends them only to the app page that asked, and stores nothing.

The helper comes with the app and is not in the browser stores. When a sign-in from Chrome or Edge fails, the sign-in screen shows the helper's folder on your computer and how to add it: open `chrome://extensions` (or `edge://extensions`), turn on **Developer mode**, click **Load unpacked** and choose that folder. The folder is `music_reshelf/helper` in the installed package (in this repository too), or `helper` in the data directory when the app was started from the installer; each GitHub release also attaches it as a zip, built with `python tools/build_extension.py`.

**Other ways to sign in: paste request headers.** On the sign-in screen, open *Other ways to sign in*:

1. Open music.youtube.com while signed in, open DevTools (F12) and go to **Network**. Filter by `browse`.
2. Click something in YT Music so a **POST** to `/youtubei/v1/browse` appears.
3. Right-click it → Copy → **Copy as cURL** (cmd or bash; "Copy all as cURL" works too), or copy the raw request headers. Paste into Music ReShelf.

The headers must include `cookie:` and `authorization: SAPISIDHASH …`.

Either way, the credentials stay valid until you sign out of that browser session. To sign in again or with another account, delete `~/.music-reshelf/browser.json` and restart.

## How edits work

YouTube Music has no official API for this. ytmusicapi uses the same internal endpoints as the web app, so Music ReShelf checks every write:

1. **Fresh read**: the playlist is re-read from YouTube Music before each edit. When the previous edit of the same playlist succeeded less than a second earlier, its verify read (step 4) serves instead, so each queued edit after the first needs one read instead of two. The local cache is only used for browsing, so changes made elsewhere, such as on your phone, are kept. An opened playlist shows the cached copy first, then reloads from YouTube Music in the background; it also reloads when you switch back to the Music ReShelf tab.
2. **Snapshot**: the playlist is saved locally (last 40 per playlist) before anything changes.
3. **Paced, small steps**: writes are spaced 0.35 s apart, adds and removes go in batches of 50, moves in batches of 25, and temporary failures are retried with backoff. Credential errors are never retried.
4. **Verify**: the playlist is read back after the change. If the order drifted (for example, something was added from the phone mid-sort), it plans again and fixes it, up to 3 passes.

Other details:
- **Moves are copy, then remove.** Tracks are removed from the source only once they are confirmed in the target. If adding fails, the source is untouched.
- **Duplicates are skipped by default.** YouTube Music rejects a whole batch if one song is already in the playlist, so Music ReShelf filters those out first and reports "N already there". Tick *allow duplicates* to override.
- **Minimal reordering.** YouTube only supports "move track X before track Y" (or to the end), sent up to 25 per request. Music ReShelf keeps the longest run of tracks already in the right order and moves only the rest: moving one track to the bottom is one move; fully re-sorting 1,000 shuffled tracks takes about 940 moves in 38 requests. After each pass Music ReShelf reads the playlist back, waiting up to 8 s for YouTube to show the new order. Jobs show progress and an ETA, and can be cancelled between requests without losing tracks.
- **Read-only playlists**: Liked Music and other people's playlists can be copied from but are never edited. Liked Music changes only through like and unlike.
- **Edits show at once and run one at a time.** A move, remove, add or like changes the table when you make it: removed rows leave at once, moved and added rows stay faded until YouTube Music confirms the change. You can go on editing: further edits wait in a queue and run in order on a single worker, so two operations can't interleave. If an edit fails, the table goes back to what YouTube Music has and the error shows.
- **Edits don't block reading.** Edits use a YouTube connection of their own; searching, opening playlists, artists and albums use three others, and release-year lookups four more. A read that hangs for 10 s is tried again; an edit request that hangs stops its job, since YouTube Music may have applied it.

## Security

The server binds to 127.0.0.1 only. Every API call needs a random per-run token embedded in the page, and the `Host` header must be localhost. Together these stop other websites in your browser from sending commands to it (CSRF, DNS rebinding).

Besides YouTube Music, the app contacts one other server: once a day it reads `https://pypi.org/pypi/music-reshelf/json` to see whether a newer version is out, and then shows it in the ⋯ menu with the command that updates your install. The request carries no account data. `--no-update-check` turns it off; demo mode never makes it.

## Options

```
music-reshelf --port 8765 --home ~/.music-reshelf --no-browser --write-interval 0.35 -v --log-to-file --no-update-check
music-reshelf --add-shortcut    # add to the app menu (keeps --home and --port when given), then exit
```
`MUSIC_RESHELF_HOME` also sets the data directory. Data directory contents: `browser.json` (credentials), `cache.db` (cache, snapshots, history), `backups/`, `update-check.json` (time and result of the last version check) and, with `--log-to-file`, `music-reshelf.log`. Started from the installer, the log always goes to `music-reshelf.log`, `helper/` holds a copy of the browser helper and `launcher-setup.json` records the app-menu entry the first start added. A start from a newer installer file updates that entry to run it; an entry you removed stays removed. When neither `--home` nor `MUSIC_RESHELF_HOME` is given and `~/.ytmo` exists, the start moves it to `~/.music-reshelf`.

## Troubleshooting

- **"Unexpected response layout … ytmusicapi may need an update"**: YouTube changed something internally. Run `uv tool upgrade music-reshelf`, which also updates ytmusicapi to its newest version. With pipx, `pipx upgrade music-reshelf` updates only Music ReShelf; `pipx runpip music-reshelf install -U ytmusicapi` updates ytmusicapi.
- **Sign-in screen appears again**: the cookie expired (you signed out in that browser). Sign in again from the browser, or paste fresh headers.
- **"… cookies could not be decrypted" or "Could not read … cookies"**: the message names the way forward for your system (see *Sign in*). Another browser or pasting headers always works.
- **A change looks wrong**: open *History* in that playlist's toolbar and undo the change. An undo is itself snapshotted, so it can be undone too.
- **"Port 8765 is used by another program"**: start with another port, for example `music-reshelf --port 8770`.

## Layout

```
music_reshelf/backend.py    ytmusicapi wrapper: normalising, pacing, retries, error mapping
music_reshelf/signin.py     sign-in from an installed browser's cookie store (via yt-dlp)
music_reshelf/fake.py       in-memory YouTube Music for --demo and tests
music_reshelf/planning.py   pure logic: reorder planner, title normalisation, sort keys
music_reshelf/service.py    every operation (fresh read → snapshot → edit → verify)
music_reshelf/store.py      SQLite cache, snapshots, history
music_reshelf/jobs.py       single-worker job queue with progress and cancel
music_reshelf/server.py     FastAPI + token/host guard
music_reshelf/shortcut.py   app-menu entry per OS (Linux .desktop, macOS .app, Windows .lnk)
music_reshelf/updates.py    daily PyPI check for a newer version and the upgrade command for the install
music_reshelf/launcher.py   start from the installer (PyApp launcher): helper copy, app-menu entry
music_reshelf/static/       UI (vanilla JS, no build step) and icons
music_reshelf/helper/       Chrome and Edge helper extension (Manifest V3), loaded unpacked
tests/                      pytest: planner, operations incl. failure and concurrency cases, HTTP API, ytmusicapi wrapper
tools/                      move_experiment.py: checks YouTube's move semantics on a throwaway playlist;
                            build_extension.py: zip of the helper for GitHub releases;
                            build_launcher.py: one-file installer (PyApp launcher) for one platform;
                            smoke_start.py: starts the installed app or installer in demo mode, checks it, quits it;
                            readme_screenshots.mjs: README screenshots through headless Chromium
.github/workflows/          test.yml: pytest and installed-wheel start on Linux, macOS, Windows;
                            release.yml: PyPI upload, helper zip and installers on a published GitHub Release
```

## License

[MIT](https://github.com/edvigsmirnov/music-reshelf/blob/main/LICENSE)
