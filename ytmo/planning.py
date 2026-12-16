"""Pure functions: reorder planning, sort keys, title normalisation. No I/O here,
so everything in this module is unit-tested directly."""

from __future__ import annotations

import bisect
import re
import unicodedata
from typing import Callable, Iterable, Mapping, Sequence

# ------------------------------------------------------------------ reordering


def _lis_indices(seq: Sequence[int]) -> list[int]:
    """Indices of one longest strictly increasing subsequence (O(n log n))."""
    if not seq:
        return []
    tails: list[int] = []      # tails[k] = smallest tail value of an increasing run of length k+1
    tails_idx: list[int] = []  # index in seq of that tail
    prev = [-1] * len(seq)
    for i, v in enumerate(seq):
        k = bisect.bisect_left(tails, v)
        if k == len(tails):
            tails.append(v)
            tails_idx.append(i)
        else:
            tails[k] = v
            tails_idx[k] = i
        prev[i] = tails_idx[k - 1] if k > 0 else -1
    out = []
    i = tails_idx[-1]
    while i != -1:
        out.append(i)
        i = prev[i]
    return out[::-1]


Move = tuple[str, str | None]  # (item, successor); no successor moves the item to the end


def plan_moves(current: Sequence[str], target: Sequence[str]) -> list[Move]:
    """Plan "move X before Y" operations that turn `current` into `target`.

    Both sequences must contain the same unique ids. Returns a minimal list of
    (item, successor) pairs, to be applied in order; only the first move may have no
    successor, and then it moves the item that ends last to the end.

    Method: keep a longest subsequence that is already in target order. Then, walking
    the target from right to left, place every other item directly before its target
    successor - which is always already in its final relative position at that point.
    """
    if len(current) != len(target) or set(current) != set(target) or len(set(target)) != len(target):
        raise ValueError("current and target must be permutations of the same unique ids")
    n = len(target)
    if n <= 1 or list(current) == list(target):
        return []
    rank = {s: i for i, s in enumerate(target)}
    keep = {current[i] for i in _lis_indices([rank[s] for s in current])}
    moves: list[Move] = []
    if target[-1] not in keep:
        moves.append((target[-1], None))
    for i in range(n - 2, -1, -1):
        item = target[i]
        if item not in keep:
            moves.append((item, target[i + 1]))
    return moves


def apply_moves(order: list[str], moves: Iterable[Move]) -> list[str]:
    """Simulate moves (used by tests and as a sanity check before executing)."""
    out = list(order)
    for item, succ in moves:
        out.remove(item)
        if succ is None:
            out.append(item)
        else:
            out.insert(out.index(succ), item)
    return out


def reconcile_target(current: Sequence[str], desired: Sequence[str]) -> list[str]:
    """Make `desired` a permutation of `current`: drop ids that no longer exist and
    keep ids that appeared meanwhile (e.g. added from a phone) at their current
    relative position, appended at the end."""
    cur = set(current)
    want = [s for s in dict.fromkeys(desired) if s in cur]
    wanted = set(want)
    return want + [s for s in current if s not in wanted]


def insert_block(order: Sequence[str], block: Sequence[str], before: str | None, *, top: bool = False) -> list[str]:
    """Desired order after placing `block` (ids already present in `order` or not)
    directly before `before` (or at the top / end)."""
    blk = list(dict.fromkeys(block))
    bset = set(blk)
    rest = [s for s in order if s not in bset]
    if top:
        return blk + rest
    if before is None or before not in rest:
        return rest + blk
    i = rest.index(before)
    return rest[:i] + blk + rest[i:]


# --------------------------------------------------------------- normalisation

_NOISE = re.compile(
    r"\b(?:official|video|audio|lyrics?|visuali[sz]er|remaster(?:ed)?|hd|hq|4k|explicit|clean|"
    r"music video|mv|from\b.*|stereo|mono|single version|album version|radio edit)\b",
)
_BRACKETS = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
_FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring|with)\s+.*$")
_DASH_SUFFIX = re.compile(r"\s+[-–—]\s+(.*)$")
_NONWORD = re.compile(r"[^\w]+", re.UNICODE)


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.casefold()


def norm_title(title: str) -> str:
    """Normalise a track title for "same song" detection.

    Strips decorations like "(Official Video)", "[HD]", "- Remastered 2011",
    "feat. X". Keeps meaningful variants such as "(Live)", "(Acoustic)", "(Remix)"
    - those are different recordings and should not be flagged as duplicates.
    """
    t = _fold(title).strip()

    def bracket(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        return "" if (_NOISE.search(inner) or _FEAT.match(" " + inner) or inner.startswith(("feat", "ft"))) else f" {inner} "

    t = _BRACKETS.sub(bracket, t)
    m = _DASH_SUFFIX.search(t)
    if m and _NOISE.search(m.group(1)):
        t = t[: m.start()]
    t = _FEAT.sub("", t)
    return _NONWORD.sub(" ", t).strip()


def norm_artist(artists: str) -> str:
    first = re.split(r",|&| x | and |\bfeat\b|\bft\b", _fold(artists))[0]
    first = re.sub(r"\s*-\s*topic$", "", first.strip())
    return _NONWORD.sub(" ", first).strip()


def song_key(title: str, artists: str) -> str:
    return f"{norm_artist(artists)}|{norm_title(title)}"


# ---------------------------------------------------------------------- sorting

def _natural(s: str) -> list[object]:
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", _fold(s).strip())]


SORT_KEYS: dict[str, Callable[[dict], object]] = {
    "title": lambda t: (_natural(t["title"]),),
    "artist": lambda t: (_natural(t["artists"]), _natural(t["album"]), _natural(t["title"])),
    "album": lambda t: (_natural(t["album"]), _natural(t["artists"]), _natural(t["title"])),
    "duration": lambda t: (t["duration"],),
}


def sorted_ids(tracks: Sequence[dict], key: str, descending: bool = False) -> list[str]:
    """Stable sort of playlist entries; returns setVideoIds. 'reverse' flips the
    current order, 'shuffle' is handled by the caller."""
    if key == "reverse":
        return [t["setVideoId"] for t in reversed(tracks)]
    if key not in SORT_KEYS:
        raise ValueError(f"unknown sort key {key}")
    fn = SORT_KEYS[key]
    ordered = sorted(tracks, key=fn, reverse=descending)
    return [t["setVideoId"] for t in ordered]


def release_year(text: str) -> int | None:
    """The first four-digit year in an album's year field, or None."""
    m = re.search(r"\d{4}", text or "")
    return int(m.group()) if m else None


_RELEASE_TYPE_RANK = {"ep": 1, "single": 2}  # every other type ranks with albums


def year_sorted_ids(tracks: Sequence[dict], albums: Mapping[str, dict], descending: bool = False) -> list[str]:
    """`year_sort_order` as setVideoIds."""
    return [tracks[i]["setVideoId"] for i in year_sort_order(tracks, albums, descending)]


def year_sort_order(tracks: Sequence[dict], albums: Mapping[str, dict], descending: bool = False) -> list[int]:
    """Discography order: by release year; within a year albums, then EPs, then singles; then album
    title, then the album's own track order.

    `albums` maps albumId to {"year": str, "releaseType": str, "videoIds": [videoId in album order]}.
    Descending flips only the year, so each year keeps albums first and every album its track order.
    Entries whose album or year is unknown go last, in their current order. Returns indices into `tracks`."""
    track_pos = {aid: {v: i for i, v in enumerate(a["videoIds"])} for aid, a in albums.items()}

    def key(item: tuple[int, dict]) -> tuple:
        i, t = item
        album = albums.get(t["albumId"])
        year = release_year(album["year"]) if album else None
        if year is None:
            return (1, 0, 0, [], "", 0, i)
        type_rank = _RELEASE_TYPE_RANK.get(album["releaseType"].casefold(), 0)
        pos = track_pos[t["albumId"]].get(t["videoId"], len(track_pos[t["albumId"]]))
        return (0, -year if descending else year, type_rank, _natural(t["album"]), t["albumId"], pos, i)

    return [i for i, _ in sorted(enumerate(tracks), key=key)]
