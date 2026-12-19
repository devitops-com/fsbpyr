"""tools/release/download.sh, the shell's downloads from GitHub, and tools/release/install-uv.sh,
which installs the pinned uv with it, under dash with the real curl, against an HTTP server on
127.0.0.1 that each test tells how to answer each request: serve the file, fail with 503, or
send the headers and half of the file and then close the connection or send nothing more.

GitHub's downloads are either fast or fail for some reason of the server's (owner, 2026-12-19),
so a try is given up after 10 seconds without data and the next one starts at once, up to 5
tries, each one's exit status checked and reported. install-uv.sh checks the status of each of
its steps; a failed download, a digest that does not match and a tarball without uv or uvx
leave its directory as it was, and its scratch directory goes on every failure. A test that
needs curl's arguments or uv's real URL has a fake curl instead. .github/workflows/downloads.yml
runs this file on GitHub's x86-64 and aarch64 runners with the uv the installer fetched there;
its shape and its "Install uv" step are tested at the end, and after them every workflow step
that runs the installer: each fails when the installer does."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from email.message import Message
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise
from pathlib import Path

import pytest

from ..support import requires

ROOT = Path(__file__).parents[2]
DOWNLOAD_SH = ROOT / "tools" / "release" / "download.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "downloads.yml"
SYSTEM_PATH = "/usr/bin:/bin"
SCRIPT_TIMEOUT_S = 60.0
IDLE_S = 10  # download.sh gives a try up after this long without data
TRIES = 5
UV_RELEASE_URL = "https://github.com/astral-sh/uv/releases/download"

pytestmark = requires.tools("curl", "dash")


def write_program(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def run_script(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run without a terminal (no stdin, no controlling tty), as in CI."""
    return subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=SCRIPT_TIMEOUT_S, start_new_session=True,
                          check=False)  # fmt: skip


# --- the server --------------------------------------------------------------------------------


class Server:
    """Answers the n-th request (from 1) as ``plan[n - 1]`` says, and every one after the plan as
    its last entry: "ok" serves ``body``; "503" fails; "cut" sends the headers and half of the
    body, then closes the connection; "stall" sends as much and then nothing until the test ends.
    ``requests`` holds each request's headers."""

    def __init__(self, plan: list[str], body: bytes) -> None:
        self.requests: list[Message] = []
        self.released = threading.Event()
        requests, released, lock = self.requests, self.released, threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                with lock:
                    requests.append(self.headers)
                    answer = plan[min(len(requests), len(plan)) - 1]
                if answer == "503":
                    self.send_error(503)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if answer == "ok":
                    self.wfile.write(body)
                    return
                self.wfile.write(body[: len(body) // 2])
                self.wfile.flush()
                if answer == "stall":
                    released.wait(SCRIPT_TIMEOUT_S)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/file"
        threading.Thread(
            target=partial(self.server.serve_forever, poll_interval=0.01), daemon=True
        ).start()

    def close(self) -> None:
        self.released.set()
        self.server.shutdown()
        self.server.server_close()


type Serve = Callable[[list[str], bytes], Server]


@pytest.fixture
def serve() -> Iterator[Serve]:
    """Starts servers as ``serve(plan, body)``; all are closed when the test ends."""
    servers: list[Server] = []

    def start(plan: list[str], body: bytes) -> Server:
        servers.append(Server(plan, body))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


def download(url: str, file: Path) -> subprocess.CompletedProcess[str]:
    return run_script([requires.tool("dash"), str(DOWNLOAD_SH), url, str(file)],
                      {"PATH": SYSTEM_PATH})  # fmt: skip


# --- download.sh -------------------------------------------------------------------------------


def test_a_failed_try_is_reported_and_the_next_one_starts(
    serve: Serve, tmp_path: Path
) -> None:
    body = os.urandom(64 * 1024)
    server = serve(["503", "503", "ok"], body)

    done = download(server.url, tmp_path / "file")

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "file").read_bytes() == body
    assert len(server.requests) == 3
    assert done.stdout == ""
    for attempt in (1, 2):
        assert f"try {attempt} of 5 failed (curl exit status 22): {server.url}" in done.stderr
    assert "try 3 of 5" not in done.stderr


@pytest.mark.parametrize("answer", ["503", "cut"])
def test_after_five_failed_tries_it_fails_and_leaves_no_file(
    answer: str, serve: Serve, tmp_path: Path
) -> None:
    """A cut-off try leaves part of the file, which goes too."""
    server = serve([answer], os.urandom(64 * 1024))

    done = download(server.url, tmp_path / "file")

    assert done.returncode == 1
    assert len(server.requests) == TRIES
    assert not (tmp_path / "file").exists()
    assert done.stdout == ""
    assert done.stderr.endswith(f"ERROR: cannot download {server.url}: 5 tries failed\n")
    for attempt in range(1, TRIES + 1):
        assert f"download.sh: try {attempt} of 5 failed (curl exit status " in done.stderr


@pytest.mark.slow
def test_a_try_without_data_for_10_seconds_is_given_up_and_the_next_one_starts(
    serve: Serve, tmp_path: Path
) -> None:
    """Takes at least 10 seconds by design (16 s measured on x86-64): the first try gets half of
    the file and then nothing, and only curl's 10 seconds below 1 byte a second end it. There is
    no upper bound: one would fail on a loaded machine. That curl is given the limits is
    test_each_try_is_one_curl_with_the_limits_and_without_curls_retry_or_resume's."""
    body = os.urandom(64 * 1024)
    server = serve(["stall", "ok"], body)

    started = time.monotonic()
    done = download(server.url, tmp_path / "file")
    took = time.monotonic() - started

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "file").read_bytes() == body
    assert len(server.requests) == 2
    assert "try 1 of 5 failed (curl exit status 28)" in done.stderr
    assert took >= IDLE_S


def test_a_connection_closed_mid_file_is_a_failed_try_and_the_next_starts_at_byte_0(
    serve: Serve, tmp_path: Path
) -> None:
    body = os.urandom(64 * 1024)
    server = serve(["cut", "ok"], body)

    done = download(server.url, tmp_path / "file")

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "file").read_bytes() == body  # not the first half twice, nor resumed
    assert len(server.requests) == 2
    assert server.requests[1].get("Range") is None
    assert "try 1 of 5 failed (curl exit status 18)" in done.stderr


def test_each_try_is_one_curl_with_the_limits_and_without_curls_retry_or_resume(
    tmp_path: Path,
) -> None:
    """A fake curl records its arguments. The 10-second limit on the connection is tested here
    only: no test against the server reaches it."""
    url, file = f"{UV_RELEASE_URL}/9.9.9/uv.tar.gz", tmp_path / "file"
    write_program(
        tmp_path / "bin" / "curl",
        f'printf "%s\\n" "$@" > "{tmp_path}/argv"\n'
        'while [ $# -gt 1 ]; do [ "$1" != -o ] || out="$2"; shift; done\n'
        'echo downloaded > "$out"\n',
    )

    done = run_script([requires.tool("dash"), str(DOWNLOAD_SH), url, str(file)],
                      {"PATH": f"{tmp_path / 'bin'}:{SYSTEM_PATH}"})  # fmt: skip

    assert done.returncode == 0 and done.stderr == "" and done.stdout == ""
    assert file.read_text() == "downloaded\n"
    argv = (tmp_path / "argv").read_text().splitlines()
    pairs = list(pairwise(argv))
    for pair in [("--connect-timeout", str(IDLE_S)), ("--speed-time", str(IDLE_S)),
                 ("--speed-limit", "1"), ("--url", url), ("-o", str(file))]:  # fmt: skip
        assert pair in pairs, argv
    assert argv.count(url) == 1, argv  # only as --url's value
    short = "".join(arg[1:] for arg in argv if re.fullmatch(r"-[A-Za-z]+", arg))
    assert "f" in short or "--fail" in argv, argv
    assert "L" in short or "--location" in argv, argv
    assert not any(arg.startswith("--retry") for arg in argv), argv
    assert not any(re.match(r"-[A-Za-z]*C|--continue-at", arg) for arg in argv), argv


@pytest.mark.parametrize("arguments", [[], ["http://127.0.0.1/file"], ["a", "b", "c"]])
def test_it_takes_a_url_and_a_file(arguments: list[str]) -> None:
    done = run_script([requires.tool("dash"), str(DOWNLOAD_SH), *arguments], {"PATH": SYSTEM_PATH})

    assert done.returncode == 2
    assert done.stderr == "usage: download.sh URL FILE\n" and done.stdout == ""


# --- install-uv.sh -----------------------------------------------------------------------------


def uv_tarball(arch: str, tools: tuple[str, ...] = ("uv", "uvx")) -> bytes:
    """A tarball laid out as uv's release tarball for ``arch``, of fake ``tools``."""
    name = f"uv-{arch}-unknown-linux-gnu"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for tool in tools:
            data = f"#!/bin/sh\necho {tool} for {arch}\n".encode()
            info = tarfile.TarInfo(f"{name}/{tool}")
            info.size, info.mode = len(data), 0o755
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def machine(tmp_path: Path, arch: str) -> dict[str, str]:
    """A PATH with a uname that says ``arch``, and the system's curl."""
    write_program(tmp_path / "bin" / "uname", f'echo "{arch}"\n')
    return {"PATH": f"{tmp_path / 'bin'}:{SYSTEM_PATH}"}


def uv_installer_env(tmp_path: Path, arch: str) -> tuple[dict[str, str], str]:
    """A PATH with a uname that says ``arch`` and a curl that 'downloads' a tarball of fake uv
    and uvx; returns the environment and the sha256 of that tarball."""
    tarball = tmp_path / "served.tar.gz"
    tarball.write_bytes(uv_tarball(arch))
    env = machine(tmp_path, arch)
    write_program(
        tmp_path / "bin" / "curl",
        'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; http*) url="$1" ;; esac;'
        ' shift; done\n'
        f'echo "$url" >> "{tmp_path}/curl.log"\ncp "{tarball}" "$out"\n',
    )
    return env, hashlib.sha256(tarball.read_bytes()).hexdigest()


def empty_tmpdir(tmp_path: Path) -> Path:
    """A TMPDIR for the installer's scratch directory, which a failure must not leave behind."""
    tmpdir = tmp_path / "tmpdir"
    tmpdir.mkdir()
    return tmpdir


def installer_copy(tmp_path: Path, version: str, x86_64: str, aarch64: str) -> Path:
    """tools/release/install-uv.sh and download.sh next to a uv.version of the test's."""
    tools = tmp_path / "tools"
    tools.mkdir()
    shutil.copy(ROOT / "tools/release/install-uv.sh", tools)
    shutil.copy(DOWNLOAD_SH, tools)
    (tools / "uv.version").write_text(f"{version} {x86_64} {aarch64}\n")
    return tools / "install-uv.sh"


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_install_uv_fetches_the_tarball_of_the_machines_architecture_and_checks_its_digest(
    arch: str, tmp_path: Path
) -> None:
    env, digest = uv_installer_env(tmp_path, arch)
    other = "0" * 64
    script = installer_copy(tmp_path, "9.9.9", *((digest, other) if arch == "x86_64"
                                                  else (other, digest)))
    dash = requires.tool("dash")

    done = run_script([dash, str(script), str(tmp_path / "out" / "bin")], env)

    assert done.returncode == 0, done.stderr
    assert done.stdout == "9.9.9\n"  # what FSBPYR_UV_VERSION is set to
    assert (tmp_path / "curl.log").read_text() == (
        f"{UV_RELEASE_URL}/9.9.9/uv-{arch}-unknown-linux-gnu.tar.gz\n")
    assert sorted(p.name for p in (tmp_path / "out" / "bin").iterdir()) == ["uv", "uvx"]
    assert os.access(tmp_path / "out" / "bin" / "uv", os.X_OK)


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_install_uv_refuses_a_tarball_that_does_not_match_the_digest_of_its_architecture(
    arch: str, tmp_path: Path
) -> None:
    env, digest = uv_installer_env(tmp_path, arch)
    # the other architecture's digest is the right one for the tarball: the wrong column fails
    script = installer_copy(tmp_path, "9.9.9", *(("1" * 64, digest) if arch == "x86_64"
                                                  else (digest, "1" * 64)))
    dash = requires.tool("dash")
    tmpdir = empty_tmpdir(tmp_path)

    done = run_script([dash, str(script), str(tmp_path / "out")], {**env, "TMPDIR": str(tmpdir)})

    assert done.returncode == 1 and "FAILED" in done.stderr
    assert "does not have the SHA-256 that uv.version records for " + arch in done.stderr
    assert not (tmp_path / "out").exists()  # nothing unpacked
    assert done.stdout == "" and list(tmpdir.iterdir()) == []


def test_install_uv_has_no_uv_for_another_architecture(tmp_path: Path) -> None:
    env, digest = uv_installer_env(tmp_path, "riscv64")
    script = installer_copy(tmp_path, "9.9.9", digest, digest)

    done = run_script(["/bin/sh", str(script), str(tmp_path / "out")], env)

    assert done.returncode == 1 and "no uv is pinned for riscv64" in done.stderr


def test_install_uv_takes_one_directory(tmp_path: Path) -> None:
    assert run_script(["/bin/sh", str(ROOT / "tools/release/install-uv.sh")], {}).returncode == 2


def test_install_uv_downloads_from_fsbpyr_uv_url_and_prints_only_the_version(
    serve: Serve, tmp_path: Path
) -> None:
    """A try that fails is said on stderr: stdout is what FSBPYR_UV_VERSION is set to."""
    tarball = uv_tarball("x86_64")
    server = serve(["503", "ok"], tarball)
    digest = hashlib.sha256(tarball).hexdigest()
    script = installer_copy(tmp_path, "9.9.9", digest, "0" * 64)
    env = {**machine(tmp_path, "x86_64"), "FSBPYR_UV_URL": server.url}

    done = run_script([requires.tool("dash"), str(script), str(tmp_path / "out")], env)

    assert done.returncode == 0, done.stderr
    assert done.stdout == "9.9.9\n"
    assert len(server.requests) == 2 and "try 1 of 5 failed" in done.stderr
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["uv", "uvx"]
    uv = run_script([str(tmp_path / "out" / "uv")], {})
    assert uv.stdout == "uv for x86_64\n"


def test_install_uv_whose_download_fails_5_times_installs_nothing(
    serve: Serve, tmp_path: Path
) -> None:
    server = serve(["503"], b"")
    script = installer_copy(tmp_path, "9.9.9", "1" * 64, "0" * 64)
    (tmp_path / "out").mkdir()
    tmpdir = empty_tmpdir(tmp_path)
    env = {**machine(tmp_path, "x86_64"), "FSBPYR_UV_URL": server.url, "TMPDIR": str(tmpdir)}

    done = run_script([requires.tool("dash"), str(script), str(tmp_path / "out")], env)

    assert done.returncode == 1
    assert len(server.requests) == TRIES
    assert done.stderr.endswith("ERROR: cannot download uv 9.9.9\n"), done.stderr
    assert done.stdout == "" and list((tmp_path / "out").iterdir()) == []
    assert list(tmpdir.iterdir()) == []


def test_install_uv_installs_nothing_from_a_tarball_whose_digest_differs(
    serve: Serve, tmp_path: Path
) -> None:
    server = serve(["ok"], uv_tarball("x86_64"))
    script = installer_copy(tmp_path, "9.9.9", "1" * 64, "0" * 64)
    (tmp_path / "out").mkdir()
    tmpdir = empty_tmpdir(tmp_path)
    env = {**machine(tmp_path, "x86_64"), "FSBPYR_UV_URL": server.url, "TMPDIR": str(tmpdir)}

    done = run_script([requires.tool("dash"), str(script), str(tmp_path / "out")], env)

    assert done.returncode == 1 and "FAILED" in done.stderr
    assert done.stdout == "" and list((tmp_path / "out").iterdir()) == []
    assert list(tmpdir.iterdir()) == []


@pytest.mark.parametrize("tools", [("uvx",), ("uv",)])
def test_install_uv_installs_nothing_from_a_tarball_that_lacks_uv_or_uvx(
    tools: tuple[str, ...], serve: Serve, tmp_path: Path
) -> None:
    """The one it has is not left in the directory either."""
    tarball = uv_tarball("x86_64", tools)
    server = serve(["ok"], tarball)
    script = installer_copy(tmp_path, "9.9.9", hashlib.sha256(tarball).hexdigest(), "0" * 64)
    (tmp_path / "out").mkdir()
    tmpdir = empty_tmpdir(tmp_path)
    env = {**machine(tmp_path, "x86_64"), "FSBPYR_UV_URL": server.url, "TMPDIR": str(tmpdir)}

    done = run_script([requires.tool("dash"), str(script), str(tmp_path / "out")], env)

    assert done.returncode == 1
    assert "ERROR: cannot unpack uv-x86_64-unknown-linux-gnu/uv and " in done.stderr
    assert done.stdout == "" and list((tmp_path / "out").iterdir()) == []
    assert list(tmpdir.iterdir()) == []


def test_install_uv_whose_directory_cannot_be_made_fails_and_says_so(
    serve: Serve, tmp_path: Path
) -> None:
    """BINDIR below a regular file: mkdir fails for any user, root included."""
    tarball = uv_tarball("x86_64")
    server = serve(["ok"], tarball)
    script = installer_copy(tmp_path, "9.9.9", hashlib.sha256(tarball).hexdigest(), "0" * 64)
    (tmp_path / "file").write_text("a regular file\n")
    bindir = tmp_path / "file" / "bin"
    tmpdir = empty_tmpdir(tmp_path)
    env = {**machine(tmp_path, "x86_64"), "FSBPYR_UV_URL": server.url, "TMPDIR": str(tmpdir)}

    done = run_script([requires.tool("dash"), str(script), str(bindir)], env)

    assert done.returncode == 1
    assert done.stderr.endswith(f"ERROR: cannot make {bindir}\n"), done.stderr
    assert done.stdout == "" and list(tmpdir.iterdir()) == []
    assert (tmp_path / "file").read_text() == "a regular file\n"


# --- downloads.yml -----------------------------------------------------------------------------


def test_the_workflow_runs_this_file_on_both_architectures_on_a_change_of_what_it_tests() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    build = (ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8")
    triggers = workflow.split("\non:\n", 1)[1].split("\n\n", 1)[0]
    paths = re.findall(r"^      - (\S+)$", triggers, re.MULTILINE)
    checkout = re.compile(r"uses: actions/checkout@[0-9a-f]{40} # v\S+")
    image = re.compile(r"debian:trixie@sha256:[0-9a-f]{64}")

    assert sorted(paths) == sorted([".github/workflows/downloads.yml", "tools/release/download.sh",
                                    "tools/release/install-uv.sh", "tools/release/uv.version",
                                    str(Path(__file__).relative_to(ROOT))])  # fmt: skip
    assert all((ROOT / path).is_file() for path in paths)
    assert '    branches: ["**"]' in triggers and "  workflow_dispatch:" in triggers
    assert not re.search(r"tags:|schedule|pull_request|workflow_run", triggers)
    assert re.findall(r"^ *permissions:.*$", workflow, re.MULTILINE) == ["permissions:"]
    assert "\npermissions:\n  contents: read\n" in workflow
    assert '- {target: "x86_64-linux-gnu", runner: "ubuntu-24.04"}' in workflow
    assert '- {target: "aarch64-linux-gnu", runner: "ubuntu-24.04-arm"}' in workflow
    assert "fail-fast: false" in workflow
    assert image.findall(workflow) == image.findall(build)[:1]
    assert checkout.findall(workflow) == checkout.findall(build)[:1]
    assert "persist-credentials: false" in workflow
    assert re.findall(r"^ +(?:- )?uses: ", workflow, re.MULTILINE) == ["      - uses: "]
    assert "\n          version=$(sh tools/release/install-uv.sh /usr/local/bin)\n" in workflow
    assert workflow.endswith(
        f"run: uv run --locked pytest {Path(__file__).relative_to(ROOT)} -q\n")


def install_uv_step() -> str:
    """The shell of the workflow's "Install uv" step."""
    step = WORKFLOW.read_text(encoding="utf-8").split("- name: Install uv\n", 1)[1]
    return textwrap.dedent(step.split("run: |\n", 1)[1].split("\n\n", 1)[0]) + "\n"


@pytest.mark.parametrize(("printed", "status", "reported", "passes"), [
    ("9.9.9", 0, "uv 9.9.9 (abcdef 2026-12-01)", True),
    ("9.9.9", 0, "uv 9.9.9", True),
    ("", 1, "uv 9.9.9", False),  # the installer failed
    ("9.9.8", 0, "uv 9.9.8", False),  # not uv.version's
    ("9.9.9", 0, "uv 9.9.10 (abcdef 2026-12-01)", False),  # not the uv it installed
])  # fmt: skip
def test_the_install_step_fails_unless_the_installer_and_uv_name_the_pinned_version(
    printed: str, status: int, reported: str, passes: bool, tmp_path: Path
) -> None:
    """As GitHub runs a step (bash -e), with a fake installer and uv."""
    bash = requires.tool("bash")
    write_program(tmp_path / "tools/release/install-uv.sh", f'echo "{printed}"\nexit {status}\n')
    (tmp_path / "tools/release/uv.version").write_text(f"9.9.9 {'1' * 64} {'0' * 64}\n")
    write_program(tmp_path / "bin" / "uv", f'echo "$*" >> uv.log\necho "{reported}"\n')
    env = {"PATH": f"{tmp_path / 'bin'}:{SYSTEM_PATH}"}

    done = subprocess.run([bash, "-e", "-c", install_uv_step()], cwd=tmp_path, env=env,
                          capture_output=True, text=True, check=False)  # fmt: skip

    assert (done.returncode == 0) is passes, done.stdout + done.stderr
    if status:  # nothing runs after the installer's failure
        assert not (tmp_path / "uv.log").exists()


# --- every workflow's step that runs the installer ---------------------------------------------

INSTALLER_CALL = "sh tools/release/install-uv.sh"
RUN_KEY = re.compile(r"^        run: (?:\|\n((?:(?:          .*)?\n)+)|(.*)\n)", re.MULTILINE)
STEP_FILES = ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")


def installer_steps() -> dict[str, str]:
    """The shell of each workflow step that runs the installer, by its workflow and the line of
    the call (`build.yml:129`)."""
    steps = {}
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        for run in RUN_KEY.finditer(text):
            script = textwrap.dedent(run[1]) if run[1] is not None else f"{run[2]}\n"
            if INSTALLER_CALL in script:
                line = text.count("\n", 0, text.index(INSTALLER_CALL, run.start())) + 1
                steps[f"{path.name}:{line}"] = script
    return steps


def installer_calls() -> list[str]:
    """Each line of a workflow, but a comment, that runs the installer (`build.yml:129`)."""
    return [f"{path.name}:{number}"
            for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if INSTALLER_CALL in line and not line.lstrip().startswith("#")]  # fmt: skip


@pytest.mark.parametrize("shell", ["bash", "dash"])
def test_every_workflow_step_that_runs_the_installer_fails_when_the_installer_fails(
    shell: str, tmp_path: Path
) -> None:
    """Each step as GitHub runs it (bash -e, or sh -e in a container without bash), with an
    installer that prints a version and exits 1: the step fails, nothing after the installer
    runs and nothing reaches $GITHUB_ENV, $GITHUB_PATH or $GITHUB_OUTPUT. In the argument of
    another command, `echo "FSBPYR_UV_VERSION=$(sh tools/release/install-uv.sh DIR)"`, the
    installer's status is lost and the step goes on without uv. The installer is each step's
    first command, so the test runs none of the step's other commands."""
    program = requires.tool(shell)
    steps = installer_steps()
    assert steps and sorted(steps) == sorted(installer_calls())

    for where, script in steps.items():
        work = tmp_path / where.replace(":", "-")
        first = next(line for line in script.splitlines()
                     if line.strip() and not line.lstrip().startswith("#"))  # fmt: skip
        assert INSTALLER_CALL in first, f"{where}: the step's first command is {first!r}"
        write_program(work / "tools/release/install-uv.sh",
                      'echo ran >> installer.log\necho "9.9.9"\nexit 1\n')  # fmt: skip
        for tool in ("uv", "sudo", "gh"):
            write_program(work / "bin" / tool, 'echo "$0 $*" >> calls.log\n')
        files = {name: work / name.lower() for name in STEP_FILES}
        for file in files.values():
            file.touch()
        env = {"PATH": f"{work / 'bin'}:{SYSTEM_PATH}", "HOME": str(work),
               "RUNNER_TEMP": str(work)} | {name: str(file) for name, file in files.items()}

        done = subprocess.run([program, "-e", "-c", script], cwd=work, env=env,
                              capture_output=True, text=True, check=False)  # fmt: skip

        assert done.returncode != 0, f"{where}: the step passed: {done.stdout}{done.stderr}"
        assert (work / "installer.log").read_text() == "ran\n", where
        assert all(file.read_text() == "" for file in files.values()), where
        assert not (work / "calls.log").exists(), where
