"""Check the host prerequisites needed by the Linux netem runner."""

import argparse
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from .batch import MEMORY_BYTES

DOCTOR_DISK_BYTES = 7 * 10**9


def _version(text: str) -> tuple[int, ...] | None:
    match = re.search(r"(?<!\d)(\d+)(?:\.(\d+))+", text)
    return tuple(map(int, match.group(0).split("."))) if match else None


def _at_least(actual: tuple[int, ...] | None, required: tuple[int, ...]) -> bool:
    return actual is not None and actual >= required


def _line(label: str, ok: bool, detail: str) -> bool:
    print(f"{'PASS' if ok else 'FAIL'} {label}: {detail}")
    return ok


def _tc_version() -> tuple[int, ...] | None:
    try:
        result = subprocess.run(["tc", "-V"], check=False, capture_output=True, text=True)
    except OSError:
        return None
    return _version(result.stdout + result.stderr)


def _tmpfs(path: Path) -> str | None:
    try:
        result = subprocess.run(["findmnt", "-T", str(path), "-no", "FSTYPE"], check=False,
                                capture_output=True, text=True)
        filesystem = result.stdout.strip()
        if filesystem:
            return filesystem
    except OSError:
        pass
    try:
        target = path.resolve()
        mounts = Path("/proc/mounts").read_text().splitlines()
    except OSError:
        return None
    best = (0, None)
    for line in mounts:
        fields = line.split()
        if len(fields) < 3:
            continue
        mount = Path(fields[1].replace("\\040", " "))
        try:
            if target == mount or mount in target.parents:
                length = len(mount.parts)
                if length > best[0]:
                    best = (length, fields[2])
        except OSError:
            continue
    return best[1]


def check(path: Path = Path.cwd()) -> bool:
    """Print all checks and return whether this host can run netem captures."""
    linux = platform.system() == "Linux"
    ok = _line("platform", linux, platform.platform())
    kernel = _version(platform.release()) if linux else None
    ok &= _line("kernel", _at_least(kernel, (6, 13)),
                f"{platform.release()} (requires Linux >= 6.13)")

    tc = _tc_version() if linux else None
    ok &= _line("iproute2", _at_least(tc, (6, 7)),
                f"{'.'.join(map(str, tc)) if tc else 'unavailable'} (requires tc >= 6.7)")

    if linux:
        try:
            result = subprocess.run(["unshare", "-Urmn", "true"], check=False, capture_output=True, text=True)
            namespaces = result.returncode == 0
            detail = "unshare -Urmn works" if namespaces else (result.stderr.strip() or "unshare -Urmn failed")
        except OSError as error:
            namespaces, detail = False, str(error)
    else:
        namespaces, detail = False, "Linux user namespaces are unavailable on this host"
    if not namespaces:
        detail += "; Ubuntu may require kernel.apparmor_restrict_unprivileged_userns=0"
    ok &= _line("user namespaces", namespaces, detail)

    schedstat = Path("/proc/self/schedstat").is_file() if linux else False
    ok &= _line("schedstat", schedstat, "/proc/self/schedstat is present" if schedstat else "missing /proc/self/schedstat")

    # The monitor reads the CPU of other users' processes. A hidepid= mount or systemd's ProtectProc= hides them.
    others = Path("/proc/1/stat").is_file() if linux else False
    ok &= _line("processes", others, "other users' processes are visible" if others else "missing /proc/1/stat")

    path = path.absolute()
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        disk = shutil.disk_usage(path).free
    except OSError as error:
        disk, ok = 0, False
        print(f"FAIL disk: {error}")
    disk_ok = disk >= DOCTOR_DISK_BYTES
    ok &= _line("disk", disk_ok, f"{disk / 10**9:.1f} GB free (requires {DOCTOR_DISK_BYTES / 10**9:.1f} GB)")
    if _tmpfs(path) == "tmpfs":
        print(f"WARN output path {path} is on tmpfs. Captures can exhaust volatile memory.")

    physical = os.cpu_count() or 1
    try:
        import psutil

        physical = psutil.cpu_count(logical=False) or physical
        memory = psutil.virtual_memory().available
    except ImportError:
        memory = 0
    memory_ok = memory >= MEMORY_BYTES
    ok &= _line("memory", memory_ok,
                f"{memory / 10**9:.1f} GB available (requires {MEMORY_BYTES / 10**9:.1f} GB minimum)")
    if memory < physical * MEMORY_BYTES:
        print(f"WARN only {memory / 10**9:.1f} GB is available for {physical} physical cores. "
              f"Batch grading will use fewer workers than {MEMORY_BYTES / 10**9:.1f} GB/core.")
    print("NOTE moq-native uses wall-clock frame times. A wall-clock step during capture voids the run. "
          "Slew NTP or pause stepping while measuring.")
    return bool(ok)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, default=Path.cwd(), help="capture output path to inspect")
    parser.add_argument("--output", dest="path_option", type=Path, help="capture output path to inspect")
    args = parser.parse_args(argv)
    return 0 if check(args.path_option or args.path) else 1


if __name__ == "__main__":
    raise SystemExit(main())
