"""Prepare role-local WAVs and calibrate the caller's echo against the reference reply."""

import json
import shutil

import numpy as np

from grader.audio import RATE, pilot, read_wav
from grader.stamp import VOICE_ROLES
from grader.voice.rir import convolve_rir, synthesize_echo
from .matrix import POLICY


def echo_gain(near, reply, rir, delay_ms, enr_db, corpus):
    """Return the room gain that meets the profile's echo-to-near-end ratio on the reference reply.

    The grader calibrates its reference echo from the unstamped speech, so the pinned clips give the
    same gain before the call starts.
    """
    near, reply = (clip.astype(np.int32) - pilot(len(clip), corpus) for clip in (near, reply))
    near = np.pad(near, (0, max(0, len(reply) - len(near))))
    raw = convolve_rir(reply, rir, delay_ms)[:len(reply)]
    peak = int(np.abs(raw).argmax())
    return float(synthesize_echo(reply, rir, delay_ms, near, enr_db)[peak] / raw[peak])


def role_inputs(source, inputs, policy):
    """Only stage the WAVs the role plays. The cache can be on another filesystem."""
    def stage(role, asset):
        name = VOICE_ROLES[asset][1]
        path = inputs / role / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, path)
        path.chmod(0o444)
        return path

    near = stage("caller", POLICY["uplink_asset_id"])
    reply = stage("agent", POLICY["downlink_asset_id"])
    caller, agent = read_wav(near), read_wav(reply)
    reply_ms = len(agent) * 1000 / RATE
    roles = {
        "caller": ["--input-audio", str(near), "--peer-audio-ms", str(reply_ms)],
        "agent": ["--input-audio", str(reply), "--peer-audio-ms", str(len(caller) * 1000 / RATE)],
    }
    if policy["kind"] == "aec":
        rir = stage("caller", policy["rir_asset_id"])
        params = {key: policy[key] for key in ("acoustic_delay_ms", "far_lead_ms", "enr_db")}
        corpus = json.loads((source / "corpus.json").read_text())
        params["echo_gain"] = echo_gain(caller, agent, read_wav(rir), params["acoustic_delay_ms"], params["enr_db"], corpus)
        roles["caller"] += ["--aec-rir-wav", str(rir), "--aec-params", json.dumps(params, allow_nan=False)]
    return roles, reply_ms
