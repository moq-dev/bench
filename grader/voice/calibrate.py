"""Verify the Voice graders over the pinned corpus, without contender adapters."""

import argparse
import ctypes
import itertools
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .. import audio, perceptual
from ..stamp import VOICE_ASSETS, VOICE_MANIFEST, fetch, stamp_voice_from_cache
from . import registry
from .align import PERIOD, REPEATS, SPLICE_STEPS
from .full_band import locate as full_band_locate
from .model import ASR_MODEL_SHA256, model_dir
from .report import EVIDENCE, validate
from .rir import derive_masks, score_aec, synthesize_echo
from .score import _activity, _active_steps, score_downlink, score_uplink
from .clock import _alignment, _unstamp, manifests

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = 2
MS = audio.RATE // 1000
OPUS_KBPS = (32, 48, 64)
VOIP_KBPS = (24, 32, 48, 64)
FRAME = 20 * MS
CALLERS = tuple(f"caller-turn-{i:02}" for i in range(1, 5))
REPLIES = tuple(f"downlink-reply-{i:02}" for i in range(1, 3))
PILOT_ROUND_TRIP_ASSETS = CALLERS + REPLIES
PAIRS = tuple((caller, REPLIES[i % 2]) for i, caller in enumerate(CALLERS))
# Each grade holds about 1-3 GB, so bound them by memory, not cores.
GRADE_JOBS = 6

POLICY = registry.policy()


def raw_corpus(cache):
    """Return the hash-verified, unstamped speech assets."""
    return {name: audio.read_wav(fetch(cache, (url, digest))) for name, url, digest in VOICE_ASSETS if name in PILOT_ROUND_TRIP_ASSETS}


def opus_commands(source, encoded, decoded, kbps, application="audio"):
    """Return the neutral encode and decode commands, matching runner/calibrate.py."""
    return (
        ["ffmpeg", "-v", "error", "-i", str(source), "-c:a", "libopus", "-application", application, "-b:a", f"{kbps}k", str(encoded)],
        ["ffmpeg", "-v", "error", "-i", str(encoded), str(decoded)],
    )


def pcm24_commands(source, encoded, decoded):
    """Return the neutral conversions to and from 24 kHz mono PCM16."""
    return tuple(["ffmpeg", "-v", "error", "-i", str(before), "-af", f"aresample={rate}:resampler=soxr", "-c:a", "pcm_s16le", str(after)]
                 for before, rate, after in ((source, 24_000, encoded), (encoded, audio.RATE, decoded)))


def telephone_commands(source, encoded, decoded):
    """Return the band limit and a plain copy, so it shares the codecs' round trip."""
    return tuple(["ffmpeg", "-v", "error", "-i", str(before), *options, "-c:a", "pcm_s16le", str(after)]
                 for before, options, after in ((source, ("-af", "highpass=f=300,lowpass=f=3400"), encoded), (encoded, (), decoded)))


def _transcode(samples, commands, suffix, *options):
    with tempfile.TemporaryDirectory() as directory:
        source, encoded, decoded = (Path(directory) / name for name in ("in.wav", f"stream.{suffix}", "out.wav"))
        audio.write_wav(source, samples)
        for command in commands(source, encoded, decoded, *options):
            subprocess.run(command, check=True)
        return audio.read_wav(decoded)


def opus(samples, kbps, application="audio"):
    """Round-trip samples through FFmpeg's libopus."""
    return _transcode(samples, opus_commands, "opus", kbps, application)


def pcm24(samples):
    """Round-trip samples through 24 kHz mono PCM16."""
    return _transcode(samples, pcm24_commands, "wav")


def telephone(samples):
    """Limit samples to the 300-3400 Hz telephone band, with gentle slopes that are hard to reject."""
    return _transcode(samples, telephone_commands, "wav")


def concealed_opus(samples, lost, kbps=32):
    """Decode 20 ms VOIP packets with libopus, concealing the lost ones with opus_decode(NULL)."""
    directory = subprocess.check_output(["pkg-config", "--variable=libdir", "opus"], text=True).strip()
    lib = ctypes.CDLL(f"{directory}/libopus.{'dylib' if sys.platform == 'darwin' else 'so'}")
    lib.opus_encoder_create.restype = lib.opus_decoder_create.restype = ctypes.c_void_p
    lib.opus_strerror.restype = ctypes.c_char_p

    def check(code):
        if code < 0:
            raise ValueError(lib.opus_strerror(code).decode())
        return code

    # opus_defines.h: OPUS_APPLICATION_VOIP, OPUS_SET_BITRATE, OPUS_GET_LOOKAHEAD.
    voip, set_bitrate, get_lookahead = 2048, 4002, 4027
    error, delay = ctypes.c_int(), ctypes.c_int()
    encoder = ctypes.c_void_p(lib.opus_encoder_create(audio.RATE, 1, voip, ctypes.byref(error)))
    check(error.value)
    decoder = ctypes.c_void_p(lib.opus_decoder_create(audio.RATE, 1, ctypes.byref(error)))
    check(error.value)
    try:
        check(lib.opus_encoder_ctl(encoder, set_bitrate, ctypes.c_int(kbps * 1000)))
        check(lib.opus_encoder_ctl(encoder, get_lookahead, ctypes.byref(delay)))
        padded = np.pad(samples, (0, delay.value + -(len(samples) + delay.value) % FRAME)).astype(np.int16)
        packet, decoded = ctypes.create_string_buffer(4000), np.zeros_like(padded)
        for index, start in enumerate(range(0, len(padded), FRAME)):
            source, target = (array[start:].ctypes.data_as(ctypes.c_void_p) for array in (padded, decoded))
            size = check(lib.opus_encode(encoder, source, FRAME, packet, len(packet)))
            data = (None, 0) if index in lost else (packet, size)
            if check(lib.opus_decode(decoder, *data, target, FRAME, 0)) != FRAME:
                raise ValueError("libopus decoded a short frame")
    finally:
        lib.opus_encoder_destroy(encoder)
        lib.opus_decoder_destroy(decoder)
    return decoded[delay.value : delay.value + len(samples)]


def time_stretch(samples, rate):
    """Speed playout up (rate > 0) or down by whole pitch periods, within NetEq's limits."""
    samples = samples.astype(float)
    shortest, longest = PERIOD
    chunks, position, owed, ready = [], 0, 0.0, 0
    while position + 2 * longest <= len(samples):
        owed += abs(rate) * audio.STEP
        if owed > 0 and position >= ready:
            score, lag = max((audio.similarity(samples[position : position + lag], samples[position + lag : position + 2 * lag]), lag)
                             for lag in range(shortest, longest + 1, 4))
            if score > REPEATS:
                first, second = samples[position : position + lag], samples[position + lag : position + 2 * lag]
                fade = np.linspace(0, 1, lag)
                if rate > 0:
                    chunks.append(first * (1 - fade) + second * fade)
                    position += 2 * lag
                else:
                    chunks += [first, second * (1 - fade) + first * fade]
                    position += lag
                owed -= lag
                ready = position + SPLICE_STEPS * audio.STEP
                continue
        chunks.append(samples[position : position + audio.STEP])
        position += audio.STEP
    return np.rint(np.concatenate((*chunks, samples[position:]))).astype(np.int16)


def _table(header, rows):
    return "\n".join("| " + " | ".join(map(str, row)) + " |" for row in (header, ["---"] * len(header), *rows))


def pilot_checks(raw, stamped, assets, cache=None):
    """Compare full-length pilot cancellation with the raw recordings, then damage each tail."""
    rows, failures = [], []
    timestamps = dict(origin_ms=0, audio=[dict(sample=0, capture_ms=0)])
    for name in CALLERS + REPLIES:
        reference = stamped[name]
        tail = len(reference) // audio.BLOCK * audio.BLOCK
        _, details = score_uplink(reference, reference, assets[name], timestamps=timestamps, hypothesis="", cache=cache)
        wrong = np.flatnonzero(details["clean"] != raw[name])
        row = dict(asset=name, samples=len(reference), tail_ms=(len(reference) - tail) / MS,
                   mismatched_samples=len(wrong), mismatched_tail_samples=int((wrong >= tail).sum()))
        rows.append(row)
        if len(wrong):
            failures.append(f"{name}: pilot cancellation differs from raw audio in {len(wrong)} samples")
        if tail == len(reference):
            continue
        for damage, capture in (("truncated", reference[:tail]), ("zeroed", np.r_[reference[:tail], np.zeros(len(reference) - tail, np.int16)])):
            scores, details = score_uplink(reference, capture, assets[name], timestamps=timestamps, hypothesis="", cache=cache)
            row[f"{damage}_tail_coverage_pct"] = scores["audio_coverage_pct"]
            if any(value is not None for value in details["latency_ms"][tail // audio.STEP:]) or scores["audio_coverage_pct"] >= 100 or details["clean"][tail:].any():
                failures.append(f"{name}: {damage} tail was fabricated")
    return rows, failures


def pilot_round_trip_checks(stamped, assets):
    """Verify pilot cancellation and alignment after an Opus round trip for every speech asset."""
    rows, failures = [], []
    for name in PILOT_ROUND_TRIP_ASSETS:
        reference = stamped[name]
        capture = opus(reference, 48)
        matches, _ = _alignment(reference, capture, np.arange(len(capture)) / MS, assets[name])
        clean = audio.cancel_matches(capture, reference, matches, assets[name])
        clicks, buzz_ms = perceptual.artifacts(clean)
        pairs = np.array(sorted(matches.items()), dtype=np.int64)
        alignment_ms = 1000 * (pairs[:, 1] - pairs[:, 0]) / audio.RATE if len(pairs) else np.array([])
        max_alignment_ms = float(np.max(np.abs(alignment_ms))) if len(alignment_ms) else None
        row = dict(asset=name, matched_steps=len(matches), clicks=clicks, buzz_ms=buzz_ms,
                   max_alignment_ms=max_alignment_ms)
        rows.append(row)
        if clicks or buzz_ms:
            failures.append(f"{name}: Opus pilot cancellation left {clicks} clicks and {buzz_ms:g} ms buzz")
        if max_alignment_ms is None or max_alignment_ms > 10:
            failures.append(f"{name}: Opus alignment moved {max_alignment_ms} ms")
    return rows, failures


# Degraded speech whose reply quality must miss the Clean floor.
REJECTED = {
    "opus-16": lambda samples: opus(samples, 16),
    "voip-16": lambda samples: opus(samples, 16, "voip"),
    "telephone": telephone,
}


def rejection_checks(stamped, assets, cache=None):
    """Require the production scorer to put degraded replies below the Clean ViSQOL floor."""
    def quality(job):
        name, condition = job
        capture = REJECTED[condition](stamped[name])
        with tempfile.TemporaryDirectory() as temp:
            scores, _ = score_downlink(stamped[name], capture, np.arange(len(capture)) / MS, Path(temp),
                                       corpus=assets[name], burst_origin_ms=0, cache=cache)
        return dict(asset=name, condition=condition, visqol_mos=scores["visqol_mos"], speech_coverage_pct=scores["speech_coverage_pct"])

    with ThreadPoolExecutor(GRADE_JOBS) as pool:
        rows = list(pool.map(quality, ((name, condition) for name in REPLIES for condition in REJECTED)))
    floor = POLICY["min_visqol_mos"]
    # No score is no proof of rejection.
    return rows, [f"{row['asset']}: {row['condition']} ViSQOL {row['visqol_mos']} does not miss the Clean floor of {floor}"
                  for row in rows if row["visqol_mos"] is None or row["visqol_mos"] >= floor]


LOSSES_MS = (20, 40, 100, 500)
STRETCHES = (-0.1, -0.05, 0.05, 0.1)


def lost_packets(count, length_ms):
    """Choose evenly spread runs of lost 20 ms packets, at most a quarter of the clip."""
    run = length_ms * MS // FRAME
    return [index + offset for index in range(7, count - run, max(4 * run, 10)) for offset in range(run)]


def damaged(samples, length_ms):
    """Return each way to fake lost packets, with a mask of the 10 ms steps it replaced whole."""
    packets = lost_packets(len(samples) // FRAME, length_ms)
    rng = np.random.default_rng(length_ms)
    repeated, noise, zeroed = (samples.copy() for _ in range(3))
    replaced = np.zeros(len(samples), dtype=bool)
    for index in packets:
        span = slice(index * FRAME, (index + 1) * FRAME)
        replaced[span] = True
        # Packets are lost in order, so a long loss repeats the last one that arrived.
        repeated[span] = repeated[span.start - FRAME : span.start]
        level = np.sqrt(np.mean(samples[span].astype(float) ** 2))
        noise[span] = np.clip(rng.normal(0, level, FRAME), -32768, 32767)
        zeroed[span] = 0

    def whole(mask):
        return mask[: len(mask) // audio.STEP * audio.STEP].reshape(-1, audio.STEP).all(axis=1)

    # libopus delays its output, so packet edges fall inside steps. Removing that delay moves them earlier.
    delay = 312
    result = {"opus PLC": (concealed_opus(samples, set(packets)), whole(np.r_[replaced[delay:], np.zeros(delay, dtype=bool)]))}
    result |= {name: (capture, whole(replaced)) for name, capture in (("repeat", repeated), ("comfort noise", noise), ("zeroed", zeroed))}
    result["spliced out"] = samples[~replaced], whole(replaced)
    return result


def perceptual_checks(raw, room, cache):
    """Regress the meters on known waveforms, independently of transport and alignment."""
    reply = raw[REPLIES[0]]
    clock = np.arange(len(reply)) / MS
    packets = np.arange(len(reply)) // FRAME
    jitter = np.cumsum(np.resize([0, 0.3, 1.5], packets[-1] + 1))[packets]
    stalls = packets // 10 * 20
    losses = damaged(reply, 20)
    tests = {
        "clean": reply,
        "WSOLA -10%": time_stretch(reply, -0.1),
        "WSOLA +10%": time_stretch(reply, 0.1),
        "jitter": audio.materialize_playout(reply, clock + jitter),
        "stalls": audio.materialize_playout(reply, clock + stalls),
        "PLC": losses["opus PLC"][0],
        "holes": losses["zeroed"][0],
        "+6 dB": np.clip(reply * 10**0.3, -32768, 32767).astype(np.int16),
    }
    scores = {name: perceptual.score(samples, samples, cache) for name, samples in tests.items()}
    failures = []
    for name in ("clean", "WSOLA -10%", "WSOLA +10%", "jitter"):
        row = scores[name]
        if any(row[key] for key in ("clicks", "buzz_ms", "clipped_samples")):
            failures.append(f"{name} registered an artifact")
        if abs(row["dnsmos_ovr"] - scores["clean"]["dnsmos_ovr"]) > 0.15:
            failures.append(f"{name} moved DNSMOS OVR by more than 0.15")
    for before, after in (("clean", "stalls"), ("PLC", "holes")):
        if scores[before]["dnsmos_ovr"] <= scores[after]["dnsmos_ovr"] or scores[before]["clicks"] >= scores[after]["clicks"]:
            failures.append(f"{before} must have higher DNSMOS OVR and fewer clicks than {after}")
    if not scores["+6 dB"]["clipped_samples"] or scores["+6 dB"]["true_peak_dbtp"] <= 0:
        failures.append("missed clipped speech at +6 dB")

    near = np.pad(raw[CALLERS[0]], (0, len(reply) - len(raw[CALLERS[0]])))
    echo = synthesize_echo(reply, room, 80, near, 0)
    _, far, talk = derive_masks(near, echo)
    mic = near + echo
    # A ducker attenuates the entire mic while the room carries echo, so
    # it loses speech during double talk despite matching linear AEC's ERLE.
    ducked = np.where(np.repeat(far | talk, audio.STEP), 0.05, 1) * mic
    aec = {}
    for name, signal in (("oracle", near), ("linear", near + 0.05 * echo), ("ducker", ducked), ("uncancelled", mic)):
        erle = score_aec(echo, signal, far, talk, set())[0]["erle_db"]
        aec[name] = dict(erle_db=erle, **perceptual.score_aecmos(reply, mic, signal, cache))
    if round(aec["linear"]["erle_db"], 1) != round(aec["ducker"]["erle_db"], 1):
        failures.append("linear and ducked ERLE differ at the reported precision")
    for key in ("aecmos_echo", "aecmos_deg"):
        if aec["ducker"][key] >= aec["linear"][key]:
            failures.append(f"ducker must score below linear AEC on {key}")
    # The pinned small room measured 4.59 vs 1.42, more than three MOS categories.
    if aec["oracle"]["aecmos_echo"] - aec["uncancelled"]["aecmos_echo"] < 3:
        failures.append("uncancelled echo did not cost three MOS categories")
    return dict(audio=scores, aec=aec), failures


def _track(reference, asset, capture):
    """Return a capture's matches, and which 10 ms steps were found."""
    matches, latency = _alignment(reference, capture, np.arange(len(capture)) / MS, asset)
    return matches, np.array([value is not None for value in latency])


def _loss_rows(reference, asset, length_ms):
    """Track one clip through every way to fake lost packets of one length."""
    speech, rows = _active_steps(_activity(reference, asset)), []
    for kind, (capture, replaced) in damaged(reference, length_ms).items():
        found, fake = _track(reference, asset, capture)[1], speech & replaced
        row = dict(kind=kind, length_ms=length_ms, coverage_pct=100 * found[speech].mean(), replaced=int(fake.sum()),
                   credited=int(found[fake].sum()), limit=0)
        if kind in ("opus PLC", "repeat"):
            # Concealment extends real voicing, so any waveform matcher credits some of it.
            baseline = full_band_locate(reference, capture, np.arange(len(capture)) / MS,
                                        round_wait=registry.SELECTED.number >= 4)
            row["limit"] = sum(bool(fake[sample // audio.STEP]) for sample in baseline)
        rows.append(row)
    return rows


def alignment_row(job, include_stretch: bool = True, run=map):
    """Track one clip through every clean time stretch and every faked loss.

    Pass a process pool's `map` as `run` to track the loss lengths at once.
    """
    name, reference, asset = job
    stretched, quality = {}, {}
    if include_stretch:
        speech = _active_steps(_activity(reference, asset))
        for condition, source in (("raw", reference), ("voip-32", opus(reference, 32, "voip"))):
            for rate in STRETCHES:
                capture = time_stretch(source, rate)
                matches, found = _track(reference, asset, capture)
                stretched[f"{condition} {rate:+.0%}"] = 100 * found[speech].mean()
                with tempfile.TemporaryDirectory() as temp:
                    quality[f"{condition} {rate:+.0%}"] = audio.visqol(reference, capture, matches, Path(temp), speech=True)
    losses = [row for rows in run(_loss_rows, itertools.repeat(reference), itertools.repeat(asset), LOSSES_MS) for row in rows]
    return dict(asset=name, stretched=stretched, quality=quality, losses=losses)


def alignment_checks(stamped, assets):
    """Require time-stretched speech to pass Clean, and faked speech to earn no more than the original full-band matcher gives it."""
    with ProcessPoolExecutor(GRADE_JOBS) as pool:
        rows = list(pool.map(alignment_row, ((name, stamped[name], assets[name]) for name in CALLERS + REPLIES)))
    floor = POLICY["min_speech_coverage_pct"]
    failures = [f"{row['asset']}: {name} covers only {value:.1f}%" for row in rows for name, value in row["stretched"].items() if value < floor]
    # Clean grades quality on replies only.
    failures += [f"{row['asset']}: {name} ViSQOL {value}" for row in rows if row["asset"] in REPLIES
                 for name, value in row["quality"].items() if value is None or value < POLICY["min_visqol_mos"]]
    failures += [f"{row['asset']}: {item['length_ms']} ms {item['kind']} passes the Clean floor" for row in rows for item in row["losses"] if item["coverage_pct"] >= floor]
    return rows, failures + credit_failures(rows)


def credited(rows, key="credited"):
    """Return the corpus-wide percentage of faked speech steps credited, by kind and loss length."""
    totals = {}
    for item in (item for row in rows for item in row["losses"]):
        total = totals.setdefault((item["kind"], item["length_ms"]), [0, 0])
        total[0] += item[key]
        total[1] += item["replaced"]
    return {name: 100 * found / max(count, 1) for name, (found, count) in totals.items()}


def credit_failures(rows):
    """Return each kind of faked speech credited above its limit."""
    limits = credited(rows, "limit")
    return [f"{length_ms} ms {kind}: {value:.1f}% credited, above {limits[kind, length_ms]:.1f}%"
            for (kind, length_ms), value in credited(rows).items() if value > limits[kind, length_ms]]


def floor_failures(report):
    """Return each original Clean baseline floor the report misses."""
    up, down = report["uplink"], report["downlink"]
    failures = []

    def require(label, value, ok):
        if value is None or not ok(value):
            failures.append(f"{label} {value}")

    require("WER", up["wer"], lambda value: value <= POLICY["max_wer"])
    require("entity accuracy", up["entity_accuracy_pct"], lambda value: value == 100)
    require("intelligible turns", up["intelligible_turn_pct"], lambda value: value == 100)
    require("ViSQOL", down["visqol_mos"], lambda value: value >= POLICY["min_visqol_mos"])
    for label, section in (("uplink", up), ("downlink", down)):
        require(f"{label} speech coverage", section["speech_coverage_pct"], lambda value: value >= POLICY["min_speech_coverage_pct"])
        require(f"{label} silence", section["silence_pct"], lambda value: value == 0)
        require(f"{label} underruns", section["underruns"], lambda value: value == 0)
    return failures


def degradation_failures(name, baseline, impaired, expected):
    """Return each metric the impairment did not move strictly the expected way."""
    failures = []
    for metric, direction in expected.items():
        section, key = metric.split(".")
        before, after = baseline[section][key], impaired[section][key]
        if before is None or after is None or not (after > before if direction == "up" else after < before):
            failures.append(f"{name}: {metric} went {before} -> {after}, expected {direction}")
    return failures


def evidence_differences(first, second):
    """Return the evidence files whose bytes differ between two grades."""
    return [name for name in EVIDENCE if (first / name).read_bytes() != (second / name).read_bytes()]


class Capture(NamedTuple):
    """One simulated receiver capture."""

    caller: str
    reply: str
    mic: np.ndarray
    speaker: np.ndarray
    metadata: dict = {}
    lead_ms: int = 0


def captures(stamped, rooms, corpus):
    """Return every live grade the verification needs, by name."""
    result = {}
    for caller, reply in PAIRS:
        for repeat in ("clean", "again"):
            result[f"{repeat}/{caller}"] = Capture(caller, reply, stamped[caller], stamped[reply])
        for kbps in OPUS_KBPS:
            result[f"opus-{kbps}/{caller}"] = Capture(caller, reply, opus(stamped[caller], kbps), opus(stamped[reply], kbps))
        for kbps in VOIP_KBPS:
            result[f"voip-{kbps}/{caller}"] = Capture(caller, reply, *(opus(stamped[name], kbps, "voip") for name in (caller, reply)))
        result[f"pcm24/{caller}"] = Capture(caller, reply, pcm24(stamped[caller]), pcm24(stamped[reply]))

    def silence(samples, *spans):
        samples = samples.copy()
        for start, end in spans:
            samples[start * MS : None if end is None else end * MS] = 0
        return samples

    caller, reply = "caller-turn-03", "downlink-reply-01"
    corpus_assets = {asset["id"]: asset for asset in corpus["assets"]}
    if not isinstance(corpus_assets.get(caller, {}).get("word_timestamps_ms"), list):
        raise ValueError(f"nat-rebind calibration asset lacks word_timestamps_ms: {caller}")
    mic, speaker = stamped[caller], stamped[reply]
    rebind = dict(scenario="nat-rebind", rebind_ms=4000, rebind_window_ms=2000)
    result["blackout"] = Capture(caller, reply, silence(mic, (400, 2700)), speaker)
    result["rebind/base"] = Capture(caller, reply, mic, speaker, rebind)
    result["rebind/drop"] = Capture(caller, reply, silence(mic, (3000, 5000)), speaker, rebind)
    result["stall"] = Capture(caller, reply, mic, silence(speaker, (0, 1000), (3000, 4500)), dict(scenario="tts-burst"))
    if registry.SELECTED.number >= 4:
        # Everything after 3 s waits 1.5 s more, and nothing is lost.
        result["delay"] = Capture(caller, reply, mic, np.insert(speaker, 3000 * MS, np.zeros(1500 * MS, np.int16)), dict(scenario="tts-burst"))
    # Caller 01 overlaps this reply throughout, so it needs no word timestamps.
    caller = "caller-turn-01"
    scenario = POLICY["scenarios"]["aec"]
    for name, lead_ms, metadata in (
        ("aec", 0, dict(rir_asset_id="rir-large-room", acoustic_delay_ms=0, far_lead_ms=0, enr_db=0)),
        # The epoch's own room, and a reply already playing when the caller interrupts.
        ("aec-lead", scenario["far_lead_ms"], {key: scenario[key] for key in ("rir_asset_id", "acoustic_delay_ms", "far_lead_ms", "enr_db")}),
    ):
        lead = lead_ms * MS
        near, mic = (np.pad(samples, (lead, len(speaker) - lead - len(samples))) for samples in (_unstamp(stamped[caller], corpus), stamped[caller]))
        echo = synthesize_echo(_unstamp(speaker, corpus), rooms[metadata["rir_asset_id"]], metadata.get("acoustic_delay_ms", 0), near, metadata.get("enr_db", 0))
        metadata |= dict(scenario="aec", render_tap=True)
        result[f"{name}/base"] = Capture(caller, reply, mic[lead:], speaker, metadata, lead_ms)
        result[f"{name}/echo"] = Capture(caller, reply, np.clip(mic + echo, -32768, 32767).astype(np.int16)[lead:], speaker, metadata, lead_ms)
    return result


# Impairment: its baseline, its capture, and how each paired metric must move.
AEC_BASE_EXPECTED = {
    "aec.erle_db": "down", "aec.false_barge_in_rate_pct": "up",
    "aec.double_talk_wer": "up", "aec.entity_accuracy_pct": "down",
}
AEC_LEAD_EXPECTED = (AEC_BASE_EXPECTED if POLICY["scenarios"]["aec"]["enr_db"] >= 0 else {
    "aec.erle_db": "down", "aec.false_barge_in_rate_pct": "up",
})

IMPAIRMENTS = {
    "entity blackout": ("clean/caller-turn-03", "blackout", {
        "uplink.entity_accuracy_pct": "down", "uplink.wer": "up", "uplink.speech_coverage_pct": "down",
        "uplink.audio_coverage_pct": "down", "uplink.silence_pct": "up", "uplink.underruns": "up"}),
    "IP rebind drop": ("rebind/base", "rebind/drop", {
        "uplink.rebind_words_lost": "up", "uplink.rebind_wer": "up", "uplink.wer": "up", "uplink.speech_coverage_pct": "down",
        "uplink.audio_coverage_pct": "down", "uplink.silence_pct": "up", "uplink.underruns": "up"}),
    "TTS stall": ("clean/caller-turn-03", "stall", {
        "downlink.ttfa_ms": "up", "downlink.speech_coverage_pct": "down", "downlink.audio_coverage_pct": "down",
        "downlink.silence_pct": "up", "downlink.underruns": "up"}),
    **({"mid-reply delay": ("clean/caller-turn-03", "delay", {
        "downlink.added_delay_ms": "up", "downlink.silence_pct": "up", "downlink.underruns": "up"})} if registry.SELECTED.number >= 4 else {}),
    "uncancelled echo": ("aec/base", "aec/echo", AEC_BASE_EXPECTED),
    "uncancelled echo of an earlier reply": ("aec-lead/base", "aec-lead/echo", AEC_LEAD_EXPECTED),
}


def _prepare(reference, work, name, capture):
    """Write a capture for the production batch CLI."""
    root = work / name
    source = root / "capture"
    source.mkdir(parents=True)
    audio.write_wav(source / "audio.wav", capture.mic)
    audio.write_wav(source / "downlink.wav", capture.speaker)
    metadata = dict(uplink_asset_id=capture.caller, downlink_asset_id=capture.reply,
                    scenario="clean", burst_origin_ms=0)
    metadata.update(capture.metadata)
    (source / "metadata.json").write_text(json.dumps(metadata))
    (source / "timestamps.json").write_text(json.dumps(dict(origin_ms=0, audio=[dict(sample=0, capture_ms=0)])))
    (source / "downlink_timestamps.json").write_text(json.dumps(dict(origin_ms=0, audio=[dict(sample=0, capture_ms=-capture.lead_ms)])))
    return reference, source, root / "result"


def verify(cache, work):
    """Regress the active recognizer and every Voice scorer over the full pinned corpus."""
    reference = work / "ref"
    stamp_voice_from_cache(cache, reference)
    corpus = json.loads((reference / "corpus.json").read_text())
    assets = {asset["id"]: asset for asset in corpus["assets"]}
    stamped = {name: audio.read_wav(reference / f"{name}.wav") for name in PILOT_ROUND_TRIP_ASSETS}
    raw = raw_corpus(cache)
    rooms = {name: audio.read_wav(reference / f"{name}.wav") for name in ("rir-small-room", "rir-large-room")}
    perceptual.prefetch(cache, aec=True)
    meters, failures = perceptual_checks(raw, rooms["rir-small-room"], cache)
    pilot, missed = pilot_checks(raw, stamped, assets, cache)
    failures += missed
    pilot_round_trip, missed = (pilot_round_trip_checks(stamped, assets)
                                if registry.SELECTED.number >= 4 else ([], []))
    failures += missed
    rejected, missed = rejection_checks(stamped, assets, cache)
    failures += missed
    # Unpack once before parallel graders share the model cache.
    model_dir(cache)
    alignment, missed = alignment_checks(stamped, assets)
    failures += missed
    jobs = captures(stamped, rooms, corpus)
    jobs["aec/again"] = jobs["aec/base"]
    triples = [_prepare(reference, work / "grades", name, capture) for name, capture in jobs.items()]

    def run(manifest):
        subprocess.run([ROOT / "grader/voice/grade", "--batch", manifest, "--cache", cache], check=True)

    with ThreadPoolExecutor(GRADE_JOBS) as pool:
        list(pool.map(run, manifests(work, triples, GRADE_JOBS)))
    reports = {name: validate(json.loads((result / "report.json").read_text()))
               for name, (_, _, result) in zip(jobs, triples)}
    changed = evidence_differences(work / "grades/aec/base/result", work / "grades/aec/again/result")
    meters["aec_repeat_identical"] = not changed
    failures += [f"aec: repeat changed {item}" for item in changed]
    clean = {}
    for name, report in reports.items():
        condition, _, caller = name.partition("/")
        if condition == "clean" or condition.startswith(("opus-", "voip-", "pcm24")):
            missed = floor_failures(report)
            clean[name] = dict(uplink=report["uplink"], downlink=report["downlink"], failures=missed)
            failures += [f"{name}: {item}" for item in missed]
        if condition == "clean":
            # The capture is the reference itself on a perfect clock, so any delay here is the grader's own. No run is gated on this.
            if (added := report["downlink"].get("added_delay_ms", 0)) != 0:
                failures.append(f"{name}: an unbroken reply added {added} ms")
            changed = evidence_differences(work / "grades" / name / "result", work / "grades/again" / caller / "result")
            clean[name]["repeat_identical"] = not changed
            failures += [f"{name}: repeat changed {item}" for item in changed]
    for caller in CALLERS:
        lossless, lossy = (reports[f"{condition}/{caller}"]["downlink"]["visqol_mos"] for condition in ("pcm24", "opus-32"))
        if lossless <= lossy:
            failures.append(f"{caller}: lossless 24 kHz PCM scores {lossless:.2f} ViSQOL, not above 32 kbps Opus at {lossy:.2f}")
    controls = {}
    for name, (before, after, expected) in IMPAIRMENTS.items():
        missed = degradation_failures(name, reports[before], reports[after], expected)
        failures += missed
        controls[name] = dict(passed=not missed, metrics={
            metric: [report[metric.split(".")[0]][metric.split(".")[1]] for report in (reports[before], reports[after])] for metric in expected})
    return dict(asr_model_sha256=ASR_MODEL_SHA256, corpus_manifest_sha256=VOICE_MANIFEST[1],
                dnsmos_model_sha256=perceptual.DNSMOS_MODEL[1], aecmos_model_sha256=perceptual.AECMOS_MODEL[1],
                perceptual=meters, pilot=pilot, pilot_round_trip=pilot_round_trip, rejected=rejected,
                alignment=alignment, clean=clean, controls=controls, failures=failures)


def _number(value):
    return "none" if value is None else f"{value:.4g}"


def verification_epochs(all_epochs):
    """Return the Voice epochs a verification command should measure."""
    return registry.SELECTABLE if all_epochs else (registry.SELECTED.number,)


def epoch_output_path(output, number):
    """Give each epoch in a multi-epoch run its own report path."""
    return output.with_name(f"{output.stem}-epoch-{number}{output.suffix}")


def verify_all_epochs(cache, output):
    """Run this module once per selectable epoch, preserving process-wide epoch state."""
    statuses = []
    environment = {**os.environ, "PYTHONPATH": str(ROOT), registry.VARIABLE: ""}
    for number in verification_epochs(True):
        report = epoch_output_path(output, number)
        command = [sys.executable, "-m", "grader.voice.calibrate", "--verify", "--epoch", str(number),
                   "--cache", str(cache), "--output", str(report)]
        statuses.append(subprocess.run(command, cwd=ROOT, env={**environment, registry.VARIABLE: str(number)}, check=False).returncode)
    return statuses


def verify_table(report):
    """Format the full-corpus verification as Markdown."""
    clean = []
    for name, item in report["clean"].items():
        up, down = item["uplink"], item["downlink"]
        clean.append([name, f"{100 * up['wer']:.2f}%", f"{up['entity_accuracy_pct']:.2f}%", f"{up['intelligible_turn_pct']:.0f}%",
                      *(f"{_number(up[key])} / {_number(down[key])}" for key in ("speech_coverage_pct", "audio_coverage_pct", "silence_pct", "underruns")),
                      _number(down["visqol_mos"]), {True: "yes", False: "NO", None: ""}[item.get("repeat_identical")], "FAIL" if item["failures"] else "pass"])
    pilot = [[row["asset"], f"{row['tail_ms']:g}", row["mismatched_samples"], row["mismatched_tail_samples"],
              *(_number(row.get(f"{damage}_tail_coverage_pct")) for damage in ("truncated", "zeroed"))] for row in report["pilot"]]
    stretched = [[row["asset"], *(f"{value:.1f} / {_number(row['quality'][name])}" for name, value in row["stretched"].items())]
                 for row in report["alignment"]]
    limits = credited(report["alignment"], "limit")
    fakes = [[kind, length_ms, f"{value:.1f}%", f"{limits[kind, length_ms]:.1f}%"] for (kind, length_ms), value in credited(report["alignment"]).items()]
    controls = [[name, "; ".join(f"{metric} {_number(before)} -> {_number(after)}" for metric, (before, after) in item["metrics"].items()),
                 "pass" if item["passed"] else "FAIL"] for name, item in report["controls"].items()]
    return "\n\n".join((
        _table(["capture", "WER", "entities", "intelligible", "speech % up / down", "audio % up / down", "silence % up / down",
                "underruns up / down", "ViSQOL", "repeat identical", "floors"], clean),
        _table(["asset", "tail ms", "wrong samples", "wrong tail samples", "coverage, tail truncated", "coverage, tail zeroed"], pilot),
        _table(["speech coverage % / ViSQOL by time stretch", *report["alignment"][0]["stretched"]], stretched),
        _table(["degraded reply", *REJECTED], [[f"{name} ViSQOL", *(_number(row["visqol_mos"]) for row in report["rejected"] if row["asset"] == name)]
                                               for name in REPLIES]),
        _table(["faked speech", "loss ms", "credited", "limit"], fakes),
        *(_table([group, *next(iter(rows.values()))], [[name, *map(_number, row.values())] for name, row in rows.items()])
          for group in ("audio", "aec") for rows in [report["perceptual"][group]]),
        _table(["impairment", "baseline -> impaired", "verdict"], controls),
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    registry.choose(parser)
    parser.add_argument("--verify", action="store_true", required=True, help="regress the active recognizer over the full corpus")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/moq-bench")
    parser.add_argument("--all-epochs", action="store_true", help="verify the active and staged epochs")
    parser.add_argument("--output", type=Path, help="JSON report path (default: .tmp/voice-calibrate/verify.json; --all-epochs adds -epoch-N)")
    args = parser.parse_args()
    output = (args.output or ROOT / ".tmp/voice-calibrate/verify.json").resolve()
    if args.all_epochs:
        output.parent.mkdir(parents=True, exist_ok=True)
        statuses = verify_all_epochs(args.cache.resolve(), output)
        print("\n".join(f"Epoch {number}: {epoch_output_path(output, number)}" for number in verification_epochs(True)))
        sys.exit(bool(any(statuses)))
    output.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        report = verify(args.cache.resolve(), Path(work))
    report = dict(schema_version=SCHEMA_VERSION, mode="verify", epoch=registry.SELECTED.number, machine=platform.machine(), elapsed_s=time.monotonic() - started, **report)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(verify_table(report), f"\nElapsed {report['elapsed_s']:.0f} s. Report: {output}", *(f"FAIL {item}" for item in report["failures"]), sep="\n")
    sys.exit(bool(report["failures"]))


if __name__ == "__main__":
    main()
