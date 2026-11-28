"""The builds of local projects a test run made, removed from uv's cache when the run ends: the
tests build their fixture projects (and fsbpyr) from new temporary copies every time, and uv
keeps every build. What it downloaded from an index stays.

A session removes at its end what was cached since it started (tests/conftest.py), unless
PRUNE_LATER is set. `make test-pythons` runs sessions side by side, and each would remove the
builds the others are using, so their sessions leave theirs (tools/test-session.sh sets it) and
the target removes everything cached since it started, once, after the last session has ended:

    python -m tests.support.local_builds SECONDS

where SECONDS is that start, in seconds since the epoch. On a problem it prints one line, as a
session does; it exits 0 either way, since a cache that could not be cleaned fails no run."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

# Set (to any value) for a session whose caller removes its builds after it has ended
PRUNE_LATER = "FSBPYR_TEST_PRUNE_LATER"
PROBLEM = "uv's cache keeps this run's builds"  # the line on a problem, before the problem


def prune(since: float) -> str | None:
    """Removes the builds of local projects uv cached since ``since`` (seconds since the epoch):
    its path and editable sources, and wheels installed by URL (the tests' are files of theirs),
    with the unpacked wheels they link to. Not `uv cache prune`: that waits for the cache lock,
    which the `uv run` around the tests holds. The problem, if any."""
    uv = shutil.which("uv")
    if uv is None:
        return None
    found = subprocess.run([uv, "cache", "dir"], capture_output=True, text=True, check=False)
    if found.returncode != 0:
        return found.stderr.strip()
    cache = Path(found.stdout.strip())
    entries = [*cache.glob("sdists-v*/path/*"), *cache.glob("sdists-v*/editable/*"),
               *cache.glob("wheels-v*/url/*")]  # fmt: skip
    try:
        for entry in entries:
            if not entry.is_dir() or entry.stat().st_mtime < since:
                continue
            unpacked = {Path(directory, name).resolve()
                        for directory, names, files in os.walk(entry)  # links not followed
                        for name in (*names, *files) if Path(directory, name).is_symlink()}
            for wheel in unpacked:
                if wheel.parent.name.startswith("archive-v") and wheel.is_dir():
                    shutil.rmtree(wheel)
            shutil.rmtree(entry)
    except OSError as error:
        return str(error)
    return None


def main(arguments: list[str]) -> int:
    """``arguments``: the one time since which builds are removed, in seconds since the epoch."""
    try:
        (since,) = (float(argument) for argument in arguments)
    except ValueError:
        print("usage: python -m tests.support.local_builds SECONDS_SINCE_THE_EPOCH",
              file=sys.stderr)  # fmt: skip
        return 2
    if problem := prune(since):
        print(f"{PROBLEM}: {problem}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
