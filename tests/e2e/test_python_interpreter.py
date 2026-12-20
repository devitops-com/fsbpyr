"""python-interpreter (D47) in a real executable: the fixture ``multi`` built with
--interpreter-reexec --python-interpreter runs a Python file of the host, or a program on a
pipe, when it is started under a name that is none of its commands, from any parent, as Ansible
starts ``sys.executable``; a directory and a zip file are not run; every other such start ends
with the usage; its commands run as before; and a build without the setting runs no file. Needs
the cached runtime."""

import os
import shlex
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from fsbpyr.cli import main
from fsbpyr.runtime.registry import Runtime

from ..support import contain

pytestmark = pytest.mark.slow

FIXTURE = Path(__file__).parents[1] / "fixtures" / "projects" / "multi"
PROGRAM = "import sys\nprint(__name__, sys.argv)\nraise SystemExit(3)\n"
USAGE = "usage: multi COMMAND [ARGUMENT...]\n"
PYTHON_LINE = ('       multi PATH [ARGUMENT...]  (a Python file, named with a "/"; with no '
               "argument, a Python program on a pipe)\n")  # fmt: skip
LISTING = "commands:\n  multi-alpha\n  multi-beta\n"


def _run(
    command: list[str], tmp: Path, *, stdin: str | None = None, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "FSBPYR_CACHE_DIR": str(tmp / "cache")}
    return contain.run(command, env=env, cwd=cwd, stdin=stdin, timeout=120)


def _build(tmp_path_factory: pytest.TempPathFactory, *options: str) -> Path:
    project = tmp_path_factory.mktemp("multi") / "multi"
    shutil.copytree(FIXTURE, project)
    assert main(["build", str(project), *options]) == 0
    return project / "dist"


@pytest.fixture(scope="module")
def chosen(tmp_path_factory: pytest.TempPathFactory, runtime: Runtime) -> Path:
    """The binary ``multi`` and its two links, built with the setting."""
    return _build(tmp_path_factory, "--interpreter-reexec", "--python-interpreter")


@pytest.fixture(scope="module")
def plain(tmp_path_factory: pytest.TempPathFactory, runtime: Runtime) -> Path:
    return _build(tmp_path_factory)


@pytest.fixture
def program(tmp_path: Path) -> Path:
    path = tmp_path / "host" / "prog.py"
    path.parent.mkdir()
    path.write_text(PROGRAM)
    return path


def test_a_file_runs_with_its_arguments_and_ends_with_its_status(
    chosen: Path, program: Path, tmp_path: Path
) -> None:
    result = _run([str(chosen / "multi"), str(program), "a", "b"], tmp_path)

    assert result.returncode == 3, result.stderr
    assert result.stdout == f"__main__ {[str(program), 'a', 'b']}\n"


def test_a_file_runs_when_a_shell_starts_it_as_ansible_does(
    chosen: Path, program: Path, tmp_path: Path
) -> None:
    """``&& sleep 0`` as Ansible adds it: the shell waits for the status, so the parent of the
    start is the shell."""
    line = f"{shlex.quote(str(chosen / 'multi'))} ./prog.py && sleep 0"

    result = _run(["/bin/sh", "-c", line], tmp_path, cwd=program.parent)

    assert result.returncode == 3, result.stderr
    assert result.stdout == "__main__ ['./prog.py']\n"


def test_a_program_on_a_pipe_runs(chosen: Path, tmp_path: Path) -> None:
    result = _run([str(chosen / "multi")], tmp_path, stdin=PROGRAM)

    assert result.returncode == 3, result.stderr
    assert result.stdout == "__main__ ['']\n"


def test_a_directory_is_not_run_and_ends_with_2(chosen: Path, tmp_path: Path) -> None:
    """``python DIR`` runs ``DIR/__main__.py``; the executable cannot open a directory."""
    directory = tmp_path / "host"
    directory.mkdir()
    (directory / "__main__.py").write_text(PROGRAM)
    exe = str(chosen / "multi")

    result = _run([exe, str(directory)], tmp_path)

    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr == (
        f"{exe}: can't open file {str(directory)!r}: [Errno 21] Is a directory\n"
    )


def test_a_zip_file_is_not_run_and_ends_with_a_syntax_error(chosen: Path, tmp_path: Path) -> None:
    """``python FILE.zip`` runs the archive's ``__main__.py``; the executable reads the file as
    source."""
    archive = tmp_path / "host.zip"
    with zipfile.ZipFile(archive, "w") as written:
        written.writestr("__main__.py", PROGRAM)

    result = _run([str(chosen / "multi"), str(archive)], tmp_path)

    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr.endswith("SyntaxError: source code string cannot contain null bytes\n")


@pytest.mark.parametrize(
    ("line", "unknown"),
    [("{exe} </dev/null", ""), ("{exe} word", "multi: unknown command 'word'\n")],
    ids=["dev-null", "word"],
)
def test_any_other_start_that_names_no_command_gets_the_usage_with_the_python_forms(
    chosen: Path, tmp_path: Path, line: str, unknown: str
) -> None:
    command = line.format(exe=shlex.quote(str(chosen / "multi")))

    result = _run(["/bin/sh", "-c", command], tmp_path)

    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr == f"{unknown}{USAGE}{PYTHON_LINE}{LISTING}"


@pytest.mark.parametrize("entry", ["link", "dispatcher"])
def test_a_command_still_runs_with_a_file_as_its_argument(
    chosen: Path, program: Path, tmp_path: Path, entry: str
) -> None:
    start = [chosen / "multi-alpha"] if entry == "link" else [chosen / "multi", "multi-alpha"]

    result = _run([*map(str, start), str(program)], tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"alpha ['multi-alpha', {str(program)!r}]\n"


def test_without_the_setting_a_file_gets_the_usage(
    plain: Path, program: Path, tmp_path: Path
) -> None:
    result = _run([str(plain / "multi"), str(program)], tmp_path)

    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr == f"multi: unknown command {str(program)!r}\n{USAGE}{LISTING}"
