"""Command-line entry point: ``fsbpyr build``, ``inspect``, ``key new|trust``, ``sign``, ``verify``,
``runtime build|list``, ``cache gc``, ``self update``, ``completion`` and ``man``. The click
commands below are the one source of the help text, the shell completions and the man page
(D40)."""

import errno
import functools
import shlex
import signal
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import click
from click.shell_completion import BashComplete, FishComplete, ShellComplete, ZshComplete

if TYPE_CHECKING:
    from .signing import BuildSigning, NothingToCheck

DEFAULT_PYTHON = f"{sys.version_info[0]}.{sys.version_info[1]}"  # the runtime of this fsbpyr
PROG = "fsbpyr"
COMPLETE_VAR = "_FSBPYR_COMPLETE"  # set by the completion scripts when they call fsbpyr
COMPLETERS: dict[str, type[ShellComplete]] = {
    "bash": BashComplete,
    "zsh": ZshComplete,
    "fish": FishComplete,
}


def _show_version(ctx: click.Context, _: click.Parameter, value: bool) -> None:
    """--version: computed only when asked, since a source checkout runs git for it."""
    if not value or ctx.resilient_parsing:
        return
    from .vcs import own_version  # noqa: PLC0415  keep the other commands free of git

    print(own_version())
    ctx.exit()


def _project_values(ctx: click.Context, field: str, incomplete: str) -> list[str]:
    """Completions read from the project being built: its console scripts or extras. Click
    stops parsing at the option whose value is completed, so a project directory named before
    it is still in ``ctx.args``; in the ``--entry=VALUE`` form parsing ends and it is a param."""
    from .project import Project  # noqa: PLC0415  keep --version fast

    directory = Path(ctx.args[0]) if ctx.args else ctx.params.get("project") or Path(".")
    try:
        project = Project.load(directory)
    except Exception:  # whatever fails, a message would land on the shell prompt
        return []
    names = project.scripts if field == "scripts" else project.extras
    return [name for name in names if name.startswith(incomplete)]


def _complete_entry(ctx: click.Context, _: click.Parameter, incomplete: str) -> list[str]:
    return _project_values(ctx, "scripts", incomplete)


def _complete_extra(ctx: click.Context, _: click.Parameter, incomplete: str) -> list[str]:
    return _project_values(ctx, "extras", incomplete)


@click.group(context_settings={"help_option_names": ["-h", "--help"]}, invoke_without_command=True,
             help="Package Python CLI projects as fast single-file executables.")  # fmt: skip
@click.option("--version", is_flag=True, expose_value=False, is_eager=True,
              callback=_show_version, help="show the version and exit")  # fmt: skip
@click.pass_context
def cli(ctx: click.Context) -> None:
    if ctx.invoked_subcommand is None:  # plain `fsbpyr`: the help, as --help prints it, and exit 0
        click.echo(ctx.get_help())
        ctx.exit()


@cli.command(
    "build",
    help="build a single-file executable from a project\n\nPROJECT is the project's directory "
    "(default: the current one); a directory of Python files with no `pyproject.toml` or "
    "`setup.py` is built from them, one command per file with a main guard or a python or "
    "`uv run` shebang. A single Python file (`*.py`, or such a shebang) builds "
    "with the files it imports from its directory, and nothing else of it; its PEP 723 "
    "block gives the dependencies, `requires-python` and `[tool.fsbpyr]`, and a "
    "`<file>.lock` from `uv lock --script` locks them. Options given here win over "
    "`[tool.fsbpyr]` in its `pyproject.toml`.\n\n"
    "The app runs on the Python that `--python`, `python` in `[tool.fsbpyr]`, a supported "
    "`.python-version` pin or `requires-python` choose, in that order (the lowest supported "
    "version `requires-python` allows, the highest below an upper-only bound). Each Python "
    "has its own fsbpyr: when this one is not it, the matching variant of this release is "
    "fetched into the cache once and run with the same arguments. A developer build never "
    "fetches one; it says how to build it.",
)
@click.argument("project", required=False, default=".", type=click.Path(path_type=Path))
@click.option("--python", metavar="X.Y",
              help="the Python to build for, 3.12 to 3.15, inside `requires-python` "
                   "(default: `python` in `[tool.fsbpyr]`, else `.python-version`, else "
                   "`requires-python` decides)")  # fmt: skip
@click.option("--glibc", metavar="X.Y", type=click.Choice(["2.34", "2.28"]),
              help="the glibc the app is built for: 2.34 (default), or 2.28 for EL8 hosts, which "
                   "needs the glibc 2.28 stub from the companion release `el8-vX.Y.Z` of the "
                   "fsbpyr release (default: `glibc` in "
                   "`[tool.fsbpyr]`, else 2.34)")  # fmt: skip
@click.option("--entry", metavar="NAME", shell_complete=_complete_entry,
              help="console script name, `module` or `module:function` "
                   "(default: the only script, else all of them as one multi-command "
                   "executable, else the only `__main__` package or guarded module)")  # fmt: skip
@click.option("-o", "--output", type=click.Path(path_type=Path),
              help="where to write the executable (default: `dist/` and the entry's "
                   "name, or the project's name for several commands)")  # fmt: skip
@click.option("--requirements", metavar="FILE", type=click.Path(),
              help="pinned requirements file, for pip projects without `pylock.toml`; in a "
                   "directory with no Python file it names the tools to build "
                   "(a tool binary)")  # fmt: skip
@click.option("--extra", "extras", metavar="NAME", multiple=True, shell_complete=_complete_extra,
              help="install a project extra (repeat); requirements and pylock files must "
                   "already contain its dependencies")  # fmt: skip
@click.option("--fs-package", "fs_packages", metavar="PACKAGE", multiple=True,
              help="a package whose files must exist on disk (repeat)")  # fmt: skip
@click.option("--allow-system-lib", "allowed_system_libs", metavar="SONAME", multiple=True,
              help="let native code use this library from the host (repeat)")  # fmt: skip
@click.option("--offline/--no-offline", default=None,
              help="no network access during the build")  # fmt: skip
@click.option("--source/--no-source", "include_source", default=None,
              help="keep the `.py` sources (default) or leave them out: smaller, but tracebacks "
                   "show no source lines and `inspect.getsource()` fails")  # fmt: skip
@click.option("--fast-compression/--no-fast-compression", default=None,
              help="zstd level 3 instead of 9 (the standard library's files of 64 KiB and more "
                   "stay level 9): a faster build, up to ~9% larger for large apps (measured "
                   "with 0.14.0 and 0.15.0, docs/performance.md)")  # fmt: skip
@click.option("--best-compression/--no-best-compression", default=None,
              help="native files (extension modules and shared libraries, nothing else) as xz "
                   "-6 instead of zstd 9: about 11% smaller for an app with numpy and "
                   "onnxruntime (measured with 0.20.0, docs/performance.md), no change for "
                   "pure-Python apps, a slower build, and a slower first run, which decodes "
                   "them into the cache; not with `--fast-compression`")  # fmt: skip
@click.option("--hints/--no-hints", default=None,
              help="also list packages that may read files next to `__file__`, "
                   "and system libraries the code may open by name (guesses)")  # fmt: skip
@click.option("--interpreter-reexec/--no-interpreter-reexec", default=None,
              help="let the app's own children started as `sys.executable -m MODULE`, "
                   "`-c CODE` or with a script of the app run as Python, or (--no-...) run the "
                   "app in them, for an app whose own options are named -m or -c; with "
                   "neither, they are refused (exit 70)")  # fmt: skip
@click.option("--python-interpreter/--no-python-interpreter", default=None,
              help="let the executable, started under a name that is none of its commands, run "
                   "a Python file of the host (`EXE PATH [ARGUMENT...]`, PATH with a `/`) or a "
                   "program on a pipe as standard input (`EXE` alone) as `python` does, for "
                   "every caller: tools that hand `sys.executable` a file to run (Ansible on "
                   "localhost) need it, and it makes the executable a Python interpreter for "
                   "whoever may start it; for an executable with several commands, none named "
                   "like it, and only with `--interpreter-reexec`")  # fmt: skip
@click.option("--signing-key", metavar="KEY", type=click.Path(path_type=Path),
              help="sign the output with this `.key` file after the smoke test, writing "
                   "`OUTPUT.sig` (default: `FSBPYR_SIGNING_KEY`, else unsigned); a key that "
                   "cannot be used gives a warning and an unsigned build")  # fmt: skip
@click.option("--smoke/--no-smoke", default=None,
              help="run the new executable once as a smoke test (default) or skip it")  # fmt: skip
@click.option("--smoke-args", "smoke_args_text", metavar="ARGS",
              help="also run the new executable once with ARGS (one string, split like a "
                   "shell would), for example \"--version\", and fail the build unless it "
                   "exits 0; only you know which arguments have no side effects; with several "
                   "commands the first word is the command (\"acme-db --version\")")  # fmt: skip
@click.option("--strict/--no-strict", default=None,
              help="fail the build, leaving the output as it was, on any warning about the app "
                   "and on an unlocked build; requirements files must pin and hash every "
                   "line. Not counted: the build host's uv and git, the notes on `requirements/` "
                   "files and `Pipfile.lock` indexes, and the guesses about packages (helper "
                   "interpreters, files read next to `__file__`, shared objects, "
                   "executables)")  # fmt: skip
@click.option("-v", "--verbose", is_flag=True,
              help="print each uv command and let uv's error output through")  # fmt: skip
def build_command(  # noqa: PLR0913  click passes every option by name
    *,
    project: Path,
    python: str | None,
    glibc: str | None,
    entry: str | None,
    output: Path | None,
    requirements: str | None,
    extras: tuple[str, ...],
    fs_packages: tuple[str, ...],
    allowed_system_libs: tuple[str, ...],
    offline: bool | None,
    include_source: bool | None,
    fast_compression: bool | None,
    best_compression: bool | None,
    hints: bool | None,
    interpreter_reexec: bool | None,
    python_interpreter: bool | None,
    signing_key: Path | None,
    smoke: bool | None,
    smoke_args_text: str | None,
    strict: bool | None,
    verbose: bool,
) -> int:
    from .signing import take_build_variables  # noqa: PLC0415  keep --version fast

    signing = take_build_variables(signing_key)  # before anything can start a process
    if _unsupported_python():
        return 1
    if fast_compression and best_compression:
        raise click.UsageError("--fast-compression and --best-compression exclude each other")
    _collect_when_due()
    from .assemble import AssemblyError  # noqa: PLC0415  keep --version fast
    from .build import BuildError, build  # noqa: PLC0415
    from .bytecode import BytecodeError  # noqa: PLC0415
    from .classify import ClassifyError  # noqa: PLC0415
    from .closure import ClosureError  # noqa: PLC0415
    from .config import ConfigError, load_config  # noqa: PLC0415
    from .dispatch import DispatchError, run  # noqa: PLC0415
    from .payload.format import PayloadError  # noqa: PLC0415
    from .project import Project, ProjectError  # noqa: PLC0415
    from .pyversion import resolve  # noqa: PLC0415
    from .runtime.registry import RuntimeCacheError  # noqa: PLC0415
    from .staging import StagingError  # noqa: PLC0415
    from .targets import UnsupportedHost  # noqa: PLC0415
    from .text import plural  # noqa: PLC0415

    try:
        smoke_args = None if smoke_args_text is None else tuple(shlex.split(smoke_args_text))
    except ValueError as exc:
        raise click.UsageError(f"--smoke-args: {exc}") from exc
    errors = (AssemblyError, BuildError, BytecodeError, ClassifyError, ClosureError, ConfigError,
              DispatchError, PayloadError, ProjectError, RuntimeCacheError, StagingError,
              UnsupportedHost, OSError)  # fmt: skip
    try:
        loaded = Project.load(project, requirements)
        config = load_config(
            loaded,
            python=python,
            glibc=glibc,
            entry=entry,
            output=output.absolute() if output else None,  # a link: build._output_path
            requirements=requirements,
            extras=extras or None,
            allowed_system_libs=allowed_system_libs or None,
            fs_packages=fs_packages or None,
            offline=offline,
            include_source=include_source,
            smoke=smoke,
            smoke_args=smoke_args,
            strict=strict,
            hints=hints,
            fast_compression=fast_compression,
            best_compression=best_compression,
            interpreter_reexec=interpreter_reexec,
            python_interpreter=python_interpreter,
        )
        loaded = (loaded if config.requirements == requirements  # the settings may name the
                  else Project.load(project, config.requirements))  # lock source  # fmt: skip
        chosen = resolve(loaded, config.python, own=DEFAULT_PYTHON).version
        if chosen != DEFAULT_PYTHON:  # another fsbpyr builds it, given this command line
            args = click.get_current_context().obj  # main() put it there
            return run(chosen, args, lambda message: print(f"fsbpyr: {message}"),
                       offline=config.offline, signing=signing)
        result = build(project, config, verbose=verbose,
                       log=lambda message: print(f"fsbpyr: {message}"))
    except errors as exc:
        for warning in getattr(exc, "__notes__", ()):  # collected before the error
            print(f"fsbpyr: warning: {warning}", file=sys.stderr)
        print(f"fsbpyr: error: {exc}", file=sys.stderr)
        return 1
    for warning in result.warnings:
        print(f"fsbpyr: warning: {warning}", file=sys.stderr)
    glibc = f", glibc >= {result.glibc}" if result.glibc else ""
    entry = (plural(len(result.commands), "command") if result.commands
             else f"entry {result.entrypoint}")
    print(f"fsbpyr: built {result.output} ({result.size / 1e6:.1f} MB, {entry}{glibc})")
    if result.commands:
        print(f"fsbpyr: commands: {', '.join(result.commands)}; "
              f"{_commands_hint(result.output.name, result.commands)}")  # fmt: skip
    for link in result.links:
        print(f"fsbpyr: linked {link} -> {link.readlink()}")
    if result.target_needs:
        print(f"fsbpyr: target needs: {result.target_needs}")
    if result.loose:
        from .links import deploy_recipe  # noqa: PLC0415  keep --version fast

        for line in deploy_recipe(result.output, result.commands):
            print(f"fsbpyr: {line}")
    _sign_output(result.output, signing)
    return 0


def _commands_hint(own: str, commands: Sequence[str]) -> str:
    """How to start the commands: ``own COMMAND`` starts the command named ``own``, if there is
    one, whatever its first argument."""
    if own in commands:
        return f"start {own} as {own}, the others through their links"
    return f"start one through its link, or as {own} COMMAND"


def _sign_output(output: Path, request: "BuildSigning") -> None:
    """Sign what a build wrote, if it is to be signed. Signing is optional for apps: a failure
    warns, and the build stands."""
    from .signing import sign_output, warning_lines  # noqa: PLC0415  keep --version fast

    if not request.wanted:
        return
    done, why = sign_output(output, request)
    if why is None:
        print(f"fsbpyr: {done}")
        return
    for line in warning_lines(output, why):
        print(f"fsbpyr: WARNING {line}", file=sys.stderr)


@cli.command("inspect", short_help="show what an executable was built from",
             help="show what BINARY, an executable built by fsbpyr, was built from")  # fmt: skip
@click.argument("binary", type=click.Path(path_type=Path))
@click.option("--json", "as_json", is_flag=True, help="machine-readable output")
@click.option("--verify", is_flag=True, help="recompute the file's digest and print its SHA-256")
@click.option("--all-modules", is_flag=True, help="list every module, not only top-level names")
@click.option("--files", "list_files", is_flag=True,
              help="list every packaged file with its kind, size and SHA-256")  # fmt: skip
@click.option("--licenses", "show_licenses", is_flag=True,
              help="print the third-party licence notices BINARY carries: the runtime's, and "
                   "the distributions' as far as they ship them")  # fmt: skip
def inspect_command(  # noqa: PLR0913  click passes every option by name
    *,
    binary: Path,
    as_json: bool,
    verify: bool,
    all_modules: bool,
    list_files: bool,
    show_licenses: bool,
) -> int:
    if show_licenses and (as_json or verify or all_modules or list_files):
        raise click.UsageError("--licenses cannot be combined with the other options")
    _collect_when_due()
    if show_licenses:
        return _print_licenses(binary)
    from .inspection import InspectError, as_text, read  # noqa: PLC0415  fast --version
    from .inspection import as_json as json_text  # noqa: PLC0415

    try:
        report = read(binary, verify=verify, files=list_files)
    except InspectError as exc:
        print(f"fsbpyr: error: {exc}", file=sys.stderr)
        return 1
    if as_json:
        print(json_text(report, all_modules=all_modules))
    else:
        print("\n".join(as_text(report, all_modules=all_modules)))
    return 0


def _print_licenses(binary: Path) -> int:
    from .licensing import read, render  # noqa: PLC0415  keep --version fast
    from .payload.format import PayloadError  # noqa: PLC0415

    try:
        print(render(read(binary)))
    except PayloadError as exc:
        print(f"fsbpyr: error: {binary} is not an executable fsbpyr built ({exc})", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"fsbpyr: error: cannot read {binary}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    return 0


@cli.group("key", help="make signing keys, and trust the keys of projects")
def key_group() -> None:
    pass


@key_group.command("new", short_help="make a signing key",
                   help="make a signing key: NAME.key (mode 600, keep it secret) and NAME.pub, "
                        "and print the fingerprint to hand out with NAME.pub. The passphrase "
                        "comes from `FSBPYR_SIGNING_PASSPHRASE`, else it is asked for twice on "
                        "the terminal. Nothing that exists is replaced.")  # fmt: skip
@click.argument("name", metavar="NAME", type=click.Path(path_type=Path))
def key_new(*, name: Path) -> int:
    from .signing import SigningError  # noqa: PLC0415  keep --version fast
    from .signing import key_new as make  # noqa: PLC0415

    try:
        print_key = make(name)
    except SigningError as exc:
        return _signing_error(exc)
    print(f"wrote {name}.key (keep it secret) and {name}.pub\nfingerprint {print_key}")
    return 0


@key_group.command("trust", short_help="save the key of a project",
                   help="save PUBKEY as the key that signs PROJECT, once FINGERPRINT, all of it, "
                        "is the file's. Get both from the publisher, by a way you trust: this is "
                        "what a pass of `fsbpyr verify` means. The keys of fsbpyr itself are "
                        "pinned in it.")  # fmt: skip
@click.argument("project", metavar="PROJECT")
@click.argument("pubkey", metavar="PUBKEY", type=click.Path(path_type=Path))
@click.argument("fingerprint", metavar="FINGERPRINT")
@click.option("--replace", is_flag=True, help="replace another key saved for PROJECT")
def key_trust(*, project: str, pubkey: Path, fingerprint: str, replace: bool) -> int:
    from .signing import SigningError  # noqa: PLC0415  keep --version fast
    from .signing import key_trust as save  # noqa: PLC0415

    try:
        done = save(project, pubkey, fingerprint, replace=replace)
    except SigningError as exc:
        return _signing_error(exc)
    if done.unchanged:
        print(f"{done.project} already has this key, {done.key}")
    elif done.replaced:
        print(f"replaced the key of {done.project}: {done.replaced} -> {done.key}")
    else:
        print(f"trusted the key of {done.project}: {done.key}")
    return 0


@cli.command("sign", short_help="sign a file, writing FILE.sig",
             help="sign FILE, writing FILE.sig beside it; the new signature is checked first, and "
                  "nothing that exists is replaced. For an executable fsbpyr built, the project "
                  "comes from its build info; for any other file `--project` names it. The "
                  "passphrase comes from `FSBPYR_SIGNING_PASSPHRASE`, else it is asked for on "
                  "the terminal.")  # fmt: skip
@click.argument("file", metavar="FILE", type=click.Path(path_type=Path))
@click.option("--project", metavar="P", help="the project FILE belongs to; for an executable "
              "fsbpyr built it must be the one in its build info")  # fmt: skip
@click.option("--signing-key", metavar="KEY", type=click.Path(path_type=Path),
              help="the `.key` file (default: `FSBPYR_SIGNING_KEY`)")  # fmt: skip
def sign_command(*, file: Path, project: str | None, signing_key: Path | None) -> int:
    from .signing import SigningError, sign, signing_key_path  # noqa: PLC0415  fast --version

    try:
        written, name, print_key = sign(file, project=project, key=signing_key_path(signing_key))
    except SigningError as exc:
        return _signing_error(exc)
    print(f"signed {file} as {name} with key {print_key}\nwrote {written}")
    return 0


@cli.command("verify", short_help="check a file's signature",
             help="check FILE against the trusted key of its project: exit 0 and VERIFIED, exit 1 "
                  "and NOT VERIFIED, exit 2 when it cannot be told (no trusted key, a project "
                  "not named). It uses what `--signature` and `--checksums` name, and nothing "
                  "else; without them FILE.sig, else a signed `SHA256SUMS` beside FILE that "
                  "lists it; a link is checked as the file it leads to. A file of fsbpyr with "
                  "neither is checked against the `SHA256SUMS` and `SHA256SUMS.sig` of the release "
                  "it records, downloaded from GitHub, with a warning of what that can and cannot "
                  "show. A pass means that the holder of the trusted key signed exactly this "
                  "file, as the project printed. It does not mean that the app is safe, or the "
                  "newest.")  # fmt: skip
@click.argument("file", metavar="FILE", type=click.Path(path_type=Path))
@click.option("--project", metavar="P", help="FILE must be this project's; whoever expects a "
              "certain app gives this, or a genuine file of any trusted project "
              "passes")  # fmt: skip
@click.option("--checksums", metavar="SUMS", type=click.Path(path_type=Path),
              envvar="FSBPYR_VERIFY_CHECKSUMS",
              help="a checksums file that lists FILE; it is signed by `SUMS.sig` unless "
                   "`--signature` names its signature (default: "
                   "`FSBPYR_VERIFY_CHECKSUMS`)")  # fmt: skip
@click.option("--signature", metavar="SIG", type=click.Path(path_type=Path),
              envvar="FSBPYR_VERIFY_SIGNATURE",
              help="FILE's signature, or with `--checksums` that file's (default: "
                   "`FSBPYR_VERIFY_SIGNATURE`)")  # fmt: skip
def verify_command(
    *, file: Path, project: str | None, checksums: Path | None, signature: Path | None
) -> int:
    from .signing import (  # noqa: PLC0415  keep --version fast
        RELEASE_PROJECT,
        NothingToCheck,
        NotVerified,
        SigningError,
        verify,
    )

    try:
        try:
            print(verify(file, project, checksums=checksums, signature=signature).line())
        except NothingToCheck as missing:
            if missing.target.project != RELEASE_PROJECT:
                raise
            return _check_against_release(missing)
    except NotVerified as exc:
        print(f"NOT VERIFIED: {exc}", file=sys.stderr)
        return 1
    except SigningError as exc:
        return _signing_error(exc)
    return 0


def _check_against_release(missing: "NothingToCheck") -> int:
    """`verify` of a file of fsbpyr with nothing to check it by: its release is asked, and whatever
    that says comes with what it is worth, since the check runs inside an fsbpyr."""
    from .selfupdate import release_files  # noqa: PLC0415  keep --version fast
    from .signing import NotVerified, check_listed, release_check_lines  # noqa: PLC0415

    tag, sums, signature = release_files(
        missing, lambda message: print(f"fsbpyr: {message}", file=sys.stderr))
    code = 0
    try:
        print(check_listed(missing.target, sums, signature, f"SHA256SUMS of {tag}").line(),
              flush=True)  # fmt: skip
    except NotVerified as exc:
        print(f"NOT VERIFIED: {exc}", file=sys.stderr)
        code = 1
    for line in release_check_lines(tag):
        print(f"fsbpyr: WARNING {line}", file=sys.stderr)
    return code


def _signing_error(exc: Exception) -> int:
    """A usage or setup error of ``key``, ``sign`` or ``verify``: exit 2, as usage errors. 1 means
    NOT VERIFIED only."""
    print(f"fsbpyr: error: {exc}", file=sys.stderr)
    return 2


@cli.group("runtime", help="manage runtimes (native stub + stdlib)")
def runtime_group() -> None:
    pass


@runtime_group.command("build", help="fetch CPython, link launcher, compile stdlib")
@click.option("--python", metavar="X.Y", default=DEFAULT_PYTHON, show_default=True,
              help="the Python version, major.minor")  # fmt: skip
@click.option("--glibc", "baseline", type=click.Choice(["2.34", "2.28"]), default="2.34",
              show_default=True,
              help="the glibc the stub is linked for: 2.34 (Debian 12's sysroot) or 2.28 "
              "(Rocky Linux 8.10's, for EL8 hosts)")  # fmt: skip
@click.option("--clang", type=click.Path(path_type=Path),
              help="clang to use (default: search PATH)")  # fmt: skip
def runtime_build(*, python: str, baseline: str, clang: Path | None) -> int:
    if _unsupported_python():
        return 1
    _collect_when_due()
    from .runtime import (  # noqa: PLC0415  keep --version fast
        pbs,
        registry,
        stdlib,
        stub,
        sysroot,
        toolchain,
    )

    try:
        registry.build_runtime(python, clang=clang, baseline=baseline)
    except (
        LookupError,
        registry.RuntimeCacheError,
        toolchain.ToolchainError,
        pbs.PbsError,
        stub.StubBuildError,
        stdlib.StdlibError,
        sysroot.SysrootError,
        OSError,
    ) as exc:
        print(f"fsbpyr: error: {exc}", file=sys.stderr)
        return 1
    return 0


@runtime_group.command("list", help="list the embedded runtime and the runtimes in the cache")
def runtime_list() -> int:
    _collect_when_due()
    from .runtime import registry  # noqa: PLC0415  keep --version fast

    try:
        runtimes = registry.list_runtimes()
    except registry.RuntimeCacheError as exc:
        print(f"fsbpyr: error: {exc}", file=sys.stderr)
        return 1
    for runtime_id, version, baseline in runtimes:
        print(f"{runtime_id}  Python {version}  glibc {baseline}")
    return 0


@cli.group("cache", help="manage fsbpyr's caches")
def cache_group() -> None:
    pass


@cache_group.command("gc", help="remove what nothing uses any more: from the tool's cache and "
                     "every app cache")  # fmt: skip
def cache_gc() -> int:
    """``fsbpyr cache gc``: the tool's cache, then every app cache found (D38); 1 if anything
    could not be removed, or the caches cannot be found (no home directory)."""
    from .boot._fsbpyr_rt import gc  # noqa: PLC0415  keep --version fast
    from .runtime import collect, registry  # noqa: PLC0415

    try:
        tool = registry.cache_root()
        apps = collect.app_caches()
    except registry.RuntimeCacheError as exc:
        print(f"fsbpyr: error: {exc}", file=sys.stderr)
        return 1
    runs = [(tool, functools.partial(collect.collect_tool, tool))]
    runs += [(root, functools.partial(gc.collect, str(root))) for root in apps]
    failed = False
    for root, run in runs:
        try:
            report = run()
        except OSError as exc:  # the root itself: the next one is collected all the same
            print(f"fsbpyr: collecting {root} failed: {exc}", file=sys.stderr)
            failed = True
            continue
        print(report.text())
        failed |= bool(report.errors)
    return 1 if failed else 0


@cli.group("self", help="manage this fsbpyr executable")
def self_group() -> None:
    pass


@self_group.command("update", help="replace this executable with the latest release\n\n"
                    "Downloads the latest GitHub release's build for the Python this executable "
                    "runs on, `fsbpyr-3.X-TARGET.xz`, when it is newer (it never moves to another "
                    "Python: install.sh --python does), verifies it as `inspect --verify` "
                    "does before anything runs it, and "
                    "renames it over this executable. The man page and the completions that "
                    "`make install` put under the same prefix are written again. Only "
                    "released executables update themselves.")  # fmt: skip
def self_update() -> int:
    from .selfupdate import UpdateError, update  # noqa: PLC0415  keep --version fast

    def warn(message: str) -> None:
        print(f"fsbpyr: warning: {message}", file=sys.stderr)

    try:
        update(log=lambda message: print(f"fsbpyr: {message}"), warn=warn)
    except UpdateError as exc:
        print(f"fsbpyr: error: {exc}", file=sys.stderr)
        return 1
    return 0


@cli.command(
    "completion",
    short_help="print the shell completion script for SHELL",
    help="print the shell completion script for SHELL (bash, zsh or fish); the shell then asks "
    "fsbpyr for the words, so `--entry` and `--extra` offer the project's console scripts and "
    "extras\n\n"
    "\b\n"
    "fsbpyr completion bash > ~/.local/share/bash-completion/completions/fsbpyr\n"
    "fsbpyr completion zsh > ~/.zfunc/_fsbpyr  # a directory in $fpath, before compinit\n"
    "fsbpyr completion fish > ~/.config/fish/completions/fsbpyr.fish",
)
@click.argument("shell", metavar="SHELL", type=click.Choice(list(COMPLETERS)))
def completion(*, shell: str) -> int:
    print(COMPLETERS[shell](cli, {}, PROG, COMPLETE_VAR).source())
    return 0


# The man page's EXAMPLES: a command line, then what it does. A test runs each one through the
# commands above, so no example can name an option or a command that is gone.
EXAMPLES = (
    ("fsbpyr build",
     "Build the project in the current directory into `dist/`, named after its console "
     "script."),
    ("fsbpyr build ~/src/mytool -o ~/.local/bin/mytool",
     "Build another project, straight into a directory on `PATH`."),
    ("fsbpyr build --python 3.12",
     "Build for Python 3.12, whatever `requires-python` and `.python-version` say. This fsbpyr "
     "hands the build to its 3.12 variant, which it fetches from its own release the first "
     "time."),
    ("fsbpyr build --glibc 2.28",
     "Build an app for EL8 hosts (glibc 2.28). It needs the glibc 2.28 stub from the "
     "companion release el8-vX.Y.Z of this fsbpyr's release: fetched once, or placed "
     "beside the fsbpyr executable."),
    ("fsbpyr build --entry mytool --extra fancy",
     "Pick one of the project's console scripts, and install the project's extra `fancy` "
     "with it."),
    ("fsbpyr build --no-source --best-compression",
     "The smallest executable: bytecode without the `.py` sources, native libraries as xz. "
     "Tracebacks show no source lines, and the first run takes longer."),
    ("fsbpyr build --source",
     "Keep the sources, for a build to debug, of a project whose `pyproject.toml` sets "
     "`include-source = false`."),
    ("fsbpyr build --fs-package mypkg.templates --allow-system-lib libcuda.so.1",
     "Put the files of `mypkg.templates` on disk for code that opens them by path, and let "
     "native code load the GPU driver's `libcuda.so.1` from the host."),
    ("fsbpyr inspect --verify ~/.local/bin/mytool",
     "Show what an executable was built from, and recompute its digest."),
    ("fsbpyr inspect --json --all-modules dist/mytool",
     "The same report as JSON, with every module listed."),
    ("fsbpyr key new ~/keys/mytool",
     "Make a signing key: `mytool.key`, to keep secret, and `mytool.pub`, to hand out with the "
     "fingerprint it prints."),
    ("fsbpyr build --signing-key ~/keys/mytool.key",
     "Build and sign: it asks for the passphrase after the smoke test, and writes `dist/mytool` "
     "and `dist/mytool.sig`."),
    ("fsbpyr sign --project mytool mytool-docs.tar.gz",
     "Sign any file as the project's."),
    ("fsbpyr key trust mytool mytool.pub SHA256:64-HEX-DIGITS",
     "Trust the key a publisher handed out, after checking all of its fingerprint."),
    ("fsbpyr verify --project mytool mytool",
     "Check that the file is the one the holder of that key signed."),
    ("fsbpyr runtime build",
     "Build the runtime that fsbpyr needs when it runs from a checkout or a wheel: once, with "
     "clang and lld 23 or newer."),
    ("fsbpyr cache gc",
     "Collect fsbpyr's own cache and every app cache now, rather than when the next "
     "collection is due."),
    ("fsbpyr self update",
     "Replace this executable with the latest release, if it is newer, along with the man "
     "page and completions installed beside it."),
    ("fsbpyr completion bash > ~/.local/share/bash-completion/completions/fsbpyr",
     "Install the completion for bash; new shells pick it up."),
    ("fsbpyr man > ~/.local/share/man/man1/fsbpyr.1",
     "Install this page."),
)  # fmt: skip


@cli.command("man", help="print the man page (roff)\n\n\b\n"
             "fsbpyr man > ~/.local/share/man/man1/fsbpyr.1")  # fmt: skip
def man() -> int:
    from .manpage import render  # noqa: PLC0415  keep --version fast

    print(render(cli, PROG, EXAMPLES), end="")
    return 0


def _unsupported_python() -> bool:
    """True, with the error printed, on any Python but 3.12 to 3.15 (D13, D16: the canonical
    bytecode knows their marshal formats). pip refuses to install fsbpyr on others, but
    `uv pip install` and `uv tool install` ignore the upper bound of its requires-python, and
    the build would fail only after staging."""
    from .bytecode import SUPPORTED_PYTHON  # noqa: PLC0415  keep --version fast

    if sys.version_info[:2] in SUPPORTED_PYTHON:
        return False
    names = [f"{major}.{minor}" for major, minor in sorted(SUPPORTED_PYTHON)]
    print(f"fsbpyr: error: fsbpyr runs on CPython {', '.join(names[:-1])} and {names[-1]} only, "
          f"not {sys.version_info[0]}.{sys.version_info[1]}", file=sys.stderr)  # fmt: skip
    return True


def _collect_when_due() -> None:
    """The tool's cache, collected at the start of ``build``, ``inspect``, ``runtime build`` and
    ``runtime list`` once a day, or once an hour when its file system has less than 10% free
    (D38); a failure never stops the command, and is reported unless it is a missing home
    directory, a cache this user may not write or a read-only file system."""
    from .runtime import collect, registry  # noqa: PLC0415  keep --version fast

    try:
        collect.collect_when_due(registry.cache_root())
    except RuntimeError:
        pass  # no home directory: no cache to collect
    except PermissionError:
        pass  # a cache we may not write (read-only, or not ours): not ours to collect
    except OSError as exc:
        if exc.errno != errno.EROFS:
            print(f"fsbpyr: collecting the cache failed: {exc}", file=sys.stderr)


def _internal_error(exc: Exception) -> int:
    """An unexpected exception: its traceback, then where to report it."""
    from .selfupdate import REPO  # noqa: PLC0415  keep --version fast
    from .vcs import own_version  # noqa: PLC0415

    traceback.print_exception(exc)
    print(f"fsbpyr: internal error (fsbpyr {own_version()}): {type(exc).__name__}: {exc}; "
          f"please report at https://github.com/{REPO}/issues with the output above and "
          "`fsbpyr inspect --json`", file=sys.stderr)  # fmt: skip
    return 1


def _terminate(signum: int, frame: object) -> None:
    """SIGTERM, like SIGINT: the unwinding removes what a build was writing."""
    raise KeyboardInterrupt


def main(argv: Sequence[str] | None = None) -> int:
    previous = signal.signal(signal.SIGTERM, _terminate)
    try:
        return _run(argv)
    finally:
        signal.signal(signal.SIGTERM, previous)


def _run(argv: Sequence[str] | None) -> int:
    try:
        code: int = cli.main(args=argv, prog_name=PROG, complete_var=COMPLETE_VAR,
                             standalone_mode=False,
                             obj=list(sys.argv[1:] if argv is None else argv))  # fmt: skip
    except click.ClickException as exc:  # usage errors: 2, as before
        exc.show()
        return exc.exit_code
    except click.Abort:  # click's form of KeyboardInterrupt
        print("fsbpyr: interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # the last resort: a bug, not a failure to explain
        return _internal_error(exc)
    return code
