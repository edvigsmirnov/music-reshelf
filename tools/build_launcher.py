"""Build the Music ReShelf installer for one platform: a PyApp launcher with the app's wheel embedded.

Usage: python tools/build_launcher.py --wheel dist/music_reshelf-X.Y.Z-py3-none-any.whl --target TRIPLE [--out DIR]

Downloads the pinned PyApp source release, checks its SHA-256, and runs `cargo build --release` for the Rust
target triple (one of TARGETS). Writes `music-reshelf-<version>-<os>-<arch>[.exe]` (default into `dist/`), for
macOS inside a `.zip` of the same name, and prints its path. Needs `cargo` with the target installed
(`rustup target add TRIPLE`).

The launcher's first run downloads Python and installs the embedded wheel into the user's data folder; later
updates come from PyPI through `<launcher> self update`. Build settings: https://ofek.dev/pyapp/latest/config/
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PYAPP_VERSION = "0.31.0"
PYAPP_SOURCE_URL = f"https://github.com/ofek/pyapp/releases/download/v{PYAPP_VERSION}/source.tar.gz"
PYAPP_SOURCE_SHA256 = "16bc883dd936584eef8d0d838feef3e839c340f201f36cc05eb810f29df92c22"

# Rust target triple: the platform part of the file name.
TARGETS = {
    "x86_64-unknown-linux-gnu": "linux-x86_64",
    "aarch64-apple-darwin": "macos-arm64",
    "x86_64-apple-darwin": "macos-x86_64",
    "x86_64-pc-windows-msvc": "windows-x86_64",
}

PYAPP_SETTINGS = {
    "PYAPP_EXEC_SPEC": "music_reshelf.__main__:main",
    # Every dependency has wheels for this Python on every target.
    "PYAPP_PYTHON_VERSION": "3.13",
    "PYAPP_UV_ENABLED": "1",
    # Sets PYAPP to the launcher's path, which the app's launcher.py reads.
    "PYAPP_PASS_LOCATION": "1",
    # pythonw on Windows (no console window); elsewhere the launcher exits once the app runs.
    "PYAPP_IS_GUI": "1",
}


def fail(message: str) -> None:
    raise SystemExit(f"build_launcher: {message}")


def wheel_version(wheel: Path) -> str:
    match = re.fullmatch(r"music_reshelf-([^-]+)-py3-none-any\.whl", wheel.name)
    if match is None:
        fail(f"{wheel.name} is not a Music ReShelf wheel")
    return match.group(1)


def pyapp_source(work: Path) -> Path:
    """The extracted PyApp source folder, downloaded and checked on the first call for this work folder."""
    folder = work / f"pyapp-v{PYAPP_VERSION}"
    if (folder / "Cargo.toml").is_file():
        return folder
    work.mkdir(parents=True, exist_ok=True)
    archive = work / "pyapp-source.tar.gz"
    with urllib.request.urlopen(PYAPP_SOURCE_URL, timeout=60) as resp:
        archive.write_bytes(resp.read())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != PYAPP_SOURCE_SHA256:
        fail(f"PyApp source SHA-256 is {digest}, expected {PYAPP_SOURCE_SHA256}")
    with tarfile.open(archive) as tar:
        if hasattr(tarfile, "data_filter"):  # Python versions before 3.10.12 and 3.11.4 have no extraction filters
            tar.extractall(work, filter="data")
        else:
            tar.extractall(work)
    if not (folder / "Cargo.toml").is_file():
        fail(f"the PyApp archive did not unpack to {folder}")
    return folder


def build(wheel: Path, target: str, out_dir: Path, work: Path) -> Path:
    version = wheel_version(wheel)
    source = pyapp_source(work)
    cargo_target_dir = work / "target"
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYAPP")}
    env.update(PYAPP_SETTINGS, PYAPP_PROJECT_PATH=str(wheel.resolve()), CARGO_TARGET_DIR=str(cargo_target_dir))
    subprocess.run(["cargo", "build", "--release", "--locked", "--target", target], cwd=source, env=env, check=True)

    suffix = ".exe" if "windows" in target else ""
    built = cargo_target_dir / target / "release" / f"pyapp{suffix}"
    name = f"music-reshelf-{version}-{TARGETS[target]}{suffix}"
    out_dir.mkdir(parents=True, exist_ok=True)
    if "apple" in target:
        return write_executable_zip(built, name, out_dir / f"{name}.zip")
    launcher = out_dir / name
    shutil.copy2(built, launcher)
    return launcher


def write_executable_zip(built: Path, name: str, target: Path) -> Path:
    """Zip `built` as `name` with the executable bit set.

    A browser download loses the bit, so a bare binary would not open on double-click; Archive Utility on macOS
    restores it from the zip entry's Unix mode.
    """
    entry = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
    entry.create_system = 3  # Unix, so unzip tools read the mode below
    entry.external_attr = (stat.S_IFREG | 0o755) << 16
    entry.compress_type = zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(entry, built.read_bytes())
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--wheel", type=Path, required=True, help="the music_reshelf wheel to embed")
    parser.add_argument("--target", required=True, choices=sorted(TARGETS), help="Rust target triple")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="folder for the launcher (default: dist/)")
    parser.add_argument("--work", type=Path, default=ROOT / "build" / "pyapp",
                        help="folder for the PyApp source and cargo output (default: build/pyapp/)")
    args = parser.parse_args()
    if not args.wheel.is_file():
        fail(f"no wheel at {args.wheel}")
    print(build(args.wheel, args.target, args.out, args.work))
    return 0


if __name__ == "__main__":
    sys.exit(main())
