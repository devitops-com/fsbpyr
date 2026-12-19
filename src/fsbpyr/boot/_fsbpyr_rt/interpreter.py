"""The executable as the Python interpreter that ``sys.executable`` promises
(``python-interpreter``, plan D47).

Tools hand ``sys.executable`` a Python file of the host: Ansible runs each module on the
implicit localhost as ``/bin/sh -c '<sys.executable> <tmp>/AnsiballZ_x.py'``, with pipelining
as ``/bin/sh -c '<sys.executable>'`` and the program on standard input, and with ``become``
through ``sudo -u USER /bin/sh -c ...``. The parent of such a start is a shell, with ``become``
one of another user, so the D22 parent check can never hold for it, and no check of the caller
holds in all three chains. A build that sets ``python-interpreter`` therefore gives the check up
for these two forms, for every caller: such an executable is a Python interpreter for whoever
may start it (docs/security.md).

Only a start of a multi-command executable that names no command gets here, the start that
ends with the usage and status 2 otherwise (``_fsbpyr_boot._command``), so no start that
runs a command changes its meaning:

- ``<exe> PATH [ARGUMENT...]``, PATH holding a ``/`` (a command's name never does): the file
  runs as ``python PATH ARGUMENT...`` runs it.
- ``<exe>`` alone with a pipe or a socket as standard input, what a parent that hands a
  program over gives: the program is read from it, as ``python`` reads it. A terminal,
  ``/dev/null`` and a file get the usage (no interactive interpreter; a start by cron or a
  service manager is not taken for a program).

Nothing else of CPython's command line is taken: an option before PATH, ``-``, ``-m`` and
``-c`` end with the usage as before. ``-m``, ``-c`` and the scripts of the payload stay what
D23 made them, the app's own children, parent checked: such a build always has
``interpreter-reexec = true`` (the build refuses the setting without it), so a program run
here starts its own helpers through ``sys.executable`` as it does under ``python``. A
directory and a zip file are not run.
"""

import json
import os
import stat
import sys
from _frozen_importlib_external import SourceFileLoader
from types import CodeType

EXIT_USAGE = 2  # CPython's status for a file it cannot open
_STDIN = "<stdin>"


def _source(path: str) -> bytes:
    """The file's bytes; a file that cannot be read ends the start as CPython ends it."""
    try:
        with open(path, "rb") as file:
            return file.read()
    except OSError as error:
        sys.stderr.write(f"{sys.orig_argv[0]}: can't open file {path!r}: "
                         f"[Errno {error.errno}] {error.strerror}\n")  # fmt: skip
        raise SystemExit(EXIT_USAGE) from None


def _compiled(source: bytes, filename: str) -> CodeType:
    """The program's code. A syntax error is shown as CPython shows it for a script, without
    this module's frame, and ends the start with status 1."""
    try:
        return compile(source, filename, "exec", dont_inherit=True)
    except SyntaxError as error:
        sys.excepthook(type(error), error.with_traceback(None), None)
        raise SystemExit(1) from None


def _absolute(path: str) -> str:
    """``path`` as CPython names a script: the working directory in front of a relative one,
    nothing collapsed; as given where there is no working directory."""
    if path.startswith("/"):
        return path
    try:
        return f"{os.getcwd()}/{path}"
    except OSError:
        return path


def _piped_stdin() -> bool:
    """Whether standard input is a pipe or a socket. A start without standard input has the
    launcher's own file as descriptor 0, or none: neither is one."""
    try:
        mode = os.fstat(0).st_mode
    except OSError:
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def chosen(build_info: str) -> bool:
    """Whether the build chose ``python-interpreter``: its build information says so."""
    return json.loads(build_info).get("python_interpreter") is True


def program(argv: list[str]) -> CodeType | None:
    """The code ``argv`` asks this executable to run as Python, with ``sys.argv``, ``sys.path``
    and ``__main__`` made what ``python`` makes them for it; None if ``argv`` names no program:
    the start then ends with the usage."""
    main = sys.modules["__main__"]
    if len(argv) < 2:  # `python` alone: the program is on standard input
        if not _piped_stdin():
            return None
        source, filename = sys.stdin.buffer.read(), _STDIN
        sys.argv[:] = [""]
        sys.path.insert(0, "")
    elif "/" in argv[1]:
        filename = _absolute(argv[1])
        source = _source(filename)
        sys.argv[:] = argv[1:]
        sys.path.insert(0, os.path.dirname(os.path.realpath(filename)))
        main.__loader__ = SourceFileLoader("__main__", filename)
    else:
        return None
    main.__dict__.pop("_fsbpyr_boot", None)  # the launcher's own import: no name of `python`'s
    main.__file__ = filename
    if sys.version_info < (3, 15):  # 3.15 no longer sets it
        main.__cached__ = None  # type: ignore[attr-defined]
    return _compiled(source, filename)
