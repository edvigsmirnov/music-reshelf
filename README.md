<img src="music_reshelf/static/icons/music-reshelf-glyph.svg" alt="" width="64" align="right">

# Music ReShelf

A local web app for managing YouTube Music playlists without the pain:

- **Bulk move / copy / remove**: multi-select with click, Shift-click and Ctrl-click, then use the toolbar or drag onto a playlist in the sidebar (Ctrl/Alt while dropping = copy).
- **Insert exactly where you want**: search songs or albums in the right panel and drag them between two tracks, or use ＋ with "at the top", "before/after the selected track" or "at the end". Whole albums go in one drop.
- **Artist discographies**: the Artists tab opens an artist's albums, EPs and singles, filtered by type, sorted by year (newest or oldest first; within a year albums, then EPs, then singles), compact or with every release's tracks unfolded. Add or drag a whole release or single tracks. Discographies and albums are cached; ↻ reloads a discography, which also happens on its own after a day.
- **See what a playlist lacks**: tracks in the panel show ✓ when that exact track is in the open playlist and "other version" when another recording of the song is. Each release shows how many of its songs the playlist has and adds the missing ones in one click; "Add all missing" fills in the whole shown discography, one version per song, preferring album versions over EP and single ones. Counts update after every add.
- **Drag to reorder** within a playlist, or send the selection to the top or bottom.
- **Like and unlike in bulk**: select tracks in any playlist, Liked Music included, and like or unlike them. Liked tracks show ♥; liked ones go to the top of Liked Music and unliked ones leave it.
  Clicking a row's heart likes or unlikes that one track; a spinner shows on the heart and on Liked Music in the
  sidebar until the change is read back.
- **Sort for real**: by artist, album, title, duration or release year, reverse, or shuffle. Release-year order suits discography playlists: years oldest or newest first; within a year albums, then EPs, then singles; each album in its own track order. YouTube Music gives only the year, not the full date. Album years are looked up once and cached. The playlist's Year column fills in on its own: albums not looked up yet are read one at a time in the background. You can also click a column header to preview an order, then "Save this order to playlist".
- **Find duplicates**: inside each playlist or across playlists. Catches exact duplicates (same video) and the same song in a different version: album track vs. music video, "- Remastered 2011", "(feat. …)", "[HD]". "(Live)", "(Acoustic)" and "(Remix)" count as different songs. A keeper is suggested for each group (available, album version, earliest).
- **Find in library**: search box at the top; shows which playlists a song is in.
- **History and undo**: every change saves a snapshot of the playlist first. Undo, on the result message or in *History*, puts back the tracks and their order, including removed ones; a like or unlike is undone by the opposite rating.
- **Backup**: exports every playlist to JSON.

Everything runs on your computer. The server only listens on 127.0.0.1, and your credentials are stored in `~/.music-reshelf/browser.json`.

Music ReShelf is an independent project. It is not affiliated with, endorsed by or sponsored by Google or YouTube.

## Install

Requires Python 3.10+.

```bash
pipx install git+https://github.com/edvigsmirnov/music-reshelf.git   # or: uv tool install, or pip install
music-reshelf                                                        # opens http://127.0.0.1:8765
```

For development: clone the repository, `pip install -e ".[dev]"`, then `pytest`.

Try it without your account first: `music-reshelf --demo` (a fake in-memory library; nothing touches YouTube).

## Sign in (once)

Music ReShelf uses [ytmusicapi](https://github.com/sigma67/ytmusicapi)'s "browser" authentication: it reuses the YouTube Music session of a browser you are signed in to. The first start shows the sign-in screen:

1. Choose the browser you use for YouTube Music (and its profile, if it has several).
2. Click **Open YouTube Music** and sign in there if you are not signed in yet.
3. Click **I'm signed in — connect**. Music ReShelf reads that browser's YouTube cookies (with [yt-dlp](https://github.com/yt-dlp/yt-dlp)'s cookie reader) and shows the account it connected to. Signed in to several Google accounts in that browser? Click **Use another account** until the right one shows.

Supported browsers: Firefox, Chrome, Edge, Brave, Chromium, Vivaldi, Opera, and Safari on macOS. Only the cookies sent to music.youtube.com are kept. Per system:

- **Windows**: Chrome and Edge encrypt their cookies so that no other program can read them. Use the browser helper (below), Firefox, or paste headers (below).
- **macOS**: for Chrome-based browsers, macOS asks for access to "<Browser> Safe Storage" in the Keychain. Allow it.
- **Linux**: Chrome-based browsers keep the cookie key in GNOME Keyring or KWallet, which must be unlocked (usually it is unlocked when you log in).

### Browser helper

The Music ReShelf helper is an extension for Chrome and Edge that hands your YouTube Music sign-in to the app, also where the browser keeps its cookies from other programs. With it installed, the sign-in screen shows **Use the Music ReShelf helper**: click it, check the address in the helper's window, and click **Allow**. Only pages on `localhost` can ask, and nothing is sent without your click. The helper reads only the youtube.com cookies, sends them only to the app page that asked, and stores nothing.

The helper comes with the app and is not in the browser stores. When a sign-in from Chrome or Edge fails, the sign-in screen shows the helper's folder on your computer and how to add it: open `chrome://extensions` (or `edge://extensions`), turn on **Developer mode**, click **Load unpacked** and choose that folder. The folder is `music_reshelf/helper` in the installed package (in this repository too); each GitHub release also attaches it as a zip, built with `python tools/build_extension.py`.

**Other ways to sign in: paste request headers.** On the sign-in screen, open *Other ways to sign in*:

1. Open music.youtube.com while signed in, open DevTools (F12) and go to **Network**. Filter by `browse`.
2. Click something in YT Music so a **POST** to `/youtubei/v1/browse` appears.
3. Right-click it → Copy → **Copy as cURL** (cmd or bash; "Copy all as cURL" works too), or copy the raw request headers. Paste into Music ReShelf.

The headers must include `cookie:` and `authorization: SAPISIDHASH …`.

Either way, the credentials stay valid until you sign out of that browser session. To sign in again or with another account, delete `~/.music-reshelf/browser.json` and restart.

## How edits work (the "robust" part)

YouTube Music has no official API for this. ytmusicapi uses the same internal endpoints as the web app, so Music ReShelf is defensive about every write:

1. **Fresh read**: the playlist is re-read from YouTube Music before each edit. The local cache is only used for browsing, so edits made on your phone are never overwritten. An opened playlist shows the cached copy first, then reloads from YouTube Music in the background; it also reloads when you switch back to the Music ReShelf tab.
2. **Snapshot**: the playlist is saved locally (last 40 per playlist) before anything changes.
3. **Paced, small steps**: writes are spaced 0.35 s apart, adds and removes go in batches of 50, moves in batches of 25, and temporary failures are retried with backoff. Credential errors are never retried.
4. **Verify**: the playlist is read back after the change. If the order drifted (for example, something was added from the phone mid-sort), it plans again and fixes it, up to 3 passes.

Other details:
- **Moves are copy, then remove.** Tracks are removed from the source only once they are confirmed in the target. If adding fails, the source is untouched.
- **Duplicates are skipped by default.** YouTube Music rejects a whole batch if one song is already in the playlist, so Music ReShelf filters those out first and reports "N already there". Tick *allow duplicates* to override.
- **Minimal reordering.** YouTube only supports "move track X before track Y" (or to the end), sent up to 25 per request. Music ReShelf keeps the longest run of tracks already in the right order and moves only the rest: moving one track to the bottom is one move; fully re-sorting 1,000 random tracks takes about 950 moves in about 40 requests. After each pass Music ReShelf reads the playlist back, waiting up to 8 s for YouTube to show the new order. Jobs show progress and an ETA, and can be cancelled between requests without losing tracks.
- **Read-only playlists**: Liked Music and other people's playlists can be copied from but are never edited. Liked Music changes only through like and unlike.
- **Edits run one at a time** on a single worker, so two operations can't interleave.

## Security

The server binds to 127.0.0.1 only. Every API call needs a random per-run token embedded in the page, and the `Host` header must be localhost. Together these stop other websites in your browser from sending commands to it (CSRF, DNS rebinding).

## Options

```
music-reshelf --port 8765 --home ~/.music-reshelf --no-browser --write-interval 0.35 -v
```
`MUSIC_RESHELF_HOME` also sets the data directory. Data directory contents: `browser.json` (credentials), `cache.db` (cache, snapshots, history) and `backups/`. When neither `--home` nor `MUSIC_RESHELF_HOME` is given and `~/.ytmo` exists, the start moves it to `~/.music-reshelf`.

## Troubleshooting

- **"Unexpected response layout … ytmusicapi may need an update"**: YouTube changed something internally. Run `pip install -U ytmusicapi` (or `pipx upgrade music-reshelf` after bumping the pin).
- **Sign-in screen appears again**: the cookie expired (you signed out in that browser). Sign in again from the browser, or paste fresh headers.
- **"… cookies could not be decrypted" or "Could not read … cookies"**: the message names the way forward for your system (see *Sign in*). Another browser or pasting headers always works.
- **A change looks wrong**: open *History* in that playlist's toolbar and undo the change. An undo is itself snapshotted, so it can be undone too.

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
music_reshelf/static/       UI (vanilla JS, no build step) and icons
music_reshelf/helper/       Chrome and Edge helper extension (Manifest V3), loaded unpacked
tests/                      pytest: planner, operations incl. failure and concurrency cases, HTTP API, ytmusicapi wrapper
tools/                      move_experiment.py: checks YouTube's move semantics on a throwaway playlist;
                            build_extension.py: zip of the helper for GitHub releases
```

## License

[MIT](LICENSE)
