#!/bin/sh
#
# install-uv.sh — install the uv that tools/release/uv.version names, for this machine's
# architecture, into a directory.
#
#     sh tools/release/install-uv.sh BINDIR
#
# uv.version is one line: the uv release, then the SHA-256 of its x86_64 and of its aarch64
# Linux glibc tarball. The tarball comes from uv's GitHub release, in up to 5 tries
# (download.sh), and is checked against the digest recorded here before anything is unpacked;
# BINDIR gets uv and uvx. Every step's exit status is checked: one that fails stops the script
# with a message that names it. A failed download, a digest that does not match and a tarball
# without uv or uvx leave BINDIR as it was. Prints the uv version on stdout once uv and uvx are
# installed, which is what release CI sets FSBPYR_UV_VERSION to. FSBPYR_UV_URL replaces the
# download URL (tests). Runs under dash (the workflows' Debian trixie containers). Exit status:
# 0 installed, 1 failed, 2 bad usage.
set -eu

[ $# -eq 1 ] || { echo "usage: install-uv.sh BINDIR" >&2; exit 2; }
bindir="$1"
here="$(dirname -- "$0")"

fail() { echo "ERROR: $*" >&2; exit 1; }

read -r version sha_x86_64 sha_aarch64 < "$here/uv.version" \
    || fail "cannot read $here/uv.version"
arch="$(uname -m)" || fail "uname -m failed"
case "$arch" in
    x86_64) sha256="$sha_x86_64" ;;
    aarch64) sha256="$sha_aarch64" ;;
    *) fail "no uv is pinned for $arch" ;;
esac
[ -n "$sha256" ] || fail "uv.version has no digest for $arch"

name="uv-$arch-unknown-linux-gnu"
url="${FSBPYR_UV_URL:-https://github.com/astral-sh/uv/releases/download/$version/$name.tar.gz}"
scratch="$(mktemp -d)" || fail "cannot make a temporary directory"
trap 'rm -rf "$scratch"' EXIT
sh -- "$here/download.sh" "$url" "$scratch/uv.tar.gz" || fail "cannot download uv $version"
echo "$sha256  $scratch/uv.tar.gz" | sha256sum -c - >&2 \
    || fail "uv's tarball does not have the SHA-256 that uv.version records for $arch"
tar -xzf "$scratch/uv.tar.gz" -C "$scratch" "$name/uv" "$name/uvx" \
    || fail "cannot unpack $name/uv and $name/uvx from uv's tarball"
mkdir -p -- "$bindir" || fail "cannot make $bindir"
mv -f -- "$scratch/$name/uv" "$scratch/$name/uvx" "$bindir/" \
    || fail "cannot install uv and uvx into $bindir"
echo "$version"
