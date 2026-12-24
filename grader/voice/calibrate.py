"""Verify the pinned Voice corpus and compare speech recognizers blind, without contender adapters."""

import argparse
import ctypes
import json
import os
import platform
import resource
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .. import audio
from ..stamp import VOICE_ASSETS, fetch, stamp_voice_from_cache
from .align import PERIOD, REPEATS, SPLICE_STEPS
from .model import ASR_MODEL_SHA256
from .normalize import normalize
from .report import validate
from .rir import synthesize_echo
from .score import _activity, _active_steps, _alignment, _entity_accuracy, _reference_text, _resample, _turn_intelligibility, _unstamp, score_uplink, word_error_rate

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = 1
MS = audio.RATE // 1000
OPUS_KBPS = (32, 48, 64)
VOIP_KBPS = (24, 32, 48)
FRAME = 20 * MS
EVIDENCE = ("report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "comparison.mp4")
CALLERS = tuple(f"caller-turn-{i:02}" for i in range(1, 5))
REPLIES = tuple(f"downlink-reply-{i:02}" for i in range(1, 3))
PAIRS = tuple((caller, REPLIES[i % 2]) for i, caller in enumerate(CALLERS))
# Each grade or recognizer holds about 1-3 GB, so bound them by memory, not cores.
GRADE_JOBS = 6
RECOGNIZER_JOBS = 3


POLICY = tomllib.loads((ROOT / "profiles/voice-epoch-1/policy.toml").read_text())


class Checkpoint(NamedTuple):
    """One pinned offline recognizer archive."""

    name: str
    sha256: str
    precision: str

    @property
    def url(self):
        return f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{self.name}.tar.bz2"

    @property
    def files(self):
        return dict(tokens="tokens.txt", **{part: f"{part}.{self.precision}.onnx" for part in ("encoder", "decoder", "joiner")})


CHECKPOINTS = {
    "v2-int8": Checkpoint("sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8", "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714", "int8"),
    "v3-int8": Checkpoint("sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8", "a2bc508667e1016024d4a335627c1f3d866a0b9e70a2279fed299b18e756e3d1", "int8"),
    "v2-fp16": Checkpoint("sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-fp16", "37f67a1a6c942dae27d345ee395fbd19e25ee48996faf70fca25779026054cf0", "fp16"),
}


class Corruption(NamedTuple):
    """Genuinely wrong audio: silence a word span, or replace it with another from the same speaker."""

    caller: str
    span_ms: tuple[int, int]
    source_ms: tuple[int, int] | None
    entity: str


# Spans index the SHA-256-pinned recordings.
CORRUPTIONS = {
    "name: Van -> Percy": Corruption("caller-turn-02", (2720, 3120), (1740, 2340), "van"),
    "name: Van -> silence": Corruption("caller-turn-02", (2720, 3120), None, "van"),
    "number: nineteen -> twenty three": Corruption("caller-turn-04", (3500, 4060), (5270, 6000), "nineteen"),
    "number: thirty six -> silence": Corruption("caller-turn-03", (400, 2700), None, "thirty"),
}


def raw_corpus(cache):
    """Return the hash-verified, unstamped callers and replies."""
    return {name: audio.read_wav(fetch(cache, (url, digest))) for name, url, digest in VOICE_ASSETS if name in CALLERS + REPLIES}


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


def corrupt(samples, corruption):
    """Apply one corruption to raw audio."""
    start, end = (ms * MS for ms in corruption.span_ms)
    if corruption.source_ms is None:
        middle = np.zeros(end - start, dtype=samples.dtype)
    else:
        first, last = (ms * MS for ms in corruption.source_ms)
        middle = samples[first:last]
    return np.concatenate((samples[:start], middle, samples[end:]))


def unpack(checkpoint, cache):
    """Fetch, verify and unpack a checkpoint into the cache layout model.py uses."""
    target = cache / "voice/models" / checkpoint.sha256 / checkpoint.name
    if not target.exists():
        archive = fetch(cache / "voice/archives", (checkpoint.url, checkpoint.sha256))
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            with tarfile.open(archive, "r:bz2") as tar:
                tar.extractall(temp, filter="data")
            (Path(temp) / checkpoint.name).rename(target)
    for name in checkpoint.files.values():
        if not (target / name).is_file():
            raise ValueError(f"{checkpoint.name} is missing {name}")
    return target


def recognize(directory, precision, clips, output):
    """Transcribe numbered clips. This process receives audio only, never the corpus or its text."""
    import sherpa_onnx

    started = time.monotonic()
    files = Checkpoint("", "", precision).files
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        **{part: str(directory / name) for part, name in files.items()},
        model_type="nemo_transducer",
        num_threads=1,
        sample_rate=16_000,
        feature_dim=80,
        decoding_method="greedy_search",
    )
    loaded = time.monotonic()
    texts = []
    for clip in sorted(clips.glob("*.npy")):
        stream = recognizer.create_stream()
        stream.accept_waveform(16_000, np.load(clip))
        recognizer.decode_stream(stream)
        texts.append(stream.result.text)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    output.write_text(json.dumps(dict(
        texts=texts,
        load_s=loaded - started,
        decode_s=time.monotonic() - loaded,
        peak_rss_mib=peak / (2**20 if sys.platform == "darwin" else 2**10),
    )))


def _spawn(command):
    env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    subprocess.run([sys.executable, "-m", "grader.voice.calibrate", "--recognize", *map(str, command)], cwd=ROOT, env=env, check=True)


def name_heard(text):
    """Classify how the disputed caller-turn-02 name was transcribed."""
    return "/".join(name for name in ("van", "fan") if name in normalize(text)).title() or "neither"


def comparison_clips(raw, stamped, assets):
    """Return (condition, caller, 48 kHz samples) for every blind recognition."""
    clips = [("raw", caller, raw[caller]) for caller in CALLERS]
    for condition, kbps in (("clean", None), *((f"opus-{rate}", rate) for rate in OPUS_KBPS)):
        for caller in CALLERS:
            capture = stamped[caller] if kbps is None else opus(stamped[caller], kbps)
            # An empty hypothesis keeps this alignment and pilot pass recognizer-free.
            _, details = score_uplink(stamped[caller], capture, assets[caller], hypothesis="")
            clips.append((condition, caller, details["clean"]))
    clips += [(name, item.caller, corrupt(raw[item.caller], item)) for name, item in CORRUPTIONS.items()]
    return clips


def score_checkpoint(checkpoint, clips, passes, assets):
    """Score one checkpoint's transcripts after recognition has finished."""
    first, second = (item["texts"] for item in passes)
    if not len(first) == len(second) == len(clips):
        raise ValueError("recognizer skipped a clip")
    results, controls = [], []
    for (condition, caller, _), text, again in zip(clips, first, second):
        asset = assets[caller]
        row = dict(condition=condition, caller=caller, hypothesis=text, repeat_identical=text == again,
                   wer=word_error_rate(_reference_text(asset), text),
                   entity_accuracy_pct=_entity_accuracy(asset["entities"], text))
        if condition in CORRUPTIONS:
            entity = CORRUPTIONS[condition].entity
            row.update(entity=entity, rejected=_entity_accuracy([entity], text) == 0 and row["entity_accuracy_pct"] < 100)
            controls.append(row)
        else:
            row["intelligible"] = _turn_intelligibility(asset, text) == 100
            if caller == "caller-turn-02":
                row["name_heard"] = name_heard(text)
            results.append(row)
    return dict(
        url=checkpoint.url, sha256=checkpoint.sha256, active_pin=checkpoint.sha256 == ASR_MODEL_SHA256,
        deterministic=first == second,
        controls_rejected=all(row["rejected"] for row in controls),
        all_intelligible=all(row["intelligible"] for row in results),
        load_s=[item["load_s"] for item in passes], decode_s=[item["decode_s"] for item in passes],
        peak_rss_mib=max(item["peak_rss_mib"] for item in passes),
        results=results, controls=controls,
    )


def compare_checkpoints(cache, work):
    """Run every checkpoint twice in fresh, reference-free processes, then score."""
    stamp_voice_from_cache(cache, work / "ref")
    assets = {asset["id"]: asset for asset in json.loads((work / "ref/corpus.json").read_text())["assets"]}
    stamped = {name: audio.read_wav(work / f"ref/{name}.wav") for name in CALLERS}
    clips = comparison_clips(raw_corpus(cache), stamped, assets)
    blind = work / "clips"
    blind.mkdir()
    for index, (_, _, samples) in enumerate(clips):
        np.save(blind / f"{index:03}.npy", _resample(samples))
    with ThreadPoolExecutor(RECOGNIZER_JOBS) as pool:
        models = dict(zip(CHECKPOINTS, pool.map(lambda item: unpack(item, cache), CHECKPOINTS.values())))
        runs = [(name, work / f"{name}-{repeat}.json") for repeat in range(2) for name in CHECKPOINTS]
        list(pool.map(lambda run: _spawn((models[run[0]], CHECKPOINTS[run[0]].precision, blind, run[1])), runs))
    checkpoints = {
        name: score_checkpoint(item, clips, [json.loads(path.read_text()) for owner, path in runs if owner == name], assets)
        for name, item in CHECKPOINTS.items()
    }
    failures = []
    for name, item in checkpoints.items():
        failures += [f"{name}: repeat run changed a transcript"] * (not item["deterministic"])
        failures += [f"{name}: accepted {row['condition']}" for row in item["controls"] if not row["rejected"]]
    return dict(audio_s=sum(len(samples) for *_, samples in clips) / audio.RATE,
                concurrent_recognizers=RECOGNIZER_JOBS, checkpoints=checkpoints, failures=failures)


def _table(header, rows):
    return "\n".join("| " + " | ".join(map(str, row)) + " |" for row in (header, ["---"] * len(header), *rows))


def comparison_table(report):
    """Format the blind comparison as Markdown."""
    main, controls, cost = [], [], []
    for name, item in report["checkpoints"].items():
        by_condition = {}
        for row in item["results"]:
            by_condition.setdefault(row["condition"], []).append(row)
        for condition, rows in by_condition.items():
            cells = [f"{100 * row['wer']:.2f}% / {row['entity_accuracy_pct']:.2f}%" for row in rows]
            heard = next(row["name_heard"] for row in rows if "name_heard" in row)
            main.append([name, condition, *cells, heard, "yes" if all(row["repeat_identical"] for row in rows) else "NO"])
        controls += [[name, row["condition"], f"{100 * row['wer']:.2f}%", f"{row['entity_accuracy_pct']:.2f}%",
                      "rejected" if row["rejected"] else "ACCEPTED", row["hypothesis"]] for row in item["controls"]]
        cost.append([name + (" (active)" if item["active_pin"] else ""), "yes" if item["all_intelligible"] else "no",
                     *(" / ".join(f"{value:.1f}" for value in item[key]) for key in ("load_s", "decode_s")), f"{item['peak_rss_mib']:.0f}"])
    return "\n\n".join((
        _table(["checkpoint", "audio", *(f"{caller[-2:]} WER / entities" for caller in CALLERS), "02 name", "repeat identical"], main),
        _table(["checkpoint", "wrong audio", "WER", "entities", "verdict", "heard"], controls),
        _table(["checkpoint", "all prompts intelligible", "load s (2 runs)", "decode s (2 runs)", "peak RSS MiB"], cost),
        f"Each run decodes {report['audio_s']:.0f} s of audio on one thread, {report['concurrent_recognizers']} recognizers at a time.",
    ))


def pilot_checks(raw, stamped, assets):
    """Compare full-length pilot cancellation with the raw recordings, then damage each tail."""
    rows, failures = [], []
    for name in CALLERS + REPLIES:
        reference = stamped[name]
        tail = len(reference) // audio.BLOCK * audio.BLOCK
        _, details = score_uplink(reference, reference, assets[name], hypothesis="")
        wrong = np.flatnonzero(details["clean"] != raw[name])
        row = dict(asset=name, samples=len(reference), tail_ms=(len(reference) - tail) / MS,
                   mismatched_samples=len(wrong), mismatched_tail_samples=int((wrong >= tail).sum()))
        rows.append(row)
        if len(wrong):
            failures.append(f"{name}: pilot cancellation differs from raw audio in {len(wrong)} samples")
        if tail == len(reference):
            continue
        for damage, capture in (("truncated", reference[:tail]), ("zeroed", np.r_[reference[:tail], np.zeros(len(reference) - tail, np.int16)])):
            scores, details = score_uplink(reference, capture, assets[name], hypothesis="")
            row[f"{damage}_tail_coverage_pct"] = scores["audio_coverage_pct"]
            if any(value is not None for value in details["latency_ms"][tail // audio.STEP:]) or scores["audio_coverage_pct"] >= 100 or details["clean"][tail:].any():
                failures.append(f"{name}: {damage} tail was fabricated")
    return rows, failures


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


def alignment_row(job):
    """Track one clip through every clean time stretch and every faked loss."""
    name, reference, asset = job
    speech = _active_steps(_activity(reference, asset))

    def track(capture):
        matches, latency = _alignment(reference, capture, np.arange(len(capture)) / MS, asset)
        return matches, np.array([value is not None for value in latency])

    voip = opus(reference, 32, "voip")
    stretched, quality = {}, {}
    for condition, source in (("raw", reference), ("voip-32", voip)):
        for rate in STRETCHES:
            capture = time_stretch(source, rate)
            matches, found = track(capture)
            stretched[f"{condition} {rate:+.0%}"] = 100 * found[speech].mean()
            with tempfile.TemporaryDirectory() as temp:
                quality[f"{condition} {rate:+.0%}"] = audio.visqol(reference, capture, matches, Path(temp), speech=True)
    losses = []
    for length_ms in LOSSES_MS:
        for kind, (capture, replaced) in damaged(reference, length_ms).items():
            found, fake = track(capture)[1], speech & replaced
            row = dict(kind=kind, length_ms=length_ms, coverage_pct=100 * found[speech].mean(), replaced=int(fake.sum()),
                       credited=int(found[fake].sum()), limit=0)
            if kind in ("opus PLC", "repeat"):
                # Concealment extends real voicing, so any waveform matcher credits some of it.
                row["limit"] = sum(bool(fake[sample // audio.STEP]) for sample in audio.locate(reference, capture, np.arange(len(capture)) / MS))
            losses.append(row)
    return dict(asset=name, stretched=stretched, quality=quality, losses=losses)


def alignment_checks(stamped, assets):
    """Require time-stretched speech to pass Clean, and faked speech to earn no more than m0's matcher gives it."""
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
    mic, speaker = stamped[caller], stamped[reply]
    rebind = dict(ip_rebind_ms=4000, rebind_window_ms=2000)
    result["blackout"] = Capture(caller, reply, silence(mic, (400, 2700)), speaker)
    result["rebind/base"] = Capture(caller, reply, mic, speaker, rebind)
    result["rebind/drop"] = Capture(caller, reply, silence(mic, (3000, 5000)), speaker, rebind)
    result["stall"] = Capture(caller, reply, mic, silence(speaker, (0, 1000), (3000, 4500)), dict(scenario="tts-burst"))
    for name, stop in (("base", 1100), ("late", 1900)):
        result[f"barge-in/{name}"] = Capture(caller, reply, mic, silence(speaker, (stop, None)), dict(scenario="barge-in", barge_in_onset_ms=1000))
    # Caller 01 overlaps this reply throughout, so it needs no word timestamps.
    caller = "caller-turn-01"
    scenario = POLICY["scenarios"]["aec"]
    for name, lead_ms, metadata in (
        ("aec", 0, dict(rir_asset_id="rir-large-room")),
        # The epoch's own room, and a reply already playing when the caller interrupts.
        ("aec-lead", scenario["far_lead_ms"], {key: scenario[key] for key in ("rir_asset_id", "acoustic_delay_ms", "far_lead_ms", "enr_db")}),
    ):
        lead = lead_ms * MS
        near, mic = (np.pad(samples, (lead, len(speaker) - lead - len(samples))) for samples in (_unstamp(stamped[caller], corpus), stamped[caller]))
        echo = synthesize_echo(_unstamp(speaker, corpus), rooms[metadata["rir_asset_id"]], metadata.get("acoustic_delay_ms", 0), near, 0)
        metadata |= dict(scenario="aec", render_tap=True)
        result[f"{name}/base"] = Capture(caller, reply, mic[lead:], speaker, metadata, lead_ms)
        result[f"{name}/echo"] = Capture(caller, reply, np.clip(mic + echo, -32768, 32767).astype(np.int16)[lead:], speaker, metadata, lead_ms)
    return result


# Impairment: its baseline, its capture, and how each paired metric must move.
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
    "late barge-in stop": ("barge-in/base", "barge-in/late", {"downlink.barge_in_stop_ms": "up"}),
    **{name: (f"{capture}/base", f"{capture}/echo", {
        "aec.erle_db": "down", "aec.false_barge_in_rate_pct": "up", "aec.double_talk_wer": "up", "aec.entity_accuracy_pct": "down"})
       for name, capture in (("uncancelled echo", "aec"), ("uncancelled echo of an earlier reply", "aec-lead"))},
}


def _grade(reference, work, name, capture, cache):
    """Grade one capture through the production CLI and decode its replay."""
    root = work / name
    source = root / "capture"
    source.mkdir(parents=True)
    audio.write_wav(source / "audio.wav", capture.mic)
    audio.write_wav(source / "downlink.wav", capture.speaker)
    (source / "metadata.json").write_text(json.dumps(dict(uplink_asset_id=capture.caller, downlink_asset_id=capture.reply, **capture.metadata)))
    (source / "downlink_timestamps.json").write_text(json.dumps(dict(origin_ms=0, audio=[dict(sample=0, capture_ms=-capture.lead_ms)])))
    result = root / "result"
    subprocess.run([ROOT / "grader/voice/grade", reference, source, result, "--cache", cache], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", result / "comparison.mp4", "-map", "0:v", "-map", "0:a", "-f", "null", "-"], check=True)
    return validate(json.loads((result / "report.json").read_text()))


def verify(cache, work):
    """Regress the active recognizer and every Voice scorer over the full pinned corpus."""
    reference = work / "ref"
    stamp_voice_from_cache(cache, reference)
    corpus = json.loads((reference / "corpus.json").read_text())
    assets = {asset["id"]: asset for asset in corpus["assets"]}
    stamped = {name: audio.read_wav(reference / f"{name}.wav") for name in CALLERS + REPLIES}
    pilot, failures = pilot_checks(raw_corpus(cache), stamped, assets)
    # Unpack once before parallel graders share the model cache.
    active = [item for item in CHECKPOINTS.values() if item.sha256 == ASR_MODEL_SHA256]
    if len(active) != 1:
        raise ValueError("the active recognizer pin is not a calibrated checkpoint")
    unpack(active[0], cache)
    alignment, missed = alignment_checks(stamped, assets)
    failures += missed
    jobs = captures(stamped, {name: audio.read_wav(reference / f"{name}.wav") for name in ("rir-small-room", "rir-large-room")}, corpus)
    with ThreadPoolExecutor(GRADE_JOBS) as pool:
        reports = dict(zip(jobs, pool.map(lambda name: _grade(reference, work / "grades", name, jobs[name], cache), jobs)))
    clean = {}
    for name, report in reports.items():
        condition, _, caller = name.partition("/")
        if condition == "clean" or condition.startswith(("opus-", "voip-", "pcm24")):
            missed = floor_failures(report)
            clean[name] = dict(uplink=report["uplink"], downlink=report["downlink"], failures=missed)
            failures += [f"{name}: {item}" for item in missed]
        if condition == "clean":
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
    return dict(asr_model_sha256=ASR_MODEL_SHA256, pilot=pilot, alignment=alignment, clean=clean, controls=controls, failures=failures)


def _number(value):
    return "none" if value is None else f"{value:.4g}"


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
        _table(["faked speech", "loss ms", "credited", "limit"], fakes),
        _table(["impairment", "baseline -> impaired", "verdict"], controls),
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--verify", action="store_true", help="regress the active recognizer over the full corpus")
    mode.add_argument("--compare-checkpoints", action="store_true", help="compare pinned recognizers blind")
    mode.add_argument("--recognize", nargs=4, metavar=("MODEL", "PRECISION", "CLIPS", "OUTPUT"), help=argparse.SUPPRESS)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/moq-bench")
    parser.add_argument("--output", type=Path, help="JSON report path (default: .tmp/voice-calibrate/<mode>.json)")
    args = parser.parse_args()
    if args.recognize:
        model, precision, clips, output = args.recognize
        recognize(Path(model), precision, Path(clips), Path(output))
        return
    name, run, table = ("verify", verify, verify_table) if args.verify else ("compare-checkpoints", compare_checkpoints, comparison_table)
    output = (args.output or ROOT / f".tmp/voice-calibrate/{name}.json").resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        report = run(args.cache.resolve(), Path(work))
    report = dict(schema_version=SCHEMA_VERSION, mode=name, machine=platform.machine(), elapsed_s=time.monotonic() - started, **report)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(table(report), f"\nElapsed {report['elapsed_s']:.0f} s. Report: {output}", *(f"FAIL {item}" for item in report["failures"]), sep="\n")
    sys.exit(bool(report["failures"]))


if __name__ == "__main__":
    main()
