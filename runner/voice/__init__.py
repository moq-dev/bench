"""Voice AI runner contracts and Linux impairment verification."""

from .contract import VoiceAdapter, VoiceManifest, verify_adapter
from .impairment import (
    ImpairmentReport,
    WireBytesSampler,
    linux_netem_command,
    verify_impairment,
)
from .matrix import VoiceCell, VOICE_EPOCH, VOICE_SEEDS, voice_matrix

__all__ = [
    "VoiceAdapter", "VoiceManifest", "verify_adapter", "ImpairmentReport",
    "WireBytesSampler", "linux_netem_command", "verify_impairment",
    "VoiceCell", "VOICE_EPOCH", "VOICE_SEEDS", "voice_matrix",
]
