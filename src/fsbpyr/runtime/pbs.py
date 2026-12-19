"""python-build-standalone distributions: verified download, safe extraction, link metadata."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import elf
from ..compat import tarfile
from ..text import tail_lines
from . import ar
from .hold import hold
from .pins import PbsPin

_INITTAB_ENTRY = re.compile(r'\{"([A-Za-z0-9_.]+)",\s*PyInit_')
_INITTAB_NAME = re.compile(r'\{"([A-Za-z0-9_.]+)",')  # builtins, sys, marshal, _warnings too
_LLVM_BITCODE = re.compile(r"llvm-bitcode:(\d+)\.")
_CHUNK = 1 << 20
_LIBZSTD = "build/lib/libzstd.a"
_HACL = "build/Modules/_hacl"  # the HACL* objects of the hash modules
_C_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# The extension modules PBS builds that the stub does not link: the test modules made to be
# loaded as shared objects, _tkinter (Tcl/Tk and X11), _dbm (Berkeley DB) and _crypt. Up to
# 20261201 PBS built exactly these as shared objects only, every other one into libpython.a.
# Since 20261208 it builds every extension module as a shared object but the core's, _ssl,
# _hashlib and on 3.14 and 3.15 a few more, and no field of PYTHON.json tells these from the
# others. A module PBS adds is linked. A change of this list or of the form of the generated
# table (stub.inittab_source) changes the link, which the runtime id does not cover, so
# registry.LAYOUT_VERSION is bumped with it.
NOT_LINKED = frozenset({
    "_crypt", "_ctypes_test", "_dbm", "_testbuffer", "_testcapi", "_testexternalinspection",
    "_testimportmultiple", "_testlimitedcapi", "_testmultiphase", "_testsinglephase", "_tkinter",
})  # fmt: skip
_ZSTD_VERSION_MEMBER = "zstd_common.o"  # holds the string ZSTD_versionString() returns
_ZSTD_STRINGS = ".rodata.str1.1"  # the object's C strings, NUL-terminated
_ZSTD_VERSION = re.compile(rb"\d+\.\d+\.\d+")
_ERROR_TAIL = 500


class PbsError(RuntimeError):
    """Download, verification or layout problem with a PBS distribution."""


@dataclass(frozen=True, slots=True)
class LinkInputs:
    libpython: Path
    extra_objects: tuple[Path, ...]  # built-in extension objects missing from libpython.a
    static_libs: tuple[Path, ...]
    system_libs: tuple[str, ...]
    # (module, init function) of the built-in modules that libpython.a's inittab lacks, by
    # name: the launcher registers them (stub.inittab_source, main.c)
    registered: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class PbsDist:
    """An extracted PBS "full" distribution (the directory containing PYTHON.json)."""

    root: Path
    info: dict[str, Any]

    @classmethod
    def load(cls, root: Path) -> PbsDist:
        try:
            info = json.loads((root / "PYTHON.json").read_text())
        except (OSError, ValueError) as exc:
            raise PbsError(f"{root} is not a PBS distribution: {exc}") from exc
        return cls(root, info)

    @property
    def version(self) -> str:
        return str(self.info["python_version"])

    @property
    def python(self) -> str:
        return str(self.info["python_major_minor_version"])

    @property
    def tag(self) -> str:
        return str(self.info["python_tag"])

    @property
    def triple(self) -> str:
        return str(self.info["target_triple"])

    @property
    def hexversion(self) -> int:
        return int(self.info["python_implementation_hex_version"])

    @property
    def bytecode_magic(self) -> bytes:
        return bytes.fromhex(self.info["python_bytecode_magic_number"])

    @property
    def llvm_major(self) -> int:
        match = _LLVM_BITCODE.match(self.info["build_info"]["object_file_format"])
        if match is None:
            raise PbsError("distribution objects are not LLVM bitcode; unsupported flavor")
        return int(match.group(1))

    @property
    def interpreter(self) -> Path:
        return self.root / str(self.info["python_exe"])

    @property
    def stdlib(self) -> Path:
        return self.root / str(self.info["python_paths"]["stdlib"])

    @property
    def include(self) -> Path:
        return self.root / str(self.info["python_paths"]["include"])

    def _inittab(self) -> str:
        """PBS's inittab: the C source of the table libpython.a holds."""
        return (self.root / str(self.info["build_info"]["inittab_source"])).read_text()

    def inittab_modules(self) -> set[str]:
        """The modules of PBS's inittab that have an init function: compiled into libpython."""
        return set(_INITTAB_ENTRY.findall(self._inittab()))

    def builtin_modules(self) -> list[str]:
        """The extension modules the stub has built in: those of PBS's inittab, and those PBS
        built as shared objects, but for NOT_LINKED, which link_inputs links from their objects
        and the launcher registers."""
        known = self.info["build_info"]["extensions"]
        shared = {name for name, variants in known.items() if variants[0].get("shared_lib")}
        return sorted((self.inittab_modules() & known.keys()) | (shared - NOT_LINKED))

    def stub_builtins(self) -> tuple[str, ...]:
        """The stub's ``sys.builtin_module_names``: every name of PBS's inittab, the modules
        the launcher registers besides, and its own ``_fsbpyr``."""
        names = {*_INITTAB_NAME.findall(self._inittab()), *self.builtin_modules(), "_fsbpyr"}
        return tuple(sorted(names))

    def hacl_objects(self) -> list[Path]:
        """The HACL* objects of the hash modules, by name."""
        return sorted((self.root / _HACL).glob("*.o"))


def link_inputs(dist: PbsDist, archive_members: set[str]) -> LinkInputs:
    """What to link besides libpython.a so every built-in module resolves (S1), and the modules
    the launcher registers, whose names go into C source (stub.inittab_source)."""
    build = dist.info["build_info"]
    extra: list[Path] = []
    static: list[Path] = []
    system = [link["name"] for link in build["core"]["links"] if link.get("system")]
    in_libpython = dist.inittab_modules()
    builtin = dist.builtin_modules()
    for name in builtin:
        variant = build["extensions"][name][0]
        for obj in variant["objs"]:
            path = dist.root / obj
            # A module of PBS's inittab is in libpython.a but for the objects the archive lacks
            # by name; any other module is linked from all its objects, whatever the archive's
            # members are called (_testinternalcapi's pytime.o is not the core's pytime.o).
            archived = name in in_libpython and obj.rsplit("/", 1)[-1] in archive_members
            if not archived and path not in extra:
                extra.append(path)
        for link in variant["links"]:
            if link.get("path_static") and dist.root / link["path_static"] not in static:
                static.append(dist.root / link["path_static"])
            elif link.get("system") and link["name"] not in system:
                system.append(link["name"])
    # PYTHON.json named the HACL* objects among the hash modules' objects up to 20261201, and
    # does for 3.12 and 3.13; since 20261208 the entries of 3.14 and 3.15 name only the module's
    # own object, so the HACL* objects that libpython.a lacks are linked by their directory.
    for path in dist.hacl_objects():
        if path.name not in archive_members and path not in extra:
            extra.append(path)
    registered = [(name, build["extensions"][name][0].get("init_fn"))
                  for name in builtin if name not in in_libpython]  # fmt: skip
    for name, init in registered:
        # PBS's init_fn is "NULL" for builtins and sys; a module's init function is PyInit_*
        if not (_C_NAME.fullmatch(name) and isinstance(init, str) and init.startswith("PyInit_")
                and _C_NAME.fullmatch(init)):  # fmt: skip
            raise PbsError(f"PYTHON.json names a module the launcher cannot register: {name!r} "
                           f"(init function {init!r}); both must be C identifiers, the "
                           "function's starting with PyInit_")  # fmt: skip
    # The launcher decodes zstd itself. 3.14's and 3.15's _zstd link libzstd.a; 3.12 and 3.13
    # have no _zstd, so no entry names the archive that PBS still ships (Phase 9 spike).
    zstd = dist.root / _LIBZSTD
    if zstd.is_file() and zstd not in static:
        static.append(zstd)
    return LinkInputs(
        libpython=dist.root / build["core"]["static_lib"],
        extra_objects=tuple(extra),
        static_libs=tuple(static),
        system_libs=tuple(system),
        registered=tuple(registered),
    )


_ASK_TIMEOUT = 60
_COMPONENTS = """\
import decimal, json, pyexpat, sqlite3, ssl, zlib
print(json.dumps({"expat": pyexpat.EXPAT_VERSION, "libmpdec": decimal.__libmpdec_version__,
                  "openssl": ssl.OPENSSL_VERSION, "sqlite": sqlite3.sqlite_version,
                  "zlib": zlib.ZLIB_RUNTIME_VERSION}))
"""
_EXTENSION_SUFFIXES = """\
import importlib.machinery, json
print(json.dumps(importlib.machinery.EXTENSION_SUFFIXES))
"""


def _ask(interpreter: Path, script: str, what: str) -> object:
    """What ``script``, run by ``interpreter``, prints as JSON."""
    try:
        result = subprocess.run([interpreter, "-I", "-c", script], capture_output=True,
                                text=True, timeout=_ASK_TIMEOUT, check=False)  # fmt: skip
        answer = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise PbsError(f"cannot run {interpreter} to read its {what}: {exc}") from exc
    if answer is None:
        raise PbsError(f"{interpreter} did not report its {what}: "
                       f"{tail_lines(result.stderr.strip(), _ERROR_TAIL)}")  # fmt: skip
    return answer


def component_versions(interpreter: Path) -> dict[str, str]:
    """The versions of the libraries ``interpreter`` carries, as it reports them: the ones a
    security fix concerns, recorded in the runtime and in every app (REP-3)."""
    versions = _ask(interpreter, _COMPONENTS, "library versions")
    if not isinstance(versions, dict):
        raise PbsError(f"{interpreter} did not report its library versions: {versions!r}")
    return {key: str(value) for key, value in versions.items()}


def zstd_version(dist: PbsDist) -> str | None:
    """The version of the ``libzstd.a`` the launcher links (every Python's, 3.12 and 3.13 too,
    which have no ``_zstd`` to ask): the one version string among the C strings of its
    ``zstd_common.o``. Not a scan of the whole object: on aarch64 the string section follows
    the code with no NUL before it, and ``.comment`` holds the compiler's version. None when
    there is no readable archive, no such member or not exactly one version in it."""
    try:
        members = dict(ar.read(dist.root / _LIBZSTD))
        strings = elf.section(members.get(_ZSTD_VERSION_MEMBER, b""), _ZSTD_STRINGS) or b""
    except (OSError, ar.ArError, elf.ElfError):
        return None
    found = {string for string in strings.split(b"\0") if _ZSTD_VERSION.fullmatch(string)}
    return found.pop().decode() if len(found) == 1 else None


def extension_suffixes(interpreter: Path) -> tuple[str, ...]:
    """The file name suffixes ``interpreter`` imports extension modules by, in its order.
    PYTHON.json lists them too, but its list lags: 3.15.1's names neither ``.abi3t.so``
    nor the abi3 suffixes with the architecture, which wheels for 3.15 use."""
    suffixes = _ask(interpreter, _EXTENSION_SUFFIXES, "extension suffixes")
    if not isinstance(suffixes, list) or not all(isinstance(s, str) for s in suffixes):
        raise PbsError(f"{interpreter} did not report its extension suffixes: {suffixes!r}")
    return tuple(suffixes)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


# Downloads are retried after a network failure (a TLS handshake that times out, a reset
# connection), never after an HTTP error: each attempt starts over, after these pauses.
DOWNLOAD_ATTEMPTS = 4
_RETRY_PAUSES_S = (2.0, 5.0, 10.0)
_BUSY = frozenset({429, 500, 502, 503, 504})  # a server's answers that the next try may not get


def download(url: str, sha256: str, target: Path) -> None:
    """Download ``url`` to ``target`` (atomically), checking its pinned SHA-256."""
    if not url.startswith("https://"):
        raise PbsError(f"refusing to download {url}: only https URLs are pinned")
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            partial = _download_once(url, target.parent)
            break
        except OSError as exc:  # URLError, TimeoutError and ConnectionError are OSErrors
            refused = isinstance(exc, urllib.error.HTTPError) and exc.code not in _BUSY
            if attempt == DOWNLOAD_ATTEMPTS or refused:  # a 404 stays a 404
                raise
            pause = _RETRY_PAUSES_S[attempt - 1]
            print(f"fsbpyr: {url}: {exc}; retrying in {pause:.0f} s", file=sys.stderr)
            time.sleep(pause)
    if sha256_of(partial) != sha256:
        partial.unlink()
        raise PbsError(f"SHA-256 mismatch for {url}")
    partial.replace(target)


def _download_once(url: str, directory: Path) -> Path:
    """``url`` into a new ``.part`` file in ``directory``; nothing is left behind on failure."""
    with tempfile.NamedTemporaryFile(dir=directory, delete=False, suffix=".part") as out:
        partial = Path(out.name)
        try:
            with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 pinned https
                shutil.copyfileobj(response, out, _CHUNK)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    return partial


def fetch(pin: PbsPin, cache: Path) -> PbsDist:
    """Download (once), verify and extract the pinned distribution under ``cache``."""
    archive = cache / "downloads" / f"{pin.name}.tar.zst"
    dest = cache / "pbs" / pin.name
    if (dest / "python" / "PYTHON.json").exists() and hold(dest):  # held: never collected (D38)
        return PbsDist.load(dest / "python")
    if not archive.exists():
        download(pin.url, pin.sha256, archive)
    elif sha256_of(archive) != pin.sha256:
        raise PbsError(f"cached {archive} does not match its pinned SHA-256; delete it")
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=dest.parent, prefix=".extract-"))
    try:
        with tarfile.open(archive, "r:zst") as tar:
            tar.extractall(staging, filter="data")
        if not (staging / "python" / "PYTHON.json").exists():
            raise PbsError(f"{archive} does not contain python/PYTHON.json")
        try:
            staging.rename(dest)
        except OSError:
            if not (dest / "python" / "PYTHON.json").exists():  # not a concurrent winner
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    hold(dest)
    return PbsDist.load(dest / "python")
