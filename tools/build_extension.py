"""Zip the Music ReShelf helper extension for a GitHub release.

Usage: python tools/build_extension.py [--out DIR]

Writes `music-reshelf-helper-<version>.zip` (default into `dist/`) with every file of `music_reshelf/helper/`.
The manifest keeps its `key`: the app finds the helper by the extension id that key fixes. Users unpack the zip
and load the folder with Load unpacked; installs of the app already carry the same folder.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "music_reshelf" / "helper"


def build(out_dir: Path) -> Path:
    manifest = json.loads((HELPER / "manifest.json").read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"music-reshelf-helper-{manifest['version']}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(HELPER.rglob("*")):
            if path.is_file():
                zf.write(path, Path("music-reshelf-helper", path.relative_to(HELPER)).as_posix())
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="folder for the zip (default: dist/)")
    target = build(parser.parse_args().out)
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
