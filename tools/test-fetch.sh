#!/usr/bin/env bash
#
# test-fetch.sh — fill uv's cache with everything the tests install, before the tests run.
#
#     bash tools/test-fetch.sh        (or: make test-fetch)
#
# uv has no command that downloads without installing, so each project is installed once into a
# temporary directory, which is removed at the end. Nothing is written into the projects.
#   - the repository's own environment and the fixture projects: on 3.12, 3.13, 3.14 and 3.15
#   - the corpus apps: on the default Python only (owner, 2026-11-28)
# It says which project it is at: on a terminal in one line that it rewrites, otherwise a line
# each. A project that has no wheel for a Python is left out, as the tests leave it out. Any
# other failure shows uv's message, and the script ends with status 1.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
pythons=(3.12 3.13 3.14 3.15)
default_python="$(cut -d. -f1,2 .python-version)"
build_platform="$(uname -m)-manylinux_2_34"  # what `fsbpyr build` asks uv for (targets.py)
fixtures=(tests/fixtures/projects/*/uv.lock)
corpus=(tests/corpus/*/uv.lock)
total=$(( ${#pythons[@]} * (1 + ${#fixtures[@]}) + ${#corpus[@]} ))
step=0
left_out=()
failed=()

# The temporary directory is made in TMPDIR (or /tmp) and removed when the script ends. The
# removal changes into TMPDIR and removes the directory there by its name, so that rm -rf never
# gets an absolute path; if it cannot change into TMPDIR, it removes nothing.
tmp_parent="${TMPDIR:-/tmp}"
tmp="$(mktemp -d -p "$tmp_parent")"
tmp_name="$(basename "$tmp")"
remove_tmp() {
    cd "$tmp_parent" || return
    rm -rf "${tmp_name:?}"
}
trap remove_tmp EXIT

# progress PYTHON PROJECT: where the script is.
progress() {
    step=$((step + 1))
    if [ -t 1 ]; then
        printf '\r[%d/%d] Python %s: %s\033[K' "$step" "$total" "$1" "$2"
    else
        printf '[%d/%d] Python %s: %s\n' "$step" "$total" "$1" "$2"
    fi
}

# install PYTHON PROJECT [UV FLAGS...]: one `uv sync` into the temporary environment.
install() {
    local python="$1" project="$2" output
    shift 2
    if output="$(UV_PROJECT_ENVIRONMENT="$tmp/venv" uv sync --locked --quiet \
            --no-install-project --python "$python" --project "$project" "$@" 2>&1)"; then
        return
    fi
    if [[ "$output" == *"source distribution or wheel for the current platform"* ]]; then
        left_out+=("$project ($python)")
    else
        printf '\n%s\n' "$output" >&2
        failed+=("$project ($python)")
    fi
}

# install_project PYTHON PROJECT: as the tests' comparison environments have it
# (tests/support/differential.py), and again with the wheels a build stages.
install_project() {
    progress "$1" "$2"
    install "$1" "$2" --no-dev --no-default-groups
    install "$1" "$2" --no-dev --no-default-groups --python-platform "$build_platform"
}

for python in "${pythons[@]}"; do
    progress "$python" "the repository"
    install "$python" .
    for lock in "${fixtures[@]}"; do
        install_project "$python" "$(dirname "$lock")"
    done
done

for lock in "${corpus[@]}"; do
    install_project "$default_python" "$(dirname "$lock")"
done

if [ -t 1 ]; then
    printf '\r\033[K'
fi
if [ ${#left_out[@]} -gt 0 ]; then
    echo "no wheel for that Python, left out as in the tests:"
    printf '  %s\n' "${left_out[@]}" | sort -u
fi
if [ ${#failed[@]} -gt 0 ]; then
    echo "test-fetch.sh: uv could not install:" >&2
    printf '  %s\n' "${failed[@]}" | sort -u >&2
    exit 1
fi
echo "uv's cache holds what the tests install: $total projects, $SECONDS s"
