"""Shared launcher for Voice WebRTC endpoints: runner flags in, one JSON config out."""

import argparse
import json
import tomllib
from pathlib import Path

import numpy as np

from grader.audio import read_wav
from grader.stamp import pilot
from grader.voice.rir import convolve_rir, synthesize_echo
from runner.voice.matrix import scenario_policy


def impulse(uplink, downlink, rir, delay_ms, enr_db):
    """Scale the delayed room response so the live echo meets the profile's ENR.

    The grader calibrates its reference echo from the unstamped speech, so the
    pinned clips give the same gain before the session starts.
    """
    near, render = (clip.astype(np.int32) - pilot(len(clip)) for clip in (uplink, downlink))
    near = np.pad(near, (0, max(0, len(render) - len(near))))
    raw = convolve_rir(render, rir, delay_ms)[:len(render)]
    peak = np.argmax(np.abs(raw))
    gain = synthesize_echo(render, rir, delay_ms, near, enr_db)[peak] / raw[peak]
    return np.pad(rir / 32768 * gain, (round(delay_ms * 48), 0)).astype("<f4")


def configure():
    """Parse the runner contract and write the role's config into the control directory."""
    parser = argparse.ArgumentParser()
    for flag in ("adapter", "scenario", "bind-ip", "impairment-endpoint", "uplink-asset", "downlink-asset"):
        parser.add_argument(f"--{flag}", required=True)
    for flag in ("input-dir", "output-dir", "control-dir", "manifest-out", "events-out"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--role", choices=("caller", "agent"), required=True)
    parser.add_argument("--max-latency-ms", type=int, required=True)
    args = parser.parse_args()
    config = {key: str(value) if isinstance(value, Path) else value for key, value in vars(args).items()}
    assets = {asset["id"]: asset for asset in json.loads((args.input_dir / "corpus.json").read_text())["assets"]}
    for key in ("uplink", "downlink"):
        config[key] = str(args.input_dir / assets[config[f"{key}_asset"]]["path"])
    profile = tomllib.loads((args.output_dir / "profile.toml").read_text())
    kind = scenario_policy(args.scenario)["kind"]
    # Every step needs live traffic after it, even past the end of the turn.
    steps = [step for way in ("up", "down") for step in profile[way].get("steps", [])]
    config["min_duration_ms"] = max((1000 * float(step["at"].removesuffix("s")) + 1000 for step in steps), default=0)
    config["metadata"] = {"uplink_asset_id": args.uplink_asset, "downlink_asset_id": args.downlink_asset}
    config["scenario_kind"] = kind
    if args.role == "caller":
        config["metadata"].update(scenario=args.scenario, scenario_kind=kind)
        if kind == "aec":
            aec = {key: profile[key] for key in ("rir_asset_id", "acoustic_delay_ms", "enr_db")}
            config["metadata"].update(aec)
            clips = (read_wav(args.input_dir / assets[key]["path"])
                     for key in (args.uplink_asset, args.downlink_asset, aec["rir_asset_id"]))
            config["impulse"] = str(args.control_dir / "impulse.f32")
            impulse(*clips, aec["acoustic_delay_ms"], aec["enr_db"]).tofile(config["impulse"])
    path = args.control_dir / f"{args.role}.config.json"
    path.write_text(json.dumps(config))
    return path
