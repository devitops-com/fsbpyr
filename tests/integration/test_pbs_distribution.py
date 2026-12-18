"""Facts about the pinned PBS distribution that the runtime build relies on (the session fetches
it)."""

import marshal
import shutil
import types
from pathlib import Path
from typing import cast

import pytest

from fsbpyr.build import TARGET_PYTHON
from fsbpyr.runtime import ar, notices, pbs, stdlib
from fsbpyr.targets import host_target

from ..support import downloads

pytestmark = pytest.mark.slow


@pytest.fixture(scope="module")
def dist() -> pbs.PbsDist:
    return downloads.pbs_distribution(TARGET_PYTHON)


def test_startup_set_matches_spike_s2(dist: pbs.PbsDist) -> None:
    names = stdlib.startup_names(dist.interpreter)

    expected = {"encodings", "encodings.aliases", "encodings.utf_8"}
    assert set(names) == expected | ({"linecache"} if TARGET_PYTHON in ("3.13", "3.14") else set())


def test_compile_worker_uses_the_target_interpreter(dist: pbs.PbsDist) -> None:
    compiled = stdlib.compile_files(dist.interpreter, dist.stdlib, ["json/__init__.py", "os.py"])

    assert marshal.loads(compiled["json/__init__.py"] or b"").co_filename == "json/__init__.py"
    assert compiled["os.py"] is not None


def test_compiled_files_come_in_their_order_whatever_the_number_of_cores(
    dist: pbs.PbsDist, monkeypatch: pytest.MonkeyPatch
) -> None:
    rels = ["os.py", "json/__init__.py", "abc.py", "ast.py", "base64.py"]
    monkeypatch.setattr(stdlib, "THREADS", 3)

    assert list(stdlib.compile_files(dist.interpreter, dist.stdlib, rels)) == rels


def test_the_compile_workers_warnings_are_given(dist: pbs.PbsDist, tmp_path: Path) -> None:
    (tmp_path / "escapes.py").write_text('PATTERN = "\\d+"\n')  # an invalid escape: warned
    warnings: list[str] = []

    compiled = stdlib.compile_files(
        dist.interpreter, tmp_path, ["escapes.py"], warn=warnings.append
    )

    assert compiled["escapes.py"] is not None
    assert len(warnings) == 1 and "escapes.py" in warnings[0] and "SyntaxWarning" in warnings[0]


def test_a_stdlib_module_that_does_not_compile_is_named(dist: pbs.PbsDist, tmp_path: Path) -> None:
    for name in ("encodings", "linecache.py"):  # what the interpreter imports at startup
        copy = shutil.copytree if name == "encodings" else shutil.copy
        copy(dist.stdlib / name, tmp_path / name)
    (tmp_path / "broken.py").write_text("def broken(:\n")
    fake = cast("pbs.PbsDist", types.SimpleNamespace(
        interpreter=dist.interpreter, stdlib=tmp_path, version=dist.version))  # fmt: skip
    warnings: list[str] = []

    _, files = stdlib.fragment(fake, warn=warnings.append)

    assert "broken.py" in {file.path for file in files}  # kept, as a plain file
    assert [w for w in warnings if "broken.py" in w] == [
        f"broken.py: not valid Python {dist.version}, kept as a plain file"
    ]


# What the link adds to libpython.a, counted on the x86-64 archives of python-build-standalone
# 20261215. Since 20261208 libpython.a holds the core, _ssl and _hashlib (and on 3.14 and 3.15 a
# few more) and no other extension module: the stub's other built-in modules are linked from
# all their objects and registered by the launcher, and so are the HACL* objects, which
# libpython.a lacks; 3.12's and 3.13's are among their modules' objects, 3.14's and 3.15's no
# entry names (on aarch64 there are 9 of them, without the 128- and 256-bit vector ones).
REGISTERED = {"3.12": 63, "3.13": 61, "3.14": 60, "3.15": 61}  # modules
MODULE_OBJECTS = {"3.12": 80, "3.13": 82, "3.14": 83, "3.15": 97}  # the HACL* ones not counted
_HACL_314 = 11 if host_target().arch == "x86-64" else 9  # 3.15 links the same objects
HACL_OBJECTS = {"3.12": 4, "3.13": 4, "3.14": _HACL_314, "3.15": _HACL_314}


def test_link_plan_adds_the_modules_libpython_lacks_and_the_hacl_objects(
    dist: pbs.PbsDist,
) -> None:
    libpython = dist.root / dist.info["build_info"]["core"]["static_lib"]
    members = set(ar.members(libpython))
    inputs = pbs.link_inputs(dist, members)
    extensions = dist.info["build_info"]["extensions"]
    registered = {name for name, _ in inputs.registered}
    named = {dist.root / obj for name in registered for obj in extensions[name][0]["objs"]}
    hacl = [path for path in inputs.extra_objects if path.parent.name == "_hacl"]

    assert registered == set(dist.builtin_modules()) - dist.inittab_modules()
    assert len(registered) == REGISTERED[TARGET_PYTHON]
    # every object of those modules and every HACL* object, once; nothing of the modules of
    # PBS's inittab, which libpython.a holds whole
    assert sorted(inputs.extra_objects) == sorted(named | set(dist.hacl_objects()))
    assert (len(inputs.extra_objects) - len(hacl), len(hacl)) == (
        MODULE_OBJECTS[TARGET_PYTHON], HACL_OBJECTS[TARGET_PYTHON],
    )  # fmt: skip
    # _testinternalcapi's pytime.o (3.13 on) is linked though the core's is a member
    assert "pytime.o" in members
    testing = dist.root / "build/Modules/_testinternalcapi/pytime.o"
    assert (testing in inputs.extra_objects) == (TARGET_PYTHON != "3.12")
    assert not {"_tkinter", "_dbm", "_testcapi"} & set(dist.builtin_modules())
    assert {"_ssl", "_sqlite3", "_ctypes", "math", "_lzma"} <= set(dist.builtin_modules())
    assert ("_zstd" in dist.builtin_modules()) == (TARGET_PYTHON not in ("3.12", "3.13"))
    # the launcher's own needs come with the modules: payload.c decodes xz with _lzma's
    # liblzma.a, and libpython.a's core calls libm, which no entry of the core names
    assert {p.name for p in inputs.static_libs} >= {"libssl.a", "libcrypto.a", "libzstd.a",
                                                    "liblzma.a"}  # fmt: skip
    assert "m" not in {link["name"] for link in dist.info["build_info"]["core"]["links"]}
    assert "m" in inputs.system_libs


def test_every_linked_static_library_has_a_licence_text(dist: pbs.PbsDist) -> None:
    libpython = dist.root / dist.info["build_info"]["core"]["static_lib"]
    inputs = pbs.link_inputs(dist, set(ar.members(libpython)))
    found = notices.collect(dist)
    extensions = dist.info["build_info"]["extensions"]
    wanted: dict[str, set[str]] = {}  # static library -> the texts PBS lists for it
    for module in dist.builtin_modules():
        variant = extensions[module][0]
        for link in variant["links"]:
            if link.get("path_static"):
                wanted.setdefault(link["path_static"], set()).update(
                    Path(path).name for path in variant.get("license_paths", ())
                )

    # no module of 3.12 and 3.13 links libzstd.a: the link plan adds it for the launcher
    added = {"libzstd.a"} if "_zstd" not in dist.builtin_modules() else set()
    assert {dist.root / lib for lib in wanted} == {
        lib for lib in inputs.static_libs if lib.name not in added
    }
    for lib, names in wanted.items():
        assert names - notices.NOT_LINKED, f"PBS lists no licence text for {lib}"
        assert (names - notices.NOT_LINKED) <= found.texts.keys(), lib
    assert b"Apache License" in found.texts["LICENSE.openssl-3.txt"]
    assert "LICENSE.hacl.txt" in found.texts  # the hash modules' objects are HACL*'s
    assert "LICENSE.zstd.txt" in found.texts  # the launcher's libzstd.a, whatever the Python


def test_the_texts_pbs_lists_but_does_not_ship_are_known(dist: pbs.PbsDist) -> None:
    # PBS ships every text it lists for what is linked from 20261020 on (zstd's among them); a
    # PBS that stops shipping one, or ships HACL*'s, needs a look at notices.py
    assert notices.collect(dist).unshipped == frozenset()
