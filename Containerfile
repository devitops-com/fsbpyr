# A Debian trixie build environment, for the architecture it is built for (amd64 or arm64):
# `make bootstrap` uses it on hosts other than Debian trixie (tools/bootstrap.sh). The checkout
# is mounted at /src and dist/fsbpyr lands in it; a volume keeps uv's cache, its Pythons,
# fsbpyr's runtime and the clang/lld 23 bootstrap.sh fetches between runs.
FROM docker.io/library/debian:trixie@sha256:a6a49c76a9f57125e5351d1fabd20e68b6ee5a0d4a2346dc95e793f240f081c9 AS build

# Everything but uv, Python and clang/lld 23 from Debian's own packages. The runtime links with
# LLVM's clang/lld 23, which bootstrap.sh fetches with curl and unpacks with zstd
# (tools/release/llvm23); trixie's clang, lld and compiler-rt 22 are not installed.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git make zstd \
    && rm -rf /var/lib/apt/lists/*

# uv of the container's architecture (TARGETARCH: amd64 or arm64; `podman build --arch arm64`),
# at the version tools/release/uv.version names, from its release tarball, downloaded in up to 5
# tries by tools/release/download.sh (from the checkout, the build's context), and checked
# against the SHA-256 that astral-sh/uv publishes for it. It installs the Python pinned in
# .python-version.
ARG TARGETARCH
ARG UV_VERSION=0.14.0
ARG UV_SHA256_AMD64=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9
ARG UV_SHA256_ARM64=8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef
COPY tools/release/download.sh /tmp/download.sh
RUN case "$TARGETARCH" in \
        amd64) name=uv-x86_64-unknown-linux-gnu; sha256=$UV_SHA256_AMD64 ;; \
        arm64) name=uv-aarch64-unknown-linux-gnu; sha256=$UV_SHA256_ARM64 ;; \
        *) echo "unsupported architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && sh /tmp/download.sh \
        "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/$name.tar.gz" \
        /tmp/uv.tar.gz \
    && echo "$sha256  /tmp/uv.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/uv.tar.gz --strip-components=1 -C /usr/local/bin "$name/uv" "$name/uvx" \
    && rm /tmp/uv.tar.gz /tmp/download.sh

# The environment outside the checkout: the host's .venv is left alone.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_INSTALL_DIR=/root/.cache/uv-python
WORKDIR /src

# The full test suite's environment (`make test-container`): the build stage plus what
# tools/test-setup.sh adds, with uv's Pythons in the home of `tester`, whom the suite runs as.
# No podman here: the tests that need one are left out with `-m "not podman"`. The project
# environment is the checkout's own .venv, as the tests expect: the build stage's /opt/venv is
# unset, since uv runs the tests start for their fixture projects would otherwise sync into it.
FROM build AS test
COPY tools/test-setup.sh /usr/local/sbin/test-setup.sh
RUN bash /usr/local/sbin/test-setup.sh \
    && mkdir /home/tester/downloads /home/tester/.cache \
    && chown tester: /home/tester/downloads /home/tester/.cache
ENV UV_PROJECT_ENVIRONMENT= \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/home/tester/.cache/uv-python
USER tester
WORKDIR /home/tester/src
