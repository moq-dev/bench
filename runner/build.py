"""Compile adapters before a run, so that no compiler takes a capture's cores."""

import subprocess


def build(programs):
    """Run the `build` script beside each program, if it has one."""
    for program in dict.fromkeys(programs):
        script = program.with_name("build")
        if script.exists():
            subprocess.run([script], check=True)
