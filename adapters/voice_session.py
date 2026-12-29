"""Shared launcher for Voice WebRTC endpoints: runner flags in, one JSON config out."""

import argparse
import json
import os
from pathlib import Path

from adapters.chromium.room import impulse
from grader.audio import read_wav


def parse_call(adapters=None):
    """Both endpoints need turn ordering. Only the AEC caller needs a room."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--adapter", choices=adapters, required=True)
    parser.add_argument("--epoch", type=int, default=3)
    parser.add_argument("--recovery-timeout-ms", type=int,
                        default=int(os.environ.get("BENCH_VOICE_RECOVERY_TIMEOUT_MS", "5000")))
    for flag in ("bind-ip", "impairment-endpoint"):
        parser.add_argument(f"--{flag}", required=True)
    for flag in ("input-audio", "output-dir", "control-dir", "manifest-out", "events-out"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--peer-audio-ms", type=float, required=True)
    parser.add_argument("--aec-rir-wav", type=Path)
    parser.add_argument("--role", choices=("caller", "agent"), required=True)
    parser.add_argument("--min-latency-ms", type=int, default=0)
    parser.add_argument("--max-latency-ms", type=int, required=True)
    parser.add_argument("--tts-speed", type=float, required=True)
    parser.add_argument("--call-mode", choices=("normal", "cold-connect", "aec"), required=True)
    parser.add_argument("--aec-params", type=json.loads)
    args = parser.parse_args()
    keys = {"acoustic_delay_ms", "far_lead_ms", "enr_db", "echo_gain"}
    if args.call_mode == "aec" and args.role == "caller":
        if args.aec_rir_wav is None:
            parser.error("aec needs --aec-rir-wav")
        if not isinstance(args.aec_params, dict) or args.aec_params.keys() != keys:
            parser.error("aec needs room parameters in --aec-params")
    elif args.aec_params is not None or args.aec_rir_wav is not None:
        parser.error("only an aec caller accepts room parameters")
    return args


def configure():
    """Parse only the role's direct WAV and runner-owned control paths."""
    args = parse_call()
    config = dict(vars(args), metadata={})
    config["recovery_timeout_ms"] = args.recovery_timeout_ms
    if args.aec_params:
        aec = args.aec_params
        config["gain"] = aec["echo_gain"]
        config["impulse"] = args.output_dir / "impulse.f32"
        impulse(read_wav(args.aec_rir_wav), aec["acoustic_delay_ms"], config["gain"]).tofile(config["impulse"])
    path = args.output_dir / f"{args.role}.config.json"
    path.write_text(json.dumps(config, default=str))
    return path
