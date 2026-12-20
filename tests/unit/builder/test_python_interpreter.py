"""The build side of python-interpreter (D47): the key and the option pair, what the setting
needs of the build, and its record in build_info."""

import json
from pathlib import Path

import pytest

from fsbpyr.build import BuildError, build, check_python_interpreter, python_interpreter_record
from fsbpyr.cli import main
from fsbpyr.config import BuildConfig, ConfigError, load_config
from fsbpyr.payload.reader import Executable
from fsbpyr.project import Project

from .test_build import APP, _staged

PYPROJECT = '[project]\nname = "app"\nversion = "1"\n\n[tool.fsbpyr]\n'
COMMANDS = ("multi-alpha", "multi-beta")


@pytest.mark.parametrize("reexec", ["", "interpreter-reexec = false\n"], ids=["unset", "false"])
def test_the_key_needs_interpreter_reexec_true(tmp_path: Path, reexec: str) -> None:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT + "python-interpreter = true\n" + reexec)

    with pytest.raises(ConfigError) as refused:
        load_config(Project.load(tmp_path))

    assert str(refused.value) == (
        "python-interpreter needs interpreter-reexec = true: a program run as Python starts its "
        "own helpers through sys.executable (-m, -c), and they are refused or run the app "
        "without it"
    )


def test_the_option_pair_switches_the_key_off_and_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chosen, plain = tmp_path / "chosen", tmp_path / "plain"
    for project, settings in ((chosen, "python-interpreter = true\ninterpreter-reexec = true\n"),
                              (plain, "")):  # fmt: skip
        project.mkdir()
        (project / "pyproject.toml").write_text(PYPROJECT + settings)
    seen: list[bool] = []

    def build(project: Path, config: object, **kwargs: object) -> None:
        seen.append(config.python_interpreter)  # type: ignore[attr-defined]
        raise OSError("stop here")

    monkeypatch.setattr("fsbpyr.build.build", build)

    main(["build", str(chosen)])
    main(["build", str(chosen), "--no-python-interpreter"])
    main(["build", str(plain)])
    main(["build", str(plain), "--interpreter-reexec", "--python-interpreter"])

    assert seen == [True, False, False, True]


def test_an_executable_with_one_command_is_refused() -> None:
    with pytest.raises(BuildError) as refused:
        check_python_interpreter((), Path("/x/app"))

    assert str(refused.value) == ("python-interpreter needs an executable with several "
                                  "commands: with one command every argument is the command's "
                                  "own")  # fmt: skip


@pytest.mark.parametrize("name", ["multi-alpha", "multi-alpha.py"])
def test_an_output_named_like_a_command_is_refused(name: str) -> None:
    check_python_interpreter(COMMANDS, Path("/x/multi"))  # named like none: accepted

    with pytest.raises(BuildError) as refused:
        check_python_interpreter(COMMANDS, Path("/x") / name)

    assert str(refused.value) == (
        "python-interpreter needs an executable that is not named like one of its commands: "
        f"every start as {name} runs the command multi-alpha; pass another -o"
    )


def test_only_a_build_that_chose_it_records_it_in_build_info() -> None:
    assert python_interpreter_record(True) == (("python_interpreter", True),)
    assert python_interpreter_record(False) == ()


def test_a_build_without_the_setting_has_no_such_field_in_build_info(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _staged(tmp_path, monkeypatch, APP)
    out = tmp_path / "bin" / "app"

    build(project, BuildConfig(entry="app.cli:main", output=out, smoke=False))

    with Executable.open(out) as executable:
        assert "python_interpreter" not in json.loads(executable.payload.build_info)
