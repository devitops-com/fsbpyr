# Contributing

Bug reports and pull requests are welcome. A vulnerability goes to a private report, as
[`SECURITY.md`](SECURITY.md) describes, not to an issue.

## Packaging fixes

Every packaging fix (a module, file or library that a built executable lacks or gets wrong)
adds a fixture or corpus test that fails without the fix: a project under
`tests/fixtures/projects/` that the end-to-end tests build and run, or an app in the corpus
(`tests/corpus`, with the rules in its README). A bug found once stays tested.

## Building from source

A checkout needs `make` and [uv](https://docs.astral.sh/uv/). On Debian trixie it also needs
the Python that `.python-version` pins (`uv python install "$(cat .python-version)"`), `curl`
and `zstd`; on any other Linux x86-64 or aarch64 host, [podman](https://podman.io) instead. No
target installs or updates a tool: a missing one is named, and the target stops. `make help`
lists the targets. To install a release instead, see
[Installing](https://github.com/devitops-com/fsbpyr/wiki/User-Installing).

```
make bootstrap   # once: from source to an installed fsbpyr
make build       # dist/fsbpyr, built by the installed fsbpyr
make install     # dist/fsbpyr, its man page and completions under ~/.local
```

The runtime's launcher is linked with clang and lld 23 or newer: the pinned
python-build-standalone release is LLVM 23 bitcode, and trixie ships clang 22. `make bootstrap`
and the targets that build a runtime fetch, once and with `curl` (`tools/release/download.sh`:
up to 5 tries, each given up after 10 seconds without data), the LLVM release tarball for
the host's architecture that `tools/release/llvm23` pins (its version, then the SHA-256 of the
x86-64 and of the aarch64 tarball), check its SHA-256, and unpack what linking needs, about
600 MB, with `zstd` into `${XDG_CACHE_HOME:-~/.cache}/fsbpyr/toolchains`. With
`FSBPYR_LLVM23=0` they use a clang and lld 23 or newer on `PATH` instead, with `llvm-profdata`
and `llvm-cov` beside that clang.

**`make bootstrap`** (`tools/bootstrap.sh`) takes a checkout to an installed fsbpyr:

1. It checks for uv and the Python of `.python-version`; uv may not download that Python
   itself (`UV_PYTHON_DOWNLOADS=never`).
2. It installs the locked dependencies into the checkout's `.venv` and builds the runtime
   (`fsbpyr runtime build`): the pinned CPython from python-build-standalone and a Debian 12
   sysroot (glibc 2.36) are downloaded and checked against their SHA-256, the launcher is
   linked with clang and lld 23 (on aarch64 with compiler-rt's builtins, which have the
   outlined atomics that CPython's aarch64 objects call), and the standard library is
   compiled. This takes a minute or two, once: the runtime is cached in
   `${XDG_CACHE_HOME:-~/.cache}/fsbpyr`.
3. fsbpyr builds itself in three stages: fsbpyr run from source builds `dist/stage1/fsbpyr`,
   that executable builds `dist/stage2/fsbpyr`, and that one builds `dist/stage3/fsbpyr`. Each
   stage must pass `fsbpyr inspect --verify` (its digest is recomputed over the whole file),
   and stages 2 and 3 must be identical byte for byte: builds are reproducible, so a difference
   means fsbpyr does not build itself faithfully, and bootstrap stops there. Stage 3 is copied
   to `dist/fsbpyr`. Of the bootstrap's bytes the project requires only this; that stage 1
   equals stages 2 and 3, and that another machine with the same fsbpyr and uv builds the same
   file, hold today and are checked, but are not required
   ([Self-hosting](https://github.com/devitops-com/fsbpyr/wiki/Dev-Self-Hosting#why-stages-2-and-3-must-be-the-same-bytes)).
4. It runs `make install`.

On Debian trixie all four steps run on the host. On any other host steps 1 to 3 run in a
Debian trixie podman image of the host's architecture, the `Containerfile`'s `build` stage
(Debian's packages and the uv that `tools/release/uv.version` names, checked against its
SHA-256; that uv installs the Python of `.python-version` there), on the checkout mounted into
it; step 4 runs on the host. The container is IPv4-only (`--network pasta:-4`):
on podman's default network, TLS handshakes from Python with GitHub's download host time out.
The podman volume `fsbpyr-cache` keeps uv's cache, its Python, the runtime and clang and lld 23
between runs; each run first upgrades that Python's minor version there to the newest build uv
offers. `FSBPYR_BOOTSTRAP=podman make bootstrap` uses the container on trixie too.

**`make build`** builds the checkout with the installed fsbpyr (`~/.local/bin/fsbpyr`, else
`fsbpyr` on `PATH`) into `dist/fsbpyr`; like every `fsbpyr build`, it runs the new executable
once as a smoke test before it replaces the old one. The installed executable carries its own
runtime, so this needs no compiler, only uv. Without an installed fsbpyr it stops and says to
run `make bootstrap`. The new executable's `--version` is `X.Y.Z-<commit>` when HEAD carries
the tag `vX.Y.Z`, else `untagged-<commit>` (the commit's first 8 hex digits).

**`make install`** installs `dist/fsbpyr` (running `make build` first when it is missing), with
the man page and shell completions it prints:

| File | Installed as |
|---|---|
| the executable | `~/.local/bin/fsbpyr` |
| man page | `~/.local/share/man/man1/fsbpyr.1` (`man fsbpyr` finds it when `~/.local/bin` is on `PATH`) |
| bash completion | `~/.local/share/bash-completion/completions/fsbpyr` (loaded by bash-completion) |
| zsh completion | `~/.local/share/zsh/site-functions/_fsbpyr` (add the directory to `fpath` before `compinit`) |
| fish completion | `~/.local/share/fish/vendor_completions.d/fsbpyr.fish` |

`PREFIX=/usr/local` (as root) installs under another prefix; `BINDIR`, `MANDIR`,
`BASH_COMPLETION_DIR`, `ZSH_COMPLETION_DIR` and `FISH_COMPLETION_DIR` set one location each, and
`DESTDIR` is put before every path, for a staged install. `make uninstall` removes the same
files and takes the same variables; `make bootstrap` passes them on to its `make install`.

**Other Pythons.** `PYTHON=3.12` (3.12 to 3.15, on the command line only) makes `make build`
build that Python's runtime (cached after the first run), then `dist/fsbpyr-3.12` with fsbpyr
run from source in the locked environment `.venv-3.12`. `make bootstrap PYTHON=3.12`
(`tools/bootstrap.sh --python 3.12`) runs steps 1 to 3 for it, into `dist/stage1-3.12` to
`dist/stage3-3.12` and `dist/fsbpyr-3.12`. Neither installs it, and `make install` refuses
`PYTHON`. uv must find that Python and may not download it: install it first
(`uv python install 3.12`). The checks and the tests take `PYTHON` too
([Running the tests](#running-the-tests)).

**Runtimes.** `fsbpyr runtime list` lists the runtime embedded in the running fsbpyr, if any,
then the runtimes in the cache, each with its Python and the glibc its launcher is linked for:
2.34 by default (linked against Debian 12's glibc 2.36, the launcher needs no symbol newer than
2.34), or 2.28 (`fsbpyr runtime build --glibc 2.28`, against Rocky Linux 8.10's sysroot, for
EL8 hosts). fsbpyr run from a checkout or a wheel, not as its own executable, always needs a
runtime in the cache, and a new fsbpyr version may need a new one: a runtime's id covers the
launcher's sources and flags and the pinned downloads. The build then names the
`fsbpyr runtime build` to run. In a checkout,
`uv run --locked fsbpyr runtime build --clang "$(bash tools/bootstrap.sh --llvm23)"` builds the
default Python's runtime with the pinned clang.

## Running the tests

Nothing in the test suite skips: a test either runs or fails, naming the tool or the setting
it lacks. Install everything under "What the tests need" below before you run them, and run
`make test-prereqs` to see what this machine still lacks, all at once. `make check` runs the static checks (ruff and mypy), `make test-ci` the core of the suite,
`make test` all of it but the corpus, and `make test-corpus` the corpus. `make check-c` runs
clang's static analyzer over the launcher's C sources and exits 1 when the analyzer has
findings, which fails full-suite.yml's run. Every target that
checks or tests but `make test-pythons` (every Python) takes `PYTHON=3.X`
(3.12 to 3.15, on the command line only) to run on that Python's variant, but `make test-corpus`
the default one only. The end-to-end tests
use a cached runtime or build one, which needs clang and lld 23 or newer: the `make` targets
put LLVM's clang and lld 23 that `tools/release/llvm23` pins first on PATH (fetched once, see
[Building from source](#building-from-source)); run directly, they fail without a clang 23 on
PATH. `make test-ci` also fails when branch coverage falls below `fail_under` in
`pyproject.toml`.

`make test-fetch` (`tools/test-fetch.sh`; it needs the network) fills uv's cache with what the
tests install: the repository's environment and the fixture projects' on 3.12 to 3.15, and the
corpus apps' on the default Python. uv has no download-only command, so the script installs each
project once into a temporary directory under `TESTTMP`, which it removes, and writes nothing
into the projects; it says which project it is at, names those that have no wheel for a Python
(the tests leave them out) and ends with status 1 on any other failure. No test target runs it,
and with nothing to download it takes seconds: run it on a new machine, after a uv upgrade (a
new uv version can use new cache buckets, where the old entries are not found) or after a lock
file changed, or the tests download while they run, and a corpus test's `uv sync` is stopped
after 300 seconds (`tests/support/differential.py`).

The tiers, from fastest to most complete:

- `make test-ci`: `tests/unit`, `tests/integration` and the core end-to-end tests
  (`test_build`, `test_runtime_app`, `test_imports`, `test_stub_hardening`, `test_multicall`,
  `test_scripts`, `test_loose_directory`, `test_single_script`, `test_install_links`,
  `test_pid1`, `test_unbuffered`, `test_file_overlay`, `test_pipfile_lock`, `test_signing` and
  `test_selfupdate`: real builds of projects, several commands, projects without a build
  system, directories of scripts, single scripts, install links, services as PID 1 with
  unbuffered output, the `__file__` overlay, Pipfile.lock projects, signatures and self
  update), in 8 processes (`JOBS=` to change it), with the coverage check.
- The full suite in CI (`.github/workflows/full-suite.yml`): every test and check there is, so
  that a release (`.github/workflows/release.yml`) only builds and publishes. The release build
  (`.github/workflows/build.yml`) with its smoke test and an independent rebuild compared byte
  for byte; everything but the portability tests and the corpus, as the user `tester` in a
  privileged Debian trixie container with rootless podman, so the root-only,
  supplementary-group and `podman unshare` tests run, in 4 processes (the cores of GitHub's
  runners for public repositories), each test file in one of them, with the kept downloads
  (`FSBPYR_TEST_DOWNLOADS`), so that the runtimes are built once before the workers start, as
  in `make test`; the corpus, in a job of its own; the
  portability tests; and the page-size smoke test (below). It runs only on request (owner,
  2026-11-13): when a release is prepared, on the main commit it is to be made from (`gh
  workflow run full-suite.yml --ref main`), and whenever else it is wanted. Nothing starts it
  by itself: not a pull request, not a merge into main (which requires no check), not a
  schedule. Every run is the whole suite, once per target (x86-64 on `ubuntu-24.04`, aarch64 on
  `ubuntu-24.04-arm`) and Python (the corpus on the default Python only: owner, 2026-11-28; its
  wheels for four Pythons were an 18 GiB cache), with every tool and setting the tests need
  present (nothing skips), and `make release` and the draft job require a green run on main,
  aarch64 jobs included, for the commit a release is made from, in which every job succeeded
  (`tools/release/green-run.sh`: none skipped, none failed under `continue-on-error`). The
  fuzzer runs for 600 s (`FSBPYR_FUZZ_SECONDS`) when `src/fsbpyr/launcher` or `tests/fuzz`
  changed since the last tag, else for 30 s, and the readers of keys for a quarter of that,
  30 s at least; what each finds (`FSBPYR_FUZZ_CORPUS`, and the `-sig`
  directory beside it) is kept in the Actions cache. The launcher
  programs the tests build, and the sanitized runtime's stub, are instrumented for llvm-cov
  (`FSBPYR_LLVM_COV_DIR`), so that every file of the launcher's C code counts, `main.c` and
  `module.c` too; the run's summary shows the report, one row per launcher source, the job's
  reports artifact holds its per-line data (`launcher-coverage.lcov`), and
  `tools/launcher-coverage.py` fails the job below 90% of the lines of fsbpyr's C code, or a file
  of it below 85% (owner, 2026-11-08). A run took 37 to 40 minutes in October 2026, while each suite
  job ran its tests in one process; the job's limit is 60 minutes. Runners of one label differ
  in disk (most have 85 GB free, some 12 GB): the suite and corpus jobs first remove software of
  the runner image they never use and stop at once unless 20 GiB beyond a tenth of the disk are
  free (`tools/runner-disk.sh`), and each logs the most it took.
- The downloads in CI (`.github/workflows/downloads.yml`): `tools/release/download.sh`, which
  makes the shell's downloads from GitHub (up to 5 tries, each given up after 10 seconds without
  data, owner 2026-12-19: those downloads are either fast or fail for some reason of the
  server's), and `tools/release/install-uv.sh`, which installs the pinned uv with it and stops
  with a message at the first step that fails, on an x86-64 and an aarch64 runner in the Debian
  trixie container: the installer fetches the real uv from GitHub, the version it prints must be
  the one `tools/release/uv.version` names and the one `uv --version` names, and that uv runs
  `tests/integration/test_download.py`, which tests both scripts against a local HTTP server. It
  runs on request and on a push, to any branch, that changes one of the two scripts,
  `uv.version`, that test file or the workflow. `tools/bootstrap.sh`'s LLVM download and the
  Containerfile's uv download use the same script and are covered by
  `tests/integration/test_release.py` and `make test-container`, not by this workflow, whose
  paths do not list them.
- `make test`: everything but the corpus, on your machine, in 8 processes (`JOBS=` to change
  it; about 2.5 minutes on 24 cores). A test whose tool or environment is missing fails,
  naming it: root's own directories, a second user, a supplementary group, strace, groff,
  podman and the rest of "What the tests need".
- `make test-pythons`: `make test` on every supported Python (`PYTHONS`, 3.12 to 3.15),
  `SESSIONS` at a time (default 2) in this checkout, the default Python's in `.venv` and the
  others' in `.venv-3.X`. A session that ends starts the next, all run even when one fails, and
  the target fails when any did. The sessions leave the builds of local projects they cached in
  uv's cache, which the target removes once the last has ended. Each session's `TEST_MEMORY` is
  an equal share of 80% of the
  machine's memory, about 25 GiB with two sessions on 62 GiB: one session takes 17.3 GiB there
  with file cache, which the limit counts. The terminal gets a line when a session starts,
  naming its log (`TESTTMP/fsbpyr-test-logs/3.X.log`, kept until the next run), and one when it
  ends: passed or FAILED, its seconds and pytest's summary line. On 24 cores the four took 904 s
  one after the other; two side by side took 290 s for the pair, four 482 s with the cores full
  (owner, 2026-11-28); three at a time are not measured.
- `make test-corpus`: the corpus (`tests/corpus`: 66 applications, each built and compared with
  its venv), on the default Python only (another `PYTHON=3.X` stops it), in 8 processes. It
  needs the network (gigabytes of wheels on a first run, kept in uv's cache), a C compiler
  (`cc`) and the C library's headers (gcc and libc6-dev on Debian), with which the `regex` app
  compiles its extension from its sdist, and up to a few gigabytes of temporary space per app,
  and runs every app contained; about 4 minutes on 24 cores once the wheels are cached.
- `make test-container`: everything but `tests/e2e/test_portability.py` and the corpus in the
  Containerfile's `test` stage, a Debian trixie container where `tools/test-setup.sh` has added
  those things and the suite runs as the user `tester`. It needs only podman, make and uv on
  the host; uv's cache and Pythons and the runtime's pinned downloads (CPython and the
  sysroot's packages, `FSBPYR_TEST_DOWNLOADS`) stay in two podman volumes, so a second run does
  not fetch them again: the summary's "runtime downloads" section says `seeded` or `fetched`
  for each. A run still upgrades uv's Pythons there when uv offers newer builds. The stage has
  no podman, so it runs with `-m "not podman"`, which leaves out the tests that map a second
  range of user ids with `podman unshare`; every other test runs.
  The container is `--privileged` (as in full-suite.yml, for `unshare --pid`; in a rootless
  podman that adds nothing on the host), has the Pythons 3.12 to 3.15 installed with uv and a
  `/var/tmp` tmpfs that allows exec and set-id bits. It copies the checkout (without `.venv` and
  `dist`) into the container, so run it from a checkout with its `.git` directory, not a
  linked worktree.
- Portability (`make test-portability`, `tests/e2e/test_portability.py`; `podman run` on 12
  distributions, 11 on aarch64 where `archlinux:latest` has no image): needs podman and
  llvm-objdump on the host and a `make build` first (it tests that executable's builds of the
  fixtures); not part of `make test-container`. CI runs it per target and Python after the
  suite job.
- The page-size smoke test, on GitHub's arm runners (aarch64 is tested on GitHub only: owner,
  2026-12-19): aarch64 apps booted in a QEMU system VM (`tools/vm-smoke.py`): EL8's kernel
  (64 KiB pages), which the aarch64 runners' 4 KiB kernels cannot test. 16K-page kernels are
  not tested (owner decision 2026-10-27). It needs `qemu-system-aarch64` (TCG, no KVM; the jobs install `qemu-system-arm`) and
  aarch64 executables, because fsbpyr builds only for its host: `tools/vm-smoke.py --app
  PATH... --run 'COMMAND => TEXT'...` (without `--run` it only boots the kernel) copies
  each app into an initramfs on a pinned Debian trixie
  (or `--userland el8`, Rocky Linux 8.10) root file system, runs each command as root over the
  serial console, and fails on the wrong page size, a non-zero exit code or output without
  the text after `=>`. The kernels and root file systems are pinned by URL and SHA-256 in
  `tools/vm-pins.toml` (`FSBPYR_TEST_DOWNLOADS` keeps the downloads, about 150 MB) and
  checked on every use. A busy server (429, 5xx) or a network failure is tried again, up to
  four times. A mirror may drop a pinned file: the script then fails (exit 2) naming the file,
  and so does the CI job, which a release waits for (owner, 2026-11-08: a smoke test that did
  not run has not passed) until the pin is renewed with the new URL and SHA-256 (from
  `Packages.gz` or the repository's `primary.xml`).
  A boot takes under a minute. CI runs it in the `vm-smoke` job after the
  suite job, with the aarch64 executable and two fixtures it builds (`hello`, and `native` with
  two native extensions). It is not part of `make test`: the VM is no pytest test, and
  `tests/unit/test_vm_smoke.py` covers the pin table and the script's own code.
- Mutation testing of the launcher's C code (owner, 2026-11-08): `make mutate FILE=way.c
  TESTS="tests/e2e/test_way_targets.py tests/e2e/test_due.py tests/e2e/test_restore.py"`
  (`tools/mutate-c.py`) changes one operator at a time in that source (a comparison, `&&` and
  `||`, a returned constant, `+ 1` and `- 1`), in a copy of the checkout, and runs the tests
  whose probes compile it after each change; it lists the mutants they let survive, each a test
  missing or a change that does what the code did. A probe-only run builds no runtime, so a
  mutant of `way.c` takes about half a minute. A run past the timeout (four times the first run
  by default) is killed with what it started and printed as `timeout`: a test that builds an app
  rebuilds the runtime for each mutant, and needs `MUTATE_ARGS="--timeout 1800"`. A campaign by hand (`sig.c`, `way.c`,
  `cache.c` above all), never in CI.
- EL8 (glibc 2.28): `make test-el8` runs the stub-dependent tests with
  the EL8 stub (`make test-el8-stub`: the launcher, the `_fsbpyr` contract and native wheels at
  manylinux_2_28, in the EL8 test mode `FSBPYR_TEST_GLIBC=2.28`, in which every `fsbpyr build`
  of a test is `--glibc 2.28` and `tests/e2e/test_el8.py` runs besides, with both runtimes) and
  the portability matrix with apps built for glibc 2.28, on the 12 images and `rockylinux:8` and
  `almalinux:8` (`make test-el8-portability`, podman; EL8 images are in no other run).
  The `el8-*` jobs of `.github/workflows/full-suite.yml` run them in every run of it, per
  target, on the default Python only (every Python's stub is still linked and checked, below),
  with a native-heavy corpus subset (`FSBPYR_CORPUS_APPS`, the mode's `pandas-csv`, `lxml`,
  `pillow` and `scipy`) and, on aarch64, the 64 KiB-page VM smoke test with the EL8 userland
  (`tools/vm-smoke.py --kernel 64k --userland el8`; a pinned file gone from its mirror fails
  it, as it fails the `vm-smoke` job: renew the pin). They gate the release like every other job
  of the full suite (owner, 2026-11-03). Only what differs from a default build is tested: the
  stub. (`tests/e2e/test_el8_use_cases.py`, EL8 builds of a directory of scripts, a single
  script and a project of several commands run on the host, builds the EL8 runtime itself and is
  in none of these lists: `make test` and the full suite run it.) The EL8 stub is linked twice
  from the commit's sources in independent caches (`tools/release/el8-stub.py` checks it needs no
  GLIBC symbol above 2.28 and carries the runtime id its release's fsbpyr expects) and the two
  must be byte for byte identical; a link takes nothing from a tag, so these are the bytes
  `el8.yml` puts in that commit's companion release. The portability and VM jobs build their apps with an
  fsbpyr of the commit tagged, in the job only, as the version it declares (`el8-build`): only a
  release's fsbpyr pairs itself with a stub placed beside it, as users do.
  **`.github/workflows/el8.yml` builds the stubs into a draft of the companion release and tests
  nothing; it is not part of the release and does not gate it**: `release.yml` does not wait for it or know it, and a release
  may have EL8 stubs or not. It starts on the push of a version tag, in parallel with
  `release.yml`, and runs on the tag itself (a workflow that ran in the default branch's context
  and checked out a tag's code was flagged by CodeQL, D46); its `plan` job checks that the tagged
  commit passed `full-suite.yml` (`tools/release/green-run.sh`) and its `stub` job links each
  stub once. Only the `draft` job, after every other job passed, writes: it creates the companion release `el8-vX.Y.Z`
  as a draft on the tag `el8-vX.Y.Z`, which `make release` pushed with `vX.Y.Z` on the same
  commit (GitHub refuses the workflow's token a release or tag whose target is a commit that
  changes a workflow file, as a release's merge often does), uploads the eight `fsbpyr-stub-3.X-<target>-glibc2.28.xz` and
  `SHA256SUMS-glibc2.28` to it and attests them, with `--latest=false`, so that `releases/latest`
  keeps pointing at `vX.Y.Z`. `make release-sign` signs and publishes it (it becomes immutable). It does not touch the
  release `vX.Y.Z`: an immutable release accepts no later upload, which is why the stubs are not
  attached to it (REL-1). A rerun that finds `el8-vX.Y.Z` published with the same sums publishes
  nothing, one that finds other sums fails (a published release cannot be changed), and one that
  finds a draft fails too, as it may be the one waiting for the signature: delete a failed run's
  by hand (`gh release delete el8-vX.Y.Z --yes`). A version has EL8 stubs when the release
  `el8-vX.Y.Z` exists; `make release-check` verifies it (and prints `skip: no EL8 stubs` when
  there is none). To publish them for a tag that has no companion release, or to retry a failed run, dispatch the workflow on the tag's ref: `gh workflow run
  el8.yml --ref vX.Y.Z` (or Actions, EL8, Run workflow, choosing the tag; it has no inputs, and
  dispatched on a branch the plan job finds no tag and nothing runs). Everything runs from the
  tag, workflow file included, so the tag must have the EL8 support (`fsbpyr runtime build
  --glibc`, `tools/release/el8-stub.py`, `tests/support/baseline.py`, el8.yml itself); an older
  one fails in the first job with a message. On a 24-core machine `make test-el8-stub` takes about 3.5 minutes with 4 processes
  (the EL8 and default runtimes linked from cached downloads) and `make test-el8` about 3
  minutes once the runtimes and images are cached. On the runners (v0.30.0's run, when these
  jobs were still `el8.yml`'s) the stub-dependent tests took 7.5 to 9 minutes, every other EL8
  job 1 to 4.5, about 65 runner-minutes in all.

### What the tests need

Install these before you run the whole suite; a subset needs only what its tests use, and a
test that lacks something fails with a line that names the Debian package or the setting.
`tools/test-setup.sh` installs most of it in the Containerfile's `test` stage and in the
full-suite container, and `make test-prereqs` lists what this machine lacks.

Tools (Debian package in parentheses; on Debian trixie `apt-get install git make gcc binutils
llvm-22 strace groff-base zstd tar xz-utils curl wget openssl libssl-dev jq time dash bash
busybox util-linux coreutils podman uidmap passt` installs all of them but uv and LLVM 23):

- `git` (git) and `make` (make);
- `uv` at the version `tools/release/uv.version` names (not packaged), with the Pythons 3.12 to
  3.15 it runs the tests on: `uv python install 3.12 3.13 3.14 3.15` (the tests never let uv
  download one); `uv python install --upgrade 3.12 3.13 3.14 3.15` moves them to the newest
  builds that uv offers, with that uv the ones `make test-container` uses;
- clang and lld 23 (not packaged), with LLVM's `llvm-profdata` and `llvm-cov` in the same
  directory (`test_launcher_coverage.py` reads its profiles with them; fsbpyr's LLVM 23 has
  both): the `make` targets put LLVM 23 first on PATH; run directly, put fsbpyr's own
  (`bash tools/bootstrap.sh --llvm23`) there;
- `cc` (gcc), `readelf` and `objdump` (binutils), `llvm-objdump` (llvm-22, or LLVM 23's own);
- `strace` (strace) and `groff` (groff-base);
- `zstd` (zstd), `tar` (tar), `xz` (xz-utils), `curl` (curl), `wget` (wget) and `jq` (jq);
- `time` (time), GNU time at `/usr/bin/time`, with which `make perf` reads a peak resident set;
- `openssl` (openssl) and its headers (libssl-dev), both 3.5 or newer (Debian 13 has 3.5.7);
- `dash` (dash), `bash` (bash) and `busybox` (busybox), which install.sh's tests run it under;
- `unshare` and `prlimit` (util-linux), and `ls` (coreutils);
- `podman` (podman, with uidmap and passt), rootless: your user needs ranges in `/etc/subuid`
  and `/etc/subgid`.

The environment:

- a normal user, not root: root ignores file modes and owns `/usr`, and the ownership tests
  need a user (a few tests assert root's own behaviour and run as either);
- at least one supplementary group (`tools/test-setup.sh` makes the group `testers`);
- user namespaces for unprivileged users: `unshare -r true` works (on Ubuntu,
  `kernel.apparmor_restrict_unprivileged_userns=0`);
- `no_new_privs` unset, and `TMPDIR` (`make`: `TESTTMP`, default `~/tmp`) on a file system that
  allows set-id bits (not `nosuid`; `/tmp` is often a `nosuid` tmpfs);
- a file system there that takes 999-byte symlink targets (ext4, XFS or a tmpfs), with at least
  10% of it free;
- a directory in `/tmp` that root owns (`sudo mkdir -m 755 /tmp/fsbpyr-test-root-owned`), and
  a searchable directory of another user that is not root under `/var/lib`, `/etc`,
  `/var/spool` or `/home` (`/var/lib/fsbpyr-other`; `tools/test-setup.sh` makes both);
- a glibc host, and the network (python-build-standalone, the sysroot's packages and wheels
  are fetched once and kept).

A case that does not apply to the Python, the target or the mode is not part of the run: its
test is not generated or is left out (`-m "not podman"` in the stub-only environments, the
packages without a wheel in `tests/support/no-wheels.txt`), or it asserts the behaviour of that
case. The one place where tests fail by design is user-mode QEMU (arm64 checks on an x86-64
host): `/proc` shows the emulator, so
`tests/unit/boot/test_mp.py::test_children_of_any_other_program_are_refused` fails there. That is a limitation of the emulation, not a skip.

## Before merging

Merging into main requires no check, and neither a pull request nor its merge starts the full
suite (owner, 2026-11-13): a pull request gets CodeQL only (and its branch `downloads.yml`
when it changes what that tests, above), and the full suite runs when a release is prepared or
when asked for. So test locally first: `make check`, `make test`, and
`make test-container`, which runs the suite as the CI container runs it (as the user `tester`,
on Debian trixie), where a change to the tests' setup, a workflow or the container shows its
failures before the full suite does. A merge batch, several pull requests that go in together,
is tested as the tree they make together.

## Documentation-only changes

A change to documentation only (`*.md` files, `docs/` and `wiki/`) needs no full suite of its
own. Never put a CI skip instruction (`[skip ci]` and the like) in a merge commit's message:
GitHub applies it to a tag pushed on that commit too, so release.yml would not run, and `make
release` refuses such a commit. Before merging, run the tests that read
documentation: `uv run pytest tests/unit/test_cli_docs.py tests/unit/test_wiki.py`
(the README's quickstart and `docs/compatibility.md`'s tables against the code, that the
commands under [Verifying a release](#verifying-a-release) name no version, and that every link
of the wiki's pages has its target), and `uv run pytest
tests/e2e/test_build.py -k quickstart` when the README's quickstart changed. A release made
from such a commit stands on the run of the newest commit of main before it that full-suite.yml
passed: `tools/release/green-run.sh`, which `make release` and the draft job use, accepts it
only when nothing but documentation changed since, and names that run. After a change to code,
tests, configuration (`pyproject.toml`, `uv.lock`, the workflows, the Makefile) or the release
tools, a release needs a run of its own commit.

## The wiki

The [wiki](https://github.com/devitops-com/fsbpyr/wiki) holds the User Guide and the
Developer Guide. Its pages live here, in `wiki/`, and change with the code they describe, in
the same pull request. The GitHub wiki and the GitLab wiki are their published copy and are
never edited by hand.

- **Pages** are `wiki/*.md`. They link the way files of the repository do, so they read in the
  repository too: another page as `Page.md` or `Page.md#heading`, a file or directory of the
  repository as `../src/fsbpyr/build.py#L120-L140` or `../tools/`, a heading of a Markdown file
  as `../docs/format.md#heading`. `@VERSION@` stands for the release the published wiki
  describes. `_Sidebar.md` is the table of contents (each guide's pages and their order, which
  the PDFs follow); `_Footer.md` is shown on every page of the GitHub wiki.
- **Diagrams** are Graphviz sources in `wiki/diagrams/`; a page shows `images/<name>.svg`. The
  import graphs (`images/arch-subsystems.svg`, `images/arch-modules-*.svg`) are drawn from
  `src/fsbpyr`. Nothing drawn is kept: images and PDFs are made when the wiki is built, and
  git ignores PNGs and PDFs under `wiki/`. An image that is not drawn goes in `wiki/images/`,
  as an SVG. A diagram too wide for the text width of a portrait page asks for a landscape page
  of its own in the PDFs with `graph [class="landscape"]` in its source; the wiki shows it as
  it is.
- `make wiki-lint` checks that every link of the pages has its target: the page and heading,
  the file or directory and the lines, the diagram. `tests/unit/test_wiki.py` runs the same
  check, so a broken link fails the tests.
- `make wiki-build` builds the wiki of this checkout into `dist/wiki/site` as it would be
  published: the pages with wiki links and with links into the repository (at the tag
  `v<version>` here; a wiki published from main links at its commit), the drawn diagrams, and
  `fsbpyr-User-Guide.pdf` and
  `fsbpyr-Developer-Guide.pdf`. A page missing from the sidebar, a page whose first heading is
  not its only H1, or raw HTML stops the build. It needs Graphviz, rsvg-convert, pandoc 3,
  LuaLaTeX with the TeX packages `tools/wiki/pdf/check-toolchain.sh` lists, pdfinfo and the
  DejaVu fonts; a missing piece is named with the package to install.

### Publishing the wiki

An admin publishes the wiki from a checkout that can push to both wikis (SSH). Publishing
needs no release: the wiki describes the code of a release, and documentation changes on main
are published whenever they are ready.

```sh
make wiki-publish                # main, when it ships the newest release's code
make wiki-publish VERSION=X.Y.Z  # the wiki of the release tag vX.Y.Z
make wiki-publish DRY_RUN=1      # build and commit, but push nothing
```

Without `VERSION` it builds main as GitHub has it, when nothing of what goes into a release
changed since the newest release tag: `src/`, `pyproject.toml`, `uv.lock`, `.python-version`
and `tools/release/`, Markdown files there excepted (`RELEASED` in `tools/wiki/publish.py`). Then main ships that release's
code, and the wiki describes it. Otherwise it refuses, naming the first such file; main's wiki
is then published after the next release, and the release's own wiki can still be published
with `VERSION`. Changes anywhere else (the documentation, the Makefile, the tests, CI, the
wiki's tools) never need a release before the wiki is published. The pages' links into the
repository point at the commit of main they come from. With `VERSION=X.Y.Z` it builds from the
tag's own tree, with that tag's tools, so the wiki describes exactly that release; it refuses a
tag whose tree has no `wiki/`. Both build with the tree's own tools (`git archive`) and refuse
a release tag GitHub does not have. The same build goes to the GitHub and the GitLab wiki; only
names differ where the wikis need them (GitLab's front page and sidebar are `home.md` and
`_sidebar.md`, copies of `Home.md` and `_Sidebar.md`). Nothing is pushed until both are ready;
then GitLab is pushed, then GitHub. A wiki that already has the build gets no commit: the same
commit gives the same files.

Every publish commit ends with `Published-From: vX.Y.Z <commit>`: the release whose code the
wiki describes and the commit its pages come from. `VERSION=X.Y.Z` does not publish the tag's
own pages over pages of the same release from main, which would undo the documentation changes
made since the tag, unless `FORCE=1`. A wiki with a commit after
the last of those was changed by hand: `make wiki-publish` lists those commits and stops.
Make the change in `wiki/` instead, or publish with `FORCE=1` to replace them; `FORCE=1` is
needed once, for a wiki that was never published this way. It also stops before publishing an
older release over the newer one a wiki has, unless `FORCE=1`. `VERSION`, `FORCE=1` and
`DRY_RUN=1` count only on the make command line.

## Verifying a release

A release's executables are built by GitHub Actions from its `vX.Y.Z` tag (`release.yml`, which
runs `build.yml`) and attested there. A pushed tag never moves, and every release from 0.19.0 on
stays published as it is: a version whose release fails is burned, and the fix comes as the
next version. The steps below take the latest release's `fsbpyr-3.14-x86_64-linux-gnu`; another
asset works the same. They need curl, git, gh, uv and python3, and the rebuilds run only on a
machine of the asset's architecture, since fsbpyr builds for its host.

The attestation comes first, before anything runs the file. It shows that this repository's
release workflow built the file from the tag:

```
asset=fsbpyr-3.14-x86_64-linux-gnu   # or another, such as fsbpyr-3.12-aarch64-linux-gnu
tag="$(gh release view --repo devitops-com/fsbpyr --json tagName --jq .tagName)"
curl -fLo "$asset" "https://github.com/devitops-com/fsbpyr/releases/download/$tag/$asset"
gh attestation verify "$asset" --repo devitops-com/fsbpyr \
  --signer-workflow devitops-com/fsbpyr/.github/workflows/release.yml --source-ref "refs/tags/$tag"
```

If it fails, stop there. `make release-check` makes the same check for every executable of a
release.

**(a) The executable rebuilds itself** from the tag, with the uv that built it. uv builds the
project's wheel, stamping its own version into the wheel's metadata, and installs every
distribution, so another uv can give other bytes from identical sources. The executable
records its uv (`uv` in `fsbpyr inspect`,
`.uv` in `--json`), the one that the tag's `tools/release/uv.version` names. If yours differs,
`sh src/tools/release/install-uv.sh DIR` installs that uv into `DIR`, checked against its
SHA-256: put `DIR` first on `PATH` and run the rest again. uv also needs the asset's Python
(`uv python install 3.14`).

```
chmod +x "$asset"
git clone --branch "$tag" https://github.com/devitops-com/fsbpyr.git src
want="$(./"$asset" inspect "$asset" | awk '$1 == "uv" { print $2; exit }')"
[ "$(uv --version | cut -d' ' -f2)" = "$want" ] || echo "install uv $want first: this uv differs"
python="${asset#fsbpyr-}"; python="${python%%-*}"   # the asset's Python: 3.14, 3.12, ...
(cd src && ../"$asset" build . --python "$python" -o ../rebuilt)
cmp "$asset" rebuilt && echo identical
```

`--python` makes the executable rebuild itself with the runtime it carries. Without it the
checkout's `.python-version` decides, and an executable of another Python hands the build to
that Python's executable of the same release, which it fetches. This checks the payload:
fsbpyr's code and its dependencies are what the tag says. It cannot vouch for the launcher,
CPython and the standard library: an fsbpyr executable builds with the runtime it carries,
copying them from itself ([D4](docs/IMPLEMENTATION_PLAN.md#2-key-decisions)), so a changed
launcher would pass.

**(b) An independent rebuild from source** checks those too. It compiles the launcher from the
tag's sources and links it with the clang and lld that the tag pins (`tools/release/llvm23`);
CPython, which the launcher links in, and the standard library, which is compiled to bytecode,
come from the python-build-standalone archive that the tag pins by SHA-256. So (b) proves the
launcher, and that CPython and the standard library are that pinned build; it does not compile
CPython. `tools/bootstrap.sh --from-source` runs steps 1 to 3 of `make bootstrap`
([Building from source](#building-from-source)) and installs nothing. With `FSBPYR_UV_VERSION`
it refuses any other uv. A new `XDG_CACHE_HOME` makes it fetch everything again and link the
runtime in this run: a runtime already cached under the same id would be reused, and the id
does not cover the clang that linked it. uv must find, without downloading it, the Python of
the tag's `.python-version` for the default asset (`uv python install "$(cat src/.python-version)"`)
or any patch release of the asset's Python for another (`uv python install 3.12`); curl and
zstd fetch clang and lld.

```
if [ "$python" = "$(cut -d. -f1,2 src/.python-version)" ]; then variant=; else variant="-$python"; fi
XDG_CACHE_HOME="$PWD/cache" FSBPYR_UV_VERSION="$want" \
  bash src/tools/bootstrap.sh --from-source ${variant:+--python "$python"}
cmp "$asset" "src/dist/stage3$variant/fsbpyr" && echo identical
```

The full suite runs the same rebuild in `build.yml`'s `reproduce` job, in a Debian trixie
container, for every Python and both targets, as another user, from another path, with other
caches and umask 077; its `compare` job checks the result against the build byte for byte. A
release is made only from a commit whose full suite passed, and its build (`make bootstrap`
on the tag, then `make build` for the default Python) differs from the full suite's only in the
tag it records. The release build's log lists the image digest, the uv version, the LLVM pin
and the version of `xz-utils`; it installs nothing from Debian but ca-certificates, git, curl,
xz-utils, make and zstd. The launcher's bytes depend on the clang and lld that link it:
`fsbpyr inspect` lists the launcher's `.comment` lines, which name them, as `toolchain`.

An executable also records the version of the fsbpyr that built it (`built with` in
`fsbpyr inspect`), so an fsbpyr of another version, or of an untagged commit, gives a different
file from the same sources; such a build works the same, only the bytes differ. For the
releases from 0.19.0 to 0.27.0, the README.md of the tag describes how to verify that release.

Each executable also has an SBOM, `<asset>.cdx.json` (CycloneDX 1.6, made by
`tools/release/sbom.py` from `fsbpyr inspect --verify --json`). It lists the executable with its
SHA-256, fsbpyr, CPython, the libraries the runtime links statically (OpenSSL, SQLite, expat,
zlib and zstd with the CPEs that vulnerability scanners match them by, and libmpdec) and the
distributions from an index with their SHA-256. `release.yml` attests it to its executable:

```
curl -fLO "https://github.com/devitops-com/fsbpyr/releases/download/$tag/$asset.cdx.json"
gh attestation verify "$asset" --repo devitops-com/fsbpyr --predicate-type https://cyclonedx.org/bom \
  --signer-workflow devitops-com/fsbpyr/.github/workflows/release.yml --source-ref "refs/tags/$tag"
./"$asset" inspect --verify --json "$asset" | python3 src/tools/release/sbom.py - | cmp - "$asset.cdx.json"
```

The last line makes the SBOM again from the executable, with the tag's `sbom.py` (standard
library only), and compares it with the published file. `make release-check` makes the
attestation check for every executable, and the full suite's `compare` job checks that the
rebuild's SBOM, made the same way, is the build's byte for byte; nothing in the repository runs
the last line against a published release.
