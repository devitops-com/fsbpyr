#!/bin/sh
#
# download.sh — download a URL into a file with curl, in up to 5 tries.
#
#     sh tools/release/download.sh URL FILE
#
# For the shell's downloads from GitHub (install-uv.sh, the Containerfile's uv, bootstrap.sh's
# LLVM), which are either fast or fail for some reason of the server's. Each try is one curl that
# fails on an HTTP error, follows redirects, and gives up after 10 seconds without a connection
# or 10 seconds below 1 byte a second (no data); it writes FILE from its first byte. A failed try
# is reported on stderr with curl's exit status, and the next one starts at once. After the
# fifth, FILE is removed. Nothing on stdout. Runs under dash (the workflows' Debian trixie
# containers). Exit status: 0 downloaded, 1 failed, 2 bad usage.
set -eu

TRIES=5
IDLE_S=10  # seconds without a connection, or without data, after which a try is given up

[ $# -eq 2 ] || { echo "usage: download.sh URL FILE" >&2; exit 2; }
url="$1"
file="$2"

try=1
while :; do
    status=0
    curl -fsSL --connect-timeout "$IDLE_S" --speed-time "$IDLE_S" --speed-limit 1 \
        -o "$file" --url "$url" || status=$?
    [ "$status" -ne 0 ] || exit 0
    echo "download.sh: try $try of $TRIES failed (curl exit status $status): $url" >&2
    [ "$try" -lt "$TRIES" ] || break
    try=$((try + 1))
done
rm -f -- "$file"
echo "ERROR: cannot download $url: $TRIES tries failed" >&2
exit 1
