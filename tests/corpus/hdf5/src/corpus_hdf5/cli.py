"""h5py and netCDF4 with cftime: native I/O libraries; py-cpuinfo, which asks a helper
interpreter (sys.executable) for the CPU's details."""

import tempfile
from pathlib import Path

import cftime
import cpuinfo
import h5py
import netCDF4
import numpy as np


def with_h5py(directory: Path) -> None:
    data = np.arange(1000, dtype="f8").reshape(10, 100)
    with h5py.File(directory / "a.h5", "w") as file:
        file.create_dataset("gzip", data=data, compression="gzip", compression_opts=4,
                            chunks=(5, 50))
        file.create_dataset("lzf", data=data, compression="lzf", chunks=(5, 50))
        file["gzip"].attrs["units"] = "metres"
        file.create_group("meta").attrs["version"] = 3
    with h5py.File(directory / "a.h5") as file:
        print("h5py", sorted(file), file["gzip"].compression, file["lzf"].compression,
              file["gzip"].attrs["units"])
        print("h5py sums", float(file["gzip"][:].sum()), float(file["lzf"][2:4].sum()),
              int(file["meta"].attrs["version"]))


def with_netcdf(directory: Path) -> None:
    with netCDF4.Dataset(directory / "n.nc", "w") as dataset:
        dataset.createDimension("time", None)
        dataset.createDimension("x", 4)
        time = dataset.createVariable("time", "f8", ("time",))
        time.units = "days since 2000-01-01"
        time.calendar = "standard"
        field = dataset.createVariable("field", "f4", ("time", "x"), zlib=True, complevel=4)
        time[:] = [0, 31, 60]
        field[:] = np.arange(12, dtype="f4").reshape(3, 4)
    with netCDF4.Dataset(directory / "n.nc") as dataset:
        times = cftime.num2date(dataset["time"][:], dataset["time"].units, dataset["time"].calendar)
        print("netcdf", dataset.dimensions["time"].size, dataset["field"].filters()["zlib"],
              [t.isoformat() for t in times])
        print("netcdf sum", float(dataset["field"][:].sum()))


def with_cpuinfo() -> None:
    # runs `sys.executable <its cpuinfo.py> --json` and reads its output; {} if that child fails.
    # Only what two runs on one machine agree on: no frequencies, flags or caches.
    info = cpuinfo.get_cpu_info()
    print("cpuinfo", info.get("cpuinfo_version_string"), info.get("bits"), info.get("arch"))


def main() -> None:
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        with_h5py(directory)
        with_netcdf(directory)
    with_cpuinfo()
