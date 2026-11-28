#!/usr/bin/env bash
#
# test-session.sh — one session of `make test-pythons`: `make test` on one Python, its output in
# a log file of its own.
#
#     bash tools/test-session.sh LOGS MEMORY PYTHON
#
# make test-pythons runs this once per Python, SESSIONS at a time (xargs -P), in this checkout.
#   - PYTHON is a minor version, 3.12 to 3.15. The default one (.python-version) runs as plain
#     `make test`, in .venv; any other as `make test PYTHON=3.12`, in .venv-3.12.
#   - MEMORY is the session's TEST_MEMORY, in bytes: its share of what the sessions may use.
#   - The session's output goes to LOGS/PYTHON.log, which the next run replaces; `tail -f`
#     follows it. The terminal gets one line when the session starts, with that path, and one
#     when it ends: passed or FAILED, the seconds it took and pytest's last summary line.
#   - pytest's cache provider is off: the sessions share the checkout's .pytest_cache, and pytest
#     rewrites its files there in place, not atomically, when a session ends. The caller's
#     PYTEST_ADDOPTS comes after that option; every other variable given to make reaches the
#     session through MAKEFLAGS or the environment.
#   - The session leaves its builds of local projects in uv's cache (FSBPYR_TEST_PRUNE_LATER):
#     removed at its end, they would include those of the sessions still running, which may be
#     using them. make test-pythons removes them all once the last session has ended
#     (tests/support/local_builds.py).
# The exit status is 0 when the session passed and 1 when it failed.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
logs="$1" memory="$2" python="$3"
log="$logs/$python.log"
default_python="$(cut -d. -f1,2 .python-version)"

# make test's PYTHON=3.X for another Python; nothing for the default one
variant=()
if [ "$python" != "$default_python" ]; then
    variant=("PYTHON=$python")
fi

mkdir -p "$logs"
echo "$python: started; its log: $log"
start=$(date +%s)
if FSBPYR_TEST_PRUNE_LATER=1 make --no-print-directory test "${variant[@]}" TEST_MEMORY="$memory" \
        PYTEST_ADDOPTS="-p no:cacheprovider ${PYTEST_ADDOPTS:-}" >"$log" 2>&1; then
    verdict=passed status=0
else
    verdict=FAILED status=1
fi
seconds=$(( $(date +%s) - start ))

# pytest's last summary line, such as "=== 2 failed, 1300 passed in 285.17s (0:04:45) ===",
# without its rules. A session that ended before pytest summed up has none.
summary="$(grep -E '^=+ .+ in [0-9.]+s( \([0-9:]+\))? =+$' "$log" | tail -n 1 \
    | sed -E 's/^=+ //; s/ =+$//' || true)"
echo "$python: $verdict after $seconds s; pytest: ${summary:-no summary line in its log}"
exit "$status"
