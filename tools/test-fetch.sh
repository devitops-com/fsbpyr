#!/usr/bin/env bash
#
# test-fetch.sh — fill uv's cache with what the tests install: the repository's environment and
# the fixtures' on 3.12 to 3.15, the corpus apps' on the default Python only (owner, 2026-11-28).
#
#     bash tools/test-fetch.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
tmp="$(mktemp -d)" && trap 'rm -rf "$tmp"' EXIT && declare -A failed=()
fetch() {  # PYTHON PROJECT [FLAGS...]: into $tmp, removed on exit; a failure is named at the end
    UV_PROJECT_ENVIRONMENT="$tmp/venv" uv sync --locked --quiet --no-install-project \
        --python "$1" --project "$2" "${@:3}" || failed["$2 ($1)"]=1
}
apps() {  # PYTHON LOCK...: as make_venv installs them, then for a build's platform (targets.py)
    for lock in "${@:2}"; do for flags in "" "--python-platform=$(uname -m)-manylinux_2_34"; do
        fetch "$1" "${lock%/*}" --no-dev --no-default-groups ${flags:+"$flags"}; done; done
}
for py in 3.12 3.13 3.14 3.15; do fetch "$py" .; apps "$py" tests/fixtures/projects/*/uv.lock; done
apps "$(cut -d. -f1,2 .python-version)" tests/corpus/*/uv.lock
[ ${#failed[@]} -eq 0 ] || echo "test-fetch.sh: uv could not install ${!failed[*]}"
