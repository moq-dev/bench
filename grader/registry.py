"""Shared epoch selection and display order for both benchmark suites."""

import argparse
import math
import os
import sys
from typing import NamedTuple


class Epoch(NamedTuple):
    number: int
    first_schema: int
    schema_version: int
    policy: str


def epochs(data: dict) -> tuple[dict[int, Epoch], int, int | None]:
    """Check the list of epochs. Return them with the active one and any staged one."""
    if extra := data.keys() - {"active", "staged", "epochs"}:
        raise ValueError(f"unknown epoch settings {sorted(extra)}")
    epochs = {int(number): Epoch(int(number), **epoch) for number, epoch in data["epochs"].items()}
    if any(not 1 <= epoch.first_schema <= epoch.schema_version for epoch in epochs.values()):
        raise ValueError("an epoch's schemas run backwards")
    active, staged = data["active"], data.get("staged")
    if active not in epochs or staged is not None and (staged not in epochs or staged <= active):
        raise ValueError("the active and any staged epoch must be listed, with the staged one last")
    return epochs, active, staged


def choose_epoch(parser: argparse.ArgumentParser, selectable, selected: Epoch, variable: str) -> None:
    """Add `--epoch`, and restart this command in the epoch it names.

    Seeds, scenarios and other choices of the parser come from the epoch, so it has to be known before they are.
    """
    def add(target):
        target.add_argument("--epoch", type=int, choices=selectable, default=selected.number,
                            help="measure the active epoch, or rehearse the staged one (default: %(default)s)")

    first = argparse.ArgumentParser(prog=parser.prog, add_help=False)
    add(first)
    number = first.parse_known_args()[0].epoch
    if number != selected.number:
        sys.stdout.flush()
        sys.stderr.flush()
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], {**os.environ, variable: str(number)})
    add(parser)


def ordered(entries: dict, name: str) -> list[tuple[str, dict]]:
    """Sort by the order an entry asks for. One that asks for none goes last."""
    return sorted(((key, entry[name]) for key, entry in entries.items() if name in entry),
                  key=lambda item: item[1].get("order", math.inf))
