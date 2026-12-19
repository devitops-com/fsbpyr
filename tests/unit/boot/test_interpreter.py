"""python-interpreter (D47): a start of a multi-command executable that names no command runs
a Python file of the host, or a program on a pipe, as ``python`` runs it
(_fsbpyr_rt.interpreter); the usage that names the two forms; and the boot's use of both
(``_fsbpyr_boot._command``)."""

import importlib
import importlib.machinery
import io
import json
import os
import pty
import socket
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import ModuleType

import pytest

from fsbpyr.assemble import build_executable

from ...support.apps import demo_app
from .conftest import FAKE_RUNTIME

TABLE = "alpha=pkg.cli:main\nbeta=pkg.cli"
EXE = "/opt/app/bin/tool"
CHOSEN = json.dumps({"interpreter_reexec": True, "python_interpreter": True})
PROGRAM = "import sys\nseen = sys.argv[:]\n"
PYTHON_LINE = ('       tool PATH [ARGUMENT...]  (a Python file, named with a "/"; with no '
               "argument, a Python program on a pipe)\n")  # fmt: skip


@pytest.fixture(scope="module")
def executable(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("interpreter") / "tool"
    build_executable(FAKE_RUNTIME, replace(demo_app(), entrypoint=TABLE), out)
    return out


@pytest.fixture
def interpreter(boot: ModuleType) -> ModuleType:
    return importlib.import_module("_fsbpyr_rt.interpreter")


@pytest.fixture
def commands(boot: ModuleType) -> ModuleType:
    return importlib.import_module("_fsbpyr_rt.commands")


@pytest.fixture
def main(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """A __main__ as the launcher leaves it, with its import of the boot module; sys.argv and
    sys.path come back afterwards."""
    module = ModuleType("__main__")
    module._fsbpyr_boot = ModuleType("_fsbpyr_boot")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "__main__", module)
    monkeypatch.setattr(sys, "argv", [EXE])
    monkeypatch.setattr(sys, "path", list(sys.path))
    return module


@pytest.fixture
def stdin(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[int | None], None]]:
    """Puts a descriptor in place of descriptor 0, with sys.stdin reading it, or (None) closes
    descriptor 0; the one there before comes back afterwards."""
    saved = os.dup(0)
    streams: list[io.TextIOWrapper] = []

    def put(descriptor: int | None) -> None:
        if descriptor is None:
            os.close(0)
            return
        os.dup2(descriptor, 0)
        os.close(descriptor)
        streams.append(open(0, encoding="utf-8", closefd=False))  # noqa: SIM115
        monkeypatch.setattr(sys, "stdin", streams[-1])

    yield put
    for stream in streams:
        stream.close()
    os.dup2(saved, 0)
    os.close(saved)


def _pipe(_: Path) -> int:
    read, write = os.pipe()
    os.write(write, PROGRAM.encode())
    os.close(write)
    return read


def _socket(_: Path) -> int:
    ours, theirs = socket.socketpair()
    with theirs:
        theirs.sendall(PROGRAM.encode())
    return ours.detach()


def _terminal(_: Path) -> int:
    primary, secondary = pty.openpty()
    os.close(primary)
    return secondary


def _dev_null(_: Path) -> int:
    return os.open(os.devnull, os.O_RDONLY)


def _file(tmp_path: Path) -> int:
    (tmp_path / "prog.py").write_text(PROGRAM)
    return os.open(tmp_path / "prog.py", os.O_RDONLY)


def _closed(_: Path) -> None:
    return None


# --- _fsbpyr_rt.interpreter ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("build_info", "expected"),
    [({"python_interpreter": True}, True), ({"python_interpreter": False}, False), ({}, False)],
)
def test_the_build_information_says_whether_the_build_chose_it(
    interpreter: ModuleType, build_info: dict[str, bool], expected: bool
) -> None:
    assert interpreter.chosen(json.dumps(build_info)) is expected


def test_a_path_with_a_slash_runs_as_python_runs_it(
    interpreter: ModuleType, main: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``__file__`` is the path as given behind the working directory, nothing collapsed;
    ``sys.path[0]`` is the directory of the file it really is, through a symlink."""
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "prog.py").write_text(PROGRAM)
    (tmp_path / "link").symlink_to("real")
    monkeypatch.chdir(tmp_path)
    sys.argv[:] = [EXE, "./link/prog.py", "a", "-b"]

    code = interpreter.program(sys.argv)
    exec(code, vars(main))  # noqa: S102  as _fsbpyr_boot._command runs it

    file = f"{os.getcwd()}/./link/prog.py"
    assert main.seen == ["./link/prog.py", "a", "-b"]
    assert sys.path[0] == os.path.realpath(tmp_path / "real")
    assert main.__file__ == code.co_filename == file
    assert isinstance(main.__loader__, importlib.machinery.SourceFileLoader)
    assert (main.__loader__.name, main.__loader__.path) == ("__main__", file)
    assert getattr(main, "__cached__", "absent") == (None if sys.version_info < (3, 15)
                                                     else "absent")  # fmt: skip
    assert not hasattr(main, "_fsbpyr_boot")


@pytest.mark.parametrize("opened", [_pipe, _socket], ids=["pipe", "socket"])
def test_with_no_argument_a_program_on_a_pipe_or_a_socket_runs(
    interpreter: ModuleType, main: ModuleType, stdin: Callable[[int | None], None],
    tmp_path: Path, opened: Callable[[Path], int],
) -> None:  # fmt: skip
    stdin(opened(tmp_path))

    code = interpreter.program(sys.argv)
    exec(code, vars(main))  # noqa: S102  as _fsbpyr_boot._command runs it

    assert main.seen == [""] and sys.path[0] == ""
    assert main.__file__ == code.co_filename == "<stdin>"
    assert not hasattr(main, "_fsbpyr_boot")


@pytest.mark.parametrize(
    "opened", [_terminal, _dev_null, _file, _closed], ids=["terminal", "dev-null", "file", "closed"]
)
def test_with_no_argument_any_other_standard_input_names_no_program(
    interpreter: ModuleType, main: ModuleType, stdin: Callable[[int | None], None],
    tmp_path: Path, opened: Callable[[Path], int | None],
) -> None:  # fmt: skip
    stdin(opened(tmp_path))

    assert interpreter.program(sys.argv) is None
    assert sys.argv == [EXE] and hasattr(main, "_fsbpyr_boot")


@pytest.mark.parametrize(
    "args",
    [["word"], ["-B", "/x/prog.py"], ["-", "/x/prog.py"], ["-m", "json.tool"], ["-c", "pass"]],
)
def test_an_argument_without_a_slash_names_no_program(
    interpreter: ModuleType, main: ModuleType, args: list[str]
) -> None:
    sys.argv[1:] = args

    assert interpreter.program(sys.argv) is None
    assert sys.argv == [EXE, *args] and hasattr(main, "_fsbpyr_boot")


@pytest.mark.parametrize(
    ("name", "error"),
    [("missing.py", "[Errno 2] No such file or directory"), ("", "[Errno 21] Is a directory")],
    ids=["missing", "directory"],
)
def test_a_file_that_cannot_be_opened_ends_with_2_as_python_ends(
    interpreter: ModuleType, main: ModuleType, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str, error: str,
) -> None:  # fmt: skip
    path = f"{tmp_path}/{name}"
    sys.argv[1:] = [path]
    monkeypatch.setattr(sys, "orig_argv", sys.argv[:])

    with pytest.raises(SystemExit) as stop:
        interpreter.program(sys.argv)

    assert stop.value.code == 2
    assert capsys.readouterr().err == f"{EXE}: can't open file {path!r}: {error}\n"


def test_a_syntax_error_ends_with_1_and_shows_no_frame_of_its_own(
    interpreter: ModuleType, main: ModuleType, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:  # fmt: skip
    (tmp_path / "broken.py").write_text("x = (\n")
    sys.argv[1:] = [str(tmp_path / "broken.py")]
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)

    with pytest.raises(SystemExit) as stop:
        interpreter.program(sys.argv)

    err = capsys.readouterr().err
    assert stop.value.code == 1
    assert err.startswith(f'  File "{tmp_path / "broken.py"}", line 1\n')
    assert err.endswith("SyntaxError: '(' was never closed\n")


# --- the usage -----------------------------------------------------------------------------


@pytest.mark.parametrize("python", [True, False], ids=["python-interpreter", "without"])
def test_the_usage_names_the_python_forms_only_where_they_run(
    commands: ModuleType, capsys: pytest.CaptureFixture[str], python: bool
) -> None:
    with pytest.raises(SystemExit) as stop:
        commands.choose(commands.parse(TABLE), [EXE], python=python)

    also = PYTHON_LINE if python else ""
    assert stop.value.code == 2
    assert capsys.readouterr().err == (
        f"usage: tool COMMAND [ARGUMENT...]\n{also}commands:\n  alpha\n  beta\n"
    )


# --- _fsbpyr_boot._command -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "shifted"),
    [([EXE, "alpha", "/x/prog.py"], ["alpha", "/x/prog.py"]), (["/x/alpha", "/x/prog.py"], None)],
    ids=["exe-command", "link"],
)
def test_with_the_setting_a_command_still_wins(
    boot: ModuleType, commands: ModuleType, main: ModuleType, monkeypatch: pytest.MonkeyPatch,
    argv: list[str], shifted: list[str] | None,
) -> None:  # fmt: skip
    monkeypatch.setitem(boot.INFO, "build_info", CHOSEN)
    sys.argv[:] = argv

    assert boot._command(commands.parse(TABLE)) == "pkg.cli:main"
    assert sys.argv == (shifted or argv)


def test_without_the_setting_a_file_gets_the_usage_and_nothing_of_it_is_imported(
    boot: ModuleType, commands: ModuleType, main: ModuleType,
    capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:  # fmt: skip
    (tmp_path / "prog.py").write_text(PROGRAM)
    sys.argv[1:] = [str(tmp_path / "prog.py")]

    with pytest.raises(SystemExit) as stop:
        boot._command(commands.parse(TABLE))

    assert stop.value.code == 2 and not hasattr(main, "seen")
    assert capsys.readouterr().err.startswith(
        f"tool: unknown command {sys.argv[1]!r}\nusage: tool COMMAND [ARGUMENT...]\ncommands:\n"
    )
    assert "_fsbpyr_rt.interpreter" not in sys.modules


def test_with_the_setting_a_file_runs_and_the_start_ends(
    boot: ModuleType, commands: ModuleType, main: ModuleType, monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:  # fmt: skip
    (tmp_path / "prog.py").write_text(PROGRAM)
    monkeypatch.setitem(boot.INFO, "build_info", CHOSEN)
    sys.argv[1:] = [str(tmp_path / "prog.py"), "a"]

    with pytest.raises(SystemExit) as stop:
        boot._command(commands.parse(TABLE))

    assert stop.value.code is None
    assert main.seen == [str(tmp_path / "prog.py"), "a"]
