"""Inspect a decrypted measurement tar stream, optionally unpacking it into a fresh directory."""

import argparse
import shutil
import sys
import tarfile
from pathlib import Path


def unpack(source, destination: Path | None):
    # Seal the run writes each directory before its contents. Require that ordering so
    # a file can never double as a parent, and never restore archive metadata.
    directories = {Path(".")}
    files = set()
    if destination is not None:
        destination.mkdir()
    with tarfile.open(fileobj=source, mode="r|", stream=True) as archive:
        for member in archive:
            path = Path(member.name)
            if (path.is_absolute() or ".." in path.parts or path.parent not in directories
                    or path in directories or path in files or "\x00" in member.name):
                raise ValueError("unsafe or duplicate run archive path")
            if member.isdir() and member.size == 0:
                directories.add(path)
                if destination is not None:
                    (destination / path).mkdir()
            elif member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and member.size >= 0 and not member.issparse():
                files.add(path)
                if destination is not None:
                    with archive.extractfile(member) as body, (destination / path).open("xb") as output:
                        shutil.copyfileobj(body, output)
            else:
                raise ValueError("expected only regular files and directories in run archive")
        # Consume the whole pipe so age authenticates the end, including tar padding.
        while block := archive.fileobj.read(tarfile.RECORDSIZE):
            if any(block):
                raise ValueError("unexpected data after run archive")
    roots = [path for path in directories if len(path.parts) == 1]
    if len(roots) != 1 or {path for path in files if len(path.parts) == 1} != {Path("host.json")}:
        raise ValueError("expected host.json and one run directory")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract", type=Path)
    unpack(sys.stdin.buffer, parser.parse_args().extract)
