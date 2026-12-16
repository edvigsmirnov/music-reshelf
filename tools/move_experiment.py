"""Checks how YouTube Music applies playlist moves, on a throwaway private playlist.

Questions:
  a) Does ACTION_MOVE_VIDEO_BEFORE without movedSetVideoIdSuccessor move the entry to the end?
  b) Are several move actions in one edit_playlist request applied, in order?
  c) Do several no-successor moves in one request append a block in order?
  d) Does a block reach the end with one no-successor move followed by moves before it, in one request?

The real run reads credentials from <data dir>/browser.json (default ~/.music-reshelf, or MUSIC_RESHELF_HOME)
and never writes it. It takes the first 6 tracks of Liked Music, creates the private playlist
"Music ReShelf move test", runs the four cases, reading the order back after each, and deletes the playlist
at the end, also after a failure.

    PYTHONPATH=. <music-reshelf venv>/bin/python tools/move_experiment.py            # real account
    PYTHONPATH=. <music-reshelf venv>/bin/python tools/move_experiment.py --dry-run  # in-memory, assumed semantics
"""

from __future__ import annotations

import argparse
import string
import sys
import time
from collections.abc import Callable
from typing import Protocol

Move = tuple[str, str | None]  # (entry, successor); no successor means "to the end" if YouTube allows it

TEST_TITLE = "Music ReShelf move test"
TRACK_COUNT = 6
LATE_READ_SECONDS = 3  # a second look at the order, reported next to the first read after an edit


class Target(Protocol):
    def create(self) -> str: ...
    def entries(self, pid: str) -> list[tuple[str, str]]: ...  # (setVideoId, videoId) in playlist order
    def send_moves(self, pid: str, moves: list[Move]) -> None: ...
    def delete(self, pid: str) -> None: ...


def settled_entries(target: Target, pid: str, max_reads: int = 8) -> list[tuple[str, str]]:
    """Reads until two reads in a row agree: a new or just edited playlist can read back stale for a moment."""
    previous = target.entries(pid)
    for read in range(2, max_reads + 1):
        current = target.entries(pid)
        if current == previous:
            if read > 2:
                print(f"    (order settled after {read} reads)")
            return current
        time.sleep(1)
        previous = current
    raise SystemExit(f"playlist order did not settle after {max_reads} reads")


def apply(order: list[str], moves: list[Move]) -> list[str]:
    """Order after the moves under the assumed semantics: before the successor, or at the end without one."""
    out = list(order)
    for item, successor in moves:
        out.remove(item)
        if successor is None:
            out.append(item)
        else:
            out.insert(out.index(successor), item)
    return out


class MemoryTarget:
    """Implements the assumed semantics, so a dry run checks only this script's bookkeeping."""

    def __init__(self) -> None:
        self.playlists: dict[str, list[str]] = {}

    def create(self) -> str:
        self.playlists["PLtest"] = [f"S{i}" for i in range(TRACK_COUNT)]
        return "PLtest"

    def entries(self, pid: str) -> list[tuple[str, str]]:
        return [(s, "v" + s) for s in self.playlists[pid]]

    def send_moves(self, pid: str, moves: list[Move]) -> None:
        self.playlists[pid] = apply(self.playlists[pid], moves)

    def delete(self, pid: str) -> None:
        del self.playlists[pid]


class YouTubeTarget:
    def __init__(self) -> None:
        from music_reshelf.backend import YTMBackend
        from music_reshelf.config import Config, default_home

        self.backend = YTMBackend(Config(home=default_home()).auth_file)

    def create(self) -> str:
        liked = self.backend.get_playlist("LM").tracks[:TRACK_COUNT]
        if len(liked) < TRACK_COUNT:
            raise SystemExit(f"Liked Music has {len(liked)} tracks; the experiment needs {TRACK_COUNT}")
        pid = self.backend.create_playlist(TEST_TITLE, "Throwaway playlist of tools/move_experiment.py")
        try:
            self.backend.add(pid, [t.videoId for t in liked])
        except Exception:
            self.delete(pid)
            raise
        return pid

    def entries(self, pid: str) -> list[tuple[str, str]]:
        return [(t.setVideoId, t.videoId) for t in self.backend.get_playlist(pid).tracks]

    def send_moves(self, pid: str, moves: list[Move]) -> None:
        self.backend.move(pid, moves)  # the app's own request, so the run checks the code it ships

    def delete(self, pid: str) -> None:
        self.backend._call(self.backend.yt.delete_playlist, pid, write=True)


def run_case(target: Target, pid: str, name: str, moves_of: Callable[[list[str]], list[Move]],
             letters: dict[str, str]) -> bool:
    """`letters`: videoId -> letter, so output stays readable whatever setVideoIds YouTube hands out."""
    read = settled_entries(target, pid)
    before = [s for s, _ in read]
    video_of = dict(read)
    moves = moves_of(before)
    expected = apply(before, moves)
    target.send_moves(pid, moves)
    after = settled_entries(target, pid)
    actual = [s for s, _ in after]
    video_of.update(after)

    def show(order: list[str]) -> str:
        return " ".join(letters.get(video_of.get(s, ""), "?") for s in order)

    def show_move(move: Move) -> str:
        successor = letters[video_of[move[1]]] if move[1] else "end"
        return f"{letters[video_of[move[0]]]}→{successor}"

    print(f"{name}\n    moves    {', '.join(show_move(m) for m in moves)} ({len(moves)} in one request)")
    print(f"    before   {show(before)}\n    expected {show(expected)}\n    actual   {show(actual)}")
    matched = actual == expected
    print(f"    {'MATCH' if matched else 'DIFFERENT'}")
    if not isinstance(target, MemoryTarget):
        time.sleep(LATE_READ_SECONDS)
        late = [s for s, _ in target.entries(pid)]
        # Reads are not monotonic: a later read can show an older order, so this one is only reported.
        changed = "" if late == actual else "  (changed since the first read)"
        print(f"    after {LATE_READ_SECONDS} s {show(late)}{changed}")
    return matched


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="run against an in-memory playlist")
    args = parser.parse_args()
    target: Target = MemoryTarget() if args.dry_run else YouTubeTarget()

    pid = target.create()
    print(f"created {pid}")
    results: dict[str, bool] = {}
    try:
        first = settled_entries(target, pid)
        if len(first) != TRACK_COUNT:
            raise SystemExit(f"test playlist has {len(first)} entries, expected {TRACK_COUNT}")
        labels = dict(zip((v for _, v in first), string.ascii_uppercase))
        results["a"] = run_case(target, pid, "a) one move without successor", lambda o: [(o[1], None)], labels)
        results["b"] = run_case(target, pid, "b) two moves with successors in one request",
                                lambda o: [(o[-1], o[0]), (o[-2], o[0])], labels)
        results["c"] = run_case(target, pid, "c) three moves without successor in one request",
                                lambda o: [(o[0], None), (o[1], None), (o[2], None)], labels)
        results["d"] = run_case(target, pid, "d) block of three to the end: last one without successor, then "
                                "the others before it, in one request",
                                lambda o: [(o[2], None), (o[1], o[2]), (o[0], o[1])], labels)
    finally:
        target.delete(pid)
        print(f"deleted {pid}")
    print("summary", " ".join(f"{k}={'match' if v else 'different'}" for k, v in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
