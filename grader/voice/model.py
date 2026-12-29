"""Pinned, offline Parakeet TDT model loading."""

import fcntl
import os
import shutil
import tarfile
import tempfile
from functools import cache
from pathlib import Path

from ..stamp import default_cache, fetch

# NVIDIA's nvidia/parakeet-tdt-0.6b-v2 is CC-BY-4.0 and k2-fsa/sherpa-onnx
# is Apache-2.0. Mirror the pinned archive because the upstream asr-models
# release tag is mutable.
MODEL = (
    "https://corpus.moq.dev/voice-epoch-1/models/"
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8-6fc4426b.tar.bz2",
    "6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714",
)
ASR_MODEL_SHA256 = MODEL[1]
MODEL_DIR = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"


def _safe_extract(archive: Path, destination: Path) -> Path:
    """Extract a pinned archive without permitting paths outside the cache."""
    with tarfile.open(archive, "r:bz2") as tar:
        root = destination.resolve()
        for member in tar.getmembers():
            target = (destination / member.name).resolve()
            if target != root and root not in target.parents:
                raise ValueError("model archive contains a path traversal")
        tar.extractall(destination, filter="data")
    model = destination / MODEL_DIR
    if not all((model / name).is_file() for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")):
        raise ValueError("Parakeet archive is missing a model file")
    return model


def model_dir(cache: Path | None = None) -> Path:
    """Fetch, verify, and unpack the exact model in the local cache."""
    cache = cache or default_cache()
    unpacked = cache / "voice" / "models" / MODEL[1] / MODEL_DIR

    def ready():
        return all((unpacked / name).is_file() for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"))

    if ready():
        return unpacked
    # A capture and a prefetch can both reach the same cold model cache.
    unpacked.parent.mkdir(parents=True, exist_ok=True)
    with (unpacked.parent / ".unpack.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if ready():
            return unpacked
        archive = fetch(cache / "voice" / "archives", MODEL)
        with tempfile.TemporaryDirectory(dir=unpacked.parent) as temp:
            model = _safe_extract(archive, Path(temp))
            if unpacked.exists():
                shutil.rmtree(unpacked)
            model.rename(unpacked)
    return unpacked


@cache
def _recognizer(directory: Path):
    """Load one single-threaded recognizer per pinned model in this worker."""
    os.environ["OMP_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"] = "1"
    try:
        import sherpa_onnx
    except ImportError as error:
        raise RuntimeError("sherpa-onnx is required for live Voice AI grading") from error
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(directory / "encoder.int8.onnx"),
        decoder=str(directory / "decoder.int8.onnx"),
        joiner=str(directory / "joiner.int8.onnx"),
        tokens=str(directory / "tokens.txt"),
        model_type="nemo_transducer",
        num_threads=1,
        sample_rate=16_000,
        feature_dim=80,
        decoding_method="greedy_search",
    )


def transcribe(samples, cache: Path | None = None):
    """Use a fresh stream so previous captures never influence this transcript."""
    recognizer = _recognizer(model_dir(cache))
    stream = recognizer.create_stream()
    stream.accept_waveform(16_000, samples.astype("float32"))
    recognizer.decode_stream(stream)
    result = stream.result
    return {"text": result.text, "tokens": getattr(result, "tokens", []), "timestamps": getattr(result, "timestamps", [])}
