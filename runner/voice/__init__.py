"""Voice AI runner contracts and Linux impairment verification."""

from .contract import VoiceManifest, verify_adapter
from .impairment import (
    ImpairmentReport,
    verify_impairment,
)
from .matrix import VoiceRow, VOICE_ROWS, VoiceCell, VOICE_EPOCH, VOICE_SEEDS, voice_matrix

__all__ = [
    "VoiceRow", "VOICE_ROWS", "VoiceManifest", "verify_adapter", "ImpairmentReport",
    "verify_impairment",
    "VoiceCell", "VOICE_EPOCH", "VOICE_SEEDS", "voice_matrix",
]
