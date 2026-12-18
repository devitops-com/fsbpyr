"""PBS fetch (download, verification, extraction) and the runtime build orchestration."""

import dataclasses
import hashlib
import importlib.machinery
import io
import json
import re
import struct
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from email.message import Message
from pathlib import Path

import pytest

from fsbpyr import cli
from fsbpyr.cli import main
from fsbpyr.compat import tarfile
from fsbpyr.payload.format import FileKind, ModuleFlag, ModuleKind
from fsbpyr.payload.spec import Blob, File, Module
from fsbpyr.runtime import notices, pbs, pins, registry, stdlib, stub, sysroot
from fsbpyr.runtime.pins import PbsPin, pin_for
from fsbpyr.runtime.toolchain import Toolchain
from fsbpyr.targets import host_target


def _archive(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:zst") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


GOOD = _archive({"python/PYTHON.json": json.dumps({"python_version": "3.14.8"}).encode()})


def _pin(data: bytes) -> PbsPin:
    return PbsPin("3.14", "3.14.8", "20990101", "x86_64-unknown-linux-gnu", "pgo+lto-full",
                  hashlib.sha256(data).hexdigest())  # fmt: skip


@contextmanager
def _serve(data: bytes) -> Iterator[io.BytesIO]:
    yield io.BytesIO(data)


def test_fetch_extracts_a_cached_archive(tmp_path: Path) -> None:
    pin = _pin(GOOD)
    (tmp_path / "downloads").mkdir()
    (tmp_path / "downloads" / f"{pin.name}.tar.zst").write_bytes(GOOD)

    dist = pbs.fetch(pin, tmp_path)

    assert dist.version == "3.14.8"
    assert dist.root == tmp_path / "pbs" / pin.name / "python"
    assert not list((tmp_path / "pbs").glob(".extract-*"))
    assert (tmp_path / "pbs" / pin.name / ".lock").is_file()  # held: never collected (D38)
    assert pbs.fetch(pin, tmp_path).root == dist.root  # second call reuses the extraction


def test_fetch_downloads_and_verifies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin(GOOD)
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: _serve(GOOD))

    assert pbs.fetch(pin, tmp_path).version == "3.14.8"
    assert (tmp_path / "downloads" / f"{pin.name}.tar.zst").read_bytes() == GOOD


def test_fetch_rejects_tampered_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pin = _pin(GOOD)
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: _serve(b"evil"))

    with pytest.raises(pbs.PbsError, match=r"SHA-256"):
        pbs.fetch(pin, tmp_path)
    assert list((tmp_path / "downloads").iterdir()) == []


def _flaky(failures: list[BaseException]) -> Callable[..., object]:
    """urlopen that raises ``failures`` in turn, then serves GOOD."""
    calls: list[str] = []

    def urlopen(url: str, timeout: float) -> object:
        calls.append(url)
        if len(calls) <= len(failures):
            raise failures[len(calls) - 1]
        return _serve(GOOD)

    urlopen.calls = calls  # type: ignore[attr-defined]
    return urlopen


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("_ssl.c:1064: The handshake operation timed out"),
        urllib.error.URLError(TimeoutError("_ssl.c:1064: The handshake operation timed out")),
        ConnectionResetError(104, "Connection reset by peer"),
    ],
    ids=["timeout", "urlerror", "reset"],
)
def test_download_retries_a_network_failure(
    error: BaseException, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urlopen = _flaky([error, error])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    target = tmp_path / "downloads" / "x.tar.zst"

    pbs.download("https://example.invalid/x", hashlib.sha256(GOOD).hexdigest(), target)

    assert target.read_bytes() == GOOD
    assert len(urlopen.calls) == 3  # type: ignore[attr-defined]
    assert len(slept) == 2
    assert [p.name for p in target.parent.iterdir()] == ["x.tar.zst"]  # no .part left


def test_download_gives_up_after_its_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urlopen = _flaky([TimeoutError("timed out")] * 10)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    target = tmp_path / "downloads" / "x.tar.zst"

    with pytest.raises(TimeoutError):
        pbs.download("https://example.invalid/x", hashlib.sha256(GOOD).hexdigest(), target)
    assert len(urlopen.calls) == pbs.DOWNLOAD_ATTEMPTS  # type: ignore[attr-defined]
    assert list(target.parent.iterdir()) == []


@pytest.mark.parametrize("code", [429, 500, 502, 503, 504])
def test_download_retries_a_server_that_answers_busy(
    code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub answers 502 and 503 now and then: the next try usually gets the file."""
    error = urllib.error.HTTPError("https://example.invalid/x", code, "Busy", Message(), None)
    urlopen = _flaky([error, error])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    target = tmp_path / "downloads" / "x.tar.zst"

    pbs.download("https://example.invalid/x", hashlib.sha256(GOOD).hexdigest(), target)

    assert target.read_bytes() == GOOD
    assert len(urlopen.calls) == 3  # type: ignore[attr-defined]


@pytest.mark.parametrize("code", [403, 404, 410])
def test_download_does_not_retry_an_http_error(
    code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404 stays a 404: only the network and a busy server are retried."""
    error = urllib.error.HTTPError("https://example.invalid/x", code, "No", Message(), None)
    urlopen = _flaky([error])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(time, "sleep", lambda _: None)

    with pytest.raises(urllib.error.HTTPError):
        pbs.download("https://example.invalid/x", "0" * 64, tmp_path / "x")
    assert len(urlopen.calls) == 1  # type: ignore[attr-defined]


def test_fetch_rejects_tampered_cached_archive(tmp_path: Path) -> None:
    pin = _pin(GOOD)
    (tmp_path / "downloads").mkdir()
    (tmp_path / "downloads" / f"{pin.name}.tar.zst").write_bytes(b"evil")

    with pytest.raises(pbs.PbsError, match=r"SHA-256"):
        pbs.fetch(pin, tmp_path)


def test_fetch_rejects_archive_without_distribution(tmp_path: Path) -> None:
    bogus = _archive({"README": b"hi"})
    pin = _pin(bogus)
    (tmp_path / "downloads").mkdir()
    (tmp_path / "downloads" / f"{pin.name}.tar.zst").write_bytes(bogus)

    with pytest.raises(pbs.PbsError, match=r"PYTHON\.json"):
        pbs.fetch(pin, tmp_path)


def test_fetch_refuses_path_traversal_in_archive(tmp_path: Path) -> None:
    hostile = _archive({"python/PYTHON.json": b"{}", "../escape.txt": b"x"})
    pin = _pin(hostile)
    (tmp_path / "cache" / "downloads").mkdir(parents=True)
    (tmp_path / "cache" / "downloads" / f"{pin.name}.tar.zst").write_bytes(hostile)

    with pytest.raises(tarfile.TarError):
        pbs.fetch(pin, tmp_path / "cache")
    assert not (tmp_path / "cache" / "escape.txt").exists()


def test_pin_lookup() -> None:
    assert pin_for("3.14", "x86_64-unknown-linux-gnu").version.startswith("3.14.")
    with pytest.raises(LookupError, match=r"3\.9"):
        pin_for("3.9", "x86_64-unknown-linux-gnu")


@pytest.mark.parametrize(
    ("triple", "python", "version", "sha256"),
    [
        ("x86_64", "3.12", "3.12.16",
         "43ff94f45a5a4389e2ca457f39dfca384005cc212e502f854bee7e349c8eccd2"),
        ("x86_64", "3.13", "3.13.18",
         "8c200ab9c362f1644fbe385b64dff5f77afb73626c3e549071dd7e9d4d956c75"),
        ("x86_64", "3.14", "3.14.10",
         "a302dcf98d9950dafdc2e724040f683957d776666d0a915e510b49d3809c607e"),
        ("x86_64", "3.15", "3.15.2",
         "f4037fd88a423b1dd731dee22a2a0a1850692b9ddc8467da50df0faf96fd2c8f"),
        ("aarch64", "3.12", "3.12.16",
         "2fef748289705ade57e1ed3fb7a6c5850703e8b172e4926a1f758b68ca78c44f"),
        ("aarch64", "3.13", "3.13.18",
         "5985b636f75bb1901faaba2bf31642df79590bdd1054c6eaaccdaa4a64dec0b5"),
        ("aarch64", "3.14", "3.14.10",
         "ccd5f955a345ccb2071efc7bd25cffbca023128940743c111c7a2f91c1a549a8"),
        ("aarch64", "3.15", "3.15.2",
         "206d9bfb31f2563954c3144ffd421ec907adf6f05f00af1ebccb02e3c9e406ed"),
    ],
)  # fmt: skip
def test_every_version_is_pinned_to_release_20261201(
    triple: str, python: str, version: str, sha256: str
) -> None:
    pin = pin_for(python, f"{triple}-unknown-linux-gnu")

    assert (pin.version, pin.release, pin.flavor, pin.sha256) == (
        version, "20261201", "pgo+lto-full", sha256,
    )  # fmt: skip
    assert pin.url == (
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/"
        f"cpython-{version}%2B20261201-{triple}-unknown-linux-gnu-pgo%2Blto-full.tar.zst"
    )


def test_runtime_ids_differ_by_version_and_name_it() -> None:
    ids = {p: registry.runtime_id(pin_for(p, "x86_64-unknown-linux-gnu"))
           for p in ("3.12", "3.13", "3.14")}  # fmt: skip

    assert len(set(ids.values())) == 3
    assert all(i.startswith(f"cp{p.replace('.', '')}-") for p, i in ids.items())


@pytest.mark.parametrize("baseline", pins.BASELINES)
def test_build_runtime_orchestrates_and_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, baseline: str
) -> None:
    fake = pbs.PbsDist(tmp_path / "python", {
        "python_version": "3.14.8", "python_tag": "cp314",
        "target_triple": registry.host_triple(),
        "python_implementation_hex_version": 0x030E08F0, "python_bytecode_magic_number": "2b0e0d0a",
        "python_suffixes": {"extension": [".so"]},
        "build_info": {"object_file_format": "llvm-bitcode:22.1.3"},
        "python_exe": "install/bin/python3.14",
    })  # fmt: skip
    boot = Module("encodings", "encodings/__init__.py", ModuleKind.PACKAGE, code=Blob.code(b"c"),
                  flags=ModuleFlag.STARTUP)  # fmt: skip
    calls: list[str] = []

    def fetch(pin: PbsPin, cache: Path) -> pbs.PbsDist:
        calls.append("fetch")
        return fake

    monkeypatch.setattr(pbs, "fetch", fetch)
    components = {"openssl": "OpenSSL 3.5.9 29 Sep 2026", "sqlite": "3.53.1"}
    monkeypatch.setattr(pbs, "component_versions", lambda interpreter: dict(components))
    monkeypatch.setattr(pbs, "zstd_version", lambda dist: "1.5.7")
    monkeypatch.setattr(pbs.PbsDist, "stub_builtins", lambda self: ("_fsbpyr", "math", "sys"))
    suffixes = (".cpython-314-x86_64-linux-gnu.so", ".abi3.so", ".so")
    monkeypatch.setattr(pbs, "extension_suffixes", lambda interpreter: suffixes)
    monkeypatch.setattr(registry, "find_toolchain", lambda major, explicit: Toolchain(
        Path("/usr/bin/clang-22"), Path("/usr/bin/ld.lld-22"), major))  # fmt: skip
    linked_against: list[Path] = []
    monkeypatch.setattr(sysroot, "fetch_sysroot", lambda pin, cache: cache / "sysroots" / pin.name)

    identities: list[str | None] = []

    def build_stub(
        dist: pbs.PbsDist, toolchain: Toolchain, out: Path, *, sanitize: bool = False,
        identity: str | None = None,
    ) -> tuple[str, ...]:
        assert toolchain.sysroot is not None and not sanitize
        linked_against.append(toolchain.sysroot)
        identities.append(identity)
        out.write_bytes(b"STUB")
        return ("ld.lld-22: warning: from the link",)

    def fragment(
        dist: pbs.PbsDist, *, warn: Callable[[str], None]
    ) -> tuple[tuple[Module, ...], tuple[File, ...]]:
        warn("x.py: SyntaxWarning: from the stdlib")
        return (boot,), ()

    notice = File("_fsbpyr_licenses/LICENSE.fsbpyr.txt", FileKind.RESOURCE, Blob.zstd(b"MIT"))
    monkeypatch.setattr(stub, "build_stub", build_stub)
    monkeypatch.setattr(stdlib, "fragment", fragment)
    monkeypatch.setattr(notices, "files", lambda dist: (notice,))
    messages: list[str] = []

    runtime = registry.build_runtime("3.14", cache=tmp_path, log=messages.append,
                                     baseline=baseline)  # fmt: skip

    assert (runtime.stub, runtime.tag, runtime.modules) == (
        b"STUB",
        f"cp314-{registry.host_triple()}",
        (boot,),
    )
    assert runtime.files == (notice,)  # the licence notices travel with the runtime (REP-4)
    assert registry.find_runtime("3.14", cache=tmp_path, baseline=baseline) == runtime
    pin = pins.pin_for("3.14", registry.host_triple())
    sysroot_pin = pins.sysroot_for(pin.triple, baseline)
    assert runtime.baseline == baseline  # recorded in runtime.json, read back by load
    assert runtime.runtime_id == registry.runtime_id(pin, baseline=baseline)
    other = next(b for b in pins.BASELINES if b != baseline)  # never mixed with the other
    with pytest.raises(registry.RuntimeCacheError, match=r"no runtime for Python 3\.14"):
        registry.find_runtime("3.14", cache=tmp_path, baseline=other)
    assert runtime.components == {**components, "zstd": "1.5.7"}  # the launcher's libzstd.a
    # the interpreter's suffixes, not PYTHON.json's [".so"]; the stub's built-in modules
    assert (runtime.extension_suffixes, runtime.builtin_modules) == (
        suffixes, ("_fsbpyr", "math", "sys"),
    )  # fmt: skip
    assert runtime.inputs == {
        "pbs": {"release": pin.release, "name": pin.name, "sha256": pin.sha256},
        "sysroot": sysroot_pin.identity,
        "layout": registry.LAYOUT_VERSION,
    }
    assert (tmp_path / "runtimes" / runtime.runtime_id / ".lock").is_file()  # held (D38)
    assert registry.list_runtimes(tmp_path) == [(runtime.runtime_id, "3.14.8", baseline)]
    assert linked_against == [tmp_path / "sysroots" / sysroot_pin.name]  # stubbed
    assert identities == [runtime.runtime_id]  # the stub records the id it is cached under
    # every warning of the build is shown, not only its failures
    assert {"ld.lld-22: warning: from the link", "x.py: SyntaxWarning: from the stdlib"} <= set(
        messages
    )

    again = registry.build_runtime("3.14", cache=tmp_path, log=messages.append, baseline=baseline)
    assert again == runtime and calls == ["fetch"]
    assert messages[-1].endswith("is already built")


def test_runtime_id_depends_on_the_glibc_sysroot(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = pin_for("3.14", "x86_64-unknown-linux-gnu")
    before = registry.runtime_id(pin)
    other = dataclasses.replace(pins.sysroot_for(pin.triple), name="debian11-glibc2.31")
    monkeypatch.setitem(pins.SYSROOTS, pin.triple, other)

    assert registry.runtime_id(pin) != before


def test_find_runtime_explains_how_to_build(tmp_path: Path) -> None:
    with pytest.raises(registry.RuntimeCacheError, match=r"fsbpyr runtime build --python 3\.14"):
        registry.find_runtime("3.14", cache=tmp_path)


def test_cache_root_honours_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FSBPYR_CACHE_DIR", str(tmp_path / "x"))
    assert registry.cache_root() == tmp_path / "x"
    monkeypatch.delenv("FSBPYR_CACHE_DIR")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert registry.cache_root() == tmp_path / "xdg" / "fsbpyr"
    monkeypatch.setenv("XDG_CACHE_HOME", "relative")  # ignored, as the XDG spec has it
    assert registry.cache_root() == Path.home() / ".cache" / "fsbpyr"


def test_runtime_id_depends_on_the_pinned_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = pin_for("3.14", "x86_64-unknown-linux-gnu")
    before = registry.runtime_id(pin)
    current = pins.sysroot_for(pin.triple)
    other = dataclasses.replace(current, packages=current.packages[:-1])  # same name
    monkeypatch.setitem(pins.SYSROOTS, pin.triple, other)

    assert registry.runtime_id(pin) != before


def test_runtime_build_reports_sysroot_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(python: str, clang: Path | None = None, baseline: str = "2.34") -> None:
        raise sysroot.SysrootError("cannot download https://example.invalid/libc6.deb")

    monkeypatch.setattr(registry, "build_runtime", fail)

    assert main(["runtime", "build"]) == 1
    assert "fsbpyr: error: cannot download" in capsys.readouterr().err


def test_runtime_build_passes_the_glibc_baseline(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[str, str]] = []

    def build(python: str, clang: Path | None = None, baseline: str = "2.34") -> None:
        asked.append((python, baseline))

    monkeypatch.setattr(registry, "build_runtime", build)

    assert main(["runtime", "build", "--python", "3.14"]) == 0
    assert main(["runtime", "build", "--python", "3.13", "--glibc", "2.28"]) == 0
    assert main(["runtime", "build", "--glibc", "2.27"]) == 2
    assert asked == [("3.14", "2.34"), ("3.13", "2.28")]
    assert "'2.27' is not one of '2.34', '2.28'" in capsys.readouterr().err
    option = next(p for p in cli.runtime_build.params if p.name == "baseline")
    assert tuple(option.type.choices) == pins.BASELINES  # type: ignore[attr-defined]


def test_the_sanitized_runtime_has_an_identity_of_its_own() -> None:
    pin = pin_for("3.14", "x86_64-unknown-linux-gnu")

    sanitized = registry.runtime_id(pin, sanitize=True)

    assert sanitized != registry.runtime_id(pin) and sanitized.endswith("-sanitized")
    assert stub.launcher_digest(pin.triple, sanitize=True) != stub.launcher_digest(pin.triple)


def test_the_runtime_id_hashes_the_link_flags_of_its_target() -> None:
    """aarch64 links with a flag of its own (the Cortex-A53 erratum fix)."""
    aarch64 = stub.launcher_digest("aarch64-unknown-linux-gnu")

    assert aarch64 != stub.launcher_digest("x86_64-unknown-linux-gnu")


def test_component_versions_come_from_running_the_interpreter() -> None:
    found = pbs.component_versions(Path(sys.executable))

    assert set(found) == {"expat", "libmpdec", "openssl", "sqlite", "zlib"}
    assert found["openssl"].startswith("OpenSSL ") and all(found.values())


def _ar(members: dict[str, bytes]) -> bytes:
    """A GNU ar archive of ``members``, as libzstd.a is."""
    out = b"!<arch>\n"
    for name, data in members.items():
        header = f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n"
        out += header.encode() + data + (b"\n" if len(data) % 2 else b"")
    return out


def _libzstd(tmp_path: Path, members: dict[str, bytes] | None) -> pbs.PbsDist:
    if members is not None:
        (tmp_path / "build" / "lib").mkdir(parents=True)
        (tmp_path / "build" / "lib" / "libzstd.a").write_bytes(_ar(members))
    return pbs.PbsDist(tmp_path, {})


def _object(strings: bytes, machine: int | None = None) -> bytes:
    """An ELF64 relocatable object laid out as libzstd's zstd_common.o is on aarch64: its code,
    then its C strings with no NUL between them, then the compiler's ``.comment``."""
    sections = [(b".text", 1, b"\xfd{\xc1\xa8\x00\x00\x00\x14"), (b".rodata.str1.1", 1, strings),
                (b".comment", 1, b"\0clang version 23.1.3\0")]  # fmt: skip
    names = b"\0" + b"".join(name + b"\0" for name, _, _ in sections) + b".shstrtab\0"
    body, headers = b"", [bytes(64)]
    for name, kind, data in [*sections, (b".shstrtab", 3, names)]:
        headers.append(struct.pack("<IIQQQQIIQQ", names.index(name + b"\0"), kind, 0, 0,
                                   64 + len(body), len(data), 0, 0, 1, 0))  # fmt: skip
        body += data
    body += bytes(-len(body) % 8)
    machine = host_target().elf_machine if machine is None else machine
    header = b"\x7fELF" + bytes([2, 1, 1]) + bytes(9) + struct.pack(
        "<HHIQQQIHHHHHH", 1, machine, 1, 0, 0, 64 + len(body), 0, 64, 0, 0, 64, len(headers),
        len(headers) - 1)  # fmt: skip
    return header + body + b"".join(headers)


def test_zstd_version_is_the_string_libzstd_returns(tmp_path: Path) -> None:
    """Every aarch64 archive of PBS 20261026: a scan for a NUL-bounded version found nothing."""
    common = _object(b"1.5.7\0")
    dist = _libzstd(tmp_path, {"pool.o": _object(b"2.0.0\0"), "zstd_common.o": common})

    assert pbs.zstd_version(dist) == "1.5.7"


def test_zstd_version_is_unknown_rather_than_guessed(tmp_path: Path) -> None:
    assert pbs.zstd_version(_libzstd(tmp_path / "none", None)) is None
    nomember = {"pool.o": _object(b"1.5.7\0")}
    assert pbs.zstd_version(_libzstd(tmp_path / "nomember", nomember)) is None
    assert pbs.zstd_version(_libzstd(tmp_path / "noelf", {"zstd_common.o": b"\0001.5.7\0"})) is None
    foreign = {"zstd_common.o": _object(b"1.5.7\0", machine=0xFFFF)}
    assert pbs.zstd_version(_libzstd(tmp_path / "foreign", foreign)) is None
    noversion = {"zstd_common.o": _object(b"ZSTD_versionString\0")}
    assert pbs.zstd_version(_libzstd(tmp_path / "noversion", noversion)) is None
    two = {"zstd_common.o": _object(b"1.5.7\0" + b"1.5.8\0")}
    assert pbs.zstd_version(_libzstd(tmp_path / "two", two)) is None
    broken = _libzstd(tmp_path / "broken", {})
    (broken.root / "build" / "lib" / "libzstd.a").write_bytes(b"\0001.5.7\0")  # no ar archive
    assert pbs.zstd_version(broken) is None


def test_component_versions_name_an_interpreter_that_fails(tmp_path: Path) -> None:
    with pytest.raises(pbs.PbsError, match="did not report"):
        pbs.component_versions(Path("/bin/false"))
    with pytest.raises(pbs.PbsError, match="cannot run"):
        pbs.component_versions(tmp_path / "missing")


def test_extension_suffixes_come_from_running_the_interpreter() -> None:
    """In the interpreter's order, which the import system tries them in; 3.15's PYTHON.json
    lacks .abi3t.so."""
    found = pbs.extension_suffixes(Path(sys.executable))

    assert found == tuple(importlib.machinery.EXTENSION_SUFFIXES)
    assert found[-1] == ".so" and ".abi3.so" in found


def test_extension_suffixes_name_an_interpreter_that_fails(tmp_path: Path) -> None:
    with pytest.raises(pbs.PbsError, match="did not report its extension suffixes"):
        pbs.extension_suffixes(Path("/bin/false"))
    with pytest.raises(pbs.PbsError, match="cannot run"):
        pbs.extension_suffixes(tmp_path / "missing")


def _noisy_script(tmp_path: Path, label: str) -> Path:
    script = tmp_path / "noisy"
    script.write_text(f"#!/bin/sh\ni=0\nwhile [ $i -lt 300 ]; do echo \"line $i of {label}\" >&2; "
                      "i=$((i+1)); done\nexit 1\n")
    script.chmod(0o755)
    return script


def test_an_interpreter_that_fails_shows_its_error_output_from_a_line_start(
    tmp_path: Path,
) -> None:
    with pytest.raises(pbs.PbsError) as caught:
        pbs.component_versions(_noisy_script(tmp_path, "the query"))

    lines = str(caught.value).splitlines()
    assert re.search(r": \(\d+ earlier lines left out\)$", lines[0])
    assert re.fullmatch(r"line \d+ of the query", lines[1])
    assert lines[-1] == "line 299 of the query"


def test_a_compile_worker_that_fails_shows_its_error_output_from_a_line_start(
    tmp_path: Path,
) -> None:
    with pytest.raises(stdlib.StdlibError) as caught:
        stdlib._run([str(_noisy_script(tmp_path, "the worker"))])

    lines = str(caught.value).splitlines()
    assert re.search(r": \(\d+ earlier lines left out\)$", lines[0])
    assert re.fullmatch(r"line \d+ of the worker", lines[1])
    assert lines[-1] == "line 299 of the worker"
