"""Shared launcher for Voice WebRTC endpoints: runner flags in, one JSON config out."""

import argparse
import json
import os
from pathlib import Path

from adapters.chromium.room import echo_gain, impulse
from grader.audio import read_wav


def parse_call(parser):
    """The caller needs turn ordering and room parameters only."""
    parser.add_argument("--call-mode", choices=("normal", "cold-connect", "aec"), required=True)
    parser.add_argument("--aec-params", type=json.loads)
    parser.add_argument("--epoch", type=int, default=3)
    args = parser.parse_args()
    keys = {"rir_asset_id", "acoustic_delay_ms", "far_lead_ms", "enr_db"}
    if args.call_mode == "aec":
        if not isinstance(args.aec_params, dict) or args.aec_params.keys() != keys:
            parser.error("aec needs room parameters in --aec-params")
    elif args.aec_params is not None:
        parser.error("--aec-params is only valid in aec mode")
    return args


def configure():
    """Parse the runner contract and write the role's config into the control directory."""
    parser = argparse.ArgumentParser()
    for flag in ("adapter", "bind-ip", "impairment-endpoint", "uplink-asset", "downlink-asset"):
        parser.add_argument(f"--{flag}", required=True)
    for flag in ("input-dir", "output-dir", "control-dir", "manifest-out", "events-out"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--role", choices=("caller", "agent"), required=True)
    parser.add_argument("--min-latency-ms", type=int, default=0)
    parser.add_argument("--max-latency-ms", type=int, required=True)
    # A WebRTC track takes the reply as it plays, slower than the synthesizer hands it over.
    parser.add_argument("--tts-speed", type=float, required=True)
    parser.add_argument("--recovery-timeout-ms", type=int,
                        default=int(os.environ.get("BENCH_VOICE_RECOVERY_TIMEOUT_MS", "5000")))
    args = parse_call(parser)
    config = {key: str(value) if isinstance(value, Path) else value for key, value in vars(args).items()}
    assets = {asset["id"]: asset for asset in json.loads((args.input_dir / "corpus.json").read_text())["assets"]}
    for key in ("uplink", "downlink"):
        config[key] = str(args.input_dir / assets[config[f"{key}_asset"]]["path"])
    config["metadata"] = {"uplink_asset_id": args.uplink_asset, "downlink_asset_id": args.downlink_asset}
    config["recovery_timeout_ms"] = args.recovery_timeout_ms
    if args.role == "caller" and args.call_mode == "aec":
        aec = args.aec_params
        config["metadata"].update(aec)
        near, reply, rir = (read_wav(args.input_dir / assets[key]["path"])
                            for key in (args.uplink_asset, args.downlink_asset, aec["rir_asset_id"]))
        delay_ms = aec["acoustic_delay_ms"]
        config["gain"] = echo_gain(near, reply, rir, delay_ms, aec["enr_db"])
        config["impulse"] = str(args.control_dir / "impulse.f32")
        impulse(rir, delay_ms, config["gain"]).tofile(config["impulse"])
    path = args.control_dir / f"{args.role}.config.json"
    path.write_text(json.dumps(config))
    return path
